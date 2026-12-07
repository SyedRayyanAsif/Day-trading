"""Federal Reserve calendar: the Board's calendar JSON (meetings, minutes, press conferences, speeches, testimony,
Beige Book) and the FOMC meetings page, which lists meeting dates a year or more ahead.

The JSON covers only the months it lists, and gives clock times without a zone, so the zone is configured and
marked inferred. The FOMC page gives dates but no times, so the decision time is inferred from the JSON entries."""
from __future__ import annotations

import datetime as dt
import html
import json
import re
from typing import Dict, List, Optional, Tuple

from ..errors import DataError
from .events import Coverage, Event, Parsed, day_bounds, local_to_utc, parse_clock

SOURCE = "fed"
CAL_URL = "https://www.federalreserve.gov/json/calendar.json"
FOMC_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
MONTHS = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                      "September", "October", "November", "December"], 1)}


def classify(kind: Optional[str], title: str) -> Optional[str]:
    """Event class, "IGNORE" for entries that are deliberately not tracked, None for a tracked kind whose title
    this code does not recognise (reported, never guessed)."""
    t = title.strip().lower()
    if kind == "FOMC":
        if t in ("fomc meeting", "fomc press conference"):
            return "FOMC"
        if t == "fomc minutes":
            return "FOMC_MINUTES"
        return None
    if kind in ("Speeches", "Testimony", "Conferences"):
        return "FED_SPEECH"
    if kind == "Beige":
        return "BEIGE_BOOK"
    return "IGNORE"


def parse_calendar_json(raw: bytes, tz: str, tz_status: str, fetched_at: int, speech_days: int) -> Parsed:
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
        entries = doc["events"]
    except (ValueError, KeyError, TypeError) as exc:
        raise DataError("Fed calendar JSON has an unexpected shape: %s" % exc)
    if not isinstance(entries, list) or not entries:
        raise DataError("Fed calendar JSON holds no events")
    events: List[Event] = []
    rejected: List[Tuple[str, str]] = []
    ignored: Dict[str, int] = {}
    months: List[str] = []
    for e in entries:
        if not e or not e.get("month"):
            ignored["no month, cannot be dated"] = ignored.get("no month, cannot be dated", 0) + 1
            continue
        months.append(e["month"])
        kind, title = e.get("type"), (e.get("title") or "").strip()
        cls = classify(kind, title)
        if cls == "IGNORE":
            ignored[str(kind)] = ignored.get(str(kind), 0) + 1
            continue
        label = "%s %s day %s %s" % (kind, e["month"], e.get("days"), title[:50])
        if cls is None:
            rejected.append((label, "tracked kind with an unrecognised title"))
            continue
        days = [d.strip() for d in str(e.get("days", "")).split(",")]
        if not days or not all(d.isdigit() for d in days):
            rejected.append((label, "cannot read the days: %r" % e.get("days")))
            continue
        try:
            y, m = e["month"].split("-")
            hm = parse_clock(e.get("time"))
            for d in days:
                day = dt.date(int(y), int(m), int(d))
                ts = local_to_utc(day, hm, tz) if hm else None
                events.append(Event(ts, day.isoformat(), cls, title, SOURCE, tz, tz_status, "stated",
                                    e.get("link") or CAL_URL, "" if ts is not None else "no time published"))
        except (ValueError, DataError) as exc:
            rejected.append((label, str(exc)))
            continue
    if not months:
        raise DataError("Fed calendar JSON has no dated entries")
    first, last = min(months), max(months)
    fy, fm = map(int, first.split("-"))
    ly, lm = map(int, last.split("-"))
    first_day = dt.date(fy, fm, 1)
    last_day = (dt.date(ly + (lm == 12), lm % 12 + 1, 1) - dt.timedelta(days=1))
    start, end = day_bounds(first_day, last_day, tz)
    note = "Fed calendar JSON lists months %s to %s" % (first, last)
    coverage = [Coverage(SOURCE, c, start, end, "inferred", note) for c in ("FOMC", "FOMC_MINUTES", "BEIGE_BOOK")]
    coverage.append(Coverage(SOURCE, "FED_SPEECH", start, min(end, fetched_at + speech_days * 86400), "inferred",
                             note + "; speeches are only listed a few days ahead"))
    return Parsed(events, coverage, rejected, ignored)


_DATE = re.compile(r"^(\d{1,2})(?:\s*-\s*(?:([A-Za-z]+)\s+)?(\d{1,2}))?$")


ABBR = {m[:3]: i for m, i in MONTHS.items()}


def parse_fomc_page(page: str, tz: str, tz_status: str, decision_clock: Tuple[int, int],
                    known_days: Optional[set] = None, since: Optional[dt.date] = None) -> Parsed:
    """FOMC meetings from the calendar page. The decision is on the last day of a meeting at the inferred clock
    time. Days already present from the JSON (with a stated time) are skipped so nothing is listed twice."""
    heads = list(re.finditer(r"<h4[^>]*>\s*<a[^>]*>\s*(\d{4}) FOMC Meetings\s*</a>\s*</h4>", page))
    if not heads:
        raise DataError("FOMC page has no 'YYYY FOMC Meetings' panels, its layout may have changed")
    events: List[Event] = []
    rejected: List[Tuple[str, str]] = []
    ignored: Dict[str, int] = {}
    known_days = known_days or set()
    years = []
    for i, h in enumerate(heads):
        year = int(h.group(1))
        years.append(year)
        seg = page[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(page)]
        for row in re.split(r'(?=<div class="(?:fomc-meeting--shaded )?row fomc-meeting)', seg)[1:]:
            mm = re.search(r'fomc-meeting__month[^>]*>(.*?)</div>', row, re.S)
            dd = re.search(r'fomc-meeting__date[^>]*>(.*?)</div>', row, re.S)
            if not mm or not dd:
                rejected.append(("%d meeting row" % year, "month or date cell missing"))
                continue
            month = re.sub(r"<[^>]+>", "", mm.group(1)).strip()
            text = html.unescape(re.sub(r"<[^>]+>", "", dd.group(1))).replace("*", "").strip()
            label = "%d %s %s" % (year, month, text)
            if "notation vote" in text.lower():
                ignored["notation votes"] = ignored.get("notation votes", 0) + 1
                continue
            m = _DATE.match(text)
            start_name, _, end_name = month.partition("/")
            end_month = MONTHS.get(end_name) or ABBR.get(end_name[:3]) if end_name else MONTHS.get(start_name)
            start_month = MONTHS.get(start_name) or ABBR.get(start_name[:3])
            if not m or not start_month or not end_month:
                rejected.append((label, "cannot read the month or date"))
                continue
            end_day = int(m.group(3) or m.group(1))
            try:
                day = dt.date(year + (1 if end_month < start_month else 0), end_month, end_day)
                if day.isoformat() in known_days or (since and day < since):
                    continue
                ts = local_to_utc(day, decision_clock, tz)
            except (ValueError, DataError) as exc:
                rejected.append((label, str(exc)))
                continue
            events.append(Event(ts, day.isoformat(), "FOMC", "FOMC Meeting", SOURCE, tz, tz_status, "inferred", FOMC_URL,
                                "decision day from the FOMC page; the 2:00 p.m. time is inferred; dates are tentative until confirmed at the preceding meeting"))
    start, end = day_bounds(dt.date(min(years), 1, 1), dt.date(max(years), 12, 31), tz)
    cov = [Coverage(SOURCE, "FOMC", start, end, "stated", "FOMC page lists the meetings of %d to %d" % (min(years), max(years)))]
    return Parsed(events, cov, rejected, ignored)
