"""Data quality checks. Reports problems, never repairs data silently."""
from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import List, Optional

from .clock import MarketClock
from .timeframes import Candle, tf_seconds


@dataclass
class Issue:
    kind: str       # unsorted, duplicate, bad_ohlc, non_positive, negative_spread, spike, gap
    ts: int
    detail: str


def validate(candles: List[Candle], tf: str, clock: Optional[MarketClock] = None,
             spike_mult: float = 8.0, spike_window: int = 50) -> List[Issue]:
    n = tf_seconds(tf)
    issues: List[Issue] = []
    ranges: List[float] = []
    prev: Optional[Candle] = None
    for c in candles:
        if min(c.open, c.high, c.low, c.close) <= 0:
            issues.append(Issue("non_positive", c.ts, "price <= 0"))
        if c.high < max(c.open, c.close) or c.low > min(c.open, c.close) or c.high < c.low:
            issues.append(Issue("bad_ohlc", c.ts, "o=%s h=%s l=%s c=%s" % (c.open, c.high, c.low, c.close)))
        if c.spread is not None and c.spread < 0:
            issues.append(Issue("negative_spread", c.ts, str(c.spread)))
        rng = c.high - c.low
        if len(ranges) >= 10:
            med = statistics.median(ranges[-spike_window:])
            if med > 0 and rng > spike_mult * med:
                issues.append(Issue("spike", c.ts, "range %.2f is %.1fx the recent median %.2f" % (rng, rng / med, med)))
        ranges.append(rng)
        if prev is not None:
            if c.ts < prev.ts:
                issues.append(Issue("unsorted", c.ts, "earlier than previous bar"))
            elif c.ts == prev.ts:
                issues.append(Issue("duplicate", c.ts, "same timestamp twice"))
            elif c.ts - prev.ts > n:
                missing = _missing_bars(prev.ts, c.ts, n, tf, clock)
                if missing:
                    issues.append(Issue("gap", prev.ts + n, "%d expected bar(s) missing before %d" % (missing, c.ts)))
        prev = c
    return issues


def _missing_bars(prev_ts: int, next_ts: int, n: int, tf: str, clock: Optional[MarketClock]) -> int:
    if tf == "D1" or clock is None:
        # daily bars skip weekends, so only flag a hole longer than a long weekend
        return 1 if next_ts - prev_ts > 4 * 86400 else 0
    missing, t = 0, prev_ts + n
    while t < next_ts:
        if clock.is_open(t):
            missing += 1
        t += n
    return missing
