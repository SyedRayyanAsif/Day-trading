"""Stored bars held in memory for a replay, sliced by bisect so a minute costs microseconds instead of a database query.

What the signal engine sees at replay time `now` is built exactly as `signals_cli.build_decision` builds it for a live
call: only bars that had CLOSED by `now`, M1 limited to `bars_m1` and every other timeframe to `bars_htf`. H4 and D1 bars
are built once from H1 (they open when the market opens, see xauusd/data/htf.py) and sliced the same way. A test
compares this view with the live construction at sampled moments."""
from __future__ import annotations

from bisect import bisect_right
from typing import Dict, List, Sequence

from ..data import htf
from ..data.timeframes import Candle, tf_seconds
from ..errors import DataError


class Series:
    def __init__(self, bars: Dict[str, Sequence[Candle]]):
        self.bars: Dict[str, List[Candle]] = {tf: list(cs) for tf, cs in bars.items()}
        self.ts: Dict[str, List[int]] = {tf: [c.ts for c in cs] for tf, cs in self.bars.items()}

    @classmethod
    def load(cls, store, symbol: str, source: str, clock, end_ts: int) -> "Series":
        """M1, M15 and H1 straight from the store, H4 and D1 built from H1. Bars that had not closed by end_ts are left out."""
        bars: Dict[str, Sequence[Candle]] = {}
        for tf in ("M1", "M15", "H1"):
            bars[tf] = store.get(symbol, source, tf, as_of=end_ts)
            if not bars[tf]:
                raise DataError("no %s bars of %s/%s are stored, so there is nothing to replay. Run: fetch-twelvedata" % (tf, symbol, source))
        bars.update(htf.build_htf(bars["H1"], list(htf.SUPPORTED), end_ts, clock))
        return cls(bars)

    def truncated(self, now: int, clock) -> "Series":
        """A copy that holds only what had closed by `now`, with H4 and D1 rebuilt from the cut H1. Used to prove that nothing after
        `now` can change the answer at `now`."""
        bars: Dict[str, Sequence[Candle]] = {}
        for tf in ("M1", "M15", "H1"):
            bars[tf] = [c for c in self.bars[tf] if c.ts + tf_seconds(tf) <= now]
        bars.update(htf.build_htf(bars["H1"], list(htf.SUPPORTED), now, clock))
        return Series(bars)

    def window(self, tf: str, now: int, n: int) -> List[Candle]:
        """The last n bars of tf that had closed by `now`."""
        i = bisect_right(self.ts[tf], now - tf_seconds(tf))
        return self.bars[tf][max(0, i - n):i]

    def view(self, now: int, tfs: Sequence[str], trigger_tf: str, bars_m1: int, bars_htf: int) -> Dict[str, List[Candle]]:
        return {tf: self.window(tf, now, bars_m1 if tf == trigger_tf else bars_htf) for tf in tfs}

    def first_after(self, tf: str, ts: int):
        """Index of the first bar with bar open >= ts, or None."""
        i = bisect_right(self.ts[tf], ts - 1)
        return i if i < len(self.bars[tf]) else None
