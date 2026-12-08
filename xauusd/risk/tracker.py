"""The challenge tracker: replays the account log into one state.

States: NOT_STARTED, PHASE_1, PHASE_1_PASSED_PENDING_CONFIRMATION, PHASE_2, PHASE_2_PASSED_PENDING_CONFIRMATION,
FUNDED, BREACHED.

Passing a phase never starts the next one. When the balance reaches the phase target with enough trading days, the
state becomes PASSED_PENDING_CONFIRMATION and stays there, and new trades are blocked, until the user records the
firm's own confirmation together with the next phase's starting balance (a `phase_confirmed` entry). The Phase 1
balance is never reused for Phase 2. The tracker only ever says "this looks passed, stop and wait for the firm": the
firm's confirmation decides.

What it counts, and what is assumed (the firm's definitions are unknown, see config/challenge_fundedgrowx.json):
  * balance is the starting balance plus every recorded result and adjustment of the phase. Floating profit is not
    counted towards a pass.
  * a trading day is a UTC date. The number of days is the smaller of the dates trades were opened on and the dates
    they were closed on, so a pass is never declared early.
  * a breach is certain only for the overall limit, which is static: balance or any entered equity at or below the
    starting balance minus the overall percentage. The daily limit depends on a reset time that is unknown, so it is
    judged by the risk engine against every candidate boundary, not here."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from ..config import StatusConfig
from .ledger import LedgerError

NOT_STARTED = "NOT_STARTED"
PHASE_1 = "PHASE_1"
PHASE_1_PENDING = "PHASE_1_PASSED_PENDING_CONFIRMATION"
PHASE_2 = "PHASE_2"
PHASE_2_PENDING = "PHASE_2_PASSED_PENDING_CONFIRMATION"
FUNDED = "FUNDED"
BREACHED = "BREACHED"
ACTIVE = (PHASE_1, PHASE_2)
PENDING = (PHASE_1_PENDING, PHASE_2_PENDING)
UTC = dt.timezone.utc


@dataclass(frozen=True)
class Position:
    id: str
    idea: Optional[str]
    side: str
    lots: float
    entry: float
    stop: Optional[float]
    take_profit: Optional[float]

    @property
    def idea_key(self) -> str:
        return self.idea or "position:" + self.id


@dataclass(frozen=True)
class Closed:
    seq: int
    id: str
    idea: Optional[str]
    side: str
    lots: float
    entry: float
    exit: float
    pnl: float
    opened_ts: int
    closed_ts: int

    @property
    def idea_key(self) -> str:
        return self.idea or "trade:" + self.id


@dataclass(frozen=True)
class Idea:
    key: str
    lots: float
    pnl: float
    opened_ts: int
    closed_ts: int
    tickets: int


def group_ideas(trades: Sequence[Closed]) -> List[Idea]:
    """Closed tickets grouped into ideas (stacked tickets are one idea), oldest close first."""
    by: Dict[str, List[Closed]] = {}
    for t in trades:
        by.setdefault(t.idea_key, []).append(t)
    out = [Idea(k, round(sum(t.lots for t in ts), 8), round(sum(t.pnl for t in ts), 8), min(t.opened_ts for t in ts),
                max(t.closed_ts for t in ts), len(ts)) for k, ts in by.items()]
    return sorted(out, key=lambda i: (i.closed_ts, i.key))


@dataclass
class TrackerState:
    state: str = NOT_STARTED
    mode: Optional[str] = None
    phase: Optional[str] = None                         # "1", "2" or "funded"
    starting_balance: Optional[float] = None
    target_pct: Optional[float] = None
    daily_pct: Optional[float] = None
    overall_pct: Optional[float] = None
    min_days: Optional[int] = None
    target_balance: Optional[float] = None
    firm_floor: Optional[float] = None                  # the static overall limit
    balance: Optional[float] = None                     # starting balance + recorded results + adjustments
    trades: List[Closed] = field(default_factory=list)
    adjustments: float = 0.0
    adj_log: List[tuple] = field(default_factory=list)   # (time recorded, amount) of every adjustment in this phase
    snapshot: Optional[Dict[str, Any]] = None           # the latest snapshot of this phase with its seq and ts
    changes_after_snapshot: bool = False                # a result or adjustment was recorded after the latest snapshot
    trading_days: int = 0
    target_reached: bool = False
    days_short: bool = False                            # target reached but too few trading days
    passed_ts: Optional[int] = None
    breach_reason: Optional[str] = None
    confirmation: Optional[str] = None                  # the firm's words that started this phase
    last_ts: Optional[int] = None
    events: int = 0

    @property
    def profit(self) -> Optional[float]:
        return None if self.balance is None or self.starting_balance is None else self.balance - self.starting_balance

    @property
    def profit_pct(self) -> Optional[float]:
        return None if self.profit is None else 100.0 * self.profit / self.starting_balance


def _params(chal: StatusConfig, phase: str) -> Dict[str, Any]:
    p = "phase%s." % phase
    get = lambda n: chal.fields.get(p + n, {}).get("value")
    return {"target_pct": get("profit_target_pct"), "daily_pct": get("daily_loss_pct"), "overall_pct": get("overall_loss_pct"),
            "min_days": get("min_trading_days")}


def _days(trades: Sequence[Closed]) -> int:
    if not trades:
        return 0
    d = lambda ts: dt.datetime.fromtimestamp(ts, UTC).date()
    return min(len({d(t.opened_ts) for t in trades}), len({d(t.closed_ts) for t in trades}))


def compute(events: Sequence[dict], chal: StatusConfig) -> TrackerState:
    """Replay the log. Raises LedgerError for a sequence the rules do not allow (for example confirming phase 2
    before phase 1 is passed, or opening an account while one is active)."""
    st = TrackerState()
    for ev in events:
        t, d, seq = ev["type"], ev["data"], ev["seq"]
        st.events, st.last_ts = seq, ev["ts"]
        if t == "account_open":
            if st.state not in (NOT_STARTED, BREACHED):
                raise LedgerError("entry %d opens an account while one is still active (state %s)" % (seq, st.state))
            st = _begin(TrackerState(events=seq, last_ts=ev["ts"]), "1", d["mode"], d["starting_balance"], chal, None)
            st.state = PHASE_1
            continue
        if t == "phase_confirmed":
            if st.state == PHASE_1_PENDING and d["to_phase"] == 2:
                st = _begin(TrackerState(events=seq, last_ts=ev["ts"]), "2", st.mode, d["starting_balance"], chal, d["firm_confirmation"])
                st.state = PHASE_2
            elif st.state == PHASE_2_PENDING and d["to_phase"] == "funded":
                st = _begin(TrackerState(events=seq, last_ts=ev["ts"]), "funded", st.mode, d["starting_balance"], chal, d["firm_confirmation"])
                st.state = FUNDED
            else:
                raise LedgerError("entry %d confirms %r but the state is %s: a phase can only be confirmed after it is passed" % (seq, d["to_phase"], st.state))
            continue
        if st.state == NOT_STARTED:
            raise LedgerError("entry %d (%s) comes before any account_open" % (seq, t))
        if t == "snapshot":
            st.snapshot = {"seq": seq, "ts": ev["ts"], "balance": d["balance"], "equity": d["equity"],
                           "positions": [Position(**p) for p in d["positions"]]}
            st.changes_after_snapshot = False
        elif t == "trade_closed":
            st.trades.append(Closed(seq, **d))
            st.balance = round(st.balance + d["pnl"], 8)
            st.changes_after_snapshot = st.snapshot is not None
        elif t == "adjustment":
            st.adjustments = round(st.adjustments + d["amount"], 8)
            st.adj_log.append((ev["ts"], d["amount"]))
            st.balance = round(st.balance + d["amount"], 8)
            st.changes_after_snapshot = st.snapshot is not None
        st.trading_days = _days(st.trades)
        _evaluate(st, ev["ts"])
    return st


def _begin(st: TrackerState, phase: str, mode: str, start: float, chal: StatusConfig, confirmation: Optional[str]) -> TrackerState:
    st.mode, st.phase, st.starting_balance, st.balance, st.confirmation = mode, phase, float(start), float(start), confirmation
    if phase in ("1", "2"):
        p = _params(chal, phase)
        st.target_pct, st.daily_pct, st.overall_pct, st.min_days = p["target_pct"], p["daily_pct"], p["overall_pct"], p["min_days"]
        if st.target_pct is not None:
            st.target_balance = round(start * (1 + st.target_pct / 100.0), 8)
        if st.overall_pct is not None:
            st.firm_floor = round(start * (1 - st.overall_pct / 100.0), 8)
    return st


def _evaluate(st: TrackerState, ts: int) -> None:
    if st.state in (BREACHED, FUNDED) or st.firm_floor is None:
        return
    eq = st.snapshot["equity"] if st.snapshot else None
    if st.balance <= st.firm_floor + 1e-9 or (eq is not None and eq <= st.firm_floor + 1e-9):
        st.breach_reason = "balance %.2f or equity %s is at or below the overall limit %.2f" % (
            st.balance, "%.2f" % eq if eq is not None else "n/a", st.firm_floor)
        st.state = BREACHED
        return
    if st.state in ACTIVE and st.target_balance is not None and st.balance >= st.target_balance - 1e-9:
        st.target_reached = True
        if st.min_days is not None and st.trading_days >= st.min_days:
            st.state = PHASE_1_PENDING if st.phase == "1" else PHASE_2_PENDING
            st.passed_ts = ts
            st.days_short = False
        else:
            st.days_short = True
    elif st.state in ACTIVE:
        st.target_reached = st.target_reached and st.balance >= (st.target_balance or 0)
        st.days_short = st.days_short and st.target_reached


def describe(st: TrackerState) -> List[str]:
    """Plain lines for the status command."""
    if st.state == NOT_STARTED:
        return ["No account is recorded yet. Start one with: account open --mode practice --balance 5000"]
    out = ["State: %s (%s mode, phase %s)" % (st.state, st.mode, st.phase)]
    if st.phase == "funded":
        return out + ["Funded account: its limits are not known to this system, so no trade is proposed for it."]
    out.append("Starting balance %.2f, recorded balance %.2f (%+.2f, %+.2f%%)" % (st.starting_balance, st.balance, st.profit, st.profit_pct))
    if st.target_balance is not None:
        out.append("Target %.2f (%s%%), still to make %.2f" % (st.target_balance, "%g" % st.target_pct, max(0.0, st.target_balance - st.balance)))
    if st.firm_floor is not None:
        out.append("Firm overall limit (static) %.2f, room above it %.2f" % (st.firm_floor, st.balance - st.firm_floor))
    if st.min_days is not None:
        out.append("Trading days %d of %d (distinct UTC dates, assumed definition)" % (st.trading_days, st.min_days))
    if st.days_short:
        out.append("The target is reached but only %d of %d trading days are done: this is NOT a pass yet" % (st.trading_days, st.min_days))
    if st.state in PENDING:
        nxt = "2" if st.state == PHASE_1_PENDING else "funded"
        out.append("PASSED on the numbers you recorded. No new trade is proposed. Wait for the firm's confirmation, then record it with: "
                   "challenge confirm --to %s --balance <the starting balance the firm gives> --confirmation \"<the firm's words>\"" % nxt)
    if st.state == BREACHED:
        out.append("BREACHED: %s" % st.breach_reason)
    if st.confirmation:
        out.append("This phase started on the firm's confirmation: %s" % st.confirmation)
    return out
