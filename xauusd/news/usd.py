"""USD context for gold: the dollar index (hourly) and the US 10 year yield (daily, because Yahoo has almost no
hourly bars for it), compared with the side of a proposed gold trade.

Context only. The flag says the dollar and rates are moving against or with the idea. It never creates a signal,
and it reports the recent measured gold to dollar correlation so a relationship that is not holding is visible."""
from __future__ import annotations

import datetime as dt
import math
from typing import Dict, List, Optional, Sequence

from ..data.store import CandleStore
from ..data.timeframes import Candle
from .config import NewsConfig

SOURCE = "yahoo"


def _state(change: Optional[float], flat: float) -> str:
    if change is None:
        return "unknown"
    return "rising" if change >= flat else ("falling" if change <= -flat else "flat")


def last_completed_weekday(now_ts: int) -> dt.date:
    """The most recent weekday strictly before today (UTC). A daily close for that date is the newest one that can exist."""
    d = dt.datetime.fromtimestamp(now_ts, dt.timezone.utc).date() - dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


def hourly_correlation(a: Sequence[Candle], b: Sequence[Candle], last_n: int, min_n: int) -> Optional[float]:
    """Pearson correlation of hourly returns over the last `last_n` hours, using only hours where both series have
    this bar and the one before it. None when there are too few pairs."""
    bm = {c.ts: c.close for c in b}
    am = {c.ts: c.close for c in a}
    pairs = []
    for ts in sorted(set(am) & set(bm)):
        if ts - 3600 in am and ts - 3600 in bm:
            pairs.append((am[ts] / am[ts - 3600] - 1.0, bm[ts] / bm[ts - 3600] - 1.0))
    pairs = pairs[-last_n:]
    if len(pairs) < min_n:
        return None
    xs, ys = [p[0] for p in pairs], [p[1] for p in pairs]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if sx == 0 or sy == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in pairs) / (sx * sy)


def usd_context(cs: CandleStore, cfg: NewsConfig, side: Optional[str], now_ts: int) -> Dict[str, object]:
    u = cfg.raw["usd"]
    lookback_h = u["dxy_lookback_hours"]["value"]
    flat_pct, flat_pp = u["dxy_flat_pct"]["value"], u["yield_flat_pp"]["value"]
    max_stale_s = u["max_stale_hours"]["value"] * 3600
    out: Dict[str, object] = {"label": "context only, not a signal", "side": side, "notes": []}
    notes: List[str] = out["notes"]

    dxy = cs.get(u["dxy_symbol"], SOURCE, "H1", as_of=now_ts)
    dxy_change = None
    if dxy:
        last = dxy[-1]
        ref = [c for c in dxy if c.ts <= last.ts - lookback_h * 3600]
        age = now_ts - (last.ts + 3600)
        if ref:
            dxy_change = (last.close / ref[-1].close - 1.0) * 100.0
        out["dxy"] = {"last": last.close, "change_pct": dxy_change, "lookback_hours": lookback_h,
                      "age_hours": round(age / 3600.0, 1), "stale": age > max_stale_s}
        if age > max_stale_s:
            notes.append("dollar index data is %.0f hours old (a weekend or a gap), so its state is shown but not trusted" % (age / 3600.0))
    else:
        out["dxy"] = None
        notes.append("no dollar index data stored, run fetch-macro")
    dxy_state = _state(dxy_change, flat_pct) if out["dxy"] and not out["dxy"]["stale"] else "unknown"

    y = cs.get(u["yield_symbol"], SOURCE, "D1", as_of=now_ts)
    y_change = None
    if len(y) >= 2:
        bar_day = dt.datetime.fromtimestamp(y[-1].ts, dt.timezone.utc).date()
        y_stale = bar_day < last_completed_weekday(now_ts)
        y_change = y[-1].close - y[-2].close
        out["yield"] = {"last": y[-1].close, "as_of": bar_day.isoformat(), "change_pp_1d": round(y_change, 4),
                        "change_pp_5d": round(y[-1].close - y[-6].close, 4) if len(y) >= 6 else None,
                        "stale": y_stale, "unit": "percent, as Yahoo quotes it"}
        if y_stale:
            notes.append("the newest closed 10 year yield bar is from %s, older than the last trading day; only daily closes are available" % bar_day)
    else:
        out["yield"] = None
        notes.append("no 10 year yield data stored, run fetch-macro")
    y_state = _state(y_change, flat_pp) if out["yield"] and not out["yield"]["stale"] else "unknown"
    out["dxy_state"], out["yield_state"] = dxy_state, y_state

    gold = cs.get(u["gold_symbol"], SOURCE, "H1", as_of=now_ts)
    corr = hourly_correlation(gold, dxy, u["corr_hours"]["value"], u["corr_min_bars"]["value"]) if gold and dxy else None
    out["gold_dxy_correlation"] = None if corr is None else round(corr, 2)
    if corr is None:
        notes.append("not enough overlapping hourly bars to measure the recent gold to dollar correlation")
    elif corr > -0.1:
        notes.append("recent gold to dollar correlation is %+.2f over up to %d hours: the usual inverse link is NOT showing, "
                     "so a dollar move says little about gold right now" % (corr, u["corr_hours"]["value"]))

    level = "unknown"
    if side in ("buy", "sell"):
        against_word = "rising" if side == "buy" else "falling"
        with_word = "falling" if side == "buy" else "rising"
        known = [x for x in (dxy_state, y_state) if x != "unknown"]
        if known:
            against, withs = known.count(against_word), known.count(with_word)
            if len(known) == 2 and against == 2:
                level = "strong"
            elif against > 0 and withs == 0:
                level = "partial"
            elif against > 0:
                level = "mixed"
            else:
                level = "none"
            out["conflict_detail"] = "dollar index %s, 10 year yield %s. For a %s of gold, a %s dollar and %s yields work against it." % (
                dxy_state, y_state, side, against_word, against_word)
    out["conflict"] = level
    return out
