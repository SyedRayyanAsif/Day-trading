"""Research commands. They replay stored bars and never place anything.

  python3 -m xauusd.cli research scan-signal      # the real signal engine, minute by minute, both blocks (slow, run once)
  python3 -m xauusd.cli research select           # OLDER block only: every strategy x take profit x time exit, then the rule picks ONE
  python3 -m xauusd.cli research test             # NEWER block, the picked configuration only, ONCE (reports/research_test_record.json)

The blocks, costs and grids are in config/research.json and were fixed before any result. `select` loads no bar after select_to, so it
cannot look at the newer block. `test` refuses to run twice."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import sys
import time

from .backtest import run as R
from .backtest import scan as S
from .backtest import sim as BS
from .backtest import stats
from .backtest.series import Series
from .data import twelvedata
from .data.clock import MarketClock
from .data.store import CandleStore
from .errors import DataError
from .research import ideas as ID
from .research import study
from .research.config import ResearchConfig
from .research.sim import run
from .signals_cli import CFG

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORTS = os.path.join(ROOT, "reports")
OFFERS = {"select": "research_offers_select.json", "test": "research_offers_test.json"}
SIMPLE = list(ID.STRATEGIES)


def _save(path: str, doc) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, sort_keys=True, default=str)
        fh.write("\n")


def _load(path: str):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _cfg() -> ResearchConfig:
    return ResearchConfig.from_file(os.path.join(CFG, "research.json"))


def _clock() -> MarketClock:
    return MarketClock.from_file(os.path.join(CFG, "market_hours_dukascopy.json"))


def _series(a, end_ts: int, clock) -> Series:
    return Series.load(CandleStore(a.db), a.symbol, a.source, clock, end_ts)


def _data_hash(series: Series, t0: int, t1: int) -> dict:
    bars = [c for c in series.bars["M1"] if t0 <= c.ts < t1]
    h = hashlib.sha256(",".join("%d:%.3f" % (c.ts, c.close) for c in bars).encode()).hexdigest()[:16]
    return {"m1_bars": len(bars), "first": R.iso(bars[0].ts) if bars else None, "last": R.iso(bars[-1].ts) if bars else None, "hash": h}


def _offers_path(a, block: str) -> str:
    return os.path.join(os.path.dirname(a.db), OFFERS[block])


def _ideas(series: Series, cfg: ResearchConfig, a, block: str):
    """The three simple strategies, and the current signal when its offers of this block were scanned."""
    out = {s: ID.build(s, series.bars["M15"], series.bars["H1"], cfg.stop_atr, cfg.min_stop) for s in SIMPLE}
    p = _offers_path(a, block)
    if os.path.exists(p):
        out["current_signal"] = [ID.Idea(**d) for d in _load(p)["ideas"]]
    return out


def cmd_scan_signal(a, store):
    cfg = _cfg()
    log = lambda m: print("  " + m, file=sys.stderr, flush=True)
    ctx = S.load_context(a.db, a.symbol, a.source, cfg.spread, 2 ** 31 - 1, history=False, news_config="news_research.json")
    end = R.data_end(ctx)
    s0, s1, t1 = R.day_ts(cfg.select_from), R.day_ts(cfg.select_to), min(R.day_ts(cfg.test_to), end // 60 * 60)
    for block, (x0, x1) in (("select", (s0, s1)), ("test", (s1, t1))):
        if a.only and a.only != block:
            continue
        log("%s block %s to %s" % (block, R.iso(x0), R.iso(x1)))
        started = time.time()
        proposals, funnel = S.scan(ctx, x0, x1, workers=a.workers, log=log)
        offers = BS.offers(proposals)
        ideas = ID.from_proposals(offers)
        _save(_offers_path(a, block), {"from": R.iso(x0), "to": R.iso(x1), "proposals": len(proposals), "offers": len(offers),
                                       "settings": ctx.cfg.fingerprint(), "ideas": [dataclasses.asdict(i) for i in ideas],
                                       "funnel": {k: (dict(v) if hasattr(v, "items") else v) for k, v in funnel.items()}})
        print("%s block: %d minutes, %d proposals, %d offers in %.0f s" % (block, funnel["minutes"], len(proposals), len(offers), time.time() - started))
    return 0


def _fmt_row(r) -> str:
    ci = r["expectancy_r_ci"]
    return "%-16s tp %-6s hold %3d  n %4d  win %5.1f%%  %+.3f R  net $%9.2f  halves %s / %s" % (
        r["strategy"], r["tp_r"], r["hold_min"], r["trades"], 100 * (r["win_rate"] or 0), r["expectancy_r"] or 0.0, r["net_pnl"] or 0.0,
        "n/a" if r["first_half_r"] is None else "%+.3f" % r["first_half_r"], "n/a" if r["second_half_r"] is None else "%+.3f" % r["second_half_r"])


def cmd_select(a, store):
    cfg = _cfg()
    clock = _clock()
    t0, t1 = R.day_ts(cfg.select_from), R.day_ts(cfg.select_to)
    series = _series(a, t1, clock)                         # no bar after t1 is loaded: the newer block cannot be seen
    first = series.bars["M1"][0].ts
    if first > t0 - 30 * 86400:
        raise DataError("the stored M1 bars start %s, but the older block starts %s and needs at least 30 days of warm up before it. Fetch more history" % (R.iso(first), R.iso(t0)))
    if series.bars["M1"][-1].ts < t1 - 7 * 86400:
        raise DataError("the stored M1 bars end %s, before the older block ends %s" % (R.iso(series.bars["M1"][-1].ts), R.iso(t1)))
    ideas = _ideas(series, cfg, a, "select")
    if "current_signal" not in ideas:
        print("NOTE: the current signal was not scanned yet (research scan-signal), so it is not part of this selection.", file=sys.stderr)
    rows = study.table(series, clock, cfg, ideas, t0, t1)
    for r in sorted(rows, key=lambda r: -(r["expectancy_r"] or -9)):
        print(_fmt_row(r))
    pick = study.choose(rows, cfg)
    doc = {"block": [R.iso(t0), R.iso(t1)], "settings": cfg.fingerprint(), "data": _data_hash(series, t0, t1), "rows": rows, "choice": pick,
           "signal_included": "current_signal" in ideas, "made_at_unix": int(time.time())}
    if pick is None:
        print("\nNOTHING IS PROFITABLE on the older block (%s to %s): no configuration has at least %d trades and a positive expectancy in both halves. "
              "Nothing is chosen and the newer block is not touched." % (R.iso(t0), R.iso(t1), cfg.min_trades_to_select))
    else:
        print("\nCHOSEN from %d configurations: %s" % (len(rows), _fmt_row(pick)))
        print("This is the best of %d tries on the same data, so it is flattered by chance. Only the test on the newer block says more." % len(rows))
    _save(os.path.join(a.reports, "research_selection.json"), doc)
    return 0


def cmd_test(a, store):
    cfg = _cfg()
    sel_path = os.path.join(a.reports, "research_selection.json")
    rec_path = os.path.join(a.reports, "research_test_record.json")
    if os.path.exists(rec_path):
        print("REFUSED: the newer block was already tested (%s). It is used once, because every look after the first is a chance to tune to it." % rec_path, file=sys.stderr)
        return 2
    if not os.path.exists(sel_path):
        raise DataError("run `research select` first")
    sel = _load(sel_path)
    if sel["settings"] != cfg.fingerprint():
        raise DataError("config/research.json changed after the selection was made (%s then, %s now). Select again" % (sel["settings"], cfg.fingerprint()))
    pick = sel["choice"]
    if pick is None:
        print("Nothing was chosen on the older block, so there is nothing to test. The newer block stays untouched.")
        return 0
    clock = _clock()
    t0, t1 = R.day_ts(cfg.select_to), R.day_ts(cfg.test_to)
    series = _series(a, t1, clock)
    t1 = min(t1, series.bars["M1"][-1].ts + 60)
    ideas = _ideas(series, cfg, a, "test")
    if pick["strategy"] not in ideas:
        raise DataError("the test offers of the current signal were not scanned: run research scan-signal --only test")
    tp = None if pick["tp_r"] == study.NATIVE else float(pick["tp_r"])
    trades = run(series, clock, cfg, ideas[pick["strategy"]], tp, int(pick["hold_min"]), t0, t1)
    s = stats.summarize(trades, cfg.start_balance, seed=cfg.seed, boot=cfg.bootstrap_resamples)
    label, why = stats.verdict(s, 100)
    wk = study.weekly(trades)
    rec = {"run_at_unix": int(time.time()), "chosen": pick["key"], "block": [R.iso(t0), R.iso(t1)], "settings": cfg.fingerprint(),
           "data": _data_hash(series, t0, t1), "trades": s.get("trades", 0), "net_pnl": s.get("net_pnl"), "expectancy_r": s.get("expectancy_r"), "verdict": label}
    doc = {"chosen": pick, "block": rec["block"], "summary": s, "verdict": [label, why], "weekly": wk, "trades": [dataclasses.asdict(t) for t in trades],
           "by_exit": stats.group(trades, lambda t: t.reason), "by_side": stats.group(trades, lambda t: t.side), "record": rec}
    _save(os.path.join(a.reports, "research_test.json"), doc)
    _save(rec_path, {"note": "The newer block is tested once. This file existing is what stops a second run.", "run": rec})
    n = s.get("trades", 0)
    print("TEST on the newer block %s to %s, chosen: %s" % (rec["block"][0], rec["block"][1], pick["key"]))
    if n:
        ci = s["expectancy_r_ci"]
        print("  %d trades, %d wins (%.1f%%), net $%.2f on $%.0f at %.1f%% risk, %+.3f R per trade%s, worst drawdown %.1f%%" % (
            n, s["wins"], 100 * s["win_rate"], s["net_pnl"], cfg.start_balance, cfg.risk_pct, s["expectancy_r"],
            "" if ci is None else " (95%% interval %+.2f to %+.2f)" % ci, s["max_drawdown_pct"]))
    else:
        print("  no trades")
    print("  verdict: %s. %s" % (label, why))
    print("  profitable on unseen data: %s" % ("YES, net %.2f" % s["net_pnl"] if n and s["net_pnl"] > 0 else "NO"))
    return 0


def register(sub) -> None:
    r = sub.add_parser("research", help="select a strategy on older data, test it once on newer data. Never places anything")
    rs = r.add_subparsers(dest="rcmd", required=True)
    for name, fn, h in (("scan-signal", cmd_scan_signal, "run the real signal engine over both blocks (slow)"),
                        ("select", cmd_select, "older block only: table of every configuration and the pick"),
                        ("test", cmd_test, "newer block, the pick only, once")):
        s = rs.add_parser(name, help=h)
        s.add_argument("--symbol", default="XAUUSD")
        s.add_argument("--source", default=twelvedata.SOURCE)
        s.add_argument("--reports", default=REPORTS)
        if name == "scan-signal":
            s.add_argument("--workers", type=int, default=4)
            s.add_argument("--only", choices=["select", "test"], default=None)
        s.set_defaults(fn=fn)
