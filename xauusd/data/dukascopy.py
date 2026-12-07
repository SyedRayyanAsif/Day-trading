"""Dukascopy historical datafeed adapter. Public bi5 files, spot XAUUSD, free, unofficial for this use.

What it stores: closed M1 BID candles. The spread of a bar is the ASK close minus the BID close of the same
minute, in price units. Higher timeframes are resampled from M1 by this repository, never downloaded, so every
timeframe agrees with the M1 data and the anchors are explicit.

What it is not: the FundedGrowX feed. Dukascopy and the firm quote different prices and spreads, so any result
built on this data is approximate and must add the firm's own spread and slippage before it is believed.

File format, checked against a real file (1440 records for 2026-12-04, no bar broke the high/low bracket):
  one file per UTC day and side, LZMA compressed, 24 byte big endian records  >IIIIIf
  seconds since 00:00 UTC, open, close, low, high (integers, price = int / 1000), volume (float)
  the month in the URL is zero based (December is 11)
  closed minutes are padded with flat zero volume bars at the last price: those are dropped here, they are not data
The volume field is quoted liquidity on Dukascopy's feed, not traded volume, so candles carry volume 0.0 and the
volume indicators stay off for this source.
"""
from __future__ import annotations

import datetime as dt
import http.client
import lzma
import os
import struct
import time
import urllib.error
import urllib.request
from typing import Callable, Dict, Iterator, List, NamedTuple, Optional, Sequence, Tuple

from ..errors import DataError
from .timeframes import TF_SECONDS, Candle, closed_only, resample

SOURCE = "dukascopy"
BASE = "https://datafeed.dukascopy.com/datafeed"
# A descriptive agent string makes the server reset the connection, a plain browser style one is accepted.
USER_AGENT = "Mozilla/5.0"
PRICE_SCALE = {"XAUUSD": 1000}            # integer price units per 1.00 of price
RECORD = struct.Struct(">IIIIIf")
DAY_SECONDS = 86400
TRANSIENT_STATUS = (429, 500, 502, 503, 504)
MAX_RETRY_AFTER = 120.0


class Decoded(NamedTuple):
    candles: List[Candle]
    padded: int                           # flat zero volume filler bars that were dropped


class DayResult(NamedTuple):
    day: dt.date
    candles: List[Candle]                 # closed M1 BID bars, spread filled when ASK was fetched
    padded: int
    has_file: bool                        # False when the server has no file for that day (weekend, not yet published)
    from_cache: bool                      # True when no network request was needed


def day_url(symbol: str, day: dt.date, side: str) -> str:
    if side not in ("BID", "ASK"):
        raise ValueError("side must be BID or ASK, got %r" % side)
    return "%s/%s/%04d/%02d/%02d/%s_candles_min_1.bi5" % (BASE, symbol, day.year, day.month - 1, day.day, side)


