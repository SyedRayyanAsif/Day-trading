"""Timeframes, candles and resampling. All timestamps are UTC epoch seconds of the bar OPEN."""
from __future__ import annotations

from typing import Iterable, List, NamedTuple, Optional

TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600, "H4": 14400, "D1": 86400}


class Candle(NamedTuple):
    ts: int                       # bar open, UTC epoch seconds
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0           # tick volume where the source has it
    spread: Optional[float] = None  # price units (not points), None when unknown


def tf_seconds(tf: str) -> int:
    try:
        return TF_SECONDS[tf]
    except KeyError:
        raise ValueError("unknown timeframe %r, expected one of %s" % (tf, ", ".join(TF_SECONDS)))


def bucket_start(ts: int, tf: str, anchor_offset_s: int = 0) -> int:
    """Start of the tf bucket holding ts. anchor_offset_s shifts where H4 and D1 bars begin
    (a broker's server day may not start at 00:00 UTC)."""
    n = tf_seconds(tf)
    return ((ts - anchor_offset_s) // n) * n + anchor_offset_s


def resample(candles: Iterable[Candle], src_tf: str, dst_tf: str, anchor_offset_s: int = 0,
             as_of: Optional[int] = None) -> List[Candle]:
    """Build dst_tf bars from finer bars.

    open = first open, high = max, low = min, close = last close, volume = sum,
    spread = the last source bar's spread (the cost at the bar's close).
    With as_of (epoch seconds) any bucket that has not finished by then is dropped, so a forming
    bar is never returned. Without as_of the data is treated as final.
    """
    s, d = tf_seconds(src_tf), tf_seconds(dst_tf)
    if d <= s or d % s:
        raise ValueError("cannot resample %s to %s" % (src_tf, dst_tf))
    out: List[Candle] = []
    cur = None
    for c in candles:
        b = bucket_start(c.ts, dst_tf, anchor_offset_s)
        if cur is None or cur[0] != b:
            if cur is not None:
                out.append(Candle(*cur))
            cur = [b, c.open, c.high, c.low, c.close, c.volume, c.spread]
        else:
            cur[2] = max(cur[2], c.high)
            cur[3] = min(cur[3], c.low)
            cur[4] = c.close
            cur[5] += c.volume
            cur[6] = c.spread
    if cur is not None:
        out.append(Candle(*cur))
    if as_of is not None:
        out = [c for c in out if c.ts + d <= as_of]
    return out


def closed_only(candles: Iterable[Candle], tf: str, as_of: int) -> List[Candle]:
    """Only bars that had finished by as_of. A bar still forming is never a signal input."""
    n = tf_seconds(tf)
    return [c for c in candles if c.ts + n <= as_of]
