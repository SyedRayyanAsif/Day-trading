"""News blackout engine. Deterministic and fail closed.

CLEAR    no tracked release is inside its window and every required class has fresh calendar coverage.
BLOCKED  a release window overlaps the trade's life (entry to entry plus the hold horizon).
UNKNOWN  a required class has no fresh coverage over the needed span, or a required release has no published
         time. Treated exactly like BLOCKED: no trade.

A window is `before_min` minutes ahead of a release and `after_min` minutes after it, from config/news.json."""
from __future__ import annotations

import datetime as dt
from typing import List, NamedTuple, Optional, Tuple
from zoneinfo import ZoneInfo

from .config import NewsConfig
from .events import Event
from .store import NewsStore


class BlackoutState(NamedTuple):
    status: str                   # CLEAR | BLOCKED | UNKNOWN
    reasons: List[str]            # why it is not CLEAR
    active: List[Event]           # releases whose window overlaps the trade
    warnings: List[str]           # worth knowing, not blocking
    next_events: List[Event]      # what comes next, whatever its class

    @property
    def tradable(self) -> bool:
        return self.status == "CLEAR"


def _covered(spans: List[Tuple[int, int]], lo: int, hi: int) -> bool:
    """True when the union of the spans contains [lo, hi]."""
    for s, e in sorted(spans):
        if s <= lo:
            if e >= hi:
                return True
            lo = max(lo, e)
    return False


def check(store: NewsStore, cfg: NewsConfig, at_ts: int, now_ts: int, horizon_min: int = 0) -> BlackoutState:
    end_ts = at_ts + horizon_min * 60
    reasons: List[str] = []
    warnings: List[str] = []
    active: List[Event] = []
    for cls, rule in cfg.classes.items():
        before, after = rule.before_min * 60, rule.after_min * 60
        for e in store.events(at_ts - after, end_ts + before + 1, [cls]):
            if e.ts - before <= end_ts and e.ts + after >= at_ts:
                active.append(e)
        # coverage: the calendar must be believed complete over every moment whose events could matter
        lo, hi = at_ts - after, end_ts + before
        rows = store.coverage_with_age(cls)
        fresh = [(c.start_ts, c.end_ts) for c, fetched in rows if fetched >= now_ts - cfg.age_limit(c.source)]
        if not _covered(fresh, lo, hi):
            if not rows:
                why = "no calendar coverage for %s (%s)" % (cls, rule.title)
            elif not any(fetched >= now_ts - cfg.age_limit(c.source) for c, fetched in rows):
                c0, f0 = max(rows, key=lambda r: r[1])
                why = "calendar for %s is stale (%s %.0f h ago, limit %.0f h)" % (
                    cls, "checked" if c0.source == "manual" else "fetched", (now_ts - f0) / 3600.0, cfg.age_limit(c0.source) / 3600.0)
            else:
                why = "calendar for %s does not cover the whole window (%s to %s)" % (
                    cls, dt.datetime.fromtimestamp(lo, dt.timezone.utc).strftime("%Y-%m-%d %H:%M"),
                    dt.datetime.fromtimestamp(hi, dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
            (reasons if rule.required else warnings).append(why + (" [required]" if rule.required else " [optional]"))
        # releases that have a date but no published time: their window cannot be placed
        for e in store.untimed([cls]):
            zone = ZoneInfo(e.tz)
            d0 = dt.datetime.fromtimestamp(at_ts, dt.timezone.utc).astimezone(zone).date().isoformat()
            d1 = dt.datetime.fromtimestamp(end_ts, dt.timezone.utc).astimezone(zone).date().isoformat()
            if d0 <= e.day <= d1:
                msg = "%s on %s has no published time (%s)" % (cls, e.day, e.title[:50])
                (reasons if rule.required else warnings).append(msg + (" [required]" if rule.required else " [optional]"))
    active.sort(key=lambda e: e.ts)
    for e in active:
        rule = cfg.classes[e.cls]
        when = dt.datetime.fromtimestamp(e.ts, dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        reasons.insert(0, "%s at %s inside its window (%d min before, %d min after): %s" % (
            e.cls, when, rule.before_min, rule.after_min, e.title[:70]))
    status = "BLOCKED" if active else ("UNKNOWN" if reasons else "CLEAR")
    return BlackoutState(status, reasons, active, warnings, store.events(at_ts + 1, None)[:5])
