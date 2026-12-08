"""Hand entered calendar (config/calendar_manual.json) for releases no reachable primary source could supply.
Strict on purpose: an unknown key, a missing zone or an event outside a declared coverage span is an error, not a
guess."""
from __future__ import annotations

import datetime as dt
import json
import re
from typing import Dict, List, NamedTuple, Optional

from ..errors import ConfigError, DataError
from .events import CLASSES, Coverage, Event, Parsed, day_bounds, local_to_utc

SOURCE = "manual"
_AT = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$")


class Manual(NamedTuple):
    parsed: Parsed
    values: List[Dict]


def _only(obj: dict, allowed: set, what: str):
    extra = set(obj) - allowed - {"_note"}
    if extra:
        raise ConfigError("%s has unknown key(s) %s (allowed: %s)" % (what, sorted(extra), sorted(allowed)))


STATUSES = ("stated", "inferred")


def _status(obj: dict, what: str) -> str:
    s = obj.get("status", "stated")
    if s not in STATUSES:
        raise ConfigError("%s: status must be one of %s, got %r" % (what, STATUSES, s))
    return s


def load_manual(path: str, now: Optional[int] = None) -> Manual:
    """`now` (epoch seconds) lets the loader refuse a verification date in the future."""
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ConfigError("cannot read %s: %s" % (path, exc))
    _only(doc, {"coverage", "events", "values"}, "calendar_manual.json")
    coverage: List[Coverage] = []
    spans: Dict[str, List[tuple]] = {}
    for i, c in enumerate(doc.get("coverage", [])):
        what = "coverage[%d]" % i
        _only(c, {"classes", "from", "to", "tz", "source", "verified_on", "status"}, what)
        try:
            classes, first, last = c["classes"], dt.date.fromisoformat(c["from"]), dt.date.fromisoformat(c["to"])
            tz, src, checked = c["tz"], c["source"], dt.date.fromisoformat(c["verified_on"])
        except (KeyError, ValueError, TypeError) as exc:
            raise ConfigError("%s needs classes, from, to (YYYY-MM-DD), tz, source and verified_on (the day you last checked "
                              "the dates, YYYY-MM-DD): %s" % (what, exc))
        cstatus = _status(c, what)
        if now is not None and checked > dt.datetime.fromtimestamp(now, dt.timezone.utc).date():
            raise ConfigError("%s: verified_on %s is in the future" % (what, checked))
        verified_ts = int(dt.datetime(checked.year, checked.month, checked.day, tzinfo=dt.timezone.utc).timestamp())
        bad = [x for x in classes if x not in CLASSES]
        if bad or not classes or last < first or not str(src).strip():
            raise ConfigError("%s is invalid (unknown classes %s, empty list, to before from, or empty source)" % (what, bad))
        s, e = day_bounds(first, last, tz)
        for cls in classes:
            coverage.append(Coverage(SOURCE, cls, s, e, cstatus, "hand entered, checked %s: %s" % (checked, src), verified_ts))
            spans.setdefault(cls, []).append((s, e))
    events: List[Event] = []
    for i, ev in enumerate(doc.get("events", [])):
        what = "events[%d]" % i
        _only(ev, {"class", "at", "tz", "title", "url", "status"}, what)
        try:
            cls, at, tz, title = ev["class"], ev["at"], ev["tz"], ev["title"]
        except KeyError as exc:
            raise ConfigError("%s needs class, at, tz and title: missing %s" % (what, exc))
        m = _AT.match(str(at))
        if cls not in CLASSES or not m:
            raise ConfigError("%s: unknown class %r or 'at' not like 2027-01-08T08:30" % (what, cls))
        try:
            day = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            ts = local_to_utc(day, (int(m.group(4)), int(m.group(5))), tz)
        except (ValueError, DataError) as exc:
            raise ConfigError("%s: %s" % (what, exc))
        if not any(s <= ts < e for s, e in spans.get(cls, [])):
            raise ConfigError("%s (%s %s) lies outside every coverage span declared for %s" % (what, cls, at, cls))
        events.append(Event(ts, day.isoformat(), cls, title, SOURCE, tz, "stated", _status(ev, what), ev.get("url", ""),
                            "hand entered"))
    values = []
    for i, v in enumerate(doc.get("values", [])):
        what = "values[%d]" % i
        _only(v, {"class", "day", "forecast", "previous", "actual", "note"}, what)
        try:
            cls, day = v["class"], dt.date.fromisoformat(v["day"]).isoformat()
        except (KeyError, ValueError) as exc:
            raise ConfigError("%s needs class and day (YYYY-MM-DD): %s" % (what, exc))
        nums = {k: v.get(k) for k in ("forecast", "previous", "actual")}
        if cls not in CLASSES or any(x is not None and not isinstance(x, (int, float)) for x in nums.values()):
            raise ConfigError("%s: unknown class or a non numeric figure" % what)
        values.append(dict(cls=cls, day=day, note=v.get("note", ""), **nums))
    return Manual(Parsed(events, coverage, [], {}), values)
