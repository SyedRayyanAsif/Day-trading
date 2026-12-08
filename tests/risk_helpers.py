"""Shared pieces for the Phase 8 tests: the real settings, a log builder that bypasses the file, and the Phase 7 BUY story
proposal (hand checked: worst fill 4055.6304, stop 4050.92, risk at the worst edge 4.7104 points)."""
import copy
import dataclasses
import json
import os
import shutil

from xauusd.config import StatusConfig, challenge_blockers, load_challenge, load_instrument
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
SHIPPED_INS = load_instrument(os.path.join(CFG_DIR, "instrument.json"))
SHIPPED_RISK = RiskConfig.from_file(os.path.join(CFG_DIR, "risk.json"))

# The hand worked numbers in these tests assume exactly these settings, so they are pinned here and do not move when
# config/risk.json or config/instrument.json is edited (the shipped files are tested on their own, see TestShippedSettings).
REFERENCE_RISK = {"risk_per_trade_pct": 0.5, "internal_daily_stop_pct": 2.0, "internal_overall_stop_pct": 5.0, "firm_margin_pct": 1.0,
                  "max_open_ideas": 1, "max_consecutive_losses": 3, "lockout_hours": 24, "max_spread": 1.2, "require_measured_spread": True,
                  "slippage_allowance": 0.3, "assumed_commission_per_lot": 0.0, "lots_cap": 0.5, "snapshot_max_age_minutes": 30,
                  "ledger_tolerance_usd": 1.0, "pnl_tolerance_usd": 3.0, "daily_boundaries_utc": [0, 21, 22, 23]}
REFERENCE_INSTRUMENT = {"contract_size": (100, "inferred"), "tick_size": (0.01, "inferred"), "tick_value_per_lot": (1.0, "inferred"),
                        "min_lot": (0.02, "inferred"), "lot_step": (0.01, "inferred"), "max_lot": (None, "unknown"),
                        "commission_per_lot_round_turn": (None, "unknown"), "account_currency": ("USD", "assumed")}


def reference_risk_fields():
    assert set(REFERENCE_RISK) == set(SHIPPED_RISK._f), "a setting was added to config/risk.json: pin it in REFERENCE_RISK"
    return {k: dict(f, value=REFERENCE_RISK[k], status="assumed") for k, f in SHIPPED_RISK._f.items()}


def reference_instrument_fields():
    fields = {k: dict(v) for k, v in SHIPPED_INS.fields.items()}
    for k, (value, status) in REFERENCE_INSTRUMENT.items():
        fields[k] = dict(fields[k], value=value, status=status)
    return fields


def reference_config_dir(dst):
    """A copy of config/ whose risk.json and instrument.json carry the pinned reference values, for the command tests."""
    shutil.copytree(CFG_DIR, dst)
    raw = {k: dict(v) for k, v in reference_risk_fields().items()}
    with open(os.path.join(CFG_DIR, "risk.json")) as fh:
        shipped = json.load(fh)
    out = {k: (shipped[k] if k == "_note" else {"value": raw[k]["value"], "status": raw[k]["status"], "evidence": "reference value of the tests"}) for k in shipped}
    with open(os.path.join(dst, "risk.json"), "w") as fh:
        json.dump(out, fh)
    with open(os.path.join(CFG_DIR, "instrument.json")) as fh:
        ins = json.load(fh)
    for k, (value, status) in REFERENCE_INSTRUMENT.items():
        ins[k] = dict(ins[k], value=value, status=status)
    with open(os.path.join(dst, "instrument.json"), "w") as fh:
        json.dump(ins, fh)
    return dst


INS = StatusConfig(reference_instrument_fields())
RISK = RiskConfig(reference_risk_fields())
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
