"""Smart Money Concepts with objective, testable rules.

Detectors return immutable events that exist at known_idx. How a zone has behaved since (touched, filled,
invalidated) is computed on demand from the candles you pass, so it can never use bars after the as-of bar.

Not implemented on purpose: inducement. No objective rule that can be tested without discretion has been
agreed yet, so it stays out of the score rather than being faked.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

from .data.clock import MarketClock
from .data.timeframes import Candle, bucket_start
from .indicators import atr as atr_series
from .params import AnalysisParams, DEFAULT
from .structure import Break, Swing


# ---------------------------------------------------------------- displacement

@dataclass(frozen=True)
class Displacement:
    direction: str        # 'up' or 'down'
    idx: int
    ts: int
    range: float
    atr: float            # ATR of the previous bar, the yardstick
    known_idx: int
    tf: str = ""

    def describe(self) -> dict:
        return {"type": "displacement", "tf": self.tf, "direction": "bullish" if self.direction == "up" else "bearish",
                "range": round(self.range, 2), "atr_multiple": round(self.range / self.atr, 2),
                "confirmation": "one bar with range >= the ATR multiple and a large body", "invalidation": "n/a", "bar_ts": self.ts}


def find_displacements(candles: Sequence[Candle], tf: str = "", p: AnalysisParams = DEFAULT,
                       atr_vals: Optional[Sequence[Optional[float]]] = None) -> List[Displacement]:
    a = atr_vals if atr_vals is not None else atr_series(candles, p.atr_n)
    out = []
    for i in range(1, len(candles)):
        prev = a[i - 1]
        if prev is None or prev <= 0:
            continue
        c = candles[i]
        rng = c.high - c.low
        body = abs(c.close - c.open)
        if rng >= p.disp_atr_mult * prev and rng > 0 and body >= p.disp_body_ratio * rng and c.close != c.open:
            out.append(Displacement("up" if c.close > c.open else "down", i, c.ts, rng, prev, i, tf))
    return out


# ---------------------------------------------------------------- zones and their status

def zone_status(direction: str, low: float, high: float, candles: Sequence[Candle], from_idx: int,
                as_of_idx: Optional[int] = None) -> dict:
    """How a zone has behaved after from_idx, using bars up to as_of_idx only.

    direction 'bull': the zone sits below price (support): touched when a low reaches its top, filled when a
    low reaches its bottom, invalidated by a close below the bottom. 'bear' mirrors it above price."""
    end = len(candles) - 1 if as_of_idx is None else min(as_of_idx, len(candles) - 1)
    size = high - low
    st = {"touched_idx": None, "filled_idx": None, "invalidated_idx": None, "fill_fraction": 0.0}
    for k in range(from_idx + 1, end + 1):
        c = candles[k]
        if direction == "bull":
            reach = high - min(c.low, high)
            if c.low <= high and st["touched_idx"] is None:
                st["touched_idx"] = k
            if c.low <= low and st["filled_idx"] is None:
                st["filled_idx"] = k
            if c.close < low and st["invalidated_idx"] is None:
                st["invalidated_idx"] = k
        else:
            reach = max(c.high, low) - low
            if c.high >= low and st["touched_idx"] is None:
                st["touched_idx"] = k
            if c.high >= high and st["filled_idx"] is None:
                st["filled_idx"] = k
            if c.close > high and st["invalidated_idx"] is None:
                st["invalidated_idx"] = k
        if size > 0:
            st["fill_fraction"] = max(st["fill_fraction"], min(1.0, reach / size))
        if st["invalidated_idx"] is not None:
            break
    return st


# ---------------------------------------------------------------- fair value gap

@dataclass(frozen=True)
class FVG:
    direction: str      # 'bull' or 'bear'
    low: float
    high: float
    mid_idx: int        # the middle of the three bars
    known_idx: int      # the third bar's close
    ts_known: int
    tf: str = ""

    @property
    def size(self) -> float:
        return self.high - self.low

    def status(self, candles: Sequence[Candle], as_of_idx: Optional[int] = None) -> dict:
        return zone_status(self.direction, self.low, self.high, candles, self.known_idx, as_of_idx)

    def describe(self) -> dict:
        bull = self.direction == "bull"
        return {"type": "FVG", "tf": self.tf, "direction": "bullish" if bull else "bearish",
                "levels": {"low": self.low, "high": self.high, "mid": round((self.low + self.high) / 2, 2)},
                "confirmation": "price returns into the gap and a bar closes %s it" % ("back above" if bull else "back below"),
                "invalidation": "a close %s %.2f" % ("below" if bull else "above", self.low if bull else self.high),
                "bar_ts": self.ts_known}


def find_fvgs(candles: Sequence[Candle], tf: str = "", p: AnalysisParams = DEFAULT,
              atr_vals: Optional[Sequence[Optional[float]]] = None) -> List[FVG]:
    """Three bars i-1, i, i+1. Bullish when low[i+1] > high[i-1]: the gap is high[i-1] to low[i+1]."""
    a = atr_vals if atr_vals is not None else atr_series(candles, p.atr_n)
    out = []
    for i in range(1, len(candles) - 1):
        k = i + 1
        y = a[k]
        if y is None:
            continue
        b0, b2 = candles[i - 1], candles[k]
        if b2.low > b0.high and (b2.low - b0.high) >= p.fvg_min_atr * y:
            out.append(FVG("bull", b0.high, b2.low, i, k, b2.ts, tf))
        elif b2.high < b0.low and (b0.low - b2.high) >= p.fvg_min_atr * y:
            out.append(FVG("bear", b2.high, b0.low, i, k, b2.ts, tf))
    return out


# ---------------------------------------------------------------- order block and supply/demand

@dataclass(frozen=True)
class OrderBlock:
    direction: str            # 'bull' (last down candle before an up move) or 'bear'
    candle_idx: int
    ts: int
    body_low: float
    body_high: float
    wick_low: float
    wick_high: float
    displacement_idx: int
    break_idx: int            # the BOS or CHOCH that qualified it
    break_kind: str
    known_idx: int            # == break_idx
    ts_known: int
    tf: str = ""

    def status(self, candles: Sequence[Candle], as_of_idx: Optional[int] = None) -> dict:
        return zone_status(self.direction, self.body_low, self.body_high, candles, self.known_idx, as_of_idx)

    def describe(self) -> dict:
        bull = self.direction == "bull"
        return {"type": "order_block", "tf": self.tf, "direction": "bullish" if bull else "bearish",
                "levels": {"body_low": self.body_low, "body_high": self.body_high,
                           "wick_low": self.wick_low, "wick_high": self.wick_high},
                "qualified_by": "%s %s with displacement" % (self.break_kind, "up" if bull else "down"),
                "confirmation": "price returns into the body and a bar closes %s it" % ("back above" if bull else "back below"),
                "invalidation": "a close %s %.2f" % ("below" if bull else "above", self.body_low if bull else self.body_high),
                "bar_ts": self.ts_known}


def find_order_blocks(candles: Sequence[Candle], breaks: Sequence[Break], displacements: Sequence[Displacement],
                      tf: str = "", p: AnalysisParams = DEFAULT) -> List[OrderBlock]:
    """The last opposite coloured candle before a displacement, kept only when that displacement is part of a
    BOS or CHOCH (a displacement bar within ob_lookback bars before the break, or on it)."""
    out, seen = [], set()
    for b in breaks:
        want = b.direction
        cands = [d for d in displacements if d.direction == want and b.known_idx - p.ob_lookback <= d.idx <= b.known_idx]
        if not cands:
            continue
        d = cands[-1]
        for k in range(d.idx - 1, max(-1, d.idx - 1 - p.ob_max_back), -1):
            c = candles[k]
            opposite = c.close < c.open if want == "up" else c.close > c.open
            if opposite:
                key = (k, want)
                if key not in seen:
                    seen.add(key)
                    out.append(OrderBlock("bull" if want == "up" else "bear", k, c.ts,
                                          min(c.open, c.close), max(c.open, c.close), c.low, c.high,
                                          d.idx, b.known_idx, b.kind, b.known_idx, b.ts_known, tf))
                break
    out.sort(key=lambda o: (o.known_idx, o.candle_idx))
    return out


@dataclass(frozen=True)
class BaseZone:
    direction: str            # 'demand' (base before an up displacement) or 'supply'
    low: float
    high: float
    base_start: int
    base_end: int
    displacement_idx: int
    known_idx: int
    ts_known: int
    tf: str = ""

    def status(self, candles: Sequence[Candle], as_of_idx: Optional[int] = None) -> dict:
        return zone_status("bull" if self.direction == "demand" else "bear", self.low, self.high, candles,
                           self.known_idx, as_of_idx)

    def describe(self) -> dict:
        d = self.direction == "demand"
        return {"type": self.direction + "_zone", "tf": self.tf, "direction": "bullish" if d else "bearish",
                "levels": {"low": self.low, "high": self.high},
                "confirmation": "price returns into the base and a bar closes %s it" % ("back above" if d else "back below"),
                "invalidation": "a close %s %.2f" % ("below" if d else "above", self.low if d else self.high),
                "bar_ts": self.ts_known}


def find_base_zones(candles: Sequence[Candle], displacements: Sequence[Displacement], tf: str = "",
                    p: AnalysisParams = DEFAULT, atr_vals: Optional[Sequence[Optional[float]]] = None) -> List[BaseZone]:
    """Supply and demand: the run of small range candles (a base) directly before a displacement."""
    a = atr_vals if atr_vals is not None else atr_series(candles, p.atr_n)
    out = []
    for d in displacements:
        yard = a[d.idx - 1] if d.idx >= 1 else None
        if yard is None:
            continue
        start = d.idx
        while start - 1 >= 0 and d.idx - (start - 1) <= p.base_max and \
                (candles[start - 1].high - candles[start - 1].low) <= p.base_range_atr * yard:
            start -= 1
        if start == d.idx:
            continue
        base = candles[start:d.idx]
        out.append(BaseZone("demand" if d.direction == "up" else "supply", min(c.low for c in base),
                            max(c.high for c in base), start, d.idx - 1, d.idx, d.idx, d.ts, tf))
    return out


# ---------------------------------------------------------------- liquidity

@dataclass(frozen=True)
class LiquidityLevel:
    kind: str          # EQH, EQL, PDH, PDL, SESSION_HIGH, SESSION_LOW
    side: str          # 'buy_side' (resting above price) or 'sell_side' (below)
    level: float
    known_idx: int
    ts_known: int
    detail: str = ""
    tf: str = ""

    def describe(self) -> dict:
        return {"type": "liquidity_" + self.kind, "tf": self.tf, "side": self.side, "level": self.level, "detail": self.detail,
                "confirmation": "price trades through %.2f and closes back inside (a sweep)" % self.level,
                "invalidation": "price closes beyond %.2f and holds (acceptance, no sweep)" % self.level, "bar_ts": self.ts_known}


def find_equal_levels(candles: Sequence[Candle], swings: Sequence[Swing], tf: str = "", p: AnalysisParams = DEFAULT,
                      atr_vals: Optional[Sequence[Optional[float]]] = None) -> List[LiquidityLevel]:
    """Equal highs (buy side liquidity) and equal lows (sell side): two swings of the same kind within
    eq_tol_atr x ATR, with nothing between them poking out beyond that tolerance."""
    a = atr_vals if atr_vals is not None else atr_series(candles, p.atr_n)
    out = []
    for kind in ("high", "low"):
        same = [s for s in swings if s.kind == kind]
        for j, s2 in enumerate(same):
            yard = a[s2.known_idx]
            if yard is None:
                continue
            tol = p.eq_tol_atr * yard
            for s1 in reversed(same[max(0, j - p.eq_max_swings_back):j]):
                if s2.idx - s1.idx > p.eq_max_bars:
                    break
                if abs(s1.price - s2.price) > tol:
                    continue
                between = candles[s1.idx:s2.idx + 1]
                if kind == "high":
                    lvl = max(s1.price, s2.price)
                    ok = max(c.high for c in between) <= lvl + tol
                else:
                    lvl = min(s1.price, s2.price)
                    ok = min(c.low for c in between) >= lvl - tol
                if ok:
                    out.append(LiquidityLevel("EQH" if kind == "high" else "EQL", "buy_side" if kind == "high" else "sell_side",
                                              lvl, s2.known_idx, candles[s2.known_idx].ts,
                                              "swings at bars %d and %d" % (s1.idx, s2.idx), tf))
                    break
    out.sort(key=lambda l: (l.known_idx, l.kind))
    return out


def day_levels(candles: Sequence[Candle], tf: str = "", p: AnalysisParams = DEFAULT) -> List[LiquidityLevel]:
    """High and low of every completed trading day, known from the first bar of the next day."""
    out, cur, cur_start = [], None, 0
    days: List[list] = []                       # [bucket, first_idx, high, low]
    for i, c in enumerate(candles):
        b = bucket_start(c.ts, "D1", p.day_anchor_offset_s)
        if cur != b:
            days.append([b, i, c.high, c.low])
            cur = b
        else:
            days[-1][2] = max(days[-1][2], c.high)
            days[-1][3] = min(days[-1][3], c.low)
    for prev, nxt in zip(days, days[1:]):
        k = nxt[1]
        out.append(LiquidityLevel("PDH", "buy_side", prev[2], k, candles[k].ts, "previous day high", tf))
        out.append(LiquidityLevel("PDL", "sell_side", prev[3], k, candles[k].ts, "previous day low", tf))
    return out


def session_levels(candles: Sequence[Candle], clock: MarketClock, session: str, tf: str = "") -> List[LiquidityLevel]:
    """High and low of every completed block of bars inside a named session (for example tokyo, the Asia range)."""
    out, hi, lo, inside = [], None, None, False
    for i, c in enumerate(candles):
        now_in = session in clock.active_sessions(c.ts)
        if now_in:
            hi = c.high if not inside else max(hi, c.high)
            lo = c.low if not inside else min(lo, c.low)
        elif inside:
            out.append(LiquidityLevel("SESSION_HIGH", "buy_side", hi, i, c.ts, session + " session high", tf))
            out.append(LiquidityLevel("SESSION_LOW", "sell_side", lo, i, c.ts, session + " session low", tf))
        inside = now_in
    return out


@dataclass(frozen=True)
class Sweep:
    side: str            # 'buy_side' sweep: price took out highs then closed back below (bearish read)
    level: float
    level_kind: str
    sweep_idx: int       # first bar that traded through the level
    known_idx: int       # bar whose close reclaimed the level
    ts_known: int
    extreme: float       # furthest price reached beyond the level
    tf: str = ""

    def describe(self) -> dict:
        bs = self.side == "buy_side"
        return {"type": "liquidity_sweep", "tf": self.tf, "direction": "bearish" if bs else "bullish",
                "levels": {"swept": self.level, "extreme": self.extreme, "kind": self.level_kind},
                "confirmation": "price traded %s %.2f and a bar closed back %s it" % ("above" if bs else "below", self.level,
                                                                                  "below" if bs else "above"),
                "invalidation": "a close %s the sweep extreme %.2f" % ("above" if bs else "below", self.extreme),
                "bar_ts": self.ts_known}


def find_sweeps(candles: Sequence[Candle], levels: Sequence[LiquidityLevel], tf: str = "",
                p: AnalysisParams = DEFAULT) -> List[Sweep]:
    """A level is swept when a bar trades through it and a close comes back inside within sweep_reclaim_bars
    bars (the same bar counts). Trading through without coming back is acceptance and consumes the level."""
    out = []
    for lv in levels:
        high_side = lv.side == "buy_side"
        a = None
        for i in range(lv.known_idx + 1, len(candles)):
            c = candles[i]
            if (c.high > lv.level) if high_side else (c.low < lv.level):
                a = i
                break
        if a is None:
            continue
        for k in range(a, min(len(candles), a + p.sweep_reclaim_bars + 1)):
            c = candles[k]
            if (c.close <= lv.level) if high_side else (c.close >= lv.level):
                seg = candles[a:k + 1]
                ext = max(x.high for x in seg) if high_side else min(x.low for x in seg)
                out.append(Sweep(lv.side, lv.level, lv.kind, a, k, c.ts, ext, tf))
                break
    out.sort(key=lambda s: (s.known_idx, s.level))
    return out


# ---------------------------------------------------------------- premium and discount

@dataclass(frozen=True)
class DealingRange:
    low: float
    high: float
    low_idx: int
    high_idx: int
    known_idx: int

    @property
    def equilibrium(self) -> float:
        return (self.low + self.high) / 2.0


def dealing_range(swings: Sequence[Swing], as_of_idx: Optional[int] = None) -> Optional[DealingRange]:
    """The most recent confirmed swing high and swing low, if they bracket a real range."""
    sw = [s for s in swings if as_of_idx is None or s.known_idx <= as_of_idx]
    hs = [s for s in sw if s.kind == "high"]
    ls = [s for s in sw if s.kind == "low"]
    if not hs or not ls or hs[-1].price <= ls[-1].price:
        return None
    return DealingRange(ls[-1].price, hs[-1].price, ls[-1].idx, hs[-1].idx, max(hs[-1].known_idx, ls[-1].known_idx))


def premium_discount(price: float, rng: Optional[DealingRange], band: float = 0.02) -> Optional[dict]:
    """Where price sits in the dealing range: position 0 is the low, 1 the high, 0.5 equilibrium."""
    if rng is None:
        return None
    pos = (price - rng.low) / (rng.high - rng.low)
    zone = "equilibrium" if abs(pos - 0.5) <= band else ("premium" if pos > 0.5 else "discount")
    return {"zone": zone, "position": round(pos, 3), "outside_range": pos < 0 or pos > 1,
            "low": rng.low, "high": rng.high, "equilibrium": rng.equilibrium}
