"""BEA release schedule pages. The 'Full Schedule' page is the current year and the 'YYYY Schedule' page is the next
year. Dates on the pages carry no year, so the year comes from the page's tabs and is refused if they disagree."""
from __future__ import annotations

import datetime as dt
import html
import re
from typing import Dict, List, Tuple

from ..errors import DataError
from .events import Coverage, Event, Parsed, day_bounds, local_to_utc, parse_clock

SOURCE = "bea"
FULL_URL = "https://www.bea.gov/news/schedule/full"
NEXT_URL = "https://www.bea.gov/news/schedule/next-year"
MONTHS = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                      "September", "October", "November", "December"], 1)}
_ROW = re.compile(r'<div class="release-date">(.*?)</div>\s*<small[^>]*>(.*?)</small>.*?'
                  r'<td class="release-title[^"]*"[^>]*>(.*?)</td>', re.S)


def _text(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", s))).strip()


def page_year(page: str) -> int:
    """The year a schedule page is for, from its tabs. 'Full Schedule' is the year between the '(Y-1) Schedule'
    and '(Y+1) Schedule' tabs, and those two must agree."""
    i = page.find("Primary tabs")
    tabs = re.findall(r'<li([^>]*)>\s*<a href="[^"]*"([^>]*)>(.*?)</a>', page[i:i + 3000] if i >= 0 else "", re.S)
    labels = [(("active" in li or "active" in a), _text(t)) for li, a, t in tabs]
    years = sorted({int(m.group(1)) for _, t in labels for m in [re.match(r"(20\d\d) Schedule$", t)] if m})
    active = [t for on, t in labels if on]
    if len(active) != 1:
        raise DataError("BEA page: cannot tell which tab is active, its layout may have changed")
    m = re.match(r"(20\d\d) Schedule$", active[0])
    if m:
        return int(m.group(1))
    if active[0] == "Full Schedule" and len(years) == 2 and years[1] - years[0] == 2:
        return years[0] + 1
    raise DataError("BEA page: tab %r gives no unambiguous year (year tabs seen: %s)" % (active[0], years))


def classify(title: str):
    if re.match(r"Personal Income and Outlays", title):
        return "PCE"
    if re.match(r"(GDP \(|Gross Domestic Product, )", title):
        return "GDP"
    return None


def parse_schedule(page: str, tz: str, tz_status: str, url: str) -> Parsed:
    year = page_year(page)
    rows = _ROW.findall(page)
    if not rows:
        raise DataError("BEA page holds no release rows, its layout may have changed")
    events: List[Event] = []
    rejected: List[Tuple[str, str]] = []
    ignored: Dict[str, int] = {}
    for d, t, title in rows:
        title, label = _text(title), "%s %s %s" % (_text(d), _text(t), _text(title)[:50])
        cls = classify(title)
        if cls is None:
            ignored["other BEA releases"] = ignored.get("other BEA releases", 0) + 1
            continue
        m = re.match(r"([A-Za-z]+) (\d{1,2})$", _text(d))
        if not m or m.group(1) not in MONTHS:
            rejected.append((label, "cannot read the date"))
            continue
        try:
            day = dt.date(year, MONTHS[m.group(1)], int(m.group(2)))
            hm = parse_clock(_text(t))
            ts = local_to_utc(day, hm, tz) if hm else None
        except (ValueError, DataError) as exc:
            rejected.append((label, str(exc)))
            continue
        events.append(Event(ts, day.isoformat(), cls, title, SOURCE, tz, tz_status, "stated", url,
                            "" if ts is not None else "no time published"))
    start, end = day_bounds(dt.date(year, 1, 1), dt.date(year, 12, 31), tz)
    cov = [Coverage(SOURCE, c, start, end, "inferred", "BEA schedule page for %d" % year) for c in ("PCE", "GDP")]
    return Parsed(events, cov, rejected, ignored)
