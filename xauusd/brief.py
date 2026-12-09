"""The market brief: one plain reading of gold right now. Pure functions, no network and no files.

It answers four questions: what is the trend on M5, M15 and H1, where are the nearest levels, what do the dollar and the next
big release (NFP, CPI) say for gold, and what is the overall lean. It is a reading of conditions. It is not a signal and it never
places an order. Every weight below is an assumption (rule of thumb), not a tested edge, and the output says so.

Inputs must be CLOSED bars (the store's as_of) so a forming bar never leaks into the reading."""
from __future__ import annotations

import datetime as dt
import statistics
from typing import Dict, List, Optional, Sequence

from .data.timeframes import Candle
from .mtf import MIN_BARS, full_analysis

UTC = dt.timezone.utc
TFS = ("M5", "M15", "H1")
WEIGHTS = {"H1": 3, "M15": 2, "M5": 1}          # assumed: the higher timeframe counts more
TECH_NEEDS = 3                                   # weighted sum needed to call a direction (so H1 alone is enough, M5 alone is not)
RELEASE_CLASSES = ("NFP", "CPI", "PCE", "PPI", "GDP", "RETAIL_SALES")
HIGH_IMPACT = ("NFP", "CPI", "FOMC", "PCE")
NEWS_RECENT_H = 36                               # a released figure is read for this many hours
LABEL = "Reading of conditions, not a signal. The weights are assumed, not tested"


def sign(lean: str) -> int:
    return {"bullish": 1, "bearish": -1}.get(lean, 0)


def lean_word(total: float, needs: float) -> str:
    return "bullish" if total >= needs else ("bearish" if total <= -needs else "neutral")


def tf_view(candles: Sequence[Candle], tf: str) -> Dict[str, object]:
    """One timeframe: trend, a lean with its reasons, momentum, ATR and the last swing levels."""
    if len(candles) < MIN_BARS:
        return {"tf": tf, "ok": False, "why": "only %d closed bars, need %d" % (len(candles), MIN_BARS)}
    v = full_analysis(candles, tf)
    close, e20, e50, rsi, atr = v["close"], v["ema20"], v["ema50"], v["rsi"], v["atr"]
    score, why = 0, []
    if v["trend"] == "up":
        score += 2
        why.append("structure up (higher highs and lows broke up)")
    elif v["trend"] == "down":
        score -= 2
        why.append("structure down")
    else:
        why.append("structure unclear, so no direction is called")
    if e50 is not None:
        score += 1 if close > e50 else -1
        why.append("price %s EMA50" % ("above" if close > e50 else "below"))
    if e20 is not None and e50 is not None:
        score += 1 if e20 > e50 else -1
        why.append("EMA20 %s EMA50" % ("above" if e20 > e50 else "below"))
    if rsi is not None:
        if rsi >= 55:
            score += 1
        elif rsi <= 45:
            score -= 1
        why.append("RSI %.0f" % rsi)
    bias = v["bias"]
    hi = bias["last_high"].price if bias["last_high"] is not None else None
    lo = bias["last_low"].price if bias["last_low"] is not None else None
    atrs = [x for x in _atr_series(candles) if x is not None]
    vol = "unknown"
    if atr is not None and len(atrs) >= 50:
        med = statistics.median(atrs[-200:])
        vol = "active" if atr > 1.3 * med else ("quiet" if atr < 0.7 * med else "normal")
    return {"tf": tf, "ok": True, "close": close, "last_ts": v["last_ts"], "trend": v["trend"], "swing_bias": bias["bias"],
            "lean": lean_word(score, 3) if v["trend"] != "none" else "neutral", "score": score, "why": why, "rsi": rsi, "atr": atr, "volatility": vol,
            "swing_high": hi, "swing_low": lo, "premium_discount": v["premium_discount"]}


def _atr_series(candles):
    from . import indicators as ind
    return ind.atr(candles, 14)


def prev_day_levels(h1: Sequence[Candle], now: int) -> Dict[str, Optional[float]]:
    """High and low of the last full UTC day in the closed hourly bars."""
    today = dt.datetime.fromtimestamp(now, UTC).date()
    days: Dict[dt.date, List[Candle]] = {}
    for c in h1:
        days.setdefault(dt.datetime.fromtimestamp(c.ts, UTC).date(), []).append(c)
    past = sorted(d for d in days if d < today)
    if not past:
        return {"high": None, "low": None, "day": None}
    d = past[-1]
    return {"high": max(c.high for c in days[d]), "low": min(c.low for c in days[d]), "day": d.isoformat()}


