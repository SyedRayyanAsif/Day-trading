"""Analysis parameters. Defaults are working hypotheses, not tuned values: they are to be tested for
sensitivity in the backtest phase and never optimised for a good looking history."""
from __future__ import annotations

import json
from dataclasses import dataclass, fields


@dataclass(frozen=True)
class AnalysisParams:
    atr_n: int = 14
    swing_n: int = 3                 # bars each side to confirm a fractal swing
    disp_atr_mult: float = 1.5       # displacement: range at least this many ATR (ATR of the previous bar)
    disp_body_ratio: float = 0.6     # and body at least this share of the range
    fvg_min_atr: float = 0.1         # ignore gaps smaller than this many ATR
    ob_lookback: int = 10            # a displacement this close before the break qualifies an order block
    ob_max_back: int = 5             # search this far before the displacement for the opposite candle
    base_range_atr: float = 0.6      # supply/demand base candles: range at most this many ATR
    base_max: int = 5
    eq_tol_atr: float = 0.15         # equal highs or lows within this many ATR
    eq_max_swings_back: int = 6
    eq_max_bars: int = 120
    sweep_reclaim_bars: int = 3      # price must close back inside within this many bars
    div_min_gap: int = 5
    div_max_gap: int = 60
    div_min_rsi_diff: float = 1.0
    rsi_n: int = 14
    day_anchor_offset_s: int = 0     # where a trading day starts, seconds after 00:00 UTC (set from broker rules)

    @classmethod
    def from_file(cls, path: str) -> "AnalysisParams":
        with open(path) as fh:
            raw = json.load(fh)
        known = {f.name for f in fields(cls)}
        bad = set(raw) - known - {"_note"}
        if bad:
            raise ValueError("unknown analysis parameter(s): %s" % ", ".join(sorted(bad)))
        return cls(**{k: v for k, v in raw.items() if k in known})


DEFAULT = AnalysisParams()
