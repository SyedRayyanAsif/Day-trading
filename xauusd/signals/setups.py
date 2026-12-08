"""Setups: where a trade could come from, when it is triggered and what the first target is.

A setup is an M15 zone in the direction the higher timeframes allow (an order block, a fair value gap, or the
swept level of a liquidity sweep), a recent retest of that zone on M1, and an M1 break of structure back in the
trade direction after that retest. Every time comparison across timeframes uses the CLOSE time of the bar that
created the zone, so an M1 bar can never be paired with a zone that was not yet known."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from ..data.timeframes import Candle, tf_seconds
from ..params import AnalysisParams
from ..smc import find_displacements
from ..structure import Break, find_breaks, find_swings
from .config import SignalConfig


@dataclass(frozen=True)
class Zone:
    kind: str            # OB, FVG or SWEEP
    side: str            # buy or sell
    low: float           # the range price has to come back to
    high: float
    stop_ref: float      # price at which the idea is wrong: the wick low for a buy, the wick high for a sell
    known_close_ts: int  # when the bar that made the zone closed: nothing earlier may be paired with it
    age_bars: int        # setup timeframe bars since it became known
    detail: str
    info: Dict[str, object]

    def label(self) -> str:
        return "%s %s %.2f to %.2f" % (self.side, self.kind, self.low, self.high)


def collect_zones(view: dict, candles: Sequence[Candle], sides: Sequence[str], cfg: SignalConfig) -> List[Zone]:
    """Usable zones on the setup timeframe as of the last closed bar, newest first. A zone is dropped when it is too
    old or a CLOSE has already gone beyond its far side."""
    tf_s = tf_seconds(cfg.setup_tf)
    last = len(candles) - 1
    out: List[Zone] = []
    for ob in view["order_blocks"]:
        side = "buy" if ob.direction == "bull" else "sell"
        age = last - ob.known_idx
        if side not in sides or age > cfg.zone_max_age_bars or ob.status(candles)["invalidated_idx"] is not None:
            continue
        out.append(Zone("OB", side, ob.body_low, ob.body_high, ob.wick_low if side == "buy" else ob.wick_high,
                        ob.ts_known + tf_s, age, "order block qualified by a %s with displacement" % ob.break_kind,
                        {"break_kind": ob.break_kind, "fill_fraction": ob.status(candles)["fill_fraction"]}))
    for g in view["fvgs"]:
        side = "buy" if g.direction == "bull" else "sell"
        age = last - g.known_idx
        if side not in sides or age > cfg.zone_max_age_bars or g.status(candles)["invalidated_idx"] is not None:
            continue
        out.append(Zone("FVG", side, g.low, g.high, g.low if side == "buy" else g.high, g.ts_known + tf_s, age,
                        "fair value gap", {"fill_fraction": g.status(candles)["fill_fraction"], "size": g.size}))
    for s in view["sweeps"]:
        side = "buy" if s.side == "sell_side" else "sell"            # sell side liquidity taken, then reclaimed: a bullish read
        age = last - s.known_idx
        if side not in sides or age > cfg.sweep_max_age_bars:
            continue
        later = candles[s.known_idx + 1:]
        if any((c.close < s.extreme) if side == "buy" else (c.close > s.extreme) for c in later):
            continue
        low, high = (s.extreme, s.level) if side == "buy" else (s.level, s.extreme)
        out.append(Zone("SWEEP", side, low, high, s.extreme, s.ts_known + tf_s, age,
                        "%s swept and reclaimed" % s.level_kind, {"level_kind": s.level_kind}))
    out.sort(key=lambda z: (z.age_bars, z.kind, z.low))
    return out


@dataclass(frozen=True)
class M1View:
    candles: Sequence[Candle]
    breaks: List[Break]
    displacement_idx: Dict[str, set]       # direction -> bar indexes that were displacements


def m1_view(candles: Sequence[Candle], p: AnalysisParams, tf: str) -> M1View:
    swings = find_swings(candles, p)
    breaks, _ = find_breaks(candles, swings, tf)
    disp: Dict[str, set] = {"up": set(), "down": set()}
    for d in find_displacements(candles, tf, p):
        disp[d.direction].add(d.idx)
    return M1View(candles, breaks, disp)


@dataclass(frozen=True)
class Trigger:
    zone: Zone
    first_touch_idx: int
    last_touch_idx: int
    brk: Break
    extreme: float          # the pullback extreme between the first touch and now: lowest low for a buy
    displacement: bool      # the breaking bar was itself a displacement
    last_idx: int


def find_trigger(zone: Zone, v: M1View, cfg: SignalConfig) -> Tuple[Optional[Trigger], str, str]:
    """Retest of the zone in the last retest_window_bars trigger timeframe bars, then a break of structure back
    in the trade direction, known no more than trigger_max_age_bars bars ago and not before the last touch.
    Returns (trigger, state, why). state is "idle" when price has not come back to the zone, "waiting" when it has
    but the break is missing or too old, and "triggered" with a trigger."""
    c = v.candles
    if not c:
        return None, "idle", "no trigger timeframe bars"
    last = len(c) - 1
    start = max(0, last - cfg.retest_window_bars + 1)
    idx = [j for j in range(start, last + 1) if c[j].ts >= zone.known_close_ts]
    buy = zone.side == "buy"
    touched = [j for j in idx if (c[j].low <= zone.high if buy else c[j].high >= zone.low)]
    if not touched:
        return None, "idle", "price has not come back to the zone in the last %d minutes" % cfg.retest_window_bars
    first, lastt = touched[0], touched[-1]
    want = "up" if buy else "down"
    after = [b for b in v.breaks if b.direction == want and b.known_idx >= lastt]
    if not after:
        return None, "waiting", "retested the zone but no M1 break back %s yet" % want
    recent = [b for b in after if b.known_idx > last - cfg.trigger_max_age_bars]
    if not recent:
        return None, "waiting", "the M1 break back %s is %d bars old, the limit is %d" % (want, last - after[-1].known_idx, cfg.trigger_max_age_bars - 1)
    brk = recent[-1]
    seg = c[first:last + 1]
    extreme = min(x.low for x in seg) if buy else max(x.high for x in seg)
    return Trigger(zone, first, lastt, brk, extreme, brk.known_idx in v.displacement_idx[want], last), "triggered", ""


@dataclass(frozen=True)
class Target:
    level: float
    kind: str
    tf: str
    detail: str


def _suffix_extreme(values: Sequence[float], high: bool) -> List[float]:
    out = [float("-inf") if high else float("inf")] * (len(values) + 1)
    for i in range(len(values) - 1, -1, -1):
        out[i] = max(values[i], out[i + 1]) if high else min(values[i], out[i + 1])
    return out


def open_targets(side: str, ref_price: float, views: Dict[str, dict], candles: Dict[str, Sequence[Candle]],
                 tfs: Sequence[str]) -> List[Target]:
    """Resting liquidity and unbroken swings beyond ref_price in the trade direction, nearest first. A level is
    open only while no later bar has traded through it (a level that was swept is used up)."""
    out: List[Target] = []
    buy = side == "buy"
    for tf in tfs:
        v, c = views.get(tf), candles.get(tf)
        if v is None or not c:
            continue
        suf = _suffix_extreme([x.high if buy else x.low for x in c], high=buy)
        for lv in v["liquidity"]:
            if lv.side != ("buy_side" if buy else "sell_side"):
                continue
            beyond = lv.level > ref_price if buy else lv.level < ref_price
            if beyond and (suf[lv.known_idx + 1] <= lv.level if buy else suf[lv.known_idx + 1] >= lv.level):
                out.append(Target(lv.level, lv.kind, tf, lv.detail))
        for s in v["swings"]:
            if s.kind != ("high" if buy else "low"):
                continue
            beyond = s.price > ref_price if buy else s.price < ref_price
            if beyond and (suf[s.idx + 1] <= s.price if buy else suf[s.idx + 1] >= s.price):
                out.append(Target(s.price, "swing_" + s.kind, tf, "confirmed swing %s, not exceeded since" % s.kind))
    out.sort(key=lambda t: (abs(t.level - ref_price), t.tf, t.kind))
    return out