def decode_candles(raw: bytes, day: dt.date, scale: int) -> Decoded:
    """Decode one day file. Anything that does not look exactly like a bi5 candle file raises DataError,
    so a wrong field order, a wrong scale or a corrupt download can never reach the store."""
    if not raw:
        return Decoded([], 0)
    try:
        data = lzma.decompress(raw)
    except (lzma.LZMAError, EOFError) as exc:
        raise DataError("%s: not a bi5 candle file (%s)" % (day, exc))
    if len(data) % RECORD.size:
        raise DataError("%s: %d bytes is not a whole number of %d byte records" % (day, len(data), RECORD.size))
    base = int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp())
    out: List[Candle] = []
    padded = 0
    prev = -1
    for i in range(len(data) // RECORD.size):
        off, o, c, l, h, vol = RECORD.unpack_from(data, i * RECORD.size)
        if off % 60 or off >= DAY_SECONDS or off <= prev:
            raise DataError("%s: record %d has a bad time offset %d" % (day, i, off))
        prev = off
        o, c, l, h = o / scale, c / scale, l / scale, h / scale
        if not (0 < l <= min(o, c) and max(o, c) <= h):
            raise DataError("%s: record %d breaks the high/low bracket (o %s c %s l %s h %s)" % (day, i, o, c, l, h))
        if vol == 0 and o == h == l == c:
            padded += 1
            continue
        out.append(Candle(base + off, o, h, l, c, 0.0, None))
    return Decoded(out, padded)


def with_spread(bid: Sequence[Candle], ask: Sequence[Candle]) -> List[Candle]:
    """BID bars with spread = ASK close minus BID close of the same minute. A minute missing from the ASK file
    gets spread None, never a guess."""
    ask_close = {c.ts: c.close for c in ask}
    out = []
    for c in bid:
        a = ask_close.get(c.ts)
        out.append(c._replace(spread=None if a is None else round(a - c.close, 5)))
    return out


def http_get(url: str, timeout: float = 30.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _retry_after(exc: Exception) -> Optional[float]:
    headers = getattr(exc, "headers", None)
    value = headers.get("Retry-After") if headers is not None else None
    try:
        return min(float(value), MAX_RETRY_AFTER) if value else None
    except ValueError:
        return None


class Downloader:
    """Polite, resumable downloader. Waits `pause` seconds between network requests, backs off and retries on
    throttling (429, 503) and dropped connections, and keeps every completed past day in a raw cache so an
    aborted run resumes without asking the server again. The current UTC day is never cached."""

    def __init__(self, cache_dir: Optional[str] = None, opener: Optional[Callable[[str], bytes]] = None,
                 pause: float = 1.5, retries: int = 5, backoff: float = 3.0,
                 sleep: Optional[Callable[[float], None]] = None, now: Optional[Callable[[], float]] = None,
                 log: Optional[Callable[[str], None]] = None):
        self.log = log                        # told about every retry, so a throttled run is visible
        self.cache_dir = cache_dir
        self.opener = opener or http_get
        self.pause = pause
        self.retries = retries
        self.backoff = backoff
        self.sleep = sleep or time.sleep
        self.now = now or time.time
        self.network_calls = 0

    # ----- network -----
    def _download(self, url: str) -> Optional[bytes]:
        """Bytes of the file, or None when the server says there is no such file (404)."""
        if self.network_calls:
            self.sleep(self.pause)
        self.network_calls += 1
        last: object = None
        for attempt in range(self.retries):
            wait = self.backoff * (2 ** attempt)
            try:
                raw = self.opener(url)
                if raw[:1] == b"<":                      # an HTML error page, a bi5 file never starts with "<"
                    last = "HTML error page: %r" % raw[:60]
                else:
                    return raw
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    return None
                if exc.code not in TRANSIENT_STATUS:
                    raise DataError("Dukascopy refused %s with HTTP %d" % (url, exc.code))
                last = "HTTP %d" % exc.code
                wait = _retry_after(exc) or wait
            except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
                last = repr(exc)
            if attempt < self.retries - 1:
                if self.log:
                    self.log("  retry %d of %d for %s: %s, waiting %.0f s" % (
                        attempt + 1, self.retries - 1, url.split("datafeed/", 1)[-1], last, wait))
                self.sleep(wait)
        raise DataError("Dukascopy download failed after %d attempts for %s: %s" % (self.retries, url, last))

    # ----- cache -----
    def _path(self, symbol: str, day: dt.date, side: str) -> Optional[str]:
        if not self.cache_dir:
            return None
        return os.path.join(self.cache_dir, symbol, "%04d" % day.year, "%02d" % day.month, "%02d" % day.day,
                            "%s_candles_min_1.bi5" % side)      # real month number here, not the URL's zero based one

    def _today(self) -> dt.date:
        return dt.datetime.fromtimestamp(self.now(), dt.timezone.utc).date()

    def _load(self, symbol: str, day: dt.date, side: str) -> Tuple[Optional[bytes], bool]:
        """(raw bytes or None when the server has no file, came from the cache)."""
        p = self._path(symbol, day, side)
        if p and os.path.exists(p):
            with open(p, "rb") as fh:
                return fh.read(), True
        if p and os.path.exists(p + ".404"):
            return None, True
        return self._download(day_url(symbol, day, side)), False

    def _remember(self, symbol: str, day: dt.date, side: str, raw: Optional[bytes]) -> None:
        """Cache only after the file decoded cleanly, and never for the current day (still being written)."""
        p = self._path(symbol, day, side)
        if not p or day >= self._today():
            return
        os.makedirs(os.path.dirname(p), exist_ok=True)
        target, body = (p + ".404", b"") if raw is None else (p, raw)
        tmp = target + ".part"
        with open(tmp, "wb") as fh:
            fh.write(body)
        os.replace(tmp, target)

    # ----- days -----
    def day(self, symbol: str, day: dt.date, with_ask: bool = True) -> DayResult:
        scale = PRICE_SCALE.get(symbol)
        if not scale:
            raise DataError("no known price scale for %s (known: %s)" % (symbol, ", ".join(PRICE_SCALE)))
        bid_raw, bid_cached = self._load(symbol, day, "BID")
        if bid_raw is None:
            self._remember(symbol, day, "BID", None)
            return DayResult(day, [], 0, False, bid_cached)
        bid = decode_candles(bid_raw, day, scale)
        self._remember(symbol, day, "BID", bid_raw)
        candles, from_cache = bid.candles, bid_cached
        if with_ask:
            ask_raw, ask_cached = self._load(symbol, day, "ASK")
            if ask_raw is None:
                raise DataError("%s has a BID file but no ASK file; try again later or use --no-ask" % day)
            ask = decode_candles(ask_raw, day, scale)
            self._remember(symbol, day, "ASK", ask_raw)
            candles = with_spread(bid.candles, ask.candles)
            from_cache = from_cache and ask_cached
        candles = closed_only(candles, "M1", int(self.now()))
        return DayResult(day, candles, bid.padded, True, from_cache)

    def range(self, symbol: str, start: dt.date, end: dt.date, with_ask: bool = True) -> Iterator[DayResult]:
        d = start
        while d <= end:
            yield self.day(symbol, d, with_ask)
            d += dt.timedelta(days=1)


def build_timeframes(m1: Sequence[Candle], tfs: Sequence[str], start_ts: int, end_ts: int, as_of: int,
                     anchor_offset_s: int = 0) -> Dict[str, List[Candle]]:
    """Resample whole UTC days of M1 into higher timeframes. Only H4 and D1 take the anchor offset, because it
    is the only place a terminal's bars can start somewhere other than the UTC grid. A bar that is not fully
    inside [start_ts, end_ts) is skipped, so a fetch edge never stores a half built bar."""
    out: Dict[str, List[Candle]] = {}
    for tf in tfs:
        if tf not in TF_SECONDS or tf == "M1":
            raise DataError("cannot build %s from M1" % tf)
        n = TF_SECONDS[tf]
        bars = resample(m1, "M1", tf, anchor_offset_s if tf in ("H4", "D1") else 0, as_of=as_of)
        out[tf] = [c for c in bars if c.ts >= start_ts and c.ts + n <= end_ts]
    return out
