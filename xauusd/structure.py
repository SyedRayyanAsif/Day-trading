"""Swings, market structure (BOS, CHOCH), bias and divergence. Rules are objective and parameterised.

Every event carries known_idx: the index of the closed bar at which it became known. Nothing is reported
before that bar, so cutting the data at any bar t and keeping events with known_idx <= t gives the same
answer as running on the cut data (tested).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .data.timeframes import Candle
from .params import AnalysisParams, DEFAULT


@dataclass(frozen=True)
class Swing:
    kind: str          # 'high' or 'low'
    idx: int           # bar of the extreme
    ts: int
    price: float
    known_idx: int     # idx + swing_n: the bar whose close confirms it

    def describe(self, tf: str = "") -> dict:
        return {"type": "swing_" + self.kind, "tf": tf, "level": self.price, "bar_ts": self.ts,
                "confirmation": "%d bars after it did not exceed it" % (self.known_idx - self.idx),
                "invalidation": "n/a (a swing is a fact once confirmed)"}


def find_swings(candles: Sequence[Candle], p: AnalysisParams = DEFAULT) -> List[Swing]:
    """Fractal swings. A high needs a strictly higher price than the n bars before it and at least as high
    as the n bars after it (so of two equal highs the first is the swing). Lows mirror this."""
    n = p.swing_n
    out: List[Swing] = []
    for i in range(n, len(candles) - n):
        hi, lo = candles[i].high, candles[i].low
        left_h = max(c.high for c in candles[i - n:i])
        right_h = max(c.high for c in candles[i + 1:i + n + 1])
        if hi > left_h and hi >= right_h:
            out.append(Swing("high", i, candles[i].ts, hi, i + n))
        left_l = min(c.low for c in candles[i - n:i])
        right_l = min(c.low for c in candles[i + 1:i + n + 1])
        if lo < left_l and lo <= right_l:
            out.append(Swing("low", i, candles[i].ts, lo, i + n))
    out.sort(key=lambda s: (s.known_idx, s.idx, s.kind))
    return out


@dataclass(frozen=True)
class Break:
    kind: str            # 'BOS' (continuation, or first break) or 'CHOCH' (against the prior trend)
    direction: str       # 'up' or 'down'
    level: float         # the swing price that was closed through
    swing_idx: int
    swing_ts: int
    known_idx: int       # bar whose close broke the level
    ts_known: int        # that bar's open time
    trend_after: str
    tf: str = ""

    def describe(self) -> dict:
        up = self.direction == "up"
        return {"type": self.kind, "tf": self.tf, "direction": "bullish" if up else "bearish", "level": self.level,
                "confirmation": "a bar closed %s %.2f" % ("above" if up else "below", self.level),
                "invalidation": "a close back %s %.2f" % ("below" if up else "above", self.level),
                "bar_ts": self.ts_known}


def find_breaks(candles: Sequence[Candle], swings: Sequence[Swing], tf: str = "") -> Tuple[List[Break], str]:
    """Walk the bars in order. The level to beat is the most recent CONFIRMED swing high (or low) that has not
    been broken yet. A close through it is a break. A break in the direction of the current trend is a BOS,
    a break against it is a CHOCH and flips the trend. The first break sets the trend (labelled BOS).
    Returns the breaks and the trend ('up', 'down', 'none') after the last bar."""
    by_known: Dict[int, List[Swing]] = {}
    for s in swings:
        by_known.setdefault(s.known_idx, []).append(s)
    last_high: Optional[Swing] = None
    last_low: Optional[Swing] = None
    trend = "none"
    out: List[Break] = []
    for j, c in enumerate(candles):
        for s in by_known.get(j, []):
            if s.kind == "high":
                last_high = s
            else:
                last_low = s
        direction, ref = None, None
        if last_high is not None and c.close > last_high.price:
            direction, ref = "up", last_high
            last_high = None
        elif last_low is not None and c.close < last_low.price:
            direction, ref = "down", last_low
            last_low = None
        if direction:
            kind = "BOS" if trend in ("none", direction) else "CHOCH"
            trend = direction
            out.append(Break(kind, direction, ref.price, ref.idx, ref.ts, j, c.ts, trend, tf))
    return out, trend


def swing_bias(swings: Sequence[Swing], as_of_idx: Optional[int] = None) -> dict:
    """HH/HL or LH/LL from the last two confirmed swing highs and lows. 'mixed' when they disagree."""
    sw = [s for s in swings if as_of_idx is None or s.known_idx <= as_of_idx]
    highs = [s for s in sw if s.kind == "high"]
    lows = [s for s in sw if s.kind == "low"]
    res = {"bias": "none", "last_high": highs[-1] if highs else None, "prev_high": highs[-2] if len(highs) > 1 else None,
           "last_low": lows[-1] if lows else None, "prev_low": lows[-2] if len(lows) > 1 else None}
    if len(highs) >= 2 and len(lows) >= 2:
        hh = highs[-1].price > highs[-2].price
        hl = lows[-1].price > lows[-2].price
        res["bias"] = "up" if hh and hl else "down" if (not hh) and (not hl) else "mixed"
    return res


@dataclass(frozen=True)
class Divergence:
    kind: str              # 'bearish' (higher price high, lower RSI high) or 'bullish' (mirror at lows)
    swing1_idx: int
    swing2_idx: int
    price1: float
    price2: float
    rsi1: float
    rsi2: float
    known_idx: int
    ts_known: int
    tf: str = ""

    def describe(self) -> dict:
        bear = self.kind == "bearish"
        return {"type": "divergence", "tf": self.tf, "direction": self.kind,
                "levels": {"price": [self.price1, self.price2], "rsi": [round(self.rsi1, 1), round(self.rsi2, 1)]},
                "confirmation": "second swing %s than the first on price but RSI %s" % (
                    "higher" if bear else "lower", "lower" if bear else "higher"),
                "invalidation": "a close %s %.2f" % ("above" if bear else "below", self.price2), "bar_ts": self.ts_known}


def find_divergences(candles: Sequence[Candle], swings: Sequence[Swing], rsi_vals: Sequence[Optional[float]],
                     tf: str = "", p: AnalysisParams = DEFAULT) -> List[Divergence]:
    """Regular divergence between consecutive same type confirmed swings, measured at the swing bars."""
    out: List[Divergence] = []
    for kind in ("high", "low"):
        same = [s for s in swings if s.kind == kind]
        for a, b in zip(same, same[1:]):
            gap = b.idx - a.idx
            if not (p.div_min_gap <= gap <= p.div_max_gap):
                continue
            r1, r2 = rsi_vals[a.idx], rsi_vals[b.idx]
            if r1 is None or r2 is None:
                continue
            if kind == "high" and b.price > a.price and r2 < r1 - p.div_min_rsi_diff:
                out.append(Divergence("bearish", a.idx, b.idx, a.price, b.price, r1, r2, b.known_idx,
                                      candles[b.known_idx].ts, tf))
            if kind == "low" and b.price < a.price and r2 > r1 + p.div_min_rsi_diff:
                out.append(Divergence("bullish", a.idx, b.idx, a.price, b.price, r1, r2, b.known_idx,
                                      candles[b.known_idx].ts, tf))
    out.sort(key=lambda d: d.known_idx)
    return out
