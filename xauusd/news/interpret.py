"""Turn a released figure into a plain reading. Everything it returns is interpretation, not data: the figures
come from the user (no consensus forecast is available from the primary sources), and the mapping from a surprise
to gold is a rule of thumb from config/news.json."""
from __future__ import annotations

from typing import Dict, Optional

from .config import NewsConfig

LABEL = "interpretation, not data"


def interpret(cfg: NewsConfig, cls: str, forecast: Optional[float], previous: Optional[float],
              actual: Optional[float]) -> Dict[str, object]:
    rule = cfg.raw.get("interpretation", {}).get(cls)
    out: Dict[str, object] = {"label": LABEL, "class": cls, "forecast": forecast, "previous": previous, "actual": actual,
                              "surprise": None, "versus_previous": None, "size": "unknown", "gold_reading": "unknown",
                              "why": []}
    why = out["why"]
    if rule is None:
        why.append("no interpretation rule for %s in config/news.json" % cls)
        return out
    out["unit"] = rule["unit"]
    if actual is None:
        why.append("no actual figure entered yet")
        return out
    if previous is not None:
        out["versus_previous"] = round(actual - previous, 6)
    if forecast is None:
        why.append("no forecast entered, so the surprise is unknown. The primary sources do not publish a consensus; "
                   "enter one from your own calendar to get a reading")
        return out
    surprise = round(actual - forecast, 6)
    band = rule["in_line"]
    out["surprise"] = surprise
    if abs(surprise) <= band:
        out["size"], out["gold_reading"] = "in line", "neutral"
        why.append("within %s of the forecast (%s)" % (band, rule["unit"]))
        return out
    above = surprise > 0
    out["size"] = "above forecast" if above else "below forecast"
    bearish_if_above = rule["above_forecast_gold"] == "bearish"
    out["gold_reading"] = "bearish pressure" if above == bearish_if_above else "bullish pressure"
    why.append("%s the forecast by %.4g %s; a higher figure usually reads as %s for gold (rule of thumb, assumed)" % (
        "above" if above else "below", abs(surprise), rule["unit"], rule["above_forecast_gold"]))
    return out
