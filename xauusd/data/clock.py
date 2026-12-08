"""Gold market clock.

ASSUMPTION, NOT VERIFIED AGAINST FUNDEDGROWX: spot gold week opens Sunday 17:00 New York time, closes
Friday 17:00 New York time, with a one hour break 17:00 to 18:00 Monday to Thursday. New York local time
is used so daylight saving is handled correctly. Holidays are a user file (empty by default, nothing is
invented). Confirm real hours with the firm before relying on this for anything except data checks.
"""
from __future__ import annotations

import datetime as dt
import json
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

UTC = dt.timezone.utc

DEFAULT_SESSIONS = {  # local city hours, [start, end), configurable
    "tokyo": ("Asia/Tokyo", 9, 18),
    "london": ("Europe/London", 8, 17),
    "new_york": ("America/New_York", 8, 17),
}


class MarketClock:
    def __init__(self, tz: str = "America/New_York", open_hour: int = 17, break_start: int = 17,
                 break_end: int = 18, holidays: Optional[List[str]] = None,
                 sessions: Optional[Dict[str, tuple]] = None, h4_anchor_utc_hours: Optional[float] = None,
                 d1_anchor_utc_hours: Optional[float] = None):
        self.tz = ZoneInfo(tz)
        self.open_hour = open_hour
        self.break_start = break_start
        self.break_end = break_end
        self.holidays = set(holidays or [])      # local dates "YYYY-MM-DD" when the market is closed
        self.sessions = sessions or DEFAULT_SESSIONS
        self.d1_anchor_utc_hours = d1_anchor_utc_hours   # same for daily bars: they open at this UTC hour
        self.h4_anchor_utc_hours = h4_anchor_utc_hours   # when set, 4 hour bars open at this UTC hour and every 4 hours after it, whatever the market hours

    @classmethod
    def from_file(cls, path: str) -> "MarketClock":
        with open(path) as fh:
            cfg = json.load(fh)
        cfg.pop("_note", None)
        if "sessions" in cfg:
            cfg["sessions"] = {k: tuple(v) for k, v in cfg["sessions"].items()}
        return cls(**cfg)

    def _local(self, ts: int) -> dt.datetime:
        return dt.datetime.fromtimestamp(ts, UTC).astimezone(self.tz)

    def is_open(self, ts: int) -> bool:
        t = self._local(ts)
        if t.date().isoformat() in self.holidays:
            return False
        wd, h = t.weekday(), t.hour          # Monday 0 ... Sunday 6
        if wd == 5:
            return False
        if wd == 6:
            return h >= self.open_hour
        if wd == 4 and h >= self.break_start:
            return False                      # Friday close
        if wd <= 3 and self.break_start <= h < self.break_end:
            return False                      # daily break
        return True

    def next_open(self, ts: int, limit_days: int = 10) -> Optional[int]:
        t = (ts // 60 + 1) * 60
        for _ in range(limit_days * 1440):
            if self.is_open(t):
                return t
            t += 60
        return None

    def active_sessions(self, ts: int) -> List[str]:
        out = []
        for name, (zone, start, end) in self.sessions.items():
            t = dt.datetime.fromtimestamp(ts, UTC).astimezone(ZoneInfo(zone))
            if t.weekday() < 5 and start <= t.hour < end:
                out.append(name)
        return out
