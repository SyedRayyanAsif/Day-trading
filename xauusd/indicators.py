"""Indicators. Every function returns a list the same length as its input, with None during warm up.
value[i] depends only on inputs up to and including index i, so cutting the series never changes the past."""
from __future__ import annotations

import math
import statistics
from typing import List, Optional, Sequence, Tuple

from .data.timeframes import Candle

Series = List[Optional[float]]


def sma(values: Sequence[Optional[float]], n: int) -> Series:
    out: Series = [None] * len(values)
    for i in range(n - 1, len(values)):
        w = values[i - n + 1:i + 1]
        if None not in w:
            out[i] = sum(w) / n
    return out


def ema(values: Sequence[Optional[float]], n: int) -> Series:
    """Exponential average seeded with the simple average of the first n values (leading Nones skipped)."""
    out: Series = [None] * len(values)
    k = 2.0 / (n + 1)
    seed: List[float] = []
    prev: Optional[float] = None
    for i, v in enumerate(values):
        if v is None:
            continue
        if prev is None:
            seed.append(v)
            if len(seed) == n:
                prev = sum(seed) / n
                out[i] = prev
        else:
            prev = v * k + prev * (1 - k)
            out[i] = prev
    return out


def rsi(closes: Sequence[float], n: int = 14) -> Series:
    """Wilder's RSI."""
    out: Series = [None] * len(closes)
    if len(closes) <= n:
        return out
    g = l = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        g += max(d, 0.0)
        l += max(-d, 0.0)
    g, l = g / n, l / n

    def val(g, l):
        if g == 0 and l == 0:
            return 50.0
        return 100.0 if l == 0 else 100.0 - 100.0 / (1.0 + g / l)
    out[n] = val(g, l)
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        g = (g * (n - 1) + max(d, 0.0)) / n
        l = (l * (n - 1) + max(-d, 0.0)) / n
        out[i] = val(g, l)
    return out


def true_ranges(candles: Sequence[Candle]) -> List[float]:
    tr: List[float] = []
    for i, c in enumerate(candles):
        if i == 0:
            tr.append(c.high - c.low)
        else:
            pc = candles[i - 1].close
            tr.append(max(c.high - c.low, abs(c.high - pc), abs(c.low - pc)))
    return tr


def atr(candles: Sequence[Candle], n: int = 14) -> Series:
    """Wilder's ATR. atr[i] includes bar i; use atr[i - 1] when judging bar i against 'normal'."""
    out: Series = [None] * len(candles)
    if len(candles) < n:
        return out
    tr = true_ranges(candles)
    a = sum(tr[:n]) / n
    out[n - 1] = a
    for i in range(n, len(candles)):
        a = (a * (n - 1) + tr[i]) / n
        out[i] = a
    return out


def macd(closes: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9) -> Tuple[Series, Series, Series]:
    f, s = ema(closes, fast), ema(closes, slow)
    line: Series = [None if a is None or b is None else a - b for a, b in zip(f, s)]
    sig = ema(line, signal)
    hist: Series = [None if a is None or b is None else a - b for a, b in zip(line, sig)]
    return line, sig, hist


def momentum(closes: Sequence[float], n: int = 10) -> Series:
    return [None if i < n else closes[i] - closes[i - n] for i in range(len(closes))]


def realized_vol(closes: Sequence[float], n: int = 20) -> Series:
    """Standard deviation of the last n log returns, per bar (not annualised)."""
    rets = [None] + [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    out: Series = [None] * len(closes)
    for i in range(n, len(closes)):
        out[i] = statistics.pstdev(rets[i - n + 1:i + 1])
    return out


def volume_ratio(candles: Sequence[Candle], n: int = 20) -> Series:
    """Tick volume against its n bar average. Spot gold tick volume is a rough activity proxy, not real
    volume. If the source has no volume at all the result is None everywhere rather than a made up number."""
    vols = [c.volume for c in candles]
    if not any(vols):
        return [None] * len(candles)
    avg = sma(vols, n)
    return [None if a in (None, 0) else v / a for v, a in zip(vols, avg)]
