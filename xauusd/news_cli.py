"""Phase 6 commands: scheduled releases, blackout check, USD context and headlines. Nothing here can place an order.

  python3 -m xauusd.cli fetch-calendar                 # Fed and BEA primary sources, plus the hand entered file
  python3 -m xauusd.cli calendar --days 21
  python3 -m xauusd.cli blackout --horizon-min 60      # CLEAR, BLOCKED or UNKNOWN (UNKNOWN means no trade)
  python3 -m xauusd.cli set-values PCE 2026-12-23 --forecast 0.2 --previous 0.3 --actual 0.4
  python3 -m xauusd.cli fetch-macro                    # dollar index and 10 year yield from Yahoo
  python3 -m xauusd.cli usd-context --side buy
  python3 -m xauusd.cli headlines --tagged-only
"""
from __future__ import annotations

import datetime as dt
import os
import sys
import time
from typing import Optional
from zoneinfo import ZoneInfo

from .config import load_instrument
from .data import yahoo
from .errors import ConfigError, DataError
from .news import blackout, calendar, headlines, interpret, usd
from .news.config import load_news_config
from .news.events import CLASSES, Event
from .news.net import Fetcher
from .news.store import NewsStore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = os.path.join(ROOT, "config")
UTC = dt.timezone.utc


def _cfg():
    return load_news_config(os.path.join(CFG, "news.json"))


def _news_store(a) -> NewsStore:
    return NewsStore(os.path.join(os.path.dirname(a.db), "news.sqlite"))


def _terminal_tz() -> Optional[str]:
    try:
        return load_instrument(os.path.join(CFG, "instrument.json")).get("terminal_timezone", "stated")
    except ConfigError:
        return None


def _when(ts: int, terminal: Optional[str]) -> str:
    t = dt.datetime.fromtimestamp(ts, UTC)
    ny = t.astimezone(ZoneInfo("America/New_York"))
    s = "%s %s UTC | %s New York" % (t.strftime("%a %Y-%m-%d"), t.strftime("%H:%M"), ny.strftime("%H:%M"))
    if terminal:
        s += " | %s terminal" % t.astimezone(ZoneInfo(terminal)).strftime("%H:%M")
    return s


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _ts(text: str) -> int:
    """ISO time to epoch seconds. A time with no offset is read as UTC, never as local time."""
    d = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    return int((d if d.tzinfo else d.replace(tzinfo=UTC)).timestamp())


def cmd_fetch_calendar(a, store):
    cfg, now = _cfg(), int(time.time())
    ns = _news_store(a)
    try:
        reports = calendar.refresh(ns, Fetcher(pause=a.pause, log=_log), cfg, [s for s in a.sources.split(",") if s],
                                   os.path.join(CFG, "calendar_manual.json"), now)
        for r in reports:
            print("%-7s %s, %d events" % (r.source, "ok" if r.ok else "PROBLEM", r.events))
            for line in r.lines:
                print("          " + line)
        print("\nCoverage by class (a required class without fresh coverage makes the blackout answer UNKNOWN):")
        for cls, rule in cfg.classes.items():
            rows = ns.coverage_with_age(cls)
            if rows:
                lo, hi = min(c.start_ts for c, _ in rows), max(c.end_ts for c, _ in rows)
                src = ",".join(sorted({c.source for c, _ in rows}))
                print("  %-13s %-9s %s to %s UTC  (%s)" % (cls, "required" if rule.required else "optional",
                      dt.datetime.fromtimestamp(lo, UTC).strftime("%Y-%m-%d"), dt.datetime.fromtimestamp(hi, UTC).strftime("%Y-%m-%d"), src))
            else:
                print("  %-13s %-9s NO COVERAGE%s" % (cls, "required" if rule.required else "optional",
                      "  <- add the dates to config/calendar_manual.json" if rule.required else ""))
        return 0 if all(r.ok for r in reports) else 1
    finally:
        ns.close()


