"""Per timeframe analysis and the multi timeframe context. Inputs must be CLOSED bars (use the store's as_of).

Higher timeframe structure decides which side a setup may take. A lower timeframe signal that disagrees is
not outvoted by a score: it is simply not allowed (a hard gate, wired up in the signal phase)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from . import indicators as ind
from .data.clock import MarketClock
from .data.timeframes import Candle
from .params import AnalysisParams, DEFAULT
from .smc import (dealing_range, day_levels, find_base_zones, find_displacements, find_equal_levels, find_fvgs,
                  find_order_blocks, find_sweeps, premium_discount, session_levels)
from .structure import find_breaks, find_divergences, find_swings, swing_bias

MIN_BARS = 60


def active(zones, candles: Sequence[Candle]) -> list:
    """Zones neither filled nor invalidated as of the last bar."""
    out = []
    for z in zones:
        st = z.status(candles)
        if st["filled_idx"] is None and st["invalidated_idx"] is None:
            out.append((z, st))
    return out


def full_analysis(candles: Sequence[Candle], tf: str, p: AnalysisParams = DEFAULT,
                  clock: Optional[MarketClock] = None) -> dict:
    """Every indicator and detector for one timeframe, as of the last bar."""
    atr_v = ind.atr(candles, p.atr_n)
    closes = [c.close for c in candles]
    rsi_v = ind.rsi(closes, p.rsi_n)
    swings = find_swings(candles, p)
    breaks, trend = find_breaks(candles, swings, tf)
    disp = find_displacements(candles, tf, p, atr_v)
    fvgs = find_fvgs(candles, tf, p, atr_v)
    obs = find_order_blocks(candles, breaks, disp, tf, p)
    bases = find_base_zones(candles, disp, tf, p, atr_v)
    levels = find_equal_levels(candles, swings, tf, p, atr_v) + day_levels(candles, tf, p)
    if clock is not None:
        levels += session_levels(candles, clock, "tokyo", tf)
    levels.sort(key=lambda l: l.known_idx)
    sweeps = find_sweeps(candles, levels, tf, p)
    macd_line, macd_sig, macd_hist = ind.macd(closes)
    rng = dealing_range(swings)
    return {
        "tf": tf, "bars": len(candles), "last_ts": candles[-1].ts if candles else None,
        "close": closes[-1] if closes else None,
        "atr": atr_v[-1] if candles else None, "rsi": rsi_v[-1] if candles else None,
        "ema20": ind.ema(closes, 20)[-1] if candles else None, "ema50": ind.ema(closes, 50)[-1] if candles else None,
        "ema200": ind.ema(closes, 200)[-1] if candles else None, "macd_hist": macd_hist[-1] if candles else None,
        "momentum": ind.momentum(closes, 10)[-1] if candles else None,
        "volume_ratio": ind.volume_ratio(candles)[-1] if candles else None,
        "swings": swings, "breaks": breaks, "trend": trend, "bias": swing_bias(swings),
        "displacements": disp, "fvgs": fvgs, "order_blocks": obs, "base_zones": bases,
        "liquidity": levels, "sweeps": sweeps, "divergences": find_divergences(candles, swings, rsi_v, tf, p),
        "dealing_range": rng, "premium_discount": premium_discount(closes[-1], rng) if candles else None,
    }


@dataclass
class MtfContext:
    views: Dict[str, dict] = field(default_factory=dict)
    htf_direction: str = "none"            # 'up', 'down' or 'none'
    allowed_sides: List[str] = field(default_factory=list)   # ['buy'], ['sell'] or []
    notes: List[str] = field(default_factory=list)


def build_context(by_tf: Dict[str, Sequence[Candle]], p: AnalysisParams = DEFAULT,
                  clock: Optional[MarketClock] = None, htf: Sequence[str] = ("H4", "H1")) -> MtfContext:
    ctx = MtfContext()
    for tf, candles in by_tf.items():
        if len(candles) >= MIN_BARS:
            ctx.views[tf] = full_analysis(candles, tf, p, clock)
        else:
            ctx.notes.append("%s has only %d bars (need %d): not analysed" % (tf, len(candles), MIN_BARS))
    dirs = {}
    for tf in htf:
        v = ctx.views.get(tf)
        if v is None:
            ctx.notes.append("higher timeframe %s missing: no direction can be allowed" % tf)
            return ctx
        dirs[tf] = v["trend"]
    values = set(dirs.values())
    if values == {"up"}:
        ctx.htf_direction, ctx.allowed_sides = "up", ["buy"]
    elif values == {"down"}:
        ctx.htf_direction, ctx.allowed_sides = "down", ["sell"]
    elif "none" in values:
        ctx.notes.append("structure unclear on %s" % ", ".join(t for t, d in dirs.items() if d == "none"))
    else:
        ctx.notes.append("higher timeframes disagree: %s" % ", ".join("%s %s" % kv for kv in dirs.items()))
    for tf in htf:
        v = ctx.views[tf]
        if v["bias"]["bias"] == "mixed":
            ctx.notes.append("%s swing labels are mixed (not clean HH/HL or LH/LL)" % tf)
    return ctx
