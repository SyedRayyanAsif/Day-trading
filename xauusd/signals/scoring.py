"""The score: a transparent checklist from 0 to 100, one line per component with its weight, the raw value and why.

It is NOT a probability. The weights are hypotheses in config/signals.json that the backtest phase will test and may
throw away. A score is only looked at after every hard gate has passed, so it can never rescue a trade a gate
refused."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

from .config import SignalConfig
from .geometry import Geometry
from .setups import Trigger, Zone


@dataclass(frozen=True)
class Component:
    name: str
    weight: float
    raw: float          # 0 to 1
    why: str

    @property
    def points(self) -> float:
        return self.weight * self.raw


@dataclass(frozen=True)
class Score:
    components: List[Component]
    min_score: float

    @property
    def total(self) -> float:
        return sum(c.points for c in self.components)

    @property
    def passed(self) -> bool:
        return self.total >= self.min_score

    def to_dict(self) -> dict:
        return {"total": round(self.total, 1), "min_score": self.min_score, "passed": self.passed,
                "note": "a checklist, not a probability. The weights are untested hypotheses",
                "components": [{"name": c.name, "weight": c.weight, "raw": round(c.raw, 3), "points": round(c.points, 1), "why": c.why}
                               for c in self.components]}


def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _lin(x: float, x0: float, y0: float, x1: float, y1: float) -> float:
    if x1 == x0:
        return y1
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


USD_PART = {"none": 1.0, "partial": 0.6, "mixed": 0.4, "strong": 0.0, "unknown": 0.5}


def build_score(side: str, zone: Zone, trig: Trigger, geo: Geometry, views: Dict[str, dict], all_zones: Sequence[Zone],
                m1_macd_hist: Optional[float], vol_ratio: Optional[float], minutes_to_next_event: Optional[float],
                usd_conflict: str, spread_measured: bool, n_bars: Dict[str, int], cfg: SignalConfig) -> Score:
    buy = side == "buy"
    want = "up" if buy else "down"
    v15 = views[cfg.setup_tf]
    comps: List[Component] = []

    # structure: the setup timeframe trend, and where price sits in the higher timeframe dealing range
    t = v15["trend"]
    trend_part = 1.0 if t == want else (0.5 if t == "none" else 0.25)
    pd_tf = cfg.bias_tfs[-1]
    pd = views[pd_tf]["premium_discount"] if pd_tf in views else None
    if pd is None:
        pd_part, pd_why = 0.5, "no %s dealing range" % pd_tf
    elif pd["zone"] == "equilibrium":
        pd_part, pd_why = 0.5, "%s price is at equilibrium" % pd_tf
    else:
        right = (pd["zone"] == "discount") == buy
        pd_part, pd_why = (1.0 if right else 0.0), "%s price is in %s (%.0f%% of its range), a %s %s" % (
            pd_tf, pd["zone"], pd["position"] * 100, side, "with it" if right else "against it")
    comps.append(Component("structure", cfg.w_structure, 0.6 * trend_part + 0.4 * pd_part,
                           "%s trend is %s (wanted %s); %s" % (cfg.setup_tf, t, want, pd_why)))

    # higher timeframe alignment: the gate already forced agreement, the context timeframe adds or removes a little
    raw, why = 0.7, "%s all agree (required)" % "/".join(cfg.bias_tfs)
    d = views.get(cfg.context_tf)
    if d is None:
        why += "; %s not available" % cfg.context_tf
    elif d["trend"] == want:
        raw, why = 1.0, why + "; %s trend agrees" % cfg.context_tf
    elif d["trend"] != "none":
        raw, why = 0.4, why + "; %s trend is against" % cfg.context_tf
    else:
        why += "; %s trend unclear" % cfg.context_tf
    comps.append(Component("htf_alignment", cfg.w_htf_alignment, raw, why))

    # liquidity: was the opposite liquidity just taken
    swept_side = "sell_side" if buy else "buy_side"
    last15 = n_bars[cfg.setup_tf] - 1
    recent15 = [s for s in v15["sweeps"] if s.side == swept_side and last15 - s.known_idx <= cfg.sweep_max_age_bars]
    h_tf = cfg.bias_tfs[-1]
    recent_h = []
    if h_tf in views:
        lh = n_bars[h_tf] - 1
        recent_h = [s for s in views[h_tf]["sweeps"] if s.side == swept_side and lh - s.known_idx <= max(1, cfg.sweep_max_age_bars // 4)]
    if zone.kind == "SWEEP" or recent15:
        comps.append(Component("liquidity", cfg.w_liquidity, 1.0, "a %s sweep on %s was reclaimed recently" % (swept_side.replace("_", " "), cfg.setup_tf)))
    elif recent_h:
        comps.append(Component("liquidity", cfg.w_liquidity, 0.8, "a %s sweep on %s was reclaimed recently" % (swept_side.replace("_", " "), h_tf)))
    else:
        comps.append(Component("liquidity", cfg.w_liquidity, 0.3, "no recent sweep, only the target level is liquidity"))

    # zone quality
    if zone.kind == "OB":
        base = 1.0 if zone.info.get("break_kind") == "CHOCH" else 0.8
        qwhy = "order block made by a %s" % zone.info.get("break_kind")
    elif zone.kind == "FVG":
        base = 0.6 + 0.4 * (1.0 - float(zone.info.get("fill_fraction", 0.0)))
        qwhy = "fair value gap, %.0f%% filled" % (100 * float(zone.info.get("fill_fraction", 0.0)))
    else:
        base, qwhy = 0.8, "swept level"
    overlap = [z for z in all_zones if z is not zone and z.side == zone.side and z.kind != zone.kind and z.low <= zone.high and z.high >= zone.low]
    if overlap:
        base += 0.2
        qwhy += " with %s overlapping" % "/".join(sorted({z.kind for z in overlap}))
    max_age = cfg.sweep_max_age_bars if zone.kind == "SWEEP" else cfg.zone_max_age_bars
    base *= 1.0 - 0.5 * clamp(zone.age_bars / max_age)
    comps.append(Component("zone_quality", cfg.w_zone_quality, clamp(base), "%s, %d bars old" % (qwhy, zone.age_bars)))

    # momentum
    pts, parts = 0.0, []
    e20, e50, rsi = v15["ema20"], v15["ema50"], v15["rsi"]
    if e20 is not None and e50 is not None and ((e20 > e50) == buy) and e20 != e50:
        pts += 0.4
        parts.append("EMA20 %s EMA50" % ("above" if buy else "below"))
    lo, hi = cfg.rsi_buy_range if buy else cfg.rsi_sell_range
    if rsi is not None and lo <= rsi <= hi:
        pts += 0.3
        parts.append("RSI %.0f inside %g to %g" % (rsi, lo, hi))
    if m1_macd_hist is not None and ((m1_macd_hist > 0) == buy) and m1_macd_hist != 0:
        pts += 0.3
        parts.append("%s MACD histogram %s zero" % (cfg.trigger_tf, "above" if buy else "below"))
    comps.append(Component("momentum", cfg.w_momentum, pts, ", ".join(parts) or "no momentum point earned"))

    # entry confirmation
    raw = 0.7 if trig.brk.kind == "CHOCH" else 0.5
    raw += 0.3 if trig.displacement else 0.0
    comps.append(Component("entry_confirmation", cfg.w_entry_confirmation, clamp(raw),
                           "%s %s break%s" % (cfg.trigger_tf, trig.brk.kind, " on a displacement bar" if trig.displacement else "")))

    # fundamentals: how far the next scheduled release is, and the dollar and yield context
    if minutes_to_next_event is None:
        quiet, qw = 1.0, "no scheduled release ahead"
    else:
        quiet, qw = clamp(minutes_to_next_event / cfg.quiet_horizon_min), "next scheduled release in %.0f min" % minutes_to_next_event
    usd = USD_PART.get(usd_conflict, 0.5)
    comps.append(Component("fundamentals", cfg.w_fundamentals, 0.4 * quiet + 0.6 * usd, "%s; dollar and yield conflict: %s" % (qw, usd_conflict)))

    # volatility regime
    if vol_ratio is None:
        vr, vw = 0.5, "volatility ratio unavailable"
    else:
        (okl, okh), (zl, zh) = cfg.vol_ok, cfg.vol_zero
        vr = 1.0 if okl <= vol_ratio <= okh else clamp(_lin(vol_ratio, zl, 0.0, okl, 1.0)) if vol_ratio < okl else clamp(_lin(vol_ratio, okh, 1.0, zh, 0.0))
        vw = "%s ATR is %.2f x its 100 bar median" % (cfg.setup_tf, vol_ratio)
    comps.append(Component("volatility", cfg.w_volatility, vr, vw))

    # spread against the stop
    frac = geo.spread / geo.risk if geo.risk > 0 else 1.0
    sp = clamp(_lin(frac, cfg.spread_full_frac, 1.0, cfg.max_spread_frac, 0.0))
    swhy = "spread %.2f is %.1f%% of the stop" % (geo.spread, frac * 100)
    if not spread_measured:
        sp = min(sp, 0.5)
        swhy += ", ASSUMED not measured, so capped at half"
    comps.append(Component("spread", cfg.w_spread, sp, swhy))

    # reward to risk at the worst edge of the entry zone
    rr = clamp(_lin(geo.rr_worst, cfg.min_rr, 0.4, cfg.rr_full, 1.0))
    comps.append(Component("reward_risk", cfg.w_reward_risk, rr, "%.2f at the worst edge of the entry zone" % geo.rr_worst))
    return Score(comps, cfg.min_score)