def cmd_calendar(a, store):
    cfg, now, term = _cfg(), int(time.time()), _terminal_tz()
    ns = _news_store(a)
    try:
        classes = [c for c in a.classes.split(",") if c] or None
        end = now + a.days * 86400
        events = ns.events(now, end, classes)
        print("Scheduled releases in the next %d days (clock times from Fed and BEA are in a zone the source does not state; "
              "New York is inferred):" % a.days)
        for e in events:
            tag = "" if e.status == "stated" else "  [time inferred]"
            print("  %s  %-12s %s%s" % (_when(e.ts, term), e.cls, e.title[:64], tag))
            v = ns.values(e.cls, e.day)
            if v and any(v[k] is not None for k in ("forecast", "previous", "actual")):
                r = interpret.interpret(cfg, e.cls, v["forecast"], v["previous"], v["actual"])
                print("      figures: forecast %s, previous %s, actual %s -> %s (%s)" % (
                    v["forecast"], v["previous"], v["actual"], r["gold_reading"], r["label"]))
        if not events:
            print("  none stored in that range. Run fetch-calendar, and enter BLS dates in config/calendar_manual.json.")
        d0 = dt.datetime.fromtimestamp(now, UTC).date().isoformat()
        d1 = dt.datetime.fromtimestamp(end, UTC).date().isoformat()
        for e in [x for x in ns.untimed(classes) if d0 <= x.day <= d1]:
            print("  %s  %-12s %s  [NO TIME PUBLISHED]" % (e.day, e.cls, e.title[:64]))
        return 0
    finally:
        ns.close()


def cmd_blackout(a, store):
    cfg, now, term = _cfg(), int(time.time()), _terminal_tz()
    at = _ts(a.at) if a.at else now
    ns = _news_store(a)
    try:
        st = blackout.check(ns, cfg, at, now, a.horizon_min)
        print("%s  at %s, holding up to %d min" % (st.status, _when(at, term), a.horizon_min))
        for r in st.reasons:
            print("  reason : " + r)
        for w in st.warnings:
            print("  warning: " + w)
        if st.next_events:
            print("  next   :")
            for e in st.next_events:
                print("     %s  %-12s %s" % (_when(e.ts, term), e.cls, e.title[:56]))
        if st.status == "UNKNOWN":
            print("UNKNOWN is treated as NO TRADE until the calendar is complete and fresh.")
        return 0 if st.tradable else 1
    finally:
        ns.close()


def cmd_set_values(a, store):
    cfg = _cfg()
    if a.cls not in CLASSES:
        raise DataError("unknown class %r, expected one of %s" % (a.cls, ", ".join(CLASSES)))
    dt.date.fromisoformat(a.day)
    ns = _news_store(a)
    try:
        old = ns.values(a.cls, a.day) or {}
        pick = lambda new, key: new if new is not None else old.get(key)
        f, p, x = pick(a.forecast, "forecast"), pick(a.previous, "previous"), pick(a.actual, "actual")
        ns.set_values(a.cls, a.day, f, p, x, a.note or old.get("note", ""))
        r = interpret.interpret(cfg, a.cls, f, p, x)
        print("%s %s: forecast %s, previous %s, actual %s" % (a.cls, a.day, f, p, x))
        print("  %s: size %s, surprise %s, versus previous %s, gold %s" % (r["label"], r["size"], r["surprise"], r["versus_previous"], r["gold_reading"]))
        for w in r["why"]:
            print("  " + w)
    finally:
        ns.close()


def cmd_fetch_macro(a, store):
    cfg = _cfg()
    u = cfg.raw["usd"]
    jobs = [(u["dxy_symbol"], "H1", "60d"), (u["dxy_symbol"], "D1", "1y"), (u["yield_symbol"], "D1", "1y"), (u["gold_symbol"], "H1", "60d")]
    for i, (sym, tf, rng) in enumerate(jobs):
        if i:
            time.sleep(a.pause)
        _, candles = yahoo.fetch(sym, tf, rng)
        n = store.upsert(sym, "yahoo", tf, candles, note="range=%s" % rng)
        print("Stored %d closed %s bars of %s (Yahoo, unofficial)." % (n, tf, sym))


