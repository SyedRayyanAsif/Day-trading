"""`brief`: one plain reading of gold now (trend on M5, M15 and H1, levels, dollar, NFP and CPI, overall lean, and the signal if there is one).

  python3 -m xauusd.cli brief                   # refresh prices, print the brief once
  python3 -m xauusd.cli brief --no-refresh      # use the stored prices only (works offline)
  python3 -m xauusd.cli brief --every 15        # print a new brief every 15 minutes, and say what changed
  python3 -m xauusd.cli brief --no-signal       # skip the BUY, SELL or NO TRADE block
  python3 -m xauusd.cli brief --json            # the same reading as JSON

It never places, changes or closes an order. The signal block is the `gold` command's answer (Current signal and Range breakout, both
UNPROVEN, see docs/PHASE10_RESEARCH.md). Needs TWELVEDATA_API_KEY in the environment unless --no-refresh is used."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import time
from typing import List, Optional

from . import brief as B
from . import gold_cli as G
from . import paper as P
from .data import twelvedata
from .errors import ConfigError, DataError
from .news import blackout, interpret, usd
from .news.store import NewsStore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(ROOT, "state", "brief")
UTC = dt.timezone.utc
LOOKBACK_S = {"M5": 6 * 86400, "M15": 20 * 86400, "H1": 80 * 86400}
MAX_BARS = 600


def load_bars(store, symbol: str, source: str, now: int) -> dict:
    out = {}
    for tf, span in LOOKBACK_S.items():
        out[tf] = store.get(symbol, source, tf, start=now - span, as_of=now)[-MAX_BARS:]
    return out


def news_inputs(ns: NewsStore, now: int):
    """Upcoming and recently released events as plain dicts, with the hand entered figures where there are any."""
    def row(e, with_values=False):
        d = {"cls": e.cls, "ts": e.ts, "title": e.title}
        if with_values:
            v = ns.values(e.cls, e.day) or {}
            d.update({"forecast": v.get("forecast"), "previous": v.get("previous"), "actual": v.get("actual")})
        return d
    upcoming = [row(e) for e in ns.events(now, now + 14 * 86400)]
    recent = [row(e, True) for e in ns.events(now - B.NEWS_RECENT_H * 3600, now + 1, list(B.RELEASE_CLASSES))]
    return upcoming, recent


def gather(a, store, now: int, with_signal: bool) -> dict:
    """Everything the brief needs, read from the stored data. Returns the reading plus the text parts the renderer prints."""
    g, rcfg, ins, clock, news_cfg = G._setup(a)
    db_dir = os.path.dirname(a.db)
    by_tf = load_bars(store, a.symbol, a.source, now)
    cs = store
    try:
        u = usd.usd_context(cs, news_cfg, None, now)
    except Exception:                                     # missing macro data must not stop the brief
        u = None
    ns = NewsStore(os.path.join(db_dir, "news.sqlite"))
    try:
        upcoming, recent = news_inputs(ns, now)
        bo = blackout.check(ns, news_cfg, now, now, 60)
    finally:
        ns.close()
    news = B.news_view(news_cfg.raw, upcoming, recent, now, lambda cls, f, p, ac: interpret.interpret(news_cfg, cls, f, p, ac))
    b = B.build(by_tf, u, news, now)
    cal = None
    if bo.status == "UNKNOWN":
        cal = "out of date or incomplete (%s). Ask Claude to refresh it" % (bo.reasons[0] if bo.reasons else "unknown")
    elif bo.status == "BLOCKED":
        cal = "BLOCKED now: %s" % bo.reasons[0]
    window = "open" if P.allowed(rcfg, clock, now) else "closed (outside 07:00 to 17:00 UTC, inside the 12:00 to 14:30 UTC skip, or the market is shut)"
    sig = None
    if with_signal:
        book = P.Book(a.gold_state)
        r = G.cycle(a, g, store, book, rcfg, ins, clock, news_cfg, now)
        if r.kind == "TRADE":
            sig = G.render_trade(r.doc, now, G.terminal_tz(), g.pip) + "\n(unproven strategy, see docs/PHASE10_RESEARCH.md)"
        else:
            sig = "NO TRADE" + (" (%s)" % r.why if r.why else "")
    b["_parts"] = {"signal": sig, "window": window, "calendar": cal}
    return b


def show(a, b: dict) -> str:
    p = b["_parts"]
    return B.render(b, G.terminal_tz(), signal_text=p["signal"], window_note=p["window"], calendar_note=p["calendar"])


def save(a, b: dict) -> Optional[dict]:
    os.makedirs(a.state, exist_ok=True)
    path = os.path.join(a.state, "last.json")
    prev = None
    try:
        with open(path, encoding="utf-8") as fh:
            prev = json.load(fh)
    except (OSError, ValueError):
        pass
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(b, fh, default=str)
    with open(os.path.join(a.state, "briefs.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"as_of": b["as_of"], "lean": b["overall"]["lean"], "score": b["overall"]["total"], "price": b["price"]}) + "\n")
    return prev


def refresh(a, g, store, now: int, calendar: bool) -> List[str]:
    notes = []
    G.ensure_history(a, g, store, now)
    err = G.refresh_prices(a)
    if err:
        notes.append("price refresh failed: %s" % err)
    if calendar:
        notes += G.refresh_calendar(a)
    return notes


def run_once(a, store, prev: Optional[dict] = None, calendar: bool = False) -> dict:
    g = G.GoldConfig(os.path.join(G.CFG, "gold.json"))
    notes = []
    if not a.no_refresh:
        notes = refresh(a, g, store, int(time.time()), calendar)
    now = int(time.time())
    b = gather(a, store, now, not a.no_signal)
    for n in notes:
        print("note: " + n, file=sys.stderr, flush=True)
    return b


def cmd_brief(a, store):
    if a.every is None:
        b = run_once(a, store, calendar=a.refresh_news)
        if a.json:
            print(json.dumps(b, default=str, indent=1))
        else:
            print(show(a, b))
        save(a, b)
        return 0
    last_cal = 0.0
    try:
        while True:
            now = time.time()
            try:
                b = run_once(a, store, calendar=now - last_cal >= 6 * 3600)
                last_cal = now if now - last_cal >= 6 * 3600 else last_cal
                prev = save(a, b)
                print("\n" + show(a, b), flush=True)
                for line in B.changes(prev, b):
                    print("CHANGE: " + line, flush=True)
            except (DataError, ConfigError) as exc:
                print("note: %s" % exc, flush=True)
            time.sleep(max(1, a.every) * 60)
    except KeyboardInterrupt:
        print("\nstopped.")
        return 0


def register(sub) -> None:
    s = sub.add_parser("brief", help="plain reading of gold now: M5, M15, H1 trend, levels, dollar, NFP and CPI, overall lean, signal. Never places anything")
    s.add_argument("--symbol", default="XAUUSD")
    s.add_argument("--source", default=twelvedata.SOURCE)
    s.add_argument("--state", default=STATE)
    s.add_argument("--gold-state", dest="gold_state", default=G.STATE)
    s.add_argument("--no-refresh", dest="no_refresh", action="store_true", help="use stored prices only")
    s.add_argument("--no-signal", dest="no_signal", action="store_true")
    s.add_argument("--refresh-news", dest="refresh_news", action="store_true", help="also refresh the Fed and BEA calendar and the dollar context")
    s.add_argument("--every", type=int, default=None, help="minutes between briefs, stays running")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_brief)
