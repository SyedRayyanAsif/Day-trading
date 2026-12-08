"""Stage 2 of the backtest: fills, exits, sizing and the account, in time order.

Every proposal the signal engine made is offered to a simulated user who behaves the way the proposal tells them to:
  * a proposal that persists from minute to minute is ONE offer, acted on at its first minute
  * the real Phase 8 risk engine (`risk.engine.check`) is run on it, against an account built by the real tracker from
    the trades so far. A blocked offer is skipped. The size is the one the risk engine gives, nothing else
  * the order reaches the terminal `delay_s` seconds later and fills at the open of the M1 bar in which that moment falls
  * the user places it only while the price is inside the entry zone and the spread is at most the proposal's limit
  * the stop and target are attached at once and never moved

Prices are MID prices. Costs, all stated numbers in `Costs`:
  * a buy fills at mid + half the spread (the ask), a sell at mid - half the spread
  * a long closes at the bid, a short at the ask, so a stop is hit when the bid (ask) reaches it, not the mid
  * a stop is a market order: it fills at the stop minus (plus) `stop_slip`, or at the bar open when the price gapped over it
  * a target is a limit order: it fills at the target, never better
  * when one M1 bar reaches both the stop and the target, the STOP is taken first
  * the trade is closed at the first bar open at or after `max_hold_minutes` (config/signals.json) when neither was hit
The M1 bar of the fill is itself checked for the stop and the target, after the fill at its open.
What this cannot know: the real fill price inside a minute, the terminal's own spread, requotes, or slippage on a news
spike. The sensitivity runs move these numbers to show how much the answer depends on them."""
from __future__ import annotations

import datetime as dt
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Tuple

from ..risk import engine as E
from ..risk import tracker as T
from ..risk.config import RiskConfig
from .series import Series

UTC = dt.timezone.utc
MIN = 60
SPREAD = "the terminal spread was above the proposal's limit"
LATE = "the order arrived after the proposal expired"
NOBAR = "no bar to fill on inside the proposal's life"
STOPPED = "the stop level traded before the order arrived"
ZONE = "the price was outside the entry zone when the order arrived"
UNRESOLVED = "unresolved at the end of the data"


@dataclass(frozen=True)
class Costs:
    spread: float = 0.55         # price points between bid and ask while the trade is open
    entry_slip: float = 0.0      # extra points against the user on the entry market order
    stop_slip: float = 0.30      # extra points against the user when a stop fills (the risk engine's own allowance)
    delay_s: int = 60            # seconds from the proposal to the order reaching the terminal


@dataclass
class Trade:
    id: str
    attempt: int
    offer_ts: int
    side: str
    kind: str
    score: float
    lots: float
    entry_ts: int
    entry: float
    stop: float
    target: float
    exit_ts: int
    exit: float
    reason: str
    pnl: float
    planned_loss: float          # the risk engine's loss at the stop for this size, USD
    fingerprint: str

    @property
    def r(self) -> float:
        return self.pnl / self.planned_loss if self.planned_loss > 0 else 0.0

    @property
    def hold_min(self) -> float:
        return (self.exit_ts - self.entry_ts) / 60.0


@dataclass
class Attempt:
    index: int
    start_ts: int
    trades: List[Trade] = field(default_factory=list)
    result: str = "open"         # passed | breached | open
    end_ts: Optional[int] = None
    end_balance: Optional[float] = None


@dataclass
class SimResult:
    trades: List[Trade]
    attempts: List[Attempt]
    offers: int
    skips: Counter               # reason -> count
    unresolved: int              # filled trades that never reached an exit before the data ended
    costs: Costs


