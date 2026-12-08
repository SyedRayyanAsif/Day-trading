"""Paper mode commands. They read stored prices and write only files under state/paper. They never place, change or cancel anything.

  python3 -m xauusd.cli paper check [--refresh]     # now: BUY, SELL or NO TRADE with entry, stop and target; settles finished paper trades
  python3 -m xauusd.cli paper run --every 60        # the same, every minute, until stopped
  python3 -m xauusd.cli paper weekly                # trades, win rate and profit or loss per week
  python3 -m xauusd.cli paper status

The strategy is the one `research select` picked on the older block (reports/research_selection.json), or one named with --strategy, and then
it is labelled UNPROVEN. --refresh downloads the last two days of one minute bars from Twelve Data first (needs TWELVEDATA_API_KEY in the
environment). Without fresh bars the answer is NO TRADE, never a guess."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

from . import paper as P
from .config import load_instrument
from .data import twelvedata
from .data.clock import MarketClock
from .errors import DataError
from .research import ideas as ID
from .research import study
from .research.config import ResearchConfig
from .signals_cli import CFG, build_decision

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(ROOT, "state", "paper")
REPORTS = os.path.join(ROOT, "reports")
NATIVE = study.NATIVE
_LAST = [0]


def _setup(a):
    cfg = ResearchConfig.from_file(os.path.join(CFG, "research.json"))
    if a.strategy:
        tp = None if a.tp == NATIVE else float(a.tp)
        return cfg, a.strategy, tp, int(a.hold), False
    path = os.path.join(a.reports, "research_selection.json")
    if not os.path.exists(path):
        raise DataError("no strategy yet: run `research select` first, or name one with --strategy (then it is UNPROVEN)")
    with open(path, encoding="utf-8") as fh:
        pick = json.load(fh).get("choice")
    if not pick:
        raise DataError("the research found nothing profitable on the older block, so no strategy was chosen. To watch one anyway: --strategy NAME --tp 2 --hold 120 (UNPROVEN)")
    return cfg, pick["strategy"], (None if pick["tp_r"] == NATIVE else float(pick["tp_r"])), int(pick["hold_min"]), True


def _refresh(a) -> None:
    if not os.environ.get(twelvedata.KEY_ENV):
        print("note: --refresh needs %s in the environment, so the stored prices were not updated" % twelvedata.KEY_ENV, file=sys.stderr)
        return
    r = subprocess.run([sys.executable, "-m", "xauusd.cli", "--db", a.db, "fetch-twelvedata", "--days", "2", "--base", "M1", "--build", "M5,M15,H1", "--pause", "1"],
                       cwd=ROOT, capture_output=True, text=True, timeout=300)
    if r.returncode:
        print("note: the refresh failed, so the stored prices may be stale: %s" % (r.stderr.strip().splitlines() or ["?"])[-1][:200], file=sys.stderr)


def render_signal(doc: dict, proven: bool) -> str:
    out = ["XAUUSD paper  %s  strategy %s%s" % (doc["checked"], doc["strategy"], "" if proven else "  (UNPROVEN: picked by hand, not by the research)")]
    out.append("DECISION: %s" % doc["decision"])
    if doc["decision"] in ("BUY", "SELL"):
        out.append("  entry   %s  (market, about; paper fills at the next minute's open)" % doc["entry"])
        out.append("  stop    %s   (%.2f points)" % (doc["stop"], doc["stop_points"]))
        out.append("  target  %s   (take profit %s R, time exit after %d minutes: %s)" % (doc["target"], doc["tp_r"], doc["hold_min"], doc["hold_until"]))
        out.append("  risk    $%.2f (%s lots rounded down, %s)" % (doc["risk_usd"], doc["lots"], doc["lots_note"]))
        out.append("  place it by hand within 5 minutes (until %s) and only if the terminal spread is normal. Nothing is placed for you." % doc["valid_until"])
    else:
        out.append("  " + doc["reason"])
    return "\n".join(out)


def one_check(a, store, now: int) -> int:
    cfg, strat, tp, hold, proven = _setup(a)
    ins = load_instrument(os.path.join(CFG, "instrument.json"))
    clock = MarketClock.from_file(os.path.join(CFG, "market_hours_dukascopy.json"))
    book = P.Book(a.state)
    if a.refresh and (now - _LAST[0] >= a.refresh_every or not _LAST[0]):
        if book.open() or P.allowed(cfg, clock, now):                    # outside the trading window nothing new can start, so no request is spent
            _refresh(a)
            _LAST[0] = now
    series = P.recent_series(store, a.symbol, a.source, now)
    done = P.settle(book, series, clock, cfg, now)
    if done:
        print("  result: " + done)
    sig = None
    if strat == "current_signal":
        b = build_decision(a.db, store, a.symbol, a.source, cfg.spread, now)
        offers = ID.from_proposals([b.decision.proposal]) if b.decision.proposal else []
        sig = offers[0] if offers else None
        if sig is None:
            book.log_signal({"checked_ts": now, "checked": P.iso(now), "strategy": strat, "tp_r": NATIVE, "hold_min": hold, "decision": "NO TRADE",
                                   "reason": "the signal engine says NO TRADE" + ("" if not b.decision.failed else ": " + ", ".join(g.name for g in b.decision.failed))})
            print("DECISION: NO TRADE (the signal engine says so, run `signal` to see every gate)")
            return 0
    doc = P.check(book, series, clock, cfg, ins, strat, tp, hold, now, signal_idea=sig)
    print(render_signal(doc, proven))
    return 0


def cmd_check(a, store):
    return one_check(a, store, int(a.at) if a.at else int(time.time()))


def cmd_run(a, store):
    print("paper run every %d s. Ctrl+C stops it. Nothing is ever placed." % a.every, file=sys.stderr)
    try:
        while True:
            try:
                one_check(a, store, int(time.time()))
            except DataError as exc:
                print("error: %s" % exc, file=sys.stderr)
            time.sleep(a.every)
    except KeyboardInterrupt:
        return 0


def cmd_weekly(a, store):
    cfg = ResearchConfig.from_file(os.path.join(CFG, "research.json"))
    book = P.Book(a.state)
    trades = [t for t in book.trades() if t.get("status") == "closed"]
    sigs = book.signals()
    n = {k: sum(1 for s in sigs if s["decision"] == k) for k in ("BUY", "SELL", "NO TRADE")}
    print("PAPER WEEKLY SUMMARY  (start balance $%.0f, risk %.1f%% per trade, no real orders)" % (cfg.start_balance, cfg.risk_pct))
    rows = P.weekly(trades, cfg.start_balance)
    if not rows:
        print("  no finished paper trades yet. Signals logged so far: %d BUY, %d SELL, %d NO TRADE checks" % (n["BUY"], n["SELL"], n["NO TRADE"]))
        return 0
    print("  %-12s %6s %5s %8s %12s %8s" % ("week of", "trades", "wins", "win rate", "profit/loss", "R"))
    for r in rows:
        print("  %-12s %6d %5d %7.0f%% %+12.2f %+8.2f" % (r["week"], r["trades"], r["wins"], 100 * r["win_rate"], r["net_pnl"], r["r"]))
    w, tot = sum(r["wins"] for r in rows), sum(r["trades"] for r in rows)
    pnl = sum(r["net_pnl"] for r in rows)
    print("  %-12s %6d %5d %7.0f%% %+12.2f %+8.2f" % ("ALL", tot, w, 100 * w / tot, pnl, sum(r["r"] for r in rows)))
    print("  balance now $%.2f. Signals logged: %d BUY, %d SELL, %d NO TRADE checks" % (book.balance(cfg.start_balance), n["BUY"], n["SELL"], n["NO TRADE"]))
    if tot < 100:
        print("  Only %d trades: too few to say whether the strategy works." % tot)
    return 0


def cmd_status(a, store):
    book = P.Book(a.state)
    op = book.open()
    print("open paper trade: %s" % ("none" if not op else "%s %s signalled %s" % (op["strategy"], op["idea"]["side"].upper(), P.iso(op["idea"]["as_of"]))))
    for s in book.signals()[-5:]:
        print("  %s  %-8s %s" % (s["checked"], s["decision"], s["reason"] if s["decision"] == "NO TRADE" else "entry %s stop %s target %s" % (s["entry"], s["stop"], s["target"])))
    return 0


def register(sub) -> None:
    p = sub.add_parser("paper", help="paper mode: BUY, SELL or NO TRADE now, logged, results recorded by itself. Never places anything")
    ps = p.add_subparsers(dest="pcmd", required=True)
    for name, fn, h in (("check", cmd_check, "one check now"), ("run", cmd_run, "check every minute"), ("weekly", cmd_weekly, "trades, win rate, profit or loss per week"),
                        ("status", cmd_status, "the open paper trade and the last checks")):
        s = ps.add_parser(name, help=h)
        s.add_argument("--symbol", default="XAUUSD")
        s.add_argument("--source", default=twelvedata.SOURCE)
        s.add_argument("--reports", default=REPORTS)
        s.add_argument("--state", default=STATE)
        s.add_argument("--strategy", default=None, choices=list(ID.STRATEGIES) + ["current_signal"])
        s.add_argument("--tp", default="2.0", help="take profit in R, or native (current signal only), used with --strategy")
        s.add_argument("--hold", default="120", help="time exit in minutes, used with --strategy")
        s.add_argument("--refresh", action="store_true")
        s.add_argument("--refresh-every", type=int, default=180, help="seconds between downloads while running (the free plan allows 800 requests a day)")
        s.add_argument("--at", default=None, help="check as of this epoch second (for tests and replays)")
        if name == "run":
            s.add_argument("--every", type=int, default=60)
        s.set_defaults(fn=fn)
