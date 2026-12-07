"""Twelve Data adapter for spot XAU/USD. Free plan, unofficial for this use, and not the FundedGrowX feed.

What it stores: closed M1 candles of the provider's own XAU/USD price (a mid price, see docs/DATA_TWELVEDATA.md),
labelled with the bar open in UTC. Coarser timeframes are built from the stored bars by this repository, only from
complete buckets.

What was measured on real data, not assumed (details and numbers in docs/DATA_TWELVEDATA.md):
  * with timezone=UTC the labels are UTC and the native 15 minute bars equal bars built from its 1 minute bars
  * start_date and end_date are both inclusive, and a window with more than 5000 bars returns the NEWEST 5000,
    whatever the order parameter says, so every request here asks for a window of at most 5000 bars
  * the feed quotes through weekends and the daily break, and its minute labels sit one minute later than the
    same minutes in Dukascopy's files

The API key is read from the environment, never from a file or a command line, and is removed from every message.
"""
from __future__ import annotations

import datetime as dt
import http.client
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from ..errors import DataError
from .timeframes import Candle, tf_seconds

SOURCE = "twelvedata"
BASE = "https://api.twelvedata.com/time_series"
KEY_ENV = "TWELVEDATA_API_KEY"
PROVIDER_SYMBOL = {"XAUUSD": "XAU/USD"}
INTERVAL = {"M1": "1min", "M5": "5min", "M15": "15min", "H1": "1h"}
PAGE = 5000
UTC = dt.timezone.utc
FMT = "%Y-%m-%d %H:%M:%S"
TRANSIENT = (500, 502, 503, 504)
RATE_WAIT = 61.0                       # the plan limit is per minute, so wait out the minute


def fmt(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, UTC).strftime(FMT)


class Parsed(NamedTuple):
    candles: List[Candle]              # closed bars inside the window, oldest first
    raw_rows: int                      # rows the provider returned
    earliest: Optional[int]            # oldest label among all rows returned
    dropped: Dict[str, int]            # what was not kept and why


def _error_text(doc: dict) -> str:
    return "Twelve Data error %s: %s" % (doc.get("code"), doc.get("message"))


def _no_data(doc: dict) -> bool:
    return doc.get("status") == "error" and str(doc.get("code")) == "400" and "no data" in str(doc.get("message", "")).lower()


def parse_values(doc: dict, tf: str, now: int, lo: Optional[int] = None, hi: Optional[int] = None) -> Parsed:
    """Closed candles from a time_series reply. Refused outright: an error reply, a row whose label does not
    parse, a label off the timeframe grid, a label in the future (a time zone mix up), two rows for one minute
    that disagree. Dropped and counted: rows with a missing or non positive price, rows that break the high/low
    bracket, the bar still forming, rows outside the window asked for."""
    if _no_data(doc):
        return Parsed([], 0, None, {})
    if doc.get("status") == "error":
        raise DataError(_error_text(doc))
    values = doc.get("values")
    if not isinstance(values, list):
        raise DataError("Twelve Data reply has no values list")
    n = tf_seconds(tf)
    dropped: Dict[str, int] = {}

    def drop(why: str) -> None:
        dropped[why] = dropped.get(why, 0) + 1

    seen: Dict[int, Tuple[float, float, float, float]] = {}
    earliest: Optional[int] = None
    for row in values:
        try:
            label = row["datetime"]
            d = dt.datetime.strptime(label, FMT if len(label) > 10 else "%Y-%m-%d").replace(tzinfo=UTC)
        except (KeyError, TypeError, ValueError):
            raise DataError("unreadable bar time in a Twelve Data row: %r" % (row,))
        ts = int(d.timestamp())
        earliest = ts if earliest is None else min(earliest, ts)
        if ts % n:
            raise DataError("bar %s is not on the %s grid, so the time labelling is not what this adapter was checked against" % (label, tf))
        if ts > now:
            raise DataError("bar %s is in the future, so the time zone is not UTC" % label)
        try:
            ohlc = tuple(float(row[k]) for k in ("open", "high", "low", "close"))
        except (KeyError, TypeError, ValueError):
            drop("missing or unreadable price")
            continue
        o, h, l, c = ohlc
        if not all(math.isfinite(x) and x > 0 for x in ohlc):
            drop("non positive price")
            continue
        if h < max(o, c) or l > min(o, c):
            drop("broke the high/low bracket")
            continue
        if ts in seen:
            if seen[ts] != ohlc:
                raise DataError("two different rows for %s" % label)
            drop("identical duplicate")
            continue
        if ts + n > now:
            drop("still forming")
            continue
        if (lo is not None and ts < lo) or (hi is not None and ts > hi):
            drop("outside the window asked for")
            continue
        seen[ts] = ohlc
    candles = [Candle(ts, *ohlc, 0.0, None) for ts, ohlc in sorted(seen.items())]
    return Parsed(candles, len(values), earliest, dropped)


