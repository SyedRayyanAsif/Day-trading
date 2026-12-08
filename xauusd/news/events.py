"""Event model for scheduled releases. All timestamps are UTC epoch seconds.

An event keeps the zone its source publishes clock times in, and how sure we are about it, so a time that was
inferred is never shown as if the source had stated it."""
from __future__ import annotations

import datetime as dt
import hashlib
import re
from typing import List, NamedTuple, Optional, Tuple
from zoneinfo import ZoneInfo

from ..errors import DataError

CLASSES = ("FOMC", "FOMC_MINUTES", "NFP", "CPI", "PPI", "PCE", "GDP", "RETAIL_SALES", "CLAIMS",
           "BEIGE_BOOK", "FED_SPEECH")
UTC = dt.timezone.utc


class Event(NamedTuple):
    ts: Optional[int]             # UTC epoch of the release, None when the source gives a date but no time
    day: str                      # local date YYYY-MM-DD in `tz`
    cls: str
    title: str
    source: str                   # fed | bea | manual
    tz: str                       # zone the source's clock times are in
    tz_status: str                # stated | inferred
    status: str                   # stated (source says so) | inferred (part of it is inferred) | unverified
    url: str = ""
    note: str = ""


def event_key(e: Event) -> str:
    return hashlib.sha1("|".join((e.source, e.cls, e.day, str(e.ts), e.title)).encode("utf-8")).hexdigest()[:16]


_TIME = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*([ap])\.?\s*m\.?\s*$", re.I)


def parse_clock(text: Optional[str]) -> Optional[Tuple[int, int]]:
    """'2:00 p.m.' or '8:30 AM' to (hour24, minute). Empty text is None (time not published). Anything else
    that is not a clock time raises, so a surprise format is seen and not silently dropped."""
    if text is None or not text.strip():
        return None
    m = _TIME.match(text)
    if not m:
        raise DataError("unreadable clock time %r" % text)
    h, mi, ap = int(m.group(1)), int(m.group(2)), m.group(3).lower()
    if not (1 <= h <= 12 and 0 <= mi < 60):
        raise DataError("clock time out of range %r" % text)
    return (h % 12) + (12 if ap == "p" else 0), mi


def local_to_utc(day: dt.date, hm: Tuple[int, int], tz: str) -> int:
    """UTC epoch of a local wall clock time. A time that does not exist or happens twice (daylight saving
    changeover) is refused instead of guessed."""
    try:
        zone = ZoneInfo(tz)
    except Exception:
        raise DataError("unknown time zone %r" % tz)
    naive = dt.datetime(day.year, day.month, day.day, hm[0], hm[1])
    a, b = naive.replace(tzinfo=zone, fold=0), naive.replace(tzinfo=zone, fold=1)
    if a.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != naive:
        raise DataError("%s %02d:%02d does not exist in %s (clocks jump over it)" % (day, hm[0], hm[1], tz))
    if a.utcoffset() != b.utcoffset():
        raise DataError("%s %02d:%02d happens twice in %s (clocks go back over it)" % (day, hm[0], hm[1], tz))
    return int(a.timestamp())


def day_bounds(first: dt.date, last: dt.date, tz: str) -> Tuple[int, int]:
    """UTC epoch of local midnight at the start of `first` and the end of `last` (exclusive)."""
    zone = ZoneInfo(tz)
    s = dt.datetime(first.year, first.month, first.day, tzinfo=zone)
    nxt = last + dt.timedelta(days=1)
    e = dt.datetime(nxt.year, nxt.month, nxt.day, tzinfo=zone)
    return int(s.timestamp()), int(e.timestamp())


class Coverage(NamedTuple):
    """A span of time over which a source's list of events for one class is believed complete."""
    source: str
    cls: str
    start_ts: int
    end_ts: int                   # exclusive
    status: str                   # stated | inferred
    note: str = ""
    verified_ts: Optional[int] = None     # when a human last checked the list (hand entered spans), None for fetched ones


class Parsed(NamedTuple):
    events: List[Event]
    coverage: List[Coverage]
    rejected: List[Tuple[str, str]]       # (what, why): rows that could not be used, always reported
    ignored: dict                         # count by kind, for entries that are deliberately not tracked
