"""`gold`: one command that watches live XAUUSD with the Current signal and Range breakout and tells you BUY, SELL or NO TRADE.

  python3 gold.py              # watch all day. A sound and one short block appear when a setup shows up
  python3 gold.py --once       # refresh the prices, answer once, exit (this is what typing "signal" does)

It only PROPOSES. It never places, changes or closes an order. One trade is shown at a time (the next setup waits until the shown trade
would have ended by its stop, target or time exit, judged from the stored prices). The news block stays on (config/news.json, fail
closed) and the command stands aside for the rest of the UTC day after two losses. The stop is at most 100 pips, the target at least 100 pips,
the lot 0.05 or 0.04 (config/gold.json). Settings and their status: config/gold.json.

State is kept in state/gold/ (every check, every finished trade). Needs TWELVEDATA_API_KEY in the environment."""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from . import paper as P
from .config import load_instrument
from .data import twelvedata
from .data.clock import MarketClock
from .errors import ConfigError, DataError
from .news import blackout
from .news.config import load_news_config
from .news.store import NewsStore
from .research.config import ResearchConfig
from .signals_cli import CFG, build_decision
from .research import ideas as ID

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(ROOT, "state", "gold")
UTC = dt.timezone.utc
VALID_S = 300                                    # a proposal is valid for 5 minutes, the same as the signal engine's own expiry
MIN_H1 = 1500                                    # hourly bars the signal engine reads