def http_get(url: str, timeout: float = 60.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


class Client:
    def __init__(self, key: str, opener: Optional[Callable[[str], bytes]] = None, pause: float = 8.0, retries: int = 4,
                 backoff: float = 15.0, sleep: Optional[Callable[[float], None]] = None,
                 log: Optional[Callable[[str], None]] = None):
        if not key or not key.strip():
            raise DataError("no Twelve Data key: set the environment variable %s (never put the key in a file or a command)" % KEY_ENV)
        self.key = key.strip()
        self.opener = opener or http_get
        self.pause, self.retries, self.backoff = pause, retries, backoff
        self.sleep = sleep or time.sleep
        self.log = log
        self.calls = 0

    def _clean(self, text: object) -> str:
        return str(text).replace(self.key, "***")

    def _say(self, msg: str) -> None:
        if self.log:
            self.log(self._clean(msg))

    def get(self, params: Dict[str, object]) -> dict:
        """One time_series request with pacing and retries. The key never appears in a message."""
        url = BASE + "?" + urllib.parse.urlencode(dict(params, apikey=self.key), safe="/")
        last = ""
        for attempt in range(self.retries):
            if self.calls:
                self.sleep(self.pause)
            self.calls += 1
            wait = None
            try:
                doc = json.loads(self.opener(url))
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403):
                    raise DataError("Twelve Data refused the request (HTTP %d): check the key and that the plan includes this data. "
                                    "Not retrying." % exc.code)
                if exc.code == 429:
                    last, wait = "HTTP 429 (rate limit)", RATE_WAIT
                elif exc.code in TRANSIENT:
                    last, wait = "HTTP %d" % exc.code, self.backoff * (2 ** attempt)
                else:
                    raise DataError("Twelve Data answered HTTP %d" % exc.code)
            except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as exc:
                last, wait = self._clean(repr(exc)), self.backoff * (2 ** attempt)
            else:
                if not isinstance(doc, dict):
                    raise DataError("Twelve Data reply is not a JSON object")
                if doc.get("status") == "error" and not _no_data(doc):
                    code, msg = str(doc.get("code")), str(doc.get("message", ""))
                    if code == "429":
                        if "day" in msg.lower():
                            raise DataError("daily credit limit reached, stopping: " + self._clean(msg))
                        last, wait = "rate limit: " + msg[:80], RATE_WAIT
                    elif code in [str(x) for x in TRANSIENT]:
                        last, wait = "error %s" % code, self.backoff * (2 ** attempt)
                    else:
                        raise DataError(self._clean(_error_text(doc)))
                else:
                    return doc
            if attempt < self.retries - 1:
                self._say("  retry %d of %d: %s, waiting %.0f s" % (attempt + 1, self.retries - 1, last, wait))
                self.sleep(wait)
        raise DataError("Twelve Data failed after %d attempts: %s" % (self.retries, last))

    def pages(self, store_symbol: str, tf: str, start_ts: int, end_ts: int, now: int, newest_first: bool = False):
        """Yield (bars, drop counts) one request at a time for the labels in [start_ts, end_ts] (inclusive), so the
        caller can store each page the moment it arrives. Every request asks for a window of at most 5000 bars,
        which the provider always answers in full, so no page is ever cut short. Oldest window first by default,
        newest window first for a span that ends right before data already held, which keeps what is stored
        contiguous if a run stops half way."""
        if store_symbol not in PROVIDER_SYMBOL or tf not in INTERVAL:
            raise DataError("unsupported symbol or timeframe: %s %s" % (store_symbol, tf))
        n = tf_seconds(tf)
        end_ts = min(end_ts, (now // n) * n - n)           # the newest bar that can have closed
        windows: List[Tuple[int, int]] = []
        if newest_first:
            hi = end_ts
            while hi >= start_ts:
                lo = max(start_ts, hi - (PAGE - 1) * n)
                windows.append((lo, hi))
                hi = lo - n
        else:
            lo = start_ts
            while lo <= end_ts:
                hi = min(end_ts, lo + (PAGE - 1) * n)
                windows.append((lo, hi))
                lo = hi + n
        for lo, hi in windows:
            doc = self.get({"symbol": PROVIDER_SYMBOL[store_symbol], "interval": INTERVAL[tf], "start_date": fmt(lo),
                            "end_date": fmt(hi), "outputsize": PAGE, "timezone": "UTC", "format": "JSON", "order": "ASC"})
            p = parse_values(doc, tf, now, lo, hi)
            yield p.candles, p.dropped

    def series(self, store_symbol: str, tf: str, start_ts: int, end_ts: int, now: int) -> Tuple[List[Candle], Dict[str, int]]:
        """All the bars of `pages`, oldest first, with the drop counts added up."""
        got: Dict[int, Candle] = {}
        dropped: Dict[str, int] = {}
        for candles, drop in self.pages(store_symbol, tf, start_ts, end_ts, now):
            got.update((c.ts, c) for c in candles)
            for why, k in drop.items():
                dropped[why] = dropped.get(why, 0) + k
        return [got[t] for t in sorted(got)], dropped


def missing_spans(first: Optional[int], last: Optional[int], start_ts: int, end_ts: int, n: int) -> List[Tuple[int, int]]:
    """Label spans still to fetch, given what is already stored (first and last stored label, None when empty).
    Holes inside the stored range are not detected here, `validate` reports them."""
    if first is None or last is None:
        return [(start_ts, end_ts)] if start_ts <= end_ts else []
    spans = []
    if start_ts < first:
        spans.append((start_ts, min(first - n, end_ts)))
    if end_ts > last:
        spans.append((max(last + n, start_ts), end_ts))
    return [s for s in spans if s[0] <= s[1]]
