"""Command line for the data layer. Nothing here can place an order.

  python3 -m xauusd.cli fetch-yahoo --symbol GC=F --tf M5 --range 5d
  python3 -m xauusd.cli import-csv FILE --symbol XAUUSD --source broker --tf M5 --tz UTC --point 0.01
  python3 -m xauusd.cli validate --symbol GC=F --source yahoo --tf M5
  python3 -m xauusd.cli stats
  python3 -m xauusd.cli clock --at 2026-12-07T21:30:00Z
  python3 -m xauusd.cli config-check
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import sys

from .config import challenge_blockers, instrument_blockers, load_challenge, load_instrument
from .data import yahoo
from .data.clock import MarketClock
from .data.csv_import import parse_csv
from .data.store import CandleStore
from .data.timeframes import resample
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
    name = "market_hours_futures.json" if source.startswith("yahoo") else "market_hours.json"
    return MarketClock.from_file(os.path.join(CFG, name))


def cmd_fetch_yahoo(a, store):
    meta, candles = yahoo.fetch(a.symbol, a.tf, a.range)
    n = store.upsert(a.symbol, "yahoo", a.tf, candles, note="range=%s" % a.range)
    print("Stored %d closed %s bars of %s (source yahoo, futures, unofficial)." % (n, a.tf, a.symbol))
    if a.tf == "H1" and a.h4:
        h4 = resample(candles, "H1", "H4", as_of=int(dt.datetime.now(dt.timezone.utc).timestamp()))
        store.upsert(a.symbol, "yahoo", "H4", h4, note="resampled from H1, UTC aligned")
        print("Also stored %d H4 bars resampled from H1 (UTC aligned)." % len(h4))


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