def cmd_usd_context(a, store):
    cfg, now = _cfg(), int(time.time())
    c = usd.usd_context(store, cfg, a.side, now)
    print("USD context (%s)" % c["label"])
    d, y = c["dxy"], c["yield"]
    print("  dollar index : %s" % ("no data" if not d else "%.3f, %+.2f%% over %dh (%s), data %.0fh old%s" % (
        d["last"], d["change_pct"] if d["change_pct"] is not None else float("nan"), d["lookback_hours"], c["dxy_state"], d["age_hours"], ", STALE" if d["stale"] else "")))
    print("  10y yield    : %s" % ("no data" if not y else "%.3f%% at the %s close, %+.3f pp in 1 day (%s), %s pp in 5 days%s" % (
        y["last"], y["as_of"], y["change_pp_1d"], c["yield_state"], y["change_pp_5d"], ", STALE" if y["stale"] else "")))
    print("  gold vs dollar hourly correlation: %s" % c["gold_dxy_correlation"])
    if a.side:
        print("  conflict with a %s of gold: %s" % (a.side, c["conflict"].upper()))
        if "conflict_detail" in c:
            print("     " + c["conflict_detail"])
    for n in c["notes"]:
        print("  note: " + n)


def cmd_headlines(a, store):
    cfg, now = _cfg(), int(time.time())
    syms = [s for s in a.symbols.split(",") if s] or cfg.raw["headlines"]["symbols"]
    ns = _news_store(a)
    try:
        fresh = headlines.fetch_new(ns, Fetcher(pause=a.pause, log=_log), cfg, syms, now)
        shown = [h for h in fresh if h["tags"]] if a.tagged_only else fresh
        print("%d new headline(s) since the last check%s (tags are word matches, not sentiment):" % (
            len(fresh), "" if not a.tagged_only else ", %d tagged" % len(shown)))
        for h in shown:
            when = "?" if h["published"] is None else dt.datetime.fromtimestamp(h["published"], UTC).strftime("%m-%d %H:%M UTC")
            print("  %s  [%s] %s  %s" % (when, ",".join(h["tags"]) or "-", h["symbol"], h["title"][:100]))
            print("      " + h["link"])
    finally:
        ns.close()


def register(sub) -> None:
    s = sub.add_parser("fetch-calendar", help="refresh Fed, BEA and the hand entered calendar")
    s.add_argument("--sources", default="fed,bea,manual")
    s.add_argument("--pause", type=float, default=2.0)
    s.set_defaults(fn=cmd_fetch_calendar)
    s = sub.add_parser("calendar", help="list upcoming scheduled releases")
    s.add_argument("--days", type=int, default=21)
    s.add_argument("--classes", default="")
    s.set_defaults(fn=cmd_calendar)
    s = sub.add_parser("blackout", help="CLEAR, BLOCKED or UNKNOWN for a trade at a time")
    s.add_argument("--at", help="ISO time, UTC if no offset; default now")
    s.add_argument("--horizon-min", type=int, default=0, help="how long the trade may stay open")
    s.set_defaults(fn=cmd_blackout)
    s = sub.add_parser("set-values", help="enter forecast, previous and actual for a release")
    s.add_argument("cls")
    s.add_argument("day", help="release day YYYY-MM-DD")
    s.add_argument("--forecast", type=float)
    s.add_argument("--previous", type=float)
    s.add_argument("--actual", type=float)
    s.add_argument("--note", default="")
    s.set_defaults(fn=cmd_set_values)
    s = sub.add_parser("fetch-macro", help="dollar index, 10 year yield and gold hourly from Yahoo")
    s.add_argument("--pause", type=float, default=2.0)
    s.set_defaults(fn=cmd_fetch_macro)
    s = sub.add_parser("usd-context", help="dollar and yield context against a gold side")
    s.add_argument("--side", choices=["buy", "sell"])
    s.set_defaults(fn=cmd_usd_context)
    s = sub.add_parser("headlines", help="new headlines since the last check")
    s.add_argument("--symbols", default="")
    s.add_argument("--tagged-only", action="store_true")
    s.add_argument("--pause", type=float, default=2.0)
    s.set_defaults(fn=cmd_headlines)