def nearest_levels(price: float, views: Dict[str, dict], pd: Dict[str, Optional[float]]) -> Dict[str, Optional[dict]]:
    """The closest level above and the closest below, from the swing levels of every timeframe and the previous day."""
    cands = []
    for tf, v in views.items():
        if not v.get("ok"):
            continue
        for key, name in (("swing_high", "%s swing high"), ("swing_low", "%s swing low")):
            if v.get(key) is not None:
                cands.append((v[key], name % tf))
    if pd.get("high") is not None:
        cands.append((pd["high"], "previous day high"))
        cands.append((pd["low"], "previous day low"))
    above = sorted((c for c in cands if c[0] > price), key=lambda c: c[0])
    below = sorted((c for c in cands if c[0] < price), key=lambda c: -c[0])
    pick = lambda lst: None if not lst else {"price": lst[0][0], "name": lst[0][1], "distance": round(abs(lst[0][0] - price), 2)}
    return {"resistance": pick(above), "support": pick(below)}


def usd_lean(usd: Optional[dict]) -> Dict[str, object]:
    """A rising dollar index or a rising yield works against gold, a falling one helps it. Unknown counts as neutral."""
    if not usd:
        return {"lean": "neutral", "score": 0, "why": ["no dollar data stored, run fetch-macro"]}
    score, why = 0, []
    for key, name in (("dxy_state", "dollar index"), ("yield_state", "10 year yield")):
        st = usd.get(key, "unknown")
        if st == "rising":
            score -= 1
        elif st == "falling":
            score += 1
        why.append("%s %s" % (name, st))
    corr = usd.get("gold_dxy_correlation")
    note = None
    if corr is not None and corr > -0.1:
        note = "the usual inverse gold to dollar link is not showing (correlation %+.2f), so trust this part less" % corr
    return {"lean": lean_word(score, 2), "score": score, "why": why, "note": note}


def news_view(cfg_raw: dict, upcoming: List[dict], recent: List[dict], now: int, interpret_fn) -> Dict[str, object]:
    """upcoming: events [{cls, ts, title}] ahead. recent: released events [{cls, ts, title, forecast, previous, actual}].
    Reads the newest released figure that has a forecast and an actual. Before a release there is no bias, only the scenario."""
    out: Dict[str, object] = {"next": None, "reading": None, "scenario": None, "notes": []}
    high = [e for e in upcoming if e["cls"] in HIGH_IMPACT]
    if high:
        e = min(high, key=lambda x: x["ts"])
        out["next"] = {"cls": e["cls"], "ts": e["ts"], "title": e["title"], "hours": round((e["ts"] - now) / 3600.0, 1)}
        rule = cfg_raw.get("interpretation", {}).get(e["cls"])
        if rule:
            hi_word = rule["above_forecast_gold"]
            lo_word = "bullish" if hi_word == "bearish" else "bearish"
            out["scenario"] = ("above forecast by more than %s (%s) reads %s for gold, below by more than that reads %s, "
                               "inside that band reads neutral (rule of thumb, assumed)" % (rule["in_line"], rule["unit"], hi_word, lo_word))
    for e in sorted((r for r in recent if r["cls"] in RELEASE_CLASSES and now - NEWS_RECENT_H * 3600 <= r["ts"] <= now), key=lambda r: -r["ts"]):
        if e.get("actual") is None:
            continue
        r = interpret_fn(e["cls"], e.get("forecast"), e.get("previous"), e["actual"])
        word = {"bullish pressure": "bullish", "bearish pressure": "bearish", "neutral": "neutral"}.get(r["gold_reading"], "neutral")
        out["reading"] = {"cls": e["cls"], "ts": e["ts"], "lean": word, "surprise": r["surprise"], "forecast": e.get("forecast"),
                          "actual": e["actual"], "why": r["why"]}
        break
    if out["reading"] is None:
        out["notes"].append("no released figure with a forecast and an actual in the last %d hours, so news adds no lean" % NEWS_RECENT_H)
    return out


def overall(tech: float, usd: Dict[str, object], news: Dict[str, object]) -> Dict[str, object]:
    """total = 2 x technical + dollar and yield score + 2 x news. Three or more points either way is a lean, anything else is mixed."""
    reading = news.get("reading")
    n = sign(reading["lean"]) if reading else 0
    total = 2 * tech + usd["score"] + 2 * n
    lean = "bullish" if total >= 3 else ("bearish" if total <= -3 else "mixed")
    return {"lean": lean, "total": total, "parts": {"technical": 2 * tech, "dollar_and_yield": usd["score"], "news": 2 * n}}


