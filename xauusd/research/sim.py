"""Run a list of ideas through one set of costs and one set of account rules, in time order.

The same rules for every strategy:
  * the order reaches the terminal `delay_s` after the idea and fills at the open of that M1 bar, at the ask (buy) or bid (sell)
  * the stop is a market order: it fills `stop_slip` worse, or at the bar open when the price gapped over it. A long closes at the bid, a short
    at the ask, so the spread is paid on both ends. When one bar reaches both stop and target the STOP is taken (backtest.sim.walk_exit)
  * the target is a limit order and fills at its price
  * the trade closes at the first bar open after `hold_min`, or 5 minutes before the market closes, whichever is first
  * one position at a time, at most `max_trades_per_day` entries per UTC day, entries only between `entry_from_utc` and `entry_to_utc`,
    never in the news skip window, never when the market is closed
  * size: the lots that lose exactly `risk_pct` of the balance at the stop, stop slippage and spread included, with no lot rounding.
    So a stop loss is -1 R and every result is written in R, in dollars on a compounding account, and in percent
No commission (the terminal history fits zero, see config/instrument.json). The challenge rules of Phase 8 (daily and overall loss limits)
are NOT applied here: this answers only whether a strategy makes money, not whether it survives the evaluation."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from ..backtest.series import Series
from ..backtest.sim import Costs, walk_exit
from .config import ResearchConfig
from .ideas import Idea

UTC = dt.timezone.utc
MIN = 60


@dataclass
class RTrade:
    strategy: str
    side: str
    idea_ts: int
    entry_ts: int
    entry: float
    stop: float
    target: float
    exit_ts: int
    exit: float
    reason: str
    r: float
    pnl: float          # dollars at the risk setting on the running balance
    balance: float      # balance after the trade

    @property
    def id(self) -> str:
        return "%s-%d" % (self.strategy, self.entry_ts)

    @property
    def hold_min(self) -> float:
        return (self.exit_ts - self.entry_ts) / 60.0


def costs_of(cfg: ResearchConfig) -> Costs:
    return Costs(spread=cfg.spread, entry_slip=0.0, stop_slip=cfg.stop_slip, delay_s=cfg.delay_s)


def allowed(cfg: ResearchConfig, clock, ts: int) -> bool:
    """May a new trade be opened at the minute `ts`?"""
    t = dt.datetime.fromtimestamp(ts, UTC)
    if t.weekday() >= 5 or not clock.is_open(ts):
        return False
    if not cfg.entry_from_utc <= t.hour < cfg.entry_to_utc:
        return False
    m = t.hour * 60 + t.minute
    return not cfg.news_skip_from_min <= m < cfg.news_skip_to_min


def hold_end(clock, entry_ts: int, hold_min: int) -> int:
    """The time exit: `hold_min` after the entry, or 5 minutes before the first closed minute, whichever is earlier."""
    end = entry_ts + hold_min * MIN
    for k in range(1, hold_min + 1):
        if not clock.is_open(entry_ts + k * MIN):
            return max(entry_ts + MIN, entry_ts + k * MIN - 5 * MIN)
    return end


UNRESOLVED = "unresolved"


def fill(series: Series, clock, idea: Idea, costs: Costs, tp_r: Optional[float], hold_min: int):
    """(entry_ts, entry, stop, target, exit_ts, exit, reason, R) or None when the idea cannot be traded. tp_r None means the idea's own target."""
    return fill_why(series, clock, idea, costs, tp_r, hold_min)[0]


def fill_why(series: Series, clock, idea: Idea, costs: Costs, tp_r: Optional[float], hold_min: int):
    """Like `fill`, with the reason: ("", ...) filled and closed, UNRESOLVED when the stored bars end before the trade is over (a live paper trade
    still open), anything else when the idea cannot be traded."""
    bars = series.bars["M1"]
    buy = idea.side == "buy"
    if idea.max_spread is not None and costs.spread > idea.max_spread + 1e-9:
        return None, "not tradable"
    fill_ts = idea.as_of + (costs.delay_s // MIN) * MIN
    if idea.expiry is not None and fill_ts >= idea.expiry:
        return None, "not tradable"
    i0 = series.first_after("M1", fill_ts)
    if i0 is None:
        return None, UNRESOLVED                               # the bar of the fill has not arrived yet
    if idea.expiry is not None and bars[i0].ts >= idea.expiry:
        return None, "not tradable"
    b0 = bars[i0]
    if b0.ts - idea.as_of > 10 * MIN:                        # a hole in the feed: the order would not be placed
        return None, "not tradable"
    h = costs.spread / 2.0
    mid = b0.open
    if idea.zone_low is not None and not (idea.zone_low - 1e-9 <= mid <= idea.zone_high + 1e-9):
        return None, "not tradable"
    if idea.stop_price is not None:
        d = (mid - idea.stop_price) if buy else (idea.stop_price - mid)
        stop = idea.stop_price
    else:
        d = idea.stop_dist
        stop = mid - d if buy else mid + d
    if d <= 0:
        return None, "not tradable"
    j = series.first_after("M1", idea.as_of)                  # the stop level traded before the order arrived: discard
    while j is not None and j < i0:
        b = bars[j]
        if (buy and b.low - h <= stop) or (not buy and b.high + h >= stop):
            return None, "not tradable"
        j += 1
    if tp_r is None:
        if idea.target_price is None:
            return None, "not tradable"
        target = idea.target_price
    else:
        target = mid + tp_r * d if buy else mid - tp_r * d
    entry = mid + h + costs.entry_slip if buy else mid - h - costs.entry_slip
    out = walk_exit(bars, i0, idea.side, stop, target, costs.spread, costs.stop_slip, hold_end(clock, b0.ts, hold_min))
    if out is None:
        return None, UNRESOLVED
    xts, xpx, reason = out
    move = xpx - entry if buy else entry - xpx
    risk_pts = d + h + costs.entry_slip + costs.stop_slip
    return (b0.ts, entry, stop, target, xts, xpx, reason, move / risk_pts), ""


def run(series: Series, clock, cfg: ResearchConfig, ideas: Sequence[Idea], tp_r: Optional[float], hold_min: int,
        t0: int, t1: int, start: Optional[float] = None) -> List[RTrade]:
    """The ideas whose moment falls in [t0, t1), traded one at a time. `start` is the balance at t0."""
    costs = costs_of(cfg)
    bal = cfg.start_balance if start is None else start
    out: List[RTrade] = []
    busy_until = 0
    per_day: Dict[str, int] = {}
    for idea in sorted(ideas, key=lambda x: x.as_of):
        if not t0 <= idea.as_of < t1:
            continue
        ets = idea.as_of + (costs.delay_s // MIN) * MIN
        if idea.as_of < busy_until or not allowed(cfg, clock, ets):
            continue
        day = dt.datetime.fromtimestamp(ets, UTC).date().isoformat()
        if per_day.get(day, 0) >= cfg.max_trades_per_day:
            continue
        f = fill(series, clock, idea, costs, tp_r, hold_min)
        if f is None:
            continue
        b0ts, entry, stop, target, xts, xpx, reason, r = f
        day = dt.datetime.fromtimestamp(b0ts, UTC).date().isoformat()
        per_day[day] = per_day.get(day, 0) + 1
        pnl = round(bal * cfg.risk_pct / 100.0 * r, 2)
        bal = round(bal + pnl, 2)
        busy_until = xts
        out.append(RTrade(idea.strategy, idea.side, idea.as_of, b0ts, round(entry, 3), round(stop, 3), round(target, 3), xts, round(xpx, 3), reason,
                          round(r, 4), pnl, bal))
    return out
