"""SQLite store for scheduled events, the spans each source covers, hand entered figures and headlines already seen.
Kept in its own file so the candle store stays pure market data."""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Dict, Iterable, List, Optional, Sequence

from .events import Coverage, Event, event_key

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  key TEXT PRIMARY KEY, ts INTEGER, day TEXT NOT NULL, cls TEXT NOT NULL, title TEXT NOT NULL, source TEXT NOT NULL,
  tz TEXT NOT NULL, tz_status TEXT NOT NULL, status TEXT NOT NULL, url TEXT, note TEXT
);
CREATE INDEX IF NOT EXISTS events_ts ON events (ts);
CREATE TABLE IF NOT EXISTS coverage (
  source TEXT NOT NULL, cls TEXT NOT NULL, start_ts INTEGER NOT NULL, end_ts INTEGER NOT NULL, fetched_at INTEGER NOT NULL,
  status TEXT NOT NULL, note TEXT, PRIMARY KEY (source, cls, start_ts)
);
CREATE TABLE IF NOT EXISTS event_values (
  cls TEXT NOT NULL, day TEXT NOT NULL, forecast REAL, previous REAL, actual REAL, note TEXT, updated_at INTEGER,
  PRIMARY KEY (cls, day)
);
CREATE TABLE IF NOT EXISTS headlines (
  uid TEXT PRIMARY KEY, symbol TEXT, title TEXT, link TEXT, published INTEGER, first_seen INTEGER, tags TEXT
);
"""


class NewsStore:
    def __init__(self, path: str = ":memory:"):
        self.conn = sqlite3.connect(path)
        self.conn.executescript(SCHEMA)

    def close(self):
        self.conn.close()

    # ----- events and coverage -----
    def replace_source(self, source: str, events: Iterable[Event], coverage: Iterable[Coverage], fetched_at: int) -> None:
        """The whole picture from one source replaces what was stored for it, so a rescheduled or removed event
        does not linger."""
        rows = [(event_key(e), e.ts, e.day, e.cls, e.title, e.source, e.tz, e.tz_status, e.status, e.url, e.note)
                for e in events]
        cov = [(c.source, c.cls, c.start_ts, c.end_ts, fetched_at if c.verified_ts is None else c.verified_ts, c.status, c.note)
               for c in coverage]
        with self.conn:
            self.conn.execute("DELETE FROM events WHERE source=?", (source,))
            self.conn.execute("DELETE FROM coverage WHERE source=?", (source,))
            self.conn.executemany("INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
            self.conn.executemany("INSERT OR REPLACE INTO coverage VALUES (?,?,?,?,?,?,?)", cov)

    def merge_source(self, events: Iterable[Event], coverage: Iterable[Coverage], fetched_at: int) -> None:
        """Add events and coverage WITHOUT removing what a source already has (replace_source does remove). Used by the
        backtest to lay a hand entered history of past releases next to the live calendar."""
        rows = [(event_key(e), e.ts, e.day, e.cls, e.title, e.source, e.tz, e.tz_status, e.status, e.url, e.note) for e in events]
        cov = [(c.source, c.cls, c.start_ts, c.end_ts, fetched_at if c.verified_ts is None else c.verified_ts, c.status, c.note)
               for c in coverage]
        with self.conn:
            self.conn.executemany("INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
            self.conn.executemany("INSERT OR REPLACE INTO coverage VALUES (?,?,?,?,?,?,?)", cov)

    def events(self, start_ts: Optional[int] = None, end_ts: Optional[int] = None,
               classes: Optional[Sequence[str]] = None) -> List[Event]:
        """Events with a known time and start_ts <= ts < end_ts, oldest first."""
        q = "SELECT ts,day,cls,title,source,tz,tz_status,status,url,note FROM events WHERE ts IS NOT NULL"
        args: list = []
        if start_ts is not None:
            q += " AND ts>=?"
            args.append(start_ts)
        if end_ts is not None:
            q += " AND ts<?"
            args.append(end_ts)
        if classes:
            q += " AND cls IN (%s)" % ",".join("?" * len(classes))
            args += list(classes)
        return [Event(*r) for r in self.conn.execute(q + " ORDER BY ts, cls, title", args)]

    def untimed(self, classes: Optional[Sequence[str]] = None) -> List[Event]:
        q = "SELECT ts,day,cls,title,source,tz,tz_status,status,url,note FROM events WHERE ts IS NULL"
        args: list = []
        if classes:
            q += " AND cls IN (%s)" % ",".join("?" * len(classes))
            args += list(classes)
        return [Event(*r) for r in self.conn.execute(q + " ORDER BY day, cls", args)]

    def coverage(self, cls: str) -> List[Coverage]:
        return [c for c, _ in self.coverage_with_age(cls)]

    def coverage_with_age(self, cls: str) -> List[tuple]:
        """(Coverage, fetched_at) for a class."""
        out = []
        for r in self.conn.execute(
                "SELECT source,cls,start_ts,end_ts,fetched_at,status,note FROM coverage WHERE cls=? ORDER BY start_ts", (cls,)):
            out.append((Coverage(r[0], r[1], r[2], r[3], r[5], r[6] or ""), r[4]))
        return out

    # ----- hand entered figures -----
    def set_values(self, cls: str, day: str, forecast: Optional[float], previous: Optional[float],
                   actual: Optional[float], note: str = "", now: Optional[int] = None) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO event_values VALUES (?,?,?,?,?,?,?)",
                              (cls, day, forecast, previous, actual, note, int(now if now is not None else time.time())))

    def values(self, cls: str, day: str) -> Optional[Dict[str, Optional[float]]]:
        r = self.conn.execute("SELECT forecast,previous,actual,note FROM event_values WHERE cls=? AND day=?", (cls, day)).fetchone()
        return None if r is None else {"forecast": r[0], "previous": r[1], "actual": r[2], "note": r[3] or ""}

    # ----- headlines -----
    def add_new_headlines(self, items: Sequence[dict], now: int) -> List[dict]:
        """Store headlines not seen before and return only those, newest first."""
        fresh = []
        with self.conn:
            for it in items:
                if self.conn.execute("SELECT 1 FROM headlines WHERE uid=?", (it["uid"],)).fetchone():
                    continue
                self.conn.execute("INSERT INTO headlines VALUES (?,?,?,?,?,?,?)",
                                  (it["uid"], it["symbol"], it["title"], it["link"], it["published"], now, json.dumps(it["tags"])))
                fresh.append(it)
        return sorted(fresh, key=lambda i: i["published"] or 0, reverse=True)
