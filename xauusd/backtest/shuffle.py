"""Is the entry timing better than chance? A permutation test with a built in check that the test itself works.

For every simulated trade, keep its side and its stop and target distances (from the mid price) but move the entry to a
RANDOM open M1 bar of the period, run the same fill and exit rules, and record the mean result in R points. Repeat many
times. That is what the same trades would earn if the engine's timing carried no information. The p value is the share of
random runs that did at least as well as the real one. Small is good for the strategy, but a small p from a handful of
trades is weak evidence, and the report says how many trades there were.

R points = signed move after costs divided by (the stop distance + the stop slippage), the same for real and random runs, so
the lot size does not matter.

The harness is validated, not assumed to work, on every run:
  * a CHEAT (an oracle that runs both sides at the real entry times and keeps the better one, which is a look ahead) must be
    flagged, IF the sample is big enough for any test to see it. The report prints the cheat's p value either way, so a sample
    too small to catch an oracle is visible as such
  * a COIN FLIP (random side at the real entry times) must not be"""
from __future__ import annotations

import random
from typing import Dict, List, Optional, Sequence, Tuple

from .series import Series
from .sim import Costs, MIN, walk_exit
from .stats import quantile


def shape(p: dict) -> Tuple[str, float, float]:
    """(side, stop distance, target distance) of a proposal, measured from its mid price."""
    ref = p["entry"]["reference"]
    return p["direction"].lower(), abs(ref - p["stop"]), abs(p["take_profit"] - ref)


def run_one(series: Series, i0: int, side: str, stop_d: float, tp_d: float, costs: Costs, hold_min: int) -> Optional[float]:
    """R points of one trade opened at the open of M1 bar i0 with the given shape, or None when the data ends first."""
    bars = series.bars["M1"]
    b = bars[i0]
    h = costs.spread / 2.0
    buy = side == "buy"
    entry = b.open + h + costs.entry_slip if buy else b.open - h - costs.entry_slip
    stop = b.open - stop_d if buy else b.open + stop_d
    target = b.open + tp_d if buy else b.open - tp_d
    out = walk_exit(bars, i0, side, stop, target, costs.spread, costs.stop_slip, b.ts + hold_min * MIN)
    if out is None:
        return None
    move = out[1] - entry if buy else entry - out[1]
    return move / (stop_d + h + costs.entry_slip + costs.stop_slip)


def eligible(series: Series, clock, t0: int, t1: int, hold_min: int) -> List[int]:
    """Indices of M1 bars that are open, inside the period and early enough for the exit to be decided."""
    bars = series.bars["M1"]
    i = series.first_after("M1", t0)
    if i is None:
        return []
    last_ts = bars[-1].ts - hold_min * MIN
    out = []
    while i < len(bars) and bars[i].ts < t1 and bars[i].ts <= last_ts:
        if clock.is_open(bars[i].ts):
            out.append(i)
        i += 1
    return out


def mean_r(series: Series, picks: Sequence[Tuple[int, str, float, float]], costs: Costs, hold_min: int) -> Optional[float]:
    rs = [run_one(series, i, s, sd, td, costs, hold_min) for i, s, sd, td in picks]
    rs = [r for r in rs if r is not None]
    return sum(rs) / len(rs) if rs else None


def p_value(actual: float, null: Sequence[float]) -> float:
    return (1 + sum(1 for x in null if x >= actual - 1e-12)) / (len(null) + 1)


def timing_test(series: Series, clock, proposals_taken: Sequence[dict], fills: Sequence[int], costs: Costs, hold_min: int, t0: int, t1: int,
                n: int = 500, seed: int = 7) -> Dict[str, object]:
    """`proposals_taken[k]` was filled on M1 bar index `fills[k]`. Returns the real mean R, the null spread, and the p values of
    the real strategy, the cheat and the coin flip."""
    shapes = [shape(p) for p in proposals_taken]
    if not shapes:
        return {"trades": 0}
    rng = random.Random(seed)
    pool = eligible(series, clock, t0, t1, hold_min)
    if not pool:
        return {"trades": len(shapes), "error": "no eligible bars"}
    real = mean_r(series, [(i, s, sd, td) for i, (s, sd, td) in zip(fills, shapes)], costs, hold_min)
    null = []
    for _ in range(n):
        picks = [(pool[rng.randrange(len(pool))], s, sd, td) for s, sd, td in shapes]
        m = mean_r(series, picks, costs, hold_min)
        if m is not None:
            null.append(m)
    best = []
    for i, (s, sd, td) in zip(fills, shapes):
        both = [run_one(series, i, side, sd, td, costs, hold_min) for side in ("buy", "sell")]
        if None not in both:
            best.append(max(both))
    cheat = sum(best) / len(best) if best else None
    coin_ps = []
    for k in range(20):                                              # a coin flip is judged over several flips, because one flip can be lucky
        r2 = random.Random(seed * 1000 + k)
        coin = mean_r(series, [(i, "buy" if r2.random() < 0.5 else "sell", sd, td) for i, (s, sd, td) in zip(fills, shapes)], costs, hold_min)
        coin_ps.append(p_value(coin, null))
    null.sort()
    q = lambda f: quantile(null, f)
    return {"trades": len(shapes), "runs": len(null), "real_mean_r": real, "null_mean_r": sum(null) / len(null), "null_p5": q(0.05), "null_p95": q(0.95),
            "p_value": p_value(real, null), "cheat_mean_r": cheat, "cheat_p_value": p_value(cheat, null) if cheat is not None else None,
            "coin_flip_p_values_median": sorted(coin_ps)[len(coin_ps) // 2], "coin_flip_share_below_0.05": sum(1 for x in coin_ps if x < 0.05) / len(coin_ps),
            "seed": seed}
