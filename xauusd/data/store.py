"""SQLite candle store. Series are kept apart by (symbol, source, timeframe): futures data from Yahoo
and broker exports never mix."""
from __future__ import annotations

import sqlite3
import time
from typing import Iterable, List, Optional, Tuple

from .timeframes import Candle, tf_seconds

SCHEMA = """
CREATE TABLE IF NOT EXISTS candles (
  symbol TEXT NOT NULL, source TEXT NOT NULL, tf TEXT NOT NULL, ts INTEGER NOT NULL,
  open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL,
  volume REAL NOT NULL DEFAULT 0, spread REAL,
  PRIMARY KEY (symbol, source, tf, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS imports (
  id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, source TEXT, tf TEXT, rows INTEGER,
  at INTEGER, note TEXT
);
"""


class CandleStore:
    def __init__(self, path: str = ":memory:"):
        self.conn = sqlite3.connect(path)
        self.conn.executescript(SCHEMA)

    def close(self):
        self.conn.close()

    def upsert(self, symbol: str, source: str, tf: str, candles: Iterable[Candle], note: str = "") -> int:
        tf_seconds(tf)
        rows = [(symbol, source, tf) + tuple(c) for c in candles]
        with self.conn:
            self.conn.executemany("INSERT OR REPLACE INTO candles VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
            self.conn.execute("INSERT INTO imports (symbol, source, tf, rows, at, note) VALUES (?,?,?,?,?,?)",
                              (symbol, source, tf, len(rows), int(time.time()), note))
        return len(rows)

    def get(self, symbol: str, source: str, tf: str, start: Optional[int] = None,
            end: Optional[int] = None, as_of: Optional[int] = None) -> List[Candle]:
        """Bars with start <= ts < end. With as_of, only bars that had closed by that moment."""
        q = "SELECT ts,open,high,low,close,volume,spread FROM candles WHERE symbol=? AND source=? AND tf=?"
        args: list = [symbol, source, tf]
        if start is not None:
            q += " AND ts>=?"
            args.append(start)
        if end is not None:
            q += " AND ts<?"
            args.append(end)
        if as_of is not None:
            q += " AND ts<=?"
            args.append(as_of - tf_seconds(tf))
        q += " ORDER BY ts"
        return [Candle(*r) for r in self.conn.execute(q, args)]

    def series(self) -> List[Tuple[str, str, str, int, int, int]]:
        """(symbol, source, tf, count, first_ts, last_ts) for every stored series."""
        return list(self.conn.execute(
            "SELECT symbol, source, tf, COUNT(*), MIN(ts), MAX(ts) FROM candles GROUP BY symbol, source, tf "
            "ORDER BY symbol, source, tf"))
