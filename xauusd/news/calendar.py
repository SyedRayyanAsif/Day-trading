"""Refresh the stored calendar from the primary sources. Each source is replaced only when it was fetched and parsed
completely, so a failing source keeps its older data (which then ages out of the freshness check) and never wipes
what was known."""
from __future__ import annotations

import datetime as dt
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence

from ..errors import ConfigError, DataError
from . import bea, fed, manual
from .config import NewsConfig
from .events import Parsed, parse_clock
from .net import Fetcher
from .store import NewsStore

ALL_SOURCES = ("fed", "bea", "manual")


class Report(NamedTuple):
    source: str
    ok: bool
    events: int
    lines: List[str]


def _describe(parsed: Parsed) -> List[str]:
    out = []
    if parsed.ignored:
        out.append("not tracked: " + ", ".join("%s %d" % (k, v) for k, v in sorted(parsed.ignored.items())))
    for what, why in parsed.rejected[:8]:
        out.append("REJECTED %s: %s" % (what, why))
    if len(parsed.rejected) > 8:
        out.append("... and %d more rejected" % (len(parsed.rejected) - 8))
    return out


def refresh_fed(store: NewsStore, fetcher: Fetcher, cfg: NewsConfig, now: int) -> Report:
    tz, tzs = cfg.tz("fed")
    j = fed.parse_calendar_json(fetcher.get(fed.CAL_URL), tz, tzs, now, int(cfg.value("speech_coverage_days")))
    hm = parse_clock(cfg.value("fomc_decision_time"))
    if hm is None:
        raise ConfigError("fomc_decision_time must be a clock time like '2:00 p.m.'")
    known = {e.day for e in j.events if e.cls == "FOMC" and e.title == "FOMC Meeting"}
    since = dt.datetime.fromtimestamp(now, dt.timezone.utc).date() - dt.timedelta(days=7)
    page = fetcher.get(fed.FOMC_URL).decode("utf-8", errors="replace")
    pg = fed.parse_fomc_page(page, tz, tzs, hm, known, since)
    events, coverage = j.events + pg.events, j.coverage + pg.coverage
    store.replace_source("fed", events, coverage, now)
    lines = ["%d from the calendar JSON, %d more FOMC meetings from the FOMC page" % (len(j.events), len(pg.events))]
    return Report("fed", True, len(events), lines + _describe(j) + _describe(pg))


def refresh_bea(store: NewsStore, fetcher: Fetcher, cfg: NewsConfig, now: int) -> Report:
    tz, tzs = cfg.tz("bea")
    events, coverage, lines, errors = [], [], [], []
    for url in (bea.FULL_URL, bea.NEXT_URL):
        try:
            p = bea.parse_schedule(fetcher.get(url).decode("utf-8", errors="replace"), tz, tzs, url)
        except DataError as exc:
            errors.append("%s: %s" % (url, exc))
            continue
        events += p.events
        coverage += p.coverage
        lines.append("%s: %d GDP/PCE releases" % (url.rsplit("/", 1)[-1], len(p.events)) + ("" if not p.rejected else ", %d rejected" % len(p.rejected)))
        lines += _describe(p)
    if not events and errors:
        raise DataError("; ".join(errors))
    store.replace_source("bea", events, coverage, now)
    return Report("bea", not errors, len(events), lines + ["PARTIAL: " + e for e in errors])


def refresh_manual(store: NewsStore, path: str, now: int) -> Report:
    m = manual.load_manual(path, now)
    store.replace_source("manual", m.parsed.events, m.parsed.coverage, now)
    for v in m.values:
        store.set_values(v["cls"], v["day"], v["forecast"], v["previous"], v["actual"], v["note"], now)
    return Report("manual", True, len(m.parsed.events),
                  ["%d events, %d coverage spans, %d figure rows from %s" % (len(m.parsed.events), len(m.parsed.coverage), len(m.values), path)])


def refresh(store: NewsStore, fetcher: Fetcher, cfg: NewsConfig, sources: Sequence[str], manual_path: str, now: int) -> List[Report]:
    reports: List[Report] = []
    for s in sources:
        try:
            if s == "fed":
                reports.append(refresh_fed(store, fetcher, cfg, now))
            elif s == "bea":
                reports.append(refresh_bea(store, fetcher, cfg, now))
            elif s == "manual":
                reports.append(refresh_manual(store, manual_path, now))
            else:
                raise ConfigError("unknown calendar source %r, expected one of %s" % (s, ", ".join(ALL_SOURCES)))
        except (DataError, ConfigError) as exc:
            reports.append(Report(s, False, 0, ["FAILED, previous data kept: %s" % exc]))
    return reports
