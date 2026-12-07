"""Import candles from a CSV export (MT5 style or generic). The file's timezone must be stated: it is
never guessed, because a wrong zone silently shifts every bar and breaks session and news logic."""
from __future__ import annotations

import csv
import datetime as dt
import io
import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple
from zoneinfo import ZoneInfo

from ..errors import DataError
from .timeframes import Candle

UTC = dt.timezone.utc


@dataclass
class ImportResult:
    candles: List[Candle] = field(default_factory=list)
    rejected: List[Tuple[int, str]] = field(default_factory=list)   # (line number, reason)


def _to_utc(text: str, tz: ZoneInfo) -> int:
    s = text.strip()
    if re.fullmatch(r"\d{13}", s):
        return int(s) // 1000
    if re.fullmatch(r"\d{9,10}", s):
        return int(s)
    s = s.replace(".", "-", 2) if re.match(r"\d{4}\.\d{2}\.\d{2}", s) else s
    s = s.replace("Z", "+00:00")
    d = dt.datetime.fromisoformat(s)
    if d.tzinfo is not None:
        return int(d.astimezone(UTC).timestamp())
    a, b = d.replace(tzinfo=tz, fold=0), d.replace(tzinfo=tz, fold=1)
    if a.utcoffset() != b.utcoffset():
        raise ValueError("ambiguous or non-existent local time at a daylight saving change")
    return int(a.astimezone(UTC).timestamp())


def parse_csv(text: str, tz_name: Optional[str], spread_unit: str = "points",
              point: Optional[float] = None) -> ImportResult:
    """tz_name is required (an IANA name such as UTC or Etc/GMT-2) unless every timestamp carries an offset
    or is epoch. spread_unit is 'points' (multiplied by `point`, needed) or 'price'."""
    if tz_name is None:
        raise DataError("state the file's timezone (for example UTC); it is never guessed")
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        raise DataError("unknown timezone %r" % tz_name)
    first = text.lstrip("﻿").splitlines()[0] if text.strip() else ""
    delim = "\t" if "\t" in first else (";" if ";" in first else ",")
    rd = csv.reader(io.StringIO(text.lstrip("﻿")), delimiter=delim)
    header = [h.strip().strip("<>").lower() for h in next(rd, [])]
    col = {name: i for i, name in enumerate(header)}

    def idx(*names):
        for nme in names:
            if nme in col:
                return col[nme]
        return None

    i_date, i_time = idx("date"), idx("time")
    i_ts = idx("timestamp", "datetime", "time") if i_date is None else None
    i_o, i_h, i_l, i_c = idx("open"), idx("high"), idx("low"), idx("close")
    i_v, i_s = idx("tickvol", "tick_volume", "volume", "vol"), idx("spread")
    if None in (i_o, i_h, i_l, i_c) or (i_date is None and i_ts is None):
        raise DataError("header needs a time column and open, high, low, close; got %s" % header)
    if i_s is not None and spread_unit == "points" and point is None:
        raise DataError("the file has a spread column in points: give the point size (price per point)")
    res = ImportResult()
    for n, row in enumerate(rd, start=2):
        if not row or not "".join(row).strip():
            continue
        try:
            if i_date is not None:
                stamp = row[i_date].strip() + (" " + row[i_time].strip() if i_time is not None and i_time != i_date else "")
            else:
                stamp = row[i_ts]
            ts = _to_utc(stamp, tz)
            o, h, l, c = (float(row[i]) for i in (i_o, i_h, i_l, i_c))
            vol = float(row[i_v]) if i_v is not None and row[i_v].strip() else 0.0
            spr = None
            if i_s is not None and row[i_s].strip():
                spr = float(row[i_s]) * (point if spread_unit == "points" else 1.0)
            res.candles.append(Candle(ts, o, h, l, c, vol, spr))
        except (ValueError, IndexError) as exc:
            res.rejected.append((n, str(exc)))
    res.candles.sort(key=lambda c: c.ts)
    return res
