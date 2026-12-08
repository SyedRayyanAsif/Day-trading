"""Synthetic market stories for the signal engine tests.

A story is a list of waypoints (minutes, price): the price moves in a straight line from the previous waypoint to the
next one over that many minutes. M1 bars are continuous (each opens at the previous close) with a small fixed wiggle
and wick, so the real swing, break, displacement and zone detectors run on them. The higher timeframes are built from
the M1 bars with the real resampler, so every timeframe tells the same story. Nothing here is real market data."""
import datetime as dt
from typing import Dict, List, Sequence, Tuple

from xauusd.data.timeframes import Candle, resample

UTC = dt.timezone.utc


def epoch(y, mo, d, h=0, mi=0):
    return int(dt.datetime(y, mo, d, h, mi, tzinfo=UTC).timestamp())


class Wiggle:
    """A tiny deterministic pseudo random sequence in [0, 1), so a story is identical on every run and machine."""

    def __init__(self, seed=12345):
        self.x = seed

    def next(self) -> float:
        self.x = (1103515245 * self.x + 12345) % (2 ** 31)
        return self.x / float(2 ** 31)


def m1_from_waypoints(start_ts: int, start_price: float, legs: Sequence[Tuple[int, float]], jitter: float = 0.12,
                      wick: float = 0.25, seed: int = 12345) -> List[Candle]:
    """Continuous M1 bars. Each close is the straight line value plus noise of at most `jitter`, so noise never
    accumulates and the story stays where it was placed. `wick` is the most a high or low pokes beyond the body.
    Set both to 0 for a perfectly clean ramp. Each bar opens at the previous close."""
    w = Wiggle(seed)
    out: List[Candle] = []
    anchor, prev_close, ts = start_price, start_price, start_ts
    for minutes, target in legs:
        step = (target - anchor) / float(minutes)
        for k in range(1, minutes + 1):
            o = prev_close
            c = anchor + step * k + (w.next() - 0.5) * 2 * jitter
            hi = max(o, c) + w.next() * wick
            lo = min(o, c) - w.next() * wick
            out.append(Candle(ts, round(o, 3), round(hi, 3), round(lo, 3), round(c, 3), 100.0, None))
            prev_close, ts = c, ts + 60
        anchor = target
    return out


def build_timeframes(m1: Sequence[Candle], now: int) -> Dict[str, List[Candle]]:
    """M1 plus M15, H1, H4 and D1 built from it with the real resampler, closed bars only."""
    by = {"M1": [c for c in m1 if c.ts + 60 <= now]}
    for tf in ("M15", "H1", "H4", "D1"):
        by[tf] = resample(m1, "M1", tf, as_of=now)
    return by


# ---------------------------------------------------------------------------------------------------------------
# The BUY story. Two weeks of a slow staircase up (so H4, H1 and M15 all trend up), then on Tuesday 2026-12-01:
#   F1 up leg, F2 a grind down that leaves red M15 candles (the base of an order block), F3 an impulse that breaks
#   structure, F4 follow through to the session high, F5 a pullback into the order block, then a small M1 reversal.
# The numbers below were checked by hand arithmetic, independent of the engine (see tests/test_signals.py).
# ---------------------------------------------------------------------------------------------------------------
STORY_START = epoch(2026, 11, 17)
BUY_TAIL = [
    (360, 4060.0), (120, 4052.0), (14, 4068.0), (1, 4068.2), (45, 4074.0), (75, 4056.0),
    (10, 4053.5), (3, 4054.6), (4, 4052.8),
    (3, 4053.9), (3, 4053.0), (3, 4054.8),
]


def buy_legs(tail=None):
    legs, p = [], 3800.0
    for _ in range(12):
        legs += [(1080, p + 40), (600, p + 20)]
        p += 20
    return legs + list(BUY_TAIL if tail is None else tail)


def buy_story_m1(start=STORY_START, tail=None):
    return m1_from_waypoints(start, 3800.0, buy_legs(tail))


def story_end(m1):
    return m1[-1].ts + 60


def mirror(candles, pivot=8000.0):
    """The exact mirror of a series around a price: every high becomes a low. A BUY story becomes a SELL story."""
    return [Candle(c.ts, round(pivot - c.open, 3), round(pivot - c.low, 3), round(pivot - c.high, 3), round(pivot - c.close, 3), c.volume, c.spread)
            for c in candles]


_CACHE = {}


def buy_story(start=STORY_START):
    """(m1 bars, end time, by_tf) for the BUY story, built once per process. Callers must not mutate the lists."""
    key = ("buy", start)
    if key not in _CACHE:
        m1 = buy_story_m1(start)
        end = story_end(m1)
        _CACHE[key] = (m1, end, build_timeframes(m1, end))
    return _CACHE[key]


def sell_story(start=STORY_START):
    key = ("sell", start)
    if key not in _CACHE:
        m1, end, _ = buy_story(start)
        mm = mirror(m1)
        _CACHE[key] = (mm, end, build_timeframes(mm, end))
    return _CACHE[key]
