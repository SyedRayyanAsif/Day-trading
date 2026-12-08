"""Shared pieces for the Phase 8 tests: the real settings, a log builder that bypasses the file, and the Phase 7 BUY story
proposal (hand checked: worst fill 4055.6304, stop 4050.92, risk at the worst edge 4.7104 points)."""
import dataclasses
import os

from xauusd.config import challenge_blockers, load_challenge, load_instrument
from xauusd.data.clock import MarketClock
from xauusd.risk import ledger
from xauusd.risk.config import RiskConfig
from xauusd.risk.engine import RiskInputs
from xauusd.risk.tracker import compute
from tests.signal_story import UTC, epoch
from tests.test_signal_engine import BY, END, run

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG_DIR = os.path.join(ROOT, "config")
CHAL = load_challenge(os.path.join(CFG_DIR, "challenge_fundedgrowx.json"))
INS = load_instrument(os.path.join(CFG_DIR, "instrument.json"))
RISK = RiskConfig.from_file(os.path.join(CFG_DIR, "risk.json"))
CLOCK = MarketClock.from_file(os.path.join(CFG_DIR, "market_hours_dukascopy.json"))
NOW = END                                                       # Tuesday 2026-12-01 10:41 UTC, the market is open
DAY = 86400
PROPOSAL = run(BY, END).proposal                                # the BUY story at the default measured spread 0.40


class Log:
    """Builds log events directly (validated by the real schema, hash fields not needed by the tracker)."""

    def __init__(self):
        self.events = []

    def add(self, ts, typ, **data):
        self.events.append({"seq": len(self.events) + 1, "ts": ts, "type": typ, "data": ledger.clean(typ, data)})
        return self

    def open(self, ts=NOW - 3 * DAY, mode="practice", balance=5000.0):
        return self.add(ts, "account_open", mode=mode, phase=1, starting_balance=balance)

    def snap(self, ts=NOW - 300, balance=5000.0, equity=None, positions=()):
        return self.add(ts, "snapshot", balance=balance, equity=balance if equity is None else equity, positions=list(positions))

    def trade(self, closed, pnl, lots=0.03, idea=None, tid=None, opened=None, side="buy", entry=4000.0, exit=None):
        tid = tid or "t%d" % (len(self.events) + 1)
        exit = exit if exit is not None else entry + pnl / (lots * 100.0)
        return self.add(closed, "trade_closed", id=tid, idea=idea, side=side, lots=lots, entry=entry, exit=exit, pnl=pnl,
                        opened_ts=opened if opened is not None else closed - 600, closed_ts=closed)

    def adjust(self, ts, amount, note="fee"):
        return self.add(ts, "adjustment", amount=amount, note=note)

    def state(self):
        return compute(self.events, CHAL)


def pos(pid="1", idea="A", side="buy", lots=0.03, entry=4055.0, stop=4050.0, take_profit=4073.0):
    return {"id": pid, "idea": idea, "side": side, "lots": lots, "entry": entry, "stop": stop, "take_profit": take_profit}


def inputs(log=None, proposal=PROPOSAL, now=NOW, state=None, **kw):
    """RiskInputs for the story. By default a fresh practice account with a snapshot of 5000 / 5000 five minutes ago."""
    if state is None:
        log = log or Log().open().snap()
        state = log.state()
    a = dict(now=now, proposal=proposal, tracker=state, log_error=None, cfg=RISK, instrument=INS, challenge=CHAL,
             challenge_blockers=challenge_blockers(CHAL), clock=CLOCK, usual_lots=(0.06, 0.08))
    a.update(kw)
    return RiskInputs(**a)


def with_(proposal, **path):
    """A copy of the proposal with one nested value replaced: with_(P, **{"spread.used": 2.0})."""
    import copy
    p = copy.deepcopy(proposal)
    for dotted, value in path.items():
        node = p
        keys = dotted.split(".")
        for k in keys[:-1]:
            node = node[k]
        if value is DELETE:
            del node[keys[-1]]
        else:
            node[keys[-1]] = value
    return p


DELETE = object()


def check_named(verdict, name):
    return next(c for c in verdict.checks if c.name == name)
