"""Yahoo chart adapter. Interim, unofficial and free: futures (GC=F) data, not a broker spot feed.
It can lag, change or rate limit. Never used to claim backtest results."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, List, Optional, Tuple

from ..errors import DataError
from .timeframes import Candle, tf_seconds

HOSTS = ("query2.finance.yahoo.com", "query1.finance.yahoo.com")
INTERVAL = {"M1": "1m", "M5": "5m", "M15": "15m", "H1": "1h", "D1": "1d"}
MAX_RANGE = {"M1": "7d", "M5": "60d", "M15": "60d", "H1": "730d", "D1": "max"}  # Yahoo's own limits
USER_AGENT = "Mozilla/5.0 (compatible; xauusd-assistant)"


def build_url(symbol: str, tf: str, rng: str, host: str = HOSTS[0]) -> str:
    if tf not in INTERVAL:
        raise DataError("Yahoo has no %s bars (H4 is built from H1 by resampling)" % tf)
    return "https://%s/v8/finance/chart/%s?interval=%s&range=%s" % (
        host, urllib.parse.quote(symbol, safe=""), INTERVAL[tf], rng)


def parse_chart(doc: dict, tf: str, now: Optional[float] = None) -> Tuple[dict, List[Candle]]:
    """Candles from a chart JSON. Dropped: rows with a missing price, the bar still forming at `now`, and the
    live-quote row Yahoo appends whose timestamp is not on the timeframe grid."""
    chart = doc.get("chart", {})
    if chart.get("error"):
        raise DataError("Yahoo error: %s" % (chart["error"].get("description") or chart["error"]))
    res = (chart.get("result") or [None])[0]
    if not res or "timestamp" not in res:
        raise DataError("Yahoo returned no data")
    q = res["indicators"]["quote"][0]
    now = time.time() if now is None else now
    n = tf_seconds(tf)
    out: List[Candle] = []
    for i, ts in enumerate(res["timestamp"]):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c):
            continue
        if ts + n > now:
            continue                      # still forming: not a closed bar
        if tf != "D1" and ts % n:
            continue                      # Yahoo ends a series with a live-quote row off the bar grid, not a candle
        v = q.get("volume", [None] * len(res["timestamp"]))[i]
        out.append(Candle(int(ts), float(o), float(h), float(l), float(c), float(v or 0), None))
    return res.get("meta", {}), out


def fetch(symbol: str, tf: str, rng: str, opener: Optional[Callable[[str], bytes]] = None,
          retries: int = 3, pause: float = 1.0) -> Tuple[dict, List[Candle]]:
    last = None
    for attempt in range(retries):
        host = HOSTS[attempt % len(HOSTS)]
        url = build_url(symbol, tf, rng, host)
        try:
            if opener:
                raw = opener(url)
            else:
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=25) as r:
                    raw = r.read()
            return parse_chart(json.loads(raw.decode("utf-8")), tf)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last = exc
            time.sleep(pause * (attempt + 1))
    raise DataError("Yahoo fetch failed for %s %s: %s" % (symbol, tf, last))
