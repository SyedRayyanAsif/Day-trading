"""Stop, target, entry zone and reward to risk, with the spread counted against the trader on both ends.

Prices from the feed are treated as MID prices (Twelve Data measured about +0.27 above the Dukascopy bid, half a
typical spread). A buy fills at the ask (mid plus half the spread), is stopped out at the bid and takes profit at
the bid, so costs hit both the risk and the reward. A sell is the mirror. The entry zone is the feed price plus or
minus a tolerance, and reward to risk is judged at its WORST edge, so a small offset between this feed and the
terminal cannot turn a passing trade into a failing one unseen.

Stops are rounded away from the entry and targets towards it, to the instrument's tick, so rounding only ever
makes the trade look slightly worse than it is."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import List

from .config import SignalConfig


def round_down(x: float, tick: float) -> float:
    return round(math.floor(x / tick + 1e-9) * tick, 10)


def round_up(x: float, tick: float) -> float:
    return round(math.ceil(x / tick - 1e-9) * tick, 10)


@dataclass(frozen=True)
class Geometry:
    side: str
    mid: float
    zone_low: float                 # entry zone in feed (mid) prices
    zone_high: float
    stop: float
    target: float
    target_level: float             # the structural level the target sits just inside of
    buffer: float
    spread: float
    risk: float                     # points from the fill at the feed price to the stop, spread included
    risk_worst: float               # same from the worst edge of the entry zone
    reward: float
    reward_worst: float
    rr: float
    rr_worst: float
    problems: List[str] = field(default_factory=list)


def make_geometry(side: str, mid: float, stop_ref: float, target_level: float, spread: float, atr: float,
                  cfg: SignalConfig, tick: float) -> Geometry:
    buf = cfg.stop_buffer_atr * atr + spread
    half = spread / 2.0
    if side == "buy":
        stop = round_down(stop_ref - buf, tick)
        fill = mid + half
        risk = fill - stop
        tol = cfg.entry_tolerance_frac * max(risk, 0.0)
        worst_fill = mid + tol + half
        target = round_down(target_level - spread, tick)
        reward, risk_worst, reward_worst = target - fill, worst_fill - stop, target - worst_fill
    else:
        stop = round_up(stop_ref + buf, tick)
        fill = mid - half
        risk = stop - fill
        tol = cfg.entry_tolerance_frac * max(risk, 0.0)
        worst_fill = mid - tol - half
        target = round_up(target_level + spread, tick)
        reward, risk_worst, reward_worst = fill - target, stop - worst_fill, worst_fill - target
    problems: List[str] = []
    if risk <= 0:
        problems.append("the stop is on the wrong side of the entry (stop %.2f, price %.2f)" % (stop, mid))
    if reward_worst <= 0:
        problems.append("the target %.2f is not beyond the worst edge of the entry zone" % target)
    rr = reward / risk if risk > 0 else 0.0
    rr_worst = reward_worst / risk_worst if risk_worst > 0 else 0.0
    return Geometry(side, mid, round(mid - tol, 10), round(mid + tol, 10), stop, target, target_level, buf, spread,
                    risk, risk_worst, reward, reward_worst, rr, rr_worst, problems)


def geometry_gates(g: Geometry, atr: float, cfg: SignalConfig) -> List[tuple]:
    """(name, passed, detail) for every check on the shape of the trade."""
    out = []
    lo, hi = cfg.min_stop_atr * atr, cfg.max_stop_atr * atr
    out.append(("geometry sane", not g.problems, "; ".join(g.problems) or "stop and target are on the right sides"))
    out.append(("stop not too tight", g.risk > 0 and g.risk >= lo, "stop is %.2f from the fill; needs at least %.2f (%.2f x ATR)" % (
        g.risk, lo, cfg.min_stop_atr)))
    out.append(("stop not too wide", 0 < g.risk <= hi, "stop is %.2f from the fill; at most %.2f (%.2f x ATR)" % (g.risk, hi, cfg.max_stop_atr)))
    frac = g.spread / g.risk if g.risk > 0 else float("inf")
    out.append(("spread small against the stop", frac <= cfg.max_spread_frac, "spread %.2f is %.1f%% of the stop, limit %.0f%%" % (
        g.spread, frac * 100 if frac != float("inf") else float("inf"), cfg.max_spread_frac * 100)))
    out.append(("reward to risk", g.rr_worst >= cfg.min_rr, "%.2f at the worst edge of the entry zone (%.2f at the feed price), needs %.2f to the first structural target" % (
        g.rr_worst, g.rr, cfg.min_rr)))
    return out