def build(by_tf: Dict[str, Sequence[Candle]], usd: Optional[dict], news: Dict[str, object], now: int) -> Dict[str, object]:
    views = {tf: tf_view(by_tf.get(tf, []), tf) for tf in TFS}
    tech = sum(WEIGHTS[tf] * sign(v["lean"]) for tf, v in views.items() if v.get("ok"))
    tech_lean = lean_word(tech, TECH_NEEDS)
    price = None
    for tf in TFS:
        if views[tf].get("ok"):
            price = views[tf]["close"]
            break
    levels = nearest_levels(price, views, prev_day_levels(by_tf.get("H1", []), now)) if price is not None else {"resistance": None, "support": None}
    u = usd_lean(usd)
    tech_unit = sign(tech_lean)
    ov = overall(tech_unit, u, news)
    m15 = views["M15"]
    return {"as_of": now, "label": LABEL, "price": price, "views": views, "technical": {"lean": tech_lean, "weighted": tech},
            "levels": levels, "usd": u, "news": news, "overall": ov,
            "volatility": m15.get("volatility", "unknown") if m15.get("ok") else "unknown"}


def _t(ts: int, tz) -> str:
    return dt.datetime.fromtimestamp(ts, tz).strftime("%a %H:%M")


def render(b: Dict[str, object], tz, signal_text: Optional[str] = None, window_note: Optional[str] = None, calendar_note: Optional[str] = None) -> str:
    """Short, plain text. Times are terminal time."""
    L: List[str] = []
    ov = b["overall"]
    L.append("XAUUSD brief %s (terminal time)" % dt.datetime.fromtimestamp(b["as_of"], tz).strftime("%a %Y-%m-%d %H:%M"))
    L.append("Price %s   Overall lean: %s (score %+d)   Volatility: %s" % (
        "n/a" if b["price"] is None else "%.2f" % b["price"], ov["lean"].upper(), ov["total"], b["volatility"]))
    p = ov["parts"]
    L.append("  parts: technical %+d, dollar and yield %+d, news %+d" % (p["technical"], p["dollar_and_yield"], p["news"]))
    L.append("")
    L.append("Trend")
    for tf in TFS:
        v = b["views"][tf]
        if not v.get("ok"):
            L.append("  %-3s no reading: %s" % (tf, v["why"]))
            continue
        L.append("  %-3s %-8s structure %s, RSI %s, ATR %.2f, %s" % (
            tf, v["lean"], v["trend"], "n/a" if v["rsi"] is None else "%.0f" % v["rsi"], v["atr"] or 0.0, v["volatility"]))
    L.append("  technical lean: %s" % b["technical"]["lean"])
    lv = b["levels"]
    L.append("")
    L.append("Levels")
    for key, label in (("resistance", "nearest resistance"), ("support", "nearest support")):
        x = lv[key]
        L.append("  %s: %s" % (label, "none found" if x is None else "%.2f (%s, %.2f away)" % (x["price"], x["name"], x["distance"])))
    u = b["usd"]
    L.append("")
    L.append("Dollar and yields: %s (%s)" % (u["lean"], ", ".join(u["why"])))
    if u.get("note"):
        L.append("  note: " + u["note"])
    n = b["news"]
    L.append("")
    L.append("News and NFP")
    if n["next"]:
        x = n["next"]
        L.append("  next: %s at %s, in %s" % (x["cls"], _t(x["ts"], tz), _hours(x["hours"])))
        if n["scenario"]:
            L.append("  scenario: " + n["scenario"])
    else:
        L.append("  next high impact release: none found in the stored calendar")
    r = n["reading"]
    if r:
        L.append("  last release: %s actual %s vs forecast %s, reads %s for gold" % (r["cls"], r["actual"], r["forecast"], r["lean"]))
    for note in n["notes"]:
        L.append("  " + note)
    if calendar_note:
        L.append("  calendar: " + calendar_note)
    if window_note:
        L.append("")
        L.append("Trading window: " + window_note)
    if signal_text:
        L.append("")
        L.append("Signal")
        L.extend("  " + ln for ln in signal_text.splitlines())
    L.append("")
    L.append("%s. Not financial advice." % b["label"])
    return "\n".join(L)


def _hours(h: float) -> str:
    if h < 0:
        return "released %.1f hours ago" % -h
    return "%.1f hours" % h if h < 48 else "%.1f days" % (h / 24.0)


def changes(prev: Optional[dict], cur: dict) -> List[str]:
    """What moved since the last brief: the overall lean, any timeframe lean, the nearest levels crossed."""
    if not prev:
        return []
    out = []
    if prev["overall"]["lean"] != cur["overall"]["lean"]:
        out.append("overall lean changed: %s to %s" % (prev["overall"]["lean"], cur["overall"]["lean"]))
    for tf in TFS:
        a, c = prev["views"].get(tf, {}), cur["views"].get(tf, {})
        if a.get("ok") and c.get("ok") and a["lean"] != c["lean"]:
            out.append("%s lean changed: %s to %s" % (tf, a["lean"], c["lean"]))
    if prev["news"].get("reading") is None and cur["news"].get("reading") is not None:
        r = cur["news"]["reading"]
        out.append("new release read: %s reads %s for gold" % (r["cls"], r["lean"]))
    return out
