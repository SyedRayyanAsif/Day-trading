"""The signal engine. Pure and deterministic: the same inputs always give the same answer, and it only ever sees bars
that had CLOSED by `now`.

  1. Hard gates. Any failure means NO TRADE, and every gate is reported, not just the first to fail.
  2. Candidates: M15 zones in the direction the higher timeframes allow, each needing an M1 retest and an M1 break
     back, a structural stop and a first structural target.
  3. Per candidate gates on the shape of the trade (stop size, spread, reward to risk), then the score.
  4. The best candidate that passed everything becomes a PROPOSAL. A proposal is not sized, not risk checked and
     not approved: those are Phases 8 and 10, and challenge mode stays locked until the firm's rules are known."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import statistics
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from .. import indicators as ind
from ..config import StatusConfig
from ..data.clock import MarketClock
from ..data.timeframes import Candle, tf_seconds
from ..mtf import MIN_BARS, MtfContext, build_context
from ..params import AnalysisParams
from .config import SignalConfig
from .geometry import Geometry, geometry_gates, make_geometry
from .scoring import Score, build_score
from .setups import M1View, Target, Trigger, Zone, collect_zones, find_trigger, m1_view, open_targets

NO_TRADE = "NO TRADE"
INSTRUMENT_NEEDED = ["contract_size", "tick_size", "min_lot", "lot_step"]


@dataclass(frozen=True)
class Gate:
    name: str
    ok: bool
    detail: str


@dataclass
class Inputs:
    now: int
    by_tf: Dict[str, Sequence[Candle]]
    clock: MarketClock
    news: Any                                   # BlackoutState, or None when no news state is available
    usd: Dict[str, dict]                        # {"buy": usd_context(...), "sell": ...}, may be empty
    spread: Optional[float]                     # measured on the terminal, in price points, None when not measured
    instrument: StatusConfig
    challenge_blockers: List[Tuple[str, str]]
    params: AnalysisParams
    balance: Optional[float] = None             # account balance used only to express an indicative loss as a percentage
    source_note: str = ""
    extra_notes: Sequence[str] = ()             # how the caller built the bars (for example where H4 and D1 open), shown in the notes


@dataclass
class CandidateReport:
    label: str
    zone: Zone
    state: str                                  # idle | waiting | rejected | low score | proposal
    reason: str
    gates: List[Gate] = field(default_factory=list)
    score: Optional[Score] = None
    geometry: Optional[Geometry] = None
    trigger: Optional[Trigger] = None
    target: Optional[Target] = None


@dataclass
class Decision:
    decision: str                               # BUY, SELL or NO TRADE
    as_of: int
    gates: List[Gate]
    candidates: List[CandidateReport]
    watching: List[str]
    notes: List[str]
    proposal: Optional[dict]
    summary: Dict[str, Any]

    @property
    def failed(self) -> List[Gate]:
        return [g for g in self.gates if not g.ok]


def closed_only(by_tf: Dict[str, Sequence[Candle]], now: int) -> Tuple[Dict[str, List[Candle]], Dict[str, int]]:
    """Drop every bar that had not closed by `now`. The engine cannot see them."""
    out, dropped = {}, {}
    for tf, cs in by_tf.items():
        n = tf_seconds(tf)
        keep = [c for c in cs if c.ts + n <= now]
        out[tf] = keep
        if len(keep) != len(cs):
            dropped[tf] = len(cs) - len(keep)
    return out, dropped


def hhmm(ts: int, tz: Optional[str] = None) -> str:
    t = dt.datetime.fromtimestamp(ts, dt.timezone.utc)
    return t.astimezone(ZoneInfo(tz)).strftime("%H:%M") if tz else t.strftime("%H:%M")


def _closure_near(clock: MarketClock, now: int, before_min: int, after_min: int) -> Optional[int]:
    base = now // 60 * 60
    for t in range(base - after_min * 60, base + before_min * 60 + 1, 60):
        if not clock.is_open(t):
            return t
    return None


def _data_gate(by_tf: Dict[str, List[Candle]], need: Sequence[str], now: int, cfg: SignalConfig) -> Gate:
    bad = []
    for tf in need:
        cs = by_tf.get(tf, [])
        n = tf_seconds(tf)
        if len(cs) < MIN_BARS:
            bad.append("%s has %d bars (needs %d)" % (tf, len(cs), MIN_BARS))
            continue
        lag = now - (cs[-1].ts + n)
        if lag > n + cfg.max_data_age_s:
            bad.append("%s last closed bar is %.0f min old (limit %.1f min)" % (tf, lag / 60.0, (n + cfg.max_data_age_s) / 60.0))
    return Gate("data complete and fresh", not bad, "; ".join(bad) or "%s all present and current" % "/".join(need))


def evaluate(inp: Inputs, cfg: SignalConfig) -> Decision:
    now = inp.now
    by_tf, dropped = closed_only(inp.by_tf, now)
    notes: List[str] = []
    if dropped:
        notes.append("bars that had not closed by the as-of time were ignored: %s" % ", ".join("%s %d" % kv for kv in sorted(dropped.items())))
    gates: List[Gate] = []
    summary: Dict[str, Any] = {"as_of": now, "source": inp.source_note}

    low = inp.instrument.below(INSTRUMENT_NEEDED, "inferred")
    gates.append(Gate("instrument specification known", not low,
                      "contract size, tick size, minimum lot and lot step are at least inferred" if not low else
                      "not known well enough: " + ", ".join("%s (%s)" % b for b in low)))
    tick = float(inp.instrument.fields["tick_size"]["value"]) if not low else 0.01
    contract = float(inp.instrument.fields["contract_size"]["value"]) if not low else 100.0

    need = list(dict.fromkeys(list(cfg.bias_tfs) + [cfg.setup_tf, cfg.trigger_tf]))
    data = _data_gate(by_tf, need, now, cfg)
    gates.append(data)
    gates.append(Gate("market open", inp.clock.is_open(now),
                      "spot gold is trading (open hours clock)" if inp.clock.is_open(now) else
                      "closed: weekend or daily break. The terminal draws no candles on weekends but does draw them in the daily break, "
                      "and no new trade is proposed in either"))
    near = _closure_near(inp.clock, now, cfg.rollover_before_min, cfg.rollover_after_min)
    gates.append(Gate("away from market closures", near is None,
                      "no closure within %d min ahead or %d min back" % (cfg.rollover_before_min, cfg.rollover_after_min) if near is None
                      else "a closure at %s UTC is inside the %d min before / %d min after window" % (hhmm(near), cfg.rollover_before_min, cfg.rollover_after_min)))
    if inp.news is None:
        gates.append(Gate("news blackout clear", False, "no news state supplied, which counts as UNKNOWN"))
    else:
        why = "; ".join(inp.news.reasons) if inp.news.status != "CLEAR" else "no tracked release inside the next %d min and the calendar is fresh" % cfg.max_hold_minutes
        gates.append(Gate("news blackout clear", inp.news.status == "CLEAR", "%s: %s" % (inp.news.status, why)))
    if inp.spread is None:
        spread_used, measured = cfg.assumed_spread, False
        gates.append(Gate("spread acceptable", True, "NOT MEASURED: assuming %.2f (config). Read the real spread in the terminal before placing anything" % spread_used))
    else:
        spread_used, measured = inp.spread, True
        gates.append(Gate("spread acceptable", 0 < inp.spread <= cfg.max_spread,
                          "measured %.2f, limit %.2f" % (inp.spread, cfg.max_spread)))

    ctx: Optional[MtfContext] = None
    views: Dict[str, dict] = {}
    if data.ok:
        use = {tf: by_tf[tf] for tf in dict.fromkeys(list(cfg.bias_tfs) + [cfg.setup_tf] + [cfg.context_tf]) if tf in by_tf and len(by_tf[tf]) >= MIN_BARS}
        ctx = build_context(use, inp.params, inp.clock, htf=tuple(cfg.bias_tfs))
        views = ctx.views
        notes += ctx.notes
        gates.append(Gate("higher timeframes agree", bool(ctx.allowed_sides),
                          "%s all %s: only %s allowed" % ("/".join(cfg.bias_tfs), ctx.htf_direction, ctx.allowed_sides[0]) if ctx.allowed_sides
                          else "; ".join(ctx.notes) or "no direction allowed"))
        summary["htf"] = {tf: {"trend": views[tf]["trend"], "swing_bias": views[tf]["bias"]["bias"]} for tf in views}
        summary["htf_direction"] = ctx.htf_direction
    else:
        gates.append(Gate("higher timeframes agree", False, "not checked: the data gate failed"))

    summary["spread_used"] = spread_used
    summary["spread_measured"] = measured
    if ctx is not None and cfg.context_tf not in views:
        notes.append("%s context not used (missing or too short)" % cfg.context_tf)
    notes.extend(inp.extra_notes)

    allowed = ctx.allowed_sides if ctx else []
    candidates: List[CandidateReport] = []
    watching: List[str] = []
    all_ok = all(g.ok for g in gates)
    if allowed:
        zones = collect_zones(views[cfg.setup_tf], by_tf[cfg.setup_tf], allowed, cfg)
        px = by_tf[cfg.trigger_tf][-1].close if by_tf.get(cfg.trigger_tf) else None
        if px is not None:
            for z in sorted(zones, key=lambda z: min(abs(px - z.low), abs(px - z.high)))[:3]:
                dist = 0.0 if z.low <= px <= z.high else min(abs(px - z.low), abs(px - z.high))
                watching.append("%s (%s, %d bars old), %.2f from price" % (z.label(), cfg.setup_tf, z.age_bars, dist))
        if all_ok:
            candidates = _candidates(zones, views, by_tf, allowed, inp, cfg, spread_used, measured, tick, now)
    elif ctx is not None:
        notes.append("no side is allowed by the higher timeframes")

    best = next((c for c in sorted(
        [c for c in candidates if c.state == "proposal"], key=lambda c: (-c.score.total, c.geometry.risk, c.zone.age_bars))), None)
    if not all_ok:
        decision, proposal = NO_TRADE, None
    elif best is None:
        decision, proposal = NO_TRADE, None
        notes.append("every gate passed but no candidate completed a retest, an M1 break, the shape gates and the score")
    else:
        decision = best.zone.side.upper()
        proposal = _proposal(best, inp, cfg, views, by_tf, spread_used, measured, contract, now)
    return Decision(decision, now, gates, candidates, watching, notes, proposal, summary)


def _candidates(zones: Sequence[Zone], views: Dict[str, dict], by_tf: Dict[str, List[Candle]], allowed: Sequence[str],
                inp: Inputs, cfg: SignalConfig, spread: float, measured: bool, tick: float, now: int) -> List[CandidateReport]:
    m1 = by_tf[cfg.trigger_tf][-cfg.bars_m1:]
    v1 = m1_view(m1, inp.params, cfg.trigger_tf)
    atr15 = views[cfg.setup_tf]["atr"]
    atrs = [a for a in ind.atr(by_tf[cfg.setup_tf], inp.params.atr_n)[-100:] if a is not None]
    vol_ratio = (atr15 / statistics.median(atrs)) if atrs and statistics.median(atrs) > 0 else None
    macd_hist = ind.macd([c.close for c in m1])[2][-1]
    nxt = None
    if inp.news is not None and inp.news.next_events:
        nxt = (inp.news.next_events[0].ts - now) / 60.0
    n_bars = {tf: len(c) for tf, c in by_tf.items()}
    cand_tfs = list(dict.fromkeys([cfg.setup_tf, cfg.bias_tfs[-1]]))
    out: List[CandidateReport] = []
    for z in zones:
        label = z.label()
        trig, st, why = find_trigger(z, v1, cfg)
        if trig is None:
            out.append(CandidateReport(label, z, st, why))
            continue
        mid = m1[-1].close
        buy = z.side == "buy"
        stop_ref = min(z.stop_ref, trig.extreme) if buy else max(z.stop_ref, trig.extreme)
        targets = open_targets(z.side, mid, views, by_tf, cand_tfs)
        if not targets:
            out.append(CandidateReport(label, z, "rejected", "no open structural target beyond the price", trigger=trig))
            continue
        t = targets[0]
        geo = make_geometry(z.side, mid, stop_ref, t.level, spread, atr15, cfg, tick)
        gg = [Gate(n, ok, d) for n, ok, d in geometry_gates(geo, atr15, cfg)]
        gg.append(Gate("first structural target", True, "%s %s %s at %.2f" % (t.tf, t.kind, t.detail, t.level)))
        bad = [g for g in gg if not g.ok]
        if bad:
            out.append(CandidateReport(label, z, "rejected", "; ".join("%s: %s" % (g.name, g.detail) for g in bad), gg, None, geo, trig, t))
            continue
        usd = inp.usd.get(z.side, {}).get("conflict", "unknown") if inp.usd else "unknown"
        score = build_score(z.side, z, trig, geo, views, zones, macd_hist, vol_ratio, nxt, usd, measured, n_bars, cfg)
        state, reason = ("proposal", "") if score.passed else ("low score", "score %.1f is below the minimum %g" % (score.total, cfg.min_score))
        out.append(CandidateReport(label, z, state, reason, gg, score, geo, trig, t))
    return out


def _proposal(c: CandidateReport, inp: Inputs, cfg: SignalConfig, views: Dict[str, dict], by_tf: Dict[str, List[Candle]],
              spread: float, measured: bool, contract: float, now: int) -> dict:
    g, z, tr, sc = c.geometry, c.zone, c.trigger, c.score
    buy = z.side == "buy"
    tz = None
    try:
        tz = inp.instrument.fields["terminal_timezone"]["value"]
    except KeyError:
        pass
    expiry = now + cfg.expiry_minutes * 60
    max_spread_ok = round(min(cfg.max_spread, cfg.max_spread_frac * g.risk), 2)
    d1 = views.get(cfg.context_tf)
    ctx_note = {tf: views[tf]["trend"] for tf in views}
    loss = []
    for lots in cfg.usual_total_lots:
        usd = lots * contract * g.risk_worst
        loss.append({"lots": lots, "loss_at_stop_usd": round(usd, 2),
                     "pct_of_balance": round(100 * usd / inp.balance, 2) if inp.balance else None})
    nxt = inp.news.next_events[0] if (inp.news is not None and inp.news.next_events) else None
    core = {"side": z.side, "as_of": now, "zone": [z.kind, round(z.low, 2), round(z.high, 2)], "entry": round(g.mid, 2),
            "stop": g.stop, "target": g.target, "config": cfg.fingerprint()}
    fingerprint = hashlib.sha256(json.dumps(core, sort_keys=True).encode()).hexdigest()[:12]
    usdc = inp.usd.get(z.side, {}) if inp.usd else {}
    return {
        "instrument": "XAUUSD", "direction": z.side.upper(), "as_of": now, "as_of_utc": hhmm(now) + " UTC",
        "price_now": round(g.mid, 2), "price_note": "last closed %s bar of %s, a mid price; the terminal can differ by a few tenths" % (cfg.trigger_tf, inp.source_note or "the feed"),
        "entry": {"zone_low": round(g.zone_low, 2), "zone_high": round(g.zone_high, 2), "reference": round(g.mid, 2),
                  "rule": "place only while the terminal price is inside this zone"},
        "stop": g.stop, "take_profit": g.target, "target_level": round(g.target_level, 2),
        "stop_distance_points": round(g.risk, 2),
        "risk_worst_points": g.risk_worst, "risk_worst_note": "points from the worst fill (far edge of the entry zone, spread paid) to the stop, unrounded. Phase 8 sizes from this",
        "reward_risk": {"at_feed_price": round(g.rr, 2), "at_worst_edge": round(g.rr_worst, 2), "needed": cfg.min_rr,
                        "note": "after the spread, to the first structural target"},
        "lots": None, "lots_note": "not sized here. The risk engine (Phase 8) sizes it, nothing in this proposal is an approved size",
        "indicative_loss_at_stop": loss, "indicative_note": "what a stop out would cost at the sizes you usually trade, worst edge of the entry zone, spread included, commission unknown and not included",
        "higher_timeframe": {"direction": "up" if buy else "down", "trends": ctx_note, "bias_tfs": list(cfg.bias_tfs)},
        "setup": {"kind": z.kind, "tf": cfg.setup_tf, "side": z.side, "zone_low": round(z.low, 2), "zone_high": round(z.high, 2),
                  "detail": z.detail, "age_bars": z.age_bars,
                  "retest": "price came back into the zone (first touch %d bars ago, last %d bars ago on %s)" % (tr.last_idx - tr.first_touch_idx, tr.last_idx - tr.last_touch_idx, cfg.trigger_tf),
                  "trigger": "%s %s break %s through %.2f, %d bar(s) ago%s" % (cfg.trigger_tf, tr.brk.kind, tr.brk.direction, tr.brk.level, tr.last_idx - tr.brk.known_idx,
                                                                          ", on a displacement bar" if tr.displacement else ""),
                  "stop_reference": round(min(z.stop_ref, tr.extreme) if buy else max(z.stop_ref, tr.extreme), 2),
                  "stop_basis": "beyond the %s of the zone or the pullback extreme, whichever is further, plus %.2f x ATR and the spread" % ("wick low" if buy else "wick high", cfg.stop_buffer_atr)},
        "reasoning": {
            "technical": ["%s trends agree: %s" % ("/".join(cfg.bias_tfs), "up" if buy else "down"),
                          "%s %s, retested, then an %s break back" % (cfg.setup_tf, z.label(), cfg.trigger_tf)],
            "liquidity": ["first structural target: %s %s at %.2f (%s)" % (c.target.tf, c.target.kind, c.target.level, c.target.detail)]
                         + [x.why for x in sc.components if x.name == "liquidity"],
            "momentum": [x.why for x in sc.components if x.name == "momentum"],
            "fundamental": [usdc.get("conflict_detail", "dollar and yield context unavailable")] + usdc.get("notes", []),
        },
        "news": {"status": inp.news.status, "warnings": list(inp.news.warnings),
                 "next_event": None if nxt is None else {"class": nxt.cls, "title": nxt.title, "ts": nxt.ts, "utc": hhmm(nxt.ts) + " UTC"}},
        "spread": {"used": spread, "measured": measured, "max_acceptable_in_terminal": max_spread_ok},
        "score": sc.to_dict(),
        "win_probability": "not calibrated: no backtest has been run, so no probability is claimed",
        "expiry": {"ts": expiry, "utc": hhmm(expiry) + " UTC", "terminal": hhmm(expiry, tz) if tz else None, "minutes": cfg.expiry_minutes},
        "invalidation": [
            "discard if price trades %s %.2f before you enter" % ("below" if buy else "above", g.stop),
            "discard if %s closes %s %.2f again (the break is undone)" % (cfg.trigger_tf, "below" if buy else "above", tr.brk.level),
            "discard after %s UTC (%d minutes)" % (hhmm(expiry), cfg.expiry_minutes),
            "discard if the terminal spread is above %.2f" % max_spread_ok,
            "discard if the terminal price is outside the entry zone",
        ],
        "before_you_place": [
            "confirm the terminal XAUUSD price is inside the entry zone and the spread is at most %.2f" % max_spread_ok,
            "attach the stop %.2f and the take profit %.2f at once, never widen or remove the stop" % (g.stop, g.target),
            "stacked tickets count as one idea: the total size is what the risk engine checks",
        ],
        "status": "UNVALIDATED PROPOSAL. Not sized, not risk checked (Phase 8), not approved (Phase 10), no backtest (Phase 9). %s. Do not trade real money on this" % (
            "Challenge mode LOCKED (%d blockers)" % len(inp.challenge_blockers) if inp.challenge_blockers else "Challenge execution is not enabled by this engine"),
        "settings_fingerprint": cfg.fingerprint(), "fingerprint": fingerprint,
    }
