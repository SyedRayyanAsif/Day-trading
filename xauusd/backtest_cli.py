"""Phase 9 command: the backtest. It replays the real signal engine and the real risk engine over stored bars. It never places
anything, and it changes no setting.

  python3 -m xauusd.cli backtest --period dev --workers 4
  python3 -m xauusd.cli backtest --period validation --sensitivity
  python3 -m xauusd.cli backtest --period dev --rescan-spreads 0.3,0.8
  python3 -m xauusd.cli backtest --period final            # ONCE. A second run is refused unless --repeat-final is given and is recorded

Periods and every number of the method are in config/backtest.json. Reports are written to reports/backtest_<period>.json."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import subprocess
import sys
import time

from .backtest import run as R
from .backtest import scan as S
from .backtest import selfcheck
from .backtest.config import BacktestConfig
from .backtest.report import render
from .config import load_challenge
from .data import twelvedata
from .errors import DataError
from .risk.config import RiskConfig
from .signals_cli import CFG

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORTS = os.path.join(ROOT, "reports")
FINAL_RECORD = "final_test_record.json"


def _git_head() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def data_fingerprint(ctx: S.Context, t0: int, t1: int) -> dict:
    """What bars the run saw, so a repeat can tell whether the data changed."""
    bars = [c for c in ctx.series.bars["M1"] if t0 <= c.ts < t1]
    h = hashlib.sha256(",".join("%d:%.3f" % (c.ts, c.close) for c in bars).encode()).hexdigest()[:16]
    return {"m1_bars": len(bars), "first": R.iso(bars[0].ts) if bars else None, "last": R.iso(bars[-1].ts) if bars else None, "hash": h}


def _save(path: str, doc: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, sort_keys=True, default=str)
        fh.write("\n")


def cmd_backtest(a, store):
    b = BacktestConfig.from_file(os.path.join(CFG, "backtest.json"))
    risk_cfg = RiskConfig.from_file(os.path.join(CFG, "risk.json"))
    names = ["dev", "validation"] if a.period == "all" else [a.period]
    record_path = os.path.join(a.reports, FINAL_RECORD)
    if "final" in names and os.path.exists(record_path) and not a.repeat_final:
        print("REFUSED: the final period was already run (%s). It is used once, because every look after the first is a chance to "
              "tune to it. To run it again anyway, pass --repeat-final: the repeat is recorded in the same file." % record_path, file=sys.stderr)
        return 2
    def log(msg): print("  " + msg, file=sys.stderr, flush=True)
    log("loading bars and calendars")
    ctx = S.load_context(a.db, a.symbol, a.source, b.spread, 2 ** 31 - 1)
    bounds = R.bounds(b, R.data_end(ctx))
    for name in names:
        t0, t1 = bounds[name]
        started = time.time()
        log("%s: %s to %s" % (name, R.iso(t0), R.iso(t1)))
        res = R.run_period(ctx, name, t0, t1, b, risk_cfg, workers=a.workers, log=log, do_sensitivity=a.sensitivity)
        if a.selftest:
            taken = [int(x["offer_ts"]) for x in res["trades"]]
            mins = selfcheck.sample_minutes(ctx, t0, t1, a.selftest, b.seed, taken[:20])
            res["lookahead_check"] = selfcheck.lookahead_check(ctx, mins)
        text = render(res)
        lk = res.get("lookahead_check")
        if lk:
            text += "\n\nLOOK AHEAD CHECK: %d of %d sampled minutes gave an identical decision when every later bar was deleted%s" % (
                lk["identical"], lk["checked"], "" if lk["identical"] == lk["checked"] else ". DIFFERENT at %s: this is a bug" % lk["different_at"])
        print(text)
        for sp in a.rescan_spreads:
            c2 = dataclasses.replace(ctx, spread=sp)
            props, fun = S.scan(c2, t0, t1, workers=a.workers, log=log)
            r2 = R.run_period(c2, name, t0, t1, b, risk_cfg, proposals=props, funnel=fun, spread=sp)
            s2 = r2["summary"]
            print("\nRESCAN with the signal engine told the spread is %.2f (and fills costing it): %d proposals, %d offers, %d trades, net %.2f, %+.3f R per trade, verdict %s" % (
                sp, fun["proposals"], r2["offers"], s2.get("trades", 0), s2.get("net_pnl", 0.0), s2.get("expectancy_r", 0.0), r2["verdict"][0]))
            res.setdefault("rescans", {})[str(sp)] = {k: r2[k] for k in ("offers", "summary", "verdict", "attempts")}
        res["elapsed_s"] = round(time.time() - started, 1)
        if not a.no_save:
            _save(os.path.join(a.reports, "backtest_%s.json" % name), res)
        if name == "final" and not a.no_save:
            rec = {}
            if os.path.exists(record_path):
                with open(record_path, encoding="utf-8") as fh:
                    rec = json.load(fh)
            runs = rec.get("runs", [])
            runs.append({"run_at_unix": int(time.time()), "repeat": len(runs), "git_head": _git_head(), "period": [res["from"], res["to"]],
                         "data": data_fingerprint(ctx, t0, t1), "settings": res["settings"], "trades": res["summary"].get("trades", 0),
                         "net_pnl": res["summary"].get("net_pnl"), "expectancy_r": res["summary"].get("expectancy_r"), "verdict": res["verdict"][0]})
            _save(record_path, {"note": "The final period is run once. A second entry means it was run again on purpose.", "runs": runs})
    return 0


def register(sub) -> None:
    s = sub.add_parser("backtest", help="Phase 9: replay the signal and risk engines over stored bars. Never places anything")
    s.add_argument("--period", choices=["dev", "validation", "final", "all"], default="dev", help="all means dev and validation, never final")
    s.add_argument("--symbol", default="XAUUSD")
    s.add_argument("--source", default=twelvedata.SOURCE)
    s.add_argument("--workers", type=int, default=4)
    s.add_argument("--sensitivity", action="store_true", help="also move the spread, delay, stop slippage and risk size one at a time")
    s.add_argument("--rescan-spreads", type=lambda t: [float(x) for x in t.split(",") if x], default=[], help="also run the signal engine again with these spreads, e.g. 0.3,0.8")
    s.add_argument("--selftest", type=int, default=20, help="minutes sampled for the look ahead check, 0 to skip")
    s.add_argument("--reports", default=REPORTS)
    s.add_argument("--no-save", action="store_true")
    s.add_argument("--repeat-final", action="store_true")
    s.set_defaults(fn=cmd_backtest)
