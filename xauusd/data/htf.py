"""4 hour and daily bars. When the clock sets `h4_anchor_utc_hours` and `d1_anchor_utc_hours` (config/market_hours_dukascopy.json: 0 and 0,
read off the user's terminal axes) the bars open on the UTC grid: 00:00, 04:00, 08:00 UTC and so on, and 00:00 UTC for a day. A Sunday
evening gives a thin bar of the hours that were open, as the terminal's chart does. Without those settings the bars follow the market open.

The market open rule, used when no anchor is set:

The user said (2026-12-08) that the terminal's 4H and 1D candles open "when market opens". The observed spot clock
(config/market_hours_dukascopy.json) puts the open at 18:00 New York time, which is 23:00 UTC in US winter time and
22:00 UTC in US summer time. A fixed offset after 00:00 UTC would be right for half the year and an hour out for the
other half, so the open is taken from the clock in New York time and daylight saving follows by itself.

Both bar sizes are built here from stored H1 bars, on demand, so no stale rows can sit in the candle store with a
different anchor. A bar is built only when every H1 bar that the clock says was open inside it is present, and only
once it has finished. A bucket with a missing hour is skipped, never built from what is left.

Daylight saving changes happen on a Sunday at 02:00 New York time, while the market is closed, so every trading day
here is exactly 24 hours: six 4 hour bars from the open. A bucket that would span an odd length is skipped."""
from __future__ import annotations

import datetime as dt
from typing import Dict, List, Sequence

from .timeframes import Candle, tf_seconds

UTC = dt.timezone.utc
H1 = 3600
SUPPORTED = ("H4", "D1")


def session_open(ts: int, clock) -> int:
    """The latest moment at or before ts when the clock reads its open hour in its own time zone (18:00 New York)."""
    local = dt.datetime.fromtimestamp(ts, UTC).astimezone(clock.tz)
    day = local.date()
    opened = dt.datetime.combine(day, dt.time(clock.open_hour), tzinfo=clock.tz)
    if opened > local:
        opened = dt.datetime.combine(day - dt.timedelta(days=1), dt.time(clock.open_hour), tzinfo=clock.tz)
    return int(opened.timestamp())


def bucket_start(ts: int, tf: str, clock) -> int:
    """Start of the H4 or D1 bar holding ts: the UTC grid when the clock sets one, else the market open (then every 4 hours for H4)."""
    if tf not in SUPPORTED:
        raise ValueError("only %s are built from the market open, got %r" % ("/".join(SUPPORTED), tf))
    if tf == "H4" and getattr(clock, "h4_anchor_utc_hours", None) is not None:
        anchor = int(clock.h4_anchor_utc_hours * 3600)
        return anchor + ((ts - anchor) // tf_seconds("H4")) * tf_seconds("H4")
    if tf == "D1" and getattr(clock, "d1_anchor_utc_hours", None) is not None:
        anchor = int(clock.d1_anchor_utc_hours * 3600)
        return anchor + ((ts - anchor) // tf_seconds("D1")) * tf_seconds("D1")
    opened = session_open(ts, clock)
    if tf == "D1":
        return opened
    return opened + ((ts - opened) // tf_seconds("H4")) * tf_seconds("H4")


def build_htf(h1: Sequence[Candle], tfs: Sequence[str], as_of: int, clock) -> Dict[str, List[Candle]]:
    """H4 and D1 bars from H1 bars: open = first open, high, low, close = last close, volume summed, spread = last.
    Only finished (start + length <= as_of) and complete buckets are returned, oldest first."""
    out: Dict[str, List[Candle]] = {}
    for tf in tfs:
        n = tf_seconds(tf)
        groups: Dict[int, List[Candle]] = {}
        for c in h1:
            if c.ts + H1 > as_of:
                continue                                    # an H1 bar that had not finished is never used
            groups.setdefault(bucket_start(c.ts, tf, clock), []).append(c)
        bars: List[Candle] = []
        for start in sorted(groups):
            cs = sorted(groups[start], key=lambda c: c.ts)
            if start + n > as_of:
                continue                                    # still forming
            if any(c.ts >= start + n for c in cs):
                continue                                    # a bucket of odd length (only possible on a daylight saving day)
            have = {c.ts for c in cs}
            expected = [t for t in range(start, start + n, H1) if clock.is_open(t)]
            if not expected or any(t not in have for t in expected):
                continue                                    # an hour is missing: skip, do not build from what is left
            bars.append(Candle(start, cs[0].open, max(c.high for c in cs), min(c.low for c in cs), cs[-1].close,
                               sum(c.volume for c in cs), cs[-1].spread))
        out[tf] = bars
    return out