class GoldConfig:
    def __init__(self, path: str):
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        try:
            v = {k: raw[k]["value"] for k in raw if not k.startswith("_")}
            self.balance = float(v["account_balance"])
            self.pip = float(v["pip_size"])
            self.sl_max_pips = float(v["sl_max_pips"])
            self.tp_min_pips = float(v["tp_min_pips"])
            self.lot_min = float(v["lot_min"])
            self.lot_max = float(v["lot_max"])
            self.lot_step = float(v["lot_step"])
            self.risk_cap_pct = float(v["risk_cap_pct"])
            self.max_losses = int(v["max_losses_per_day"])
            self.strategies = [(s["name"], float(s["tp_r"]), int(s["hold_min"])) for s in v["strategies"]]
            self.check_every = int(v["check_every_s"])
            self.refresh_every = int(v["price_refresh_every_s"])
            self.calendar_hours = float(v["calendar_refresh_hours"])
            self.history_days = int(v["history_days"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ConfigError("config/gold.json is malformed: %s" % exc)
        if not (0 < self.pip <= 1 and 0 < self.sl_max_pips and 0 < self.tp_min_pips and 0 < self.lot_step <= self.lot_min <= self.lot_max <= 100 and 0 < self.risk_cap_pct <= 5
                and self.max_losses >= 1 and self.strategies and self.balance > 0):
            raise ConfigError("config/gold.json has a value out of range")
        for name, tp, hold in self.strategies:
            if name not in list(ID.STRATEGIES) + ["current_signal"] or tp <= 0 or hold <= 0:
                raise ConfigError("config/gold.json: bad strategy %r" % name)


def terminal_tz() -> Any:
    ins = load_instrument(os.path.join(CFG, "instrument.json"))
    try:
        return ZoneInfo(ins.fields["terminal_timezone"]["value"])
    except Exception:
        return UTC


def hhmm(ts: int, tz) -> str:
    return dt.datetime.fromtimestamp(ts, tz).strftime("%H:%M")


def render_trade(doc: dict, now: int, tz, pip: float = 0.10) -> str:
    """Only: the side, entry, SL, TP, lot and how long the signal is valid. Pips and the ratio are in brackets."""
    until = doc["idea_ts"] + VALID_S
    mins = max(0, int((until - now + 59) // 60))
    sl_pips = doc["stop_points"] / pip
    ratio = doc.get("tp_r_used") or 0.0
    return "\n".join([doc["decision"], "  entry  %.2f" % doc["entry"], "  SL     %.2f  (%.0f pips)" % (doc["stop"], sl_pips),
                      "  TP     %.2f  (%.0f pips, 1:%.1f)" % (doc["target"], sl_pips * ratio, ratio),
                      "  lot    %.2f" % doc["lots"], "  valid  until %s (%d min left)" % (hhmm(until, tz), mins)])


def make_sizer(g: "GoldConfig", rcfg: ResearchConfig, ins):
    """The largest lot from lot_max down to lot_min (steps of lot_step) whose loss at the stop fits the risk cap, else no trade. The loss counts the
    stop, half the spread and the stop slip."""
    f = ins.fields
    usd_per_point = f["tick_value_per_lot"]["value"] / f["tick_size"]["value"]
    cap = round(g.balance * g.risk_cap_pct / 100.0, 2)

    def size(d: float) -> Dict[str, Any]:
        per_lot = (d + rcfg.spread / 2.0 + rcfg.stop_slip) * usd_per_point
        n = int(round((g.lot_max - g.lot_min) / g.lot_step))
        for lots in [round(g.lot_max - k * g.lot_step, 8) for k in range(n + 1)]:
            loss = round(lots * per_lot + 1e-9, 2)
            if loss <= cap:
                return {"budget_usd": cap, "lots": lots, "loss_at_lots_usd": loss, "note": "%s lots, the loss at the stop is $%.2f" % (lots, loss)}
        return {"budget_usd": cap, "lots": 0.0, "note": "even %s lots would lose more than the cap of $%.2f at this stop" % (g.lot_min, cap)}
    return size


def alert() -> None:
    """A sound, as loud as the machine allows without installing anything. The terminal bell is always sent."""
    try:
        if sys.platform.startswith("win"):
            import winsound
            for f in (880, 1175, 1568):
                winsound.Beep(f, 250)
        elif sys.platform == "darwin":
            subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"], timeout=5, capture_output=True)
        else:
            for snd in ("/usr/share/sounds/freedesktop/stereo/complete.oga", "/usr/share/sounds/freedesktop/stereo/bell.oga"):
                if os.path.exists(snd):
                    subprocess.run(["paplay", snd], timeout=5, capture_output=True)
                    break
    except Exception:
        pass
    sys.stdout.write("\a\a\a")
    sys.stdout.flush()


def _run(a, args: List[str], timeout: int) -> Optional[str]:
    """Run another command of this package. Returns None when it worked, else a one line reason."""
    try:
        r = subprocess.run([sys.executable, "-m", "xauusd.cli", "--db", a.db] + args, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    except Exception as exc:
        return str(exc)[:160]
    if r.returncode:
        return (r.stderr.strip().splitlines() or ["failed"])[-1][:160]
    return None


def ensure_history(a, g: GoldConfig, store, now: int) -> None:
    """First start: download the history the engine needs. Later starts: only what is missing since the last run."""
    if not os.environ.get(twelvedata.KEY_ENV):
        raise DataError("set %s first (your Twelve Data key), see the steps. Without live prices nothing can be judged" % twelvedata.KEY_ENV)
    m1 = store.get(a.symbol, a.source, "M1", start=now - 4 * 86400, as_of=now)
    h1 = store.get(a.symbol, a.source, "H1", as_of=now)
    if len(h1) >= MIN_H1 and m1 and now - m1[-1].ts < 4 * 86400 - 3600:
        return
    print("Downloading price history (first start only, about 5 to 10 minutes). Please wait...", file=sys.stderr, flush=True)
    err = _run(a, ["fetch-twelvedata", "--days", str(g.history_days), "--base", "M1", "--build", "M5,M15,H1", "--pause", "8", "--max-calls", "120"], 3600)
    if err:
        raise DataError("the price download failed: %s" % err)


def refresh_prices(a) -> Optional[str]:
    return _run(a, ["fetch-twelvedata", "--days", "2", "--base", "M1", "--build", "M5,M15,H1", "--pause", "1"], 300)


def refresh_calendar(a) -> List[str]:
    """Best effort: the Fed and BEA calendar (and the hand entered one), then the dollar context. A failure is reported, never hidden."""
    notes = []
    for args in (["fetch-calendar"], ["fetch-macro"]):
        err = _run(a, args, 180)
        if err:
            notes.append("%s failed: %s" % (args[0], err))
    return notes


def losses_today(book: P.Book, now: int) -> int:
    day = dt.datetime.fromtimestamp(now, UTC).date().isoformat()
    return sum(1 for t in book.trades() if t.get("status") == "closed" and t["pnl"] < 0
               and dt.datetime.fromtimestamp(t["exit_ts"], UTC).date().isoformat() == day)


def news_block(a, news_cfg):
    """The news gate for the simple strategies (the Current signal has its own inside the engine): a reason to stand aside, or None."""
    def f(now: int, hold_min: int) -> Optional[str]:
        ns = NewsStore(os.path.join(os.path.dirname(a.db), "news.sqlite"))
        try:
            st = blackout.check(ns, news_cfg, now, now, hold_min)
        finally:
            ns.close()
        if st.tradable:
            return None
        if st.status == "UNKNOWN":
            return "news calendar out of date or incomplete (%s)" % (st.reasons[0] if st.reasons else "unknown")
        return "news block: %s" % (st.reasons[0] if st.reasons else "a release is close")
    return f


class Result:
    def __init__(self, kind: str, doc: Optional[dict] = None, why: str = "", loud: bool = False, closed: Optional[str] = None):
        self.kind, self.doc, self.why, self.loud, self.closed = kind, doc, why, loud, closed     # kind: TRADE, NO TRADE, STOPPED


def cycle(a, g: GoldConfig, store, book: P.Book, rcfg: ResearchConfig, ins, clock, news_cfg, now: int, fresh_ok: bool = True) -> Result:
    """One look. Settles a finished trade, then looks for ONE setup. `loud` marks a reason the user must know (the command cannot judge)."""
    series = P.recent_series(store, a.symbol, a.source, now)
    m1 = series.bars["M1"]
    done = P.settle(book, series, clock, rcfg, now)
    closed = done.split(" CLOSED by ")[1].split(" at ")[0] if done and " CLOSED by " in done else None
    if losses_today(book, now) >= g.max_losses:
        return Result("STOPPED", why="stopped for today after %d losses" % g.max_losses, loud=True, closed=closed)
    op = book.open()
    if op:
        sigs = [s for s in book.signals() if s.get("decision") in ("BUY", "SELL") and s.get("idea_ts") == op["idea"]["as_of"] and s.get("strategy") == op["strategy"]]
        if sigs and now <= sigs[-1]["idea_ts"] + VALID_S:
            return Result("TRADE", doc=sigs[-1], closed=closed)
        return Result("NO TRADE", why="a trade is still open, no new one until it ends", closed=closed)
    if not m1 or now - (m1[-1].ts + 60) > P.FRESH_S:
        return Result("NO TRADE", why="live prices are not current, cannot judge", loud=True, closed=closed)
    if not P.allowed(rcfg, clock, now):
        return Result("NO TRADE", why="outside the trading window", closed=closed)
    block = news_block(a, news_cfg)
    sizer = make_sizer(g, rcfg, ins)
    stale = None
    for name, tp, hold in g.strategies:
        sig = None
        if name == "current_signal":
            b = build_decision(a.db, store, a.symbol, a.source, rcfg.spread, now)
            offers = ID.from_proposals([b.decision.proposal]) if b.decision.proposal else []
            sig = offers[0] if offers else None
            if sig is None:
                if any("news" in x.name for x in b.decision.failed):
                    st = block(now, hold)
                    stale = stale or (st if st and "out of date" in st else None)
                continue
        doc = P.check(book, series, clock, rcfg, ins, name, tp, hold, now, signal_idea=sig, sizer=sizer, max_stop=g.sl_max_pips * g.pip,
                      tp_min_dist=g.tp_min_pips * g.pip, extra_block=block if name != "current_signal" else None)
        if doc["decision"] in ("BUY", "SELL"):
            return Result("TRADE", doc=doc, loud=False, closed=closed)
        if "out of date" in doc.get("reason", ""):
            stale = stale or doc["reason"]
    if stale:
        return Result("NO TRADE", why="news calendar out of date, ask Claude to refresh it", loud=True, closed=closed)
    return Result("NO TRADE", closed=closed)


def _setup(a):
    g = GoldConfig(os.path.join(CFG, "gold.json"))
    rcfg = ResearchConfig.from_file(os.path.join(CFG, "research.json"))
    ins = load_instrument(os.path.join(CFG, "instrument.json"))
    clock = MarketClock.from_file(os.path.join(CFG, "market_hours_dukascopy.json"))
    news_cfg = load_news_config(os.path.join(CFG, "news.json"))
    return g, rcfg, ins, clock, news_cfg


def cmd_once(a, store):
    g, rcfg, ins, clock, news_cfg = _setup(a)
    now = int(time.time())
    ensure_history(a, g, store, now)
    err = refresh_prices(a)
    if err:
        print("NO TRADE (could not refresh live prices: %s)" % err)
        return 0
    book = P.Book(a.state)
    r = cycle(a, g, store, book, rcfg, ins, clock, news_cfg, int(time.time()))
    if r.kind == "TRADE":
        print(render_trade(r.doc, int(time.time()), terminal_tz(), g.pip))
    else:
        print("NO TRADE" + (" (%s)" % r.why if r.loud else ""))
    return 0


def cmd_watch(a, store):
    g, rcfg, ins, clock, news_cfg = _setup(a)
    tz = terminal_tz()
    book = P.Book(a.state)
    ensure_history(a, g, store, int(time.time()))
    print("Watching XAUUSD (Current signal and Range breakout). Times are terminal time. Nothing is ever placed. Ctrl+C stops.", flush=True)
    last_refresh = last_cal = 0.0
    shown: Optional[str] = None
    quiet = 0
    try:
        while True:
            now = int(time.time())
            try:
                if now - last_cal >= g.calendar_hours * 3600:
                    for n in refresh_calendar(a):
                        print("note: " + n, flush=True)
                    last_cal = now
                if now - last_refresh >= g.refresh_every and (book.open() or P.allowed(rcfg, clock, now)):
                    err = refresh_prices(a)
                    last_refresh = now
                    if err:
                        print("note: price refresh failed: %s" % err, flush=True)
                r = cycle(a, g, store, book, rcfg, ins, clock, news_cfg, int(time.time()))
            except DataError as exc:
                r = Result("NO TRADE", why=str(exc), loud=True)
            stamp = hhmm(now, tz)
            if r.closed:
                print("%s  trade ended by %s, a new one can now be shown" % (stamp, r.closed), flush=True)
            if r.kind == "TRADE":
                key = "%s|%s" % (r.doc.get("strategy"), r.doc.get("idea_ts"))
                if key != shown:
                    shown = key
                    alert()
                    print("\n%s  %s\n" % (stamp, render_trade(r.doc, now, tz, g.pip)), flush=True)
            elif r.kind == "STOPPED":
                if shown != "stopped:" + dt.datetime.fromtimestamp(now, UTC).date().isoformat():
                    shown = "stopped:" + dt.datetime.fromtimestamp(now, UTC).date().isoformat()
                    print("%s  %s. Back tomorrow." % (stamp, r.why), flush=True)
            else:
                msg = "%s  no trade%s" % (stamp, " (%s)" % r.why if r.loud else "")
                if sys.stdout.isatty():
                    sys.stdout.write("\r" + msg + " " * 40)
                    sys.stdout.flush()
                else:
                    quiet += 1
                    if quiet % 15 == 1 or r.loud:
                        print(msg, flush=True)
            time.sleep(g.check_every)
    except KeyboardInterrupt:
        print("\nstopped.")
        return 0


def register(sub) -> None:
    s = sub.add_parser("gold", help="watch live XAUUSD (Current signal + Range breakout): BUY, SELL or NO TRADE with entry, SL, TP, lot. Never places anything")
    s.add_argument("--symbol", default="XAUUSD")
    s.add_argument("--source", default=twelvedata.SOURCE)
    s.add_argument("--state", default=STATE)
    s.add_argument("--once", action="store_true", help="refresh, answer once and exit")
    s.set_defaults(fn=lambda a, store: cmd_once(a, store) if a.once else cmd_watch(a, store))