def walk_exit(bars, i0: int, side: str, stop: float, target: float, spread: float, stop_slip: float, hold_end: int
              ) -> Optional[Tuple[int, float, str]]:
    """(exit time, exit price, reason) for a position opened at the open of bars[i0], or None when the data ends first."""
    h = spread / 2.0
    buy = side == "buy"
    for i in range(i0, len(bars)):
        b = bars[i]
        if b.ts >= hold_end:
            return b.ts, (b.open - h) if buy else (b.open + h), "time"
        if buy:
            if b.open - h <= stop:
                return b.ts, b.open - h - stop_slip, "stop (gap)"
            if b.open - h >= target:
                return b.ts, target, "target (gap)"
            if b.low - h <= stop:
                return b.ts + MIN, stop - stop_slip, "stop"
            if b.high - h >= target:
                return b.ts + MIN, target, "target"
        else:
            if b.open + h >= stop:
                return b.ts, b.open + h + stop_slip, "stop (gap)"
            if b.open + h <= target:
                return b.ts, target, "target (gap)"
            if b.high + h >= stop:
                return b.ts + MIN, stop + stop_slip, "stop"
            if b.low + h <= target:
                return b.ts + MIN, target, "target"
    return None


def try_fill(p: dict, series: Series, costs: Costs, hold_min: int):
    """Place the proposal. Returns (Fill or None, why not). Fill = (entry_ts, entry price, exit_ts, exit price, reason)."""
    bars = series.bars["M1"]
    now = p["as_of"]
    side = p["direction"].lower()
    buy = side == "buy"
    limit = p.get("spread", {}).get("max_acceptable_in_terminal")
    if limit is not None and costs.spread > limit + 1e-9:
        return None, SPREAD
    fill_ts = now + (costs.delay_s // MIN) * MIN
    if fill_ts >= p["expiry"]["ts"]:
        return None, LATE
    i0 = series.first_after("M1", fill_ts)
    if i0 is None or bars[i0].ts >= p["expiry"]["ts"]:
        return None, NOBAR
    b0 = bars[i0]
    h = costs.spread / 2.0
    j = series.first_after("M1", now)
    while j is not None and j < i0:                         # the stop level traded before the order arrived: the proposal says discard
        b = bars[j]
        if (buy and b.low - h <= p["stop"]) or (not buy and b.high + h >= p["stop"]):
            return None, STOPPED
        j += 1
    z = p["entry"]
    if not (z["zone_low"] - 1e-9 <= b0.open <= z["zone_high"] + 1e-9):
        return None, ZONE
    entry = b0.open + h + costs.entry_slip if buy else b0.open - h - costs.entry_slip
    out = walk_exit(bars, i0, side, p["stop"], p["take_profit"], costs.spread, costs.stop_slip, b0.ts + hold_min * MIN)
    if out is None:
        return None, UNRESOLVED
    return (b0.ts, entry, out[0], out[1], out[2]), ""


def offers(proposals: List[dict]) -> List[dict]:
    """One offer per run of consecutive-minute proposals for the same zone and side, at its first minute."""
    last: Dict[tuple, int] = {}
    out = []
    for p in sorted(proposals, key=lambda p: p["as_of"]):
        s = p["setup"]
        key = (p["direction"], s["kind"], s["zone_low"], s["zone_high"])
        if key not in last or p["as_of"] - last[key] > MIN:
            out.append(p)
        last[key] = p["as_of"]
    return out


class Account:
    """The simulated account: builds the real tracker's state from the trades so far."""

    def __init__(self, start: float, chal, risk_cfg: RiskConfig, ins, blockers, clock, params):
        self.start, self.chal, self.cfg, self.ins, self.blockers, self.clock, self.params = start, chal, risk_cfg, ins, blockers, clock, params

    def events(self, attempt: Attempt, now: int, equity_extra: float, open_trade: Optional[Trade], snapshot: bool = True) -> List[dict]:
        ev = [{"seq": 1, "ts": attempt.start_ts, "type": "account_open",
               "data": {"mode": "practice", "phase": 1, "starting_balance": self.start}}]
        for t in attempt.trades:
            if t.exit_ts <= now:
                ev.append({"seq": len(ev) + 1, "ts": t.exit_ts, "type": "trade_closed",
                           "data": {"id": t.id, "idea": t.id, "side": t.side, "lots": t.lots, "entry": t.entry, "exit": t.exit, "pnl": t.pnl,
                                    "opened_ts": t.entry_ts, "closed_ts": t.exit_ts}})
        if snapshot:
            bal = round(self.start + sum(t.pnl for t in attempt.trades if t.exit_ts <= now), 2)
            pos = []
            if open_trade is not None:
                pos.append({"id": open_trade.id, "idea": open_trade.id, "side": open_trade.side, "lots": open_trade.lots,
                            "entry": open_trade.entry, "stop": open_trade.stop, "take_profit": open_trade.target})
            ev.append({"seq": len(ev) + 1, "ts": now, "type": "snapshot", "data": {"balance": bal, "equity": round(bal + equity_extra, 2), "positions": pos}})
        return ev


def floating(t: Trade, series: Series, now: int, spread: float, contract: float) -> float:
    """Open profit of a position at the last closed M1 bar before `now`, marked at the closing side of the spread."""
    if now <= t.entry_ts:
        return 0.0                                           # the order has not filled yet
    i = series.first_after("M1", now)
    i = (len(series.bars["M1"]) if i is None else i) - 1
    mid = series.bars["M1"][i].close
    h = spread / 2.0
    move = (mid - h) - t.entry if t.side == "buy" else t.entry - (mid + h)
    return move * t.lots * contract


def simulate(proposals: List[dict], series: Series, costs: Costs, *, risk_cfg: RiskConfig, ins, chal, blockers, clock, params,
             hold_min: int, start: float = 5000.0, t0: Optional[int] = None) -> SimResult:
    """Offer every proposal, in time order, to the simulated user. `start` is the account's starting balance."""
    prm, problem, _ = E.instrument_params(ins, risk_cfg)
    if prm is None:
        raise ValueError("the instrument cannot be sized: %s" % problem)
    acct = Account(start, chal, risk_cfg, ins, blockers, clock, params)
    ofs = offers(proposals)
    skips: Counter = Counter()
    first_ts = (t0 if t0 is not None else (ofs[0]["as_of"] if ofs else 0)) - 1
    attempts = [Attempt(1, first_ts)]
    unresolved = 0
    seq = 0
    all_trades: List[Trade] = []
    for p in ofs:
        now = p["as_of"]
        att = attempts[-1]
        open_trade = next((t for t in att.trades if t.offer_ts <= now < t.exit_ts), None)       # an order in flight counts as open
        extra = floating(open_trade, series, now, costs.spread, prm["contract"]) if open_trade else 0.0
        st = T.compute(acct.events(att, now, extra, open_trade), chal)
        if st.state in (T.PHASE_1_PENDING, T.BREACHED):
            att.result = "passed" if st.state == T.PHASE_1_PENDING else "breached"
            att.end_ts, att.end_balance = st.last_ts, st.balance
            att = Attempt(len(attempts) + 1, now - 1)
            attempts.append(att)
            open_trade, extra = None, 0.0
            st = T.compute(acct.events(att, now, 0.0, None), chal)
        v = E.check(E.RiskInputs(now, p, st, None, risk_cfg, ins, chal, blockers, clock))
        if not v.passed:
            first = next((c for c in v.checks if not c.ok), None)
            skips["risk engine: " + (first.name if first else "sizing")] += 1
            continue
        fill, why = try_fill(p, series, costs, hold_min)
        if fill is None:
            unresolved += why == UNRESOLVED
            skips[("" if why == UNRESOLVED else "missed: ") + why] += 1
            continue
        ets, entry, xts, xpx, reason = fill
        lots = v.sizing.lots
        move = xpx - entry if p["direction"] == "BUY" else entry - xpx
        pnl = round(move * lots * prm["contract"] - prm["commission"] * lots, 2)
        seq += 1
        tr = Trade("bt-%04d" % seq, att.index, now, p["direction"].lower(), p["setup"]["kind"], p["score"]["total"], lots, ets, round(entry, 3), p["stop"],
                   p["take_profit"], xts, round(xpx, 3), reason, pnl, v.sizing.loss_at_lots, p["fingerprint"])
        att.trades.append(tr)
        all_trades.append(tr)
    last = attempts[-1]
    end_state = T.compute(acct.events(last, 1 << 40, 0.0, None, snapshot=False), chal)
    if end_state.state in (T.PHASE_1_PENDING, T.BREACHED):
        last.result = "passed" if end_state.state == T.PHASE_1_PENDING else "breached"
        last.end_ts, last.end_balance = end_state.last_ts, end_state.balance
    else:
        last.end_balance = end_state.balance
    return SimResult(all_trades, attempts, len(ofs), skips, unresolved, costs)
