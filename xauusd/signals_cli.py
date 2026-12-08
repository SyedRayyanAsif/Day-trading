"""Phase 7 command: the signal engine. It proposes. Nothing here can place an order, and no option skips or loosens a
gate: every threshold lives in config/signals.json.

  python3 -m xauusd.cli signal                     # as of now, on the stored Twelve Data bars
  python3 -m xauusd.cli signal --spread 0.62       # the spread you read in the terminal
  python3 -m xauusd.cli signal --at 2026-12-04T14:20:00Z    # replay: what it would have said then, from stored bars
  python3 -m xauusd.cli signal --json
Exit code 0 only when there is a proposal."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import time

from .config import challenge_blockers, load_challenge, load_instrument
from .data import twelvedata
from .data import htf
from .data.clock import MarketClock
from .data.timeframes import tf_seconds
from .errors import ConfigError, DataError
from .news import blackout, usd
from .news.config import load_news_config
from .news.store import NewsStore
from .params import AnalysisParams
from .signals.config import SignalConfig
from .signals.engine import Inputs, evaluate
from .signals.render import render, to_json_dict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = os.path.join(ROOT, "config")
UTC = dt.timezone.utc


def _ts(text: str) -> int:
    d = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    return int((d if d.tzinfo else d.replace(tzinfo=UTC)).timestamp())


class Built:
    """Everything a caller needs after the signal engine ran."""

    def __init__(self, decision, cfg, ins, chal, clock, now, replay):
        self.decision, self.cfg, self.ins, self.chal, self.clock, self.now, self.replay = decision, cfg, ins, chal, clock, now, replay


def htf_note(clock: MarketClock, now: int) -> str:
    """The note that says where H4 and D1 candles open. The backtest passes the same text, so a replay and a live call match word for word."""
    opens = dt.datetime.fromtimestamp(htf.session_open(now, clock), UTC)
    if getattr(clock, "h4_anchor_utc_hours", None) is not None and getattr(clock, "d1_anchor_utc_hours", None) is not None:
        return "4 hour candles open at 00:00, 04:00, 08:00 UTC and so on and daily candles at 00:00 UTC, as read off the terminal's 4H and 1D axes"
    return ("H4 and D1 candles are built here from H1 bars and open when the market opens (%02d:00 %s, %02d:00 UTC at the moment), as the user says "
            "the terminal's do. That conversion is inferred: check one terminal 1D candle" % (clock.open_hour, str(clock.tz), opens.hour))


def build_decision(db: str, store, symbol: str, source: str, spread, now: int, replay: bool = False) -> Built:
    """Read the stored bars and the news state and run the signal engine as of `now`. Used by `signal` and `risk-check`."""
    cfg = SignalConfig.from_file(os.path.join(CFG, "signals.json"))
    params = AnalysisParams.from_file(os.path.join(CFG, "analysis.json"))
    ins = load_instrument(os.path.join(CFG, "instrument.json"))
    chal = load_challenge(os.path.join(CFG, "challenge_fundedgrowx.json"))
    news_cfg = load_news_config(os.path.join(CFG, "news.json"))
    clock = MarketClock.from_file(os.path.join(CFG, "market_hours_dukascopy.json"))     # observed spot hours, the same clock that validated this feed
    tfs = list(dict.fromkeys([cfg.context_tf] + list(cfg.bias_tfs) + [cfg.setup_tf, cfg.trigger_tf]))
    by_tf = {}
    for tf in tfs:
        if tf in htf.SUPPORTED:
            continue                                                       # built below from H1, so they open when the market opens
        n = cfg.bars_m1 if tf == cfg.trigger_tf else cfg.bars_htf
        by_tf[tf] = store.get(symbol, source, tf, as_of=now)[-n:]
        if not by_tf[tf]:
            raise DataError("no %s bars of %s/%s stored. Run: fetch-twelvedata --days 3 --base M1 --build M5,M15,H1" % (tf, symbol, source))
    wanted = [tf for tf in tfs if tf in htf.SUPPORTED]
    if wanted:
        h1 = store.get(symbol, source, "H1", as_of=now)
        if not h1:
            raise DataError("no H1 bars of %s/%s stored, and %s are built from them. Run: fetch-twelvedata --days 3 --base M1 --build M5,M15,H1" % (
                symbol, source, "/".join(wanted)))
        for tf in wanted:
            per = tf_seconds(tf) // tf_seconds("H1")
            by_tf[tf] = htf.build_htf(h1[-cfg.bars_htf * per:], [tf], now, clock)[tf][-cfg.bars_htf:]
    ns = NewsStore(os.path.join(os.path.dirname(db), "news.sqlite"))
    try:
        news = blackout.check(ns, news_cfg, now, now, cfg.max_hold_minutes)
        usd_ctx = {side: usd.usd_context(store, news_cfg, side, now) for side in ("buy", "sell")}
    finally:
        ns.close()
    try:
        balance = float(chal.fields["phase1.starting_balance"]["value"])
    except (KeyError, TypeError, ValueError):
        balance = None
    d = evaluate(Inputs(now, by_tf, clock, news, usd_ctx, spread, ins, challenge_blockers(chal), params, balance,
                        "%s %s" % (source, symbol), (htf_note(clock, now),)), cfg)
    if replay:
        d.notes.insert(0, "REPLAY of %s: the news calendar freshness and the dollar context are judged as of that time from what is stored now, "
                          "so this is a look at the logic, not a record of what was knowable then" % dt.datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M UTC"))
    return Built(d, cfg, ins, chal, clock, now, replay)


def cmd_signal(a, store):
    replay = bool(a.at)
    now = _ts(a.at) if replay else int(time.time())
    b = build_decision(a.db, store, a.symbol, a.source, a.spread, now, replay)
    d, cfg = b.decision, b.cfg
    terminal_tz = b.ins.fields.get("terminal_timezone", {}).get("value")
    if a.json:
        print(json.dumps(to_json_dict(d), indent=2, sort_keys=True))
    else:
        print(render(d, terminal_tz))
        print("\nSettings: %d of %d numbers are assumptions, fingerprint %s (config/signals.json). Prices are %s, not the FundedGrowX feed." % (
            cfg.status_counts().get("assumed", 0), sum(cfg.status_counts().values()), cfg.fingerprint(), twelvedata.SOURCE))
    return 0 if d.proposal else 1


def register(sub) -> None:
    s = sub.add_parser("signal", help="Phase 7: BUY, SELL or NO TRADE with every gate shown. Proposes only, never places")
    s.add_argument("--symbol", default="XAUUSD")
    s.add_argument("--source", default=twelvedata.SOURCE)
    s.add_argument("--spread", type=float, default=None, help="the spread you read in the terminal, in price points. Without it an assumed spread is used and said so")
    s.add_argument("--at", default=None, help="replay as of this ISO time (UTC if no offset) from stored bars")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_signal)
