"""Command line for the data layer. Nothing here can place an order.

  python3 -m xauusd.cli fetch-yahoo --symbol GC=F --tf M5 --range 5d
  python3 -m xauusd.cli fetch-dukascopy --from 2026-11-02 --to 2026-12-06
  python3 -m xauusd.cli import-csv FILE --symbol XAUUSD --source broker --tf M5 --tz UTC --point 0.01
  python3 -m xauusd.cli validate --symbol GC=F --source yahoo --tf M5
  python3 -m xauusd.cli stats
  python3 -m xauusd.cli clock --at 2026-12-07T21:30:00Z
  python3 -m xauusd.cli config-check
  python3 -m xauusd.cli fetch-calendar | calendar | blackout | usd-context | headlines   (see news_cli.py)
  python3 -m xauusd.cli signal [--spread 0.6] [--at ISO] [--json]                        (Phase 7, see signals_cli.py)
  python3 -m xauusd.cli backtest --period dev|validation|final|all [--sensitivity]       (Phase 9, see backtest_cli.py)
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import statistics
import sys
import time

from .config import challenge_blockers, instrument_blockers, load_challenge, load_instrument
from . import backtest_cli, brief_cli, gold_cli, news_cli, paper_cli, research_cli, risk_cli, signals_cli
from .data import dukascopy, twelvedata, yahoo
from .data.clock import MarketClock
from .data.csv_import import parse_csv
from .data.store import CandleStore
from .data.timeframes import TF_SECONDS, build_full, resample
from .mtf import active, build_context
from .params import AnalysisParams
from .data.validate import validate
from .errors import ConfigError, DataError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "data", "market.sqlite")
CFG = os.path.join(ROOT, "config")


def _ts(s: str) -> int:
    return int(dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())


def _fmt(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def clock_for(source: str) -> MarketClock:
    """Yahoo series are futures with a different Sunday open from spot, so they get their own clock."""
    if source.startswith("yahoo"):
        name = "market_hours_futures.json"
    elif source in (dukascopy.SOURCE, twelvedata.SOURCE):
        name = "market_hours_dukascopy.json"           # spot, with the week open observed in the feeds, not the broker's
    else:
        name = "market_hours.json"
    return MarketClock.from_file(os.path.join(CFG, name))


def cmd_fetch_yahoo(a, store):
    meta, candles = yahoo.fetch(a.symbol, a.tf, a.range)
    n = store.upsert(a.symbol, "yahoo", a.tf, candles, note="range=%s" % a.range)
    print("Stored %d closed %s bars of %s (source yahoo, futures, unofficial)." % (n, a.tf, a.symbol))
    if a.tf == "H1" and a.h4:
        h4 = resample(candles, "H1", "H4", as_of=int(dt.datetime.now(dt.timezone.utc).timestamp()))
        store.upsert(a.symbol, "yahoo", "H4", h4, note="resampled from H1, UTC aligned")
        print("Also stored %d H4 bars resampled from H1 (UTC aligned)." % len(h4))


def _midnight(day: dt.date) -> int:
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp())


def cmd_fetch_dukascopy(a, store):
    now = int(time.time())
    today = dt.datetime.fromtimestamp(now, dt.timezone.utc).date()
    try:
        start = dt.date.fromisoformat(a.start)
        end = dt.date.fromisoformat(a.end) if a.end else today
    except ValueError as exc:
        raise DataError("dates must look like 2026-11-02: %s" % exc)
    if end > today or end < start:
        raise DataError("need --from <= --to <= today (UTC), got %s to %s" % (start, end))
    days = (end - start).days + 1
    if days > a.max_days:
        raise DataError("%d days is over --max-days %d (about %.0f minutes at %.1f s per request). Raise --max-days "
                        "on purpose if you really want that much." % (days, a.max_days, days * 2 * a.pause / 60, a.pause))
    tfs = [t for t in a.tfs.split(",") if t]
    for t in tfs:
        if t not in TF_SECONDS or t == "M1":
            raise DataError("--tfs takes timeframes above M1 (M5, M15, H1, H4, D1), got %r" % t)
    note = "dukascopy bid%s" % ("" if a.no_ask else ", spread = ask close minus bid close")
    dl = dukascopy.Downloader(cache_dir=a.cache, pause=a.pause, retries=a.retries, backoff=a.backoff, now=lambda: now,
                              log=lambda m: print(m, file=sys.stderr, flush=True))
    padded = 0
    missing = []
    try:
        for r in dl.range(a.symbol, start, end, with_ask=not a.no_ask):
            if r.candles:
                store.upsert(a.symbol, dukascopy.SOURCE, "M1", r.candles, note=note)
            padded += r.padded
            if not r.candles and r.day.weekday() < 5:
                missing.append(r.day)
            print("%s %s  %4d bars  %4d filler dropped  %s" % (
                r.day, r.day.strftime("%a"), len(r.candles), r.padded,
                ("cache" if r.from_cache else "downloaded") if r.has_file else "no file on the server"))
    except DataError:
        print("Stopped. Days already stored are kept and the raw cache lets the same command resume.", file=sys.stderr)
        raise
    start_ts, end_ts = _midnight(start), min(_midnight(end) + 86400, now // 60 * 60)
    m1 = store.get(a.symbol, dukascopy.SOURCE, "M1", start_ts, end_ts)
    built = dukascopy.build_timeframes(m1, tfs, start_ts, end_ts, now, int(a.anchor_hours * 3600))
    for tf, bars in built.items():
        store.upsert(a.symbol, dukascopy.SOURCE, tf, bars, note="resampled from M1, anchor %.1fh for H4/D1" % a.anchor_hours)
    print("\nStored %d M1 bars of %s (source %s, spot, BID) and %s." % (
        len(m1), a.symbol, dukascopy.SOURCE, ", ".join("%d %s" % (len(b), tf) for tf, b in built.items())))
    print("%d zero volume filler bars (closed market minutes) were dropped, not stored." % padded)
    if missing:
        print("Weekdays with no bars (holiday or not published yet): %s" % ", ".join(str(d) for d in missing))
    spreads = sorted(c.spread for c in m1 if c.spread is not None)
    if spreads:
        print("Dukascopy spread at the minute close: median %.3f, 95th percentile %.3f, over %d of %d bars." % (
            statistics.median(spreads), spreads[int(len(spreads) * 0.95) - 1], len(spreads), len(m1)))
        print("This is Dukascopy's spread. The FundedGrowX spread is different and must be measured on its terminal.")
    if "D1" in tfs or "H4" in tfs:
        print("H4 and D1 are anchored %.1f h after 00:00 UTC. Where the terminal's candles open is still unverified." % a.anchor_hours)


def cmd_fetch_twelvedata(a, store):
    now = int(time.time())
    key = os.environ.get(twelvedata.KEY_ENV, "")
    if a.start:
        try:
            start_ts = _midnight(dt.date.fromisoformat(a.start))
        except ValueError as exc:
            raise DataError("--from must look like 2026-11-02: %s" % exc)
    elif a.days:
        start_ts = _midnight(dt.datetime.fromtimestamp(now - a.days * 86400, dt.timezone.utc).date())
    else:
        raise DataError("give --from DATE or --days N")
    try:
        end_ts = int(dt.datetime.fromisoformat(a.end.replace("Z", "+00:00")).replace(tzinfo=dt.timezone.utc).timestamp()) if a.end else now
    except ValueError as exc:
        raise DataError("--to must be an ISO time such as 2026-12-07T21:00: %s" % exc)
    if end_ts < start_ts:
        raise DataError("--to is before --from")
    base = a.base
    build = [t for t in a.build.split(",") if t]
    for t in build:
        if t not in TF_SECONDS or TF_SECONDS[t] <= TF_SECONDS[base] or TF_SECONDS[t] % TF_SECONDS[base]:
            raise DataError("--build takes timeframes coarser than the base %s that it divides into, got %r" % (base, t))
    n = TF_SECONDS[base]
    end_ts = min(end_ts, (now // n) * n - n)
    start_ts = (start_ts // n) * n
    held = [r for r in store.series() if r[0] == a.symbol and r[1] == twelvedata.SOURCE and r[2] == base]
    first, last = (held[0][4], held[0][5]) if held else (None, None)
    spans = twelvedata.missing_spans(first, last, start_ts, end_ts, n)
    calls = sum(max(1, -(-((e - s) // n + 1) // twelvedata.PAGE)) for s, e in spans)
    if calls > a.max_calls:
        raise DataError("this needs about %d requests, over --max-calls %d (the free plan allows 800 a day, 8 a minute). "
                        "Raise --max-calls on purpose or ask for a shorter span." % (calls, a.max_calls))
    print("%s %s: %s stored, %d span(s) to fetch, about %d request(s), roughly %.0f minute(s) at %.0f s per request." % (
        a.symbol, base, "%d bars" % held[0][3] if held else "nothing", len(spans), calls, calls * a.pause / 60.0, a.pause))
    client = twelvedata.Client(key, pause=a.pause, retries=a.retries, backoff=a.backoff, log=lambda m: print(m, file=sys.stderr, flush=True))
    note = "twelvedata XAU/USD mid, labels UTC bar open, one minute later than Dukascopy for the same minute"
    dropped = {}
    try:
        for s, e in spans:
            older = first is not None and e < first            # a span right before what is held is paged newest first
            for candles, drop in client.pages(a.symbol, base, s, e, now, newest_first=older):
                stored = store.upsert(a.symbol, twelvedata.SOURCE, base, candles, note=note)
                for why, k in drop.items():
                    dropped[why] = dropped.get(why, 0) + k
                if candles:
                    print("  %s to %s: %d %s bars stored (%d requests so far)" % (
                        _fmt(candles[0].ts), _fmt(candles[-1].ts), stored, base, client.calls))
    except DataError:
        print("Stopped. Every page already received is stored and what is stored stays contiguous, so running the same "
              "command again continues from there.", file=sys.stderr)
        raise
    held = [r for r in store.series() if r[0] == a.symbol and r[1] == twelvedata.SOURCE and r[2] == base]
    if build and held:
        lo = max(start_ts, held[0][4])
        bars = store.get(a.symbol, twelvedata.SOURCE, base, lo, end_ts + n)
        hours = None if a.strict_buckets else clock_for(dukascopy.SOURCE)     # spot hours, so a bucket is not lost to a closed market
        built, skipped = build_full(bars, base, build, lo, end_ts + n, now, int(a.anchor_hours * 3600), clock=hours)
        for tf, rows in built.items():
            store.upsert(a.symbol, twelvedata.SOURCE, tf, rows, note="built from %s, complete buckets only, anchor %.1fh for H4/D1" % (base, a.anchor_hours))
            print("  built %d %s bars%s" % (len(rows), tf, ", skipped %d incomplete bucket(s)" % skipped[tf] if skipped[tf] else ""))
    print("\n%d request(s) used. Dropped rows: %s" % (client.calls, ", ".join("%s %d" % (w, k) for w, k in dropped.items()) or "none"))
    if held:
        bars = store.get(a.symbol, twelvedata.SOURCE, base, start_ts, end_ts + n)
        clock = clock_for(dukascopy.SOURCE)
        closed = sum(1 for c in bars if not clock.is_open(c.ts))
        print("%d of %d %s bars fall in hours when spot gold is normally closed (weekends and the daily break). The feed quotes "
              "through them. They are stored as given and must be masked when trading hours matter." % (closed, len(bars), base))
    print("Prices are this provider's XAU/USD, not the FundedGrowX feed. H4 and D1 are anchored %.1f h after 00:00 UTC, "
          "unverified against the terminal." % a.anchor_hours)


def cmd_import_csv(a, store):
    with open(a.file, encoding="utf-8-sig") as fh:
        res = parse_csv(fh.read(), a.tz, a.spread_unit, a.point)
    n = store.upsert(a.symbol, a.source, a.tf, res.candles, note="csv %s tz=%s" % (os.path.basename(a.file), a.tz))
    print("Imported %d bars into %s/%s/%s, rejected %d row(s)." % (n, a.symbol, a.source, a.tf, len(res.rejected)))
    for line, why in res.rejected[:10]:
        print("  line %d: %s" % (line, why))


def cmd_validate(a, store):
    clock = clock_for(a.source)
    candles = store.get(a.symbol, a.source, a.tf)
    issues = validate(candles, a.tf, clock)
    print("%d bars checked, %d issue(s)." % (len(candles), len(issues)))
    for i in issues[:50]:
        print("  %-14s %s  %s" % (i.kind, _fmt(i.ts), i.detail))
    return 1 if issues else 0


def cmd_stats(a, store):
    for sym, src, tf, n, first, last in store.series():
        print("%-8s %-8s %-4s %7d bars  %s to %s" % (sym, src, tf, n, _fmt(first), _fmt(last)))


def cmd_clock(a, store):
    clock = clock_for("yahoo" if a.futures else "broker")
    ts = _ts(a.at) if a.at else int(dt.datetime.now(dt.timezone.utc).timestamp())
    print("%s: market %s (ASSUMED hours, unverified), sessions: %s" % (
        _fmt(ts), "OPEN" if clock.is_open(ts) else "CLOSED", ", ".join(clock.active_sessions(ts)) or "none"))
    if not clock.is_open(ts):
        print("next open: %s" % _fmt(clock.next_open(ts)))


def cmd_analyze(a, store):
    p = AnalysisParams.from_file(os.path.join(CFG, "analysis.json"))
    clock = clock_for(a.source)
    now = int(dt.datetime.now(dt.timezone.utc).timestamp())
    tfs = a.tfs.split(",")
    by_tf = {tf: store.get(a.symbol, a.source, tf, as_of=now)[-a.bars:] for tf in tfs}
    ctx = build_context(by_tf, p, clock)
    print("%s %s, closed bars as of %s. Source: %s (%s)." % (a.symbol, a.source, _fmt(now), a.source,
          "futures, not your broker feed" if a.source.startswith("yahoo") else "check feed"))
    for tf in tfs:
        v = ctx.views.get(tf)
        if not v:
            continue
        b = v["bias"]
        pd = v["premium_discount"]
        print("\n%s  close %.2f  trend %s  swing bias %s  ATR %.2f  RSI %.1f  EMA20/50 %.1f/%.1f" % (
            tf, v["close"], v["trend"], b["bias"], v["atr"], v["rsi"], v["ema20"], v["ema50"] or 0))
        if b["last_high"] and b["last_low"]:
            print("   last swing high %.2f, low %.2f%s" % (b["last_high"].price, b["last_low"].price,
                  ("  | %s (%.0f%% of range)" % (pd["zone"], pd["position"] * 100)) if pd else ""))
        if v["breaks"]:
            br = v["breaks"][-1]
            print("   last break: %s %s through %.2f at %s" % (br.kind, br.direction, br.level, _fmt(br.ts_known)))
        for z, st in active(v["fvgs"], by_tf[tf])[-2:]:
            print("   open FVG %s %.2f to %.2f (%.0f%% filled)" % (z.direction, z.low, z.high, st["fill_fraction"] * 100))
        for z, st in active(v["order_blocks"], by_tf[tf])[-2:]:
            print("   open order block %s body %.2f to %.2f" % (z.direction, z.body_low, z.body_high))
        if v["sweeps"]:
            sw = v["sweeps"][-1]
            print("   last sweep: %s %s %.2f at %s" % (sw.side, sw.level_kind, sw.level, _fmt(sw.ts_known)))
    print("\nHigher timeframe direction: %s. Sides allowed: %s." % (ctx.htf_direction, ", ".join(ctx.allowed_sides) or "none (NO TRADE)"))
    for n in ctx.notes:
        print("  note: " + n)


def cmd_config_check(a, store):
    ins = load_instrument(os.path.join(CFG, "instrument.json"))
    ch = load_challenge(os.path.join(CFG, "challenge_fundedgrowx.json"))
    ib, cb = instrument_blockers(ins), challenge_blockers(ch)
    print("Instrument fields not yet verified (%d):" % len(ib))
    for n, s in ib:
        print("  %-32s %s" % (n, s))
    print("Challenge fields still blocking challenge mode (%d):" % len(cb))
    for n, s in cb:
        print("  %-32s %s" % (n, s))
    print("Challenge mode: %s" % ("LOCKED" if ib or cb else "unlocked by config (risk engine still decides)"))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="xauusd", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", default=DB)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("fetch-yahoo")
    s.add_argument("--symbol", default="GC=F")
    s.add_argument("--tf", default="M5", choices=sorted(yahoo.INTERVAL))
    s.add_argument("--range", default="5d")
    s.add_argument("--h4", action="store_true", help="with H1, also store H4 resampled from it")
    s.set_defaults(fn=cmd_fetch_yahoo)
    s = sub.add_parser("fetch-dukascopy", help="download spot XAUUSD M1 bid/ask candle files and build higher timeframes")
    s.add_argument("--symbol", default="XAUUSD")
    s.add_argument("--from", dest="start", required=True, help="first UTC day, YYYY-MM-DD")
    s.add_argument("--to", dest="end", default=None, help="last UTC day, default today (UTC)")
    s.add_argument("--tfs", default="M5,M15,H1,H4", help="timeframes to build from M1")
    s.add_argument("--anchor-hours", type=float, default=0.0, help="start offset of H4 and D1 bars after 00:00 UTC")
    s.add_argument("--no-ask", action="store_true", help="skip the ASK files, spread stays unknown")
    s.add_argument("--pause", type=float, default=1.5, help="seconds between network requests")
    s.add_argument("--retries", type=int, default=5, help="attempts per file before giving up")
    s.add_argument("--backoff", type=float, default=3.0, help="first wait after a failed attempt, doubles each time")
    s.add_argument("--max-days", type=int, default=120, help="safety limit on the span of one run")
    s.add_argument("--cache", default=os.path.join(ROOT, "data", "raw", "dukascopy"), help="raw file cache")
    s.set_defaults(fn=cmd_fetch_dukascopy)
    s = sub.add_parser("fetch-twelvedata", help="download spot XAU/USD candles from Twelve Data (key in env TWELVEDATA_API_KEY)")
    s.add_argument("--symbol", default="XAUUSD")
    s.add_argument("--from", dest="start", default=None, help="first UTC day, YYYY-MM-DD")
    s.add_argument("--days", type=int, default=0, help="alternative to --from: this many days back")
    s.add_argument("--to", dest="end", default=None, help="end, ISO time in UTC, default now")
    s.add_argument("--base", default="M1", choices=sorted(twelvedata.INTERVAL), help="timeframe downloaded")
    s.add_argument("--build", default="", help="coarser timeframes to build from the base, e.g. M5,M15,H1,H4,D1")
    s.add_argument("--anchor-hours", type=float, default=0.0, help="start offset of H4 and D1 bars after 00:00 UTC")
    s.add_argument("--strict-buckets", action="store_true", help="build a bar only when every constituent bar exists, ignoring market hours")
    s.add_argument("--pause", type=float, default=8.0, help="seconds between requests (free plan: 8 a minute)")
    s.add_argument("--retries", type=int, default=4)
    s.add_argument("--backoff", type=float, default=15.0)
    s.add_argument("--max-calls", type=int, default=120, help="safety limit on requests in one run")
    s.set_defaults(fn=cmd_fetch_twelvedata)
    s = sub.add_parser("import-csv")
    s.add_argument("file")
    s.add_argument("--symbol", default="XAUUSD")
    s.add_argument("--source", required=True)
    s.add_argument("--tf", required=True)
    s.add_argument("--tz", required=True, help="timezone of the file, e.g. UTC (never guessed)")
    s.add_argument("--spread-unit", default="points", choices=["points", "price"])
    s.add_argument("--point", type=float, default=None, help="price per point, needed for a points spread")
    s.set_defaults(fn=cmd_import_csv)
    s = sub.add_parser("validate")
    s.add_argument("--symbol", required=True)
    s.add_argument("--source", required=True)
    s.add_argument("--tf", required=True)
    s.set_defaults(fn=cmd_validate)
    sub.add_parser("stats").set_defaults(fn=cmd_stats)
    s = sub.add_parser("clock")
    s.add_argument("--at")
    s.add_argument("--futures", action="store_true", help="use the COMEX futures hours instead of spot")
    s.set_defaults(fn=cmd_clock)
    s = sub.add_parser("analyze")
    s.add_argument("--symbol", default="GC=F")
    s.add_argument("--source", default="yahoo")
    s.add_argument("--tfs", default="H4,H1,M15,M5")
    s.add_argument("--bars", type=int, default=1500, help="most recent closed bars per timeframe")
    s.set_defaults(fn=cmd_analyze)
    sub.add_parser("config-check").set_defaults(fn=cmd_config_check)
    news_cli.register(sub)
    signals_cli.register(sub)
    risk_cli.register(sub)
    backtest_cli.register(sub)
    research_cli.register(sub)
    paper_cli.register(sub)
    gold_cli.register(sub)
    brief_cli.register(sub)
    a = p.parse_args(argv)
    os.makedirs(os.path.dirname(a.db), exist_ok=True)
    store = CandleStore(a.db)
    try:
        return a.fn(a, store) or 0
    except (DataError, ConfigError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
