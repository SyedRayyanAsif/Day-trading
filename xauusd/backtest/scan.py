"""Stage 1 of the backtest: ask the REAL signal engine, minute by minute, what it would have proposed.

The signal engine does not depend on the account, so this stage is independent of money. Every open minute of the period
is evaluated with exactly the inputs the live `signal` command builds, using only bars that had closed by that minute.
Two speed-ups change nothing about the answer, and both are tested against the slow route:
  * the per timeframe analysis is remembered while its last bar does not change (an H1 view is the same for 60 minutes)
  * the dollar context is only computed when a candidate reaches the score, which is the only place that reads it

Limits that the replay cannot remove, and the report repeats:
  * the calendar is judged fresh at every minute, because nobody recorded how fresh it was then
  * the dollar index (hourly) is stored only from 2026-09-28, so before that the fundamentals component sees "unknown"
  * prices are Twelve Data MID prices, the spread is a number passed in, not the terminal's"""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import multiprocessing
import os
import sqlite3
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from .. import mtf, signals_cli
from ..config import challenge_blockers, load_challenge, load_instrument
from ..data.clock import MarketClock
from ..data.store import CandleStore
from ..errors import DataError
from ..news import blackout, usd
from ..news.config import load_news_config
from ..news.manual import load_manual
from ..news.store import NewsStore
from ..params import DEFAULT, AnalysisParams
from ..signals.config import SignalConfig
from ..signals.engine import Inputs, evaluate
from .series import Series

UTC = dt.timezone.utc
HISTORY_CALENDAR = "calendar_history_2026.json"


class LazyUsd(dict):
    """{"buy": ..., "sell": ...} whose values are computed on first use. The engine only calls .get(side) and tests truthiness."""

    def __init__(self, store, cfg, now: int):
        super().__init__(buy=None, sell=None)
        self._store, self._cfg, self._now = store, cfg, now

    def get(self, side, default=None):
        if side not in ("buy", "sell"):
            return default
        if dict.__getitem__(self, side) is None:
            dict.__setitem__(self, side, usd.usd_context(self._store, self._cfg, side, self._now))
        return dict.__getitem__(self, side)


@contextmanager
def memoized_analysis():
    """Remember the latest analysis per timeframe. Time only moves forward in a replay, so one entry per timeframe is enough."""
    orig = mtf.full_analysis
    last: Dict[str, Tuple[tuple, dict]] = {}

    def wrapped(candles, tf, p=DEFAULT, clock=None):
        key = (candles[0].ts, candles[-1].ts, len(candles))
        hit = last.get(tf)
        if hit is not None and hit[0] == key:
            return hit[1]
        val = orig(candles, tf, p, clock)
        last[tf] = (key, val)
        return val

    mtf.full_analysis = wrapped
    try:
        yield
    finally:
        mtf.full_analysis = orig


@dataclass
class Context:
    series: Series
    cfg: SignalConfig
    params: AnalysisParams
    ins: Any
    chal: Any
    clock: MarketClock
    news: NewsStore
    news_cfg: Any
    market: CandleStore
    symbol: str
    source: str
    spread: float
    blockers: list
    tfs: List[str]
    balance: Optional[float]


def news_with_history(news_db: str, history_path: Optional[str]) -> NewsStore:
    """An in memory copy of data/news.sqlite with the hand entered history of past releases added next to it."""
    ns = NewsStore(":memory:")
    if os.path.exists(news_db):
        src = sqlite3.connect(news_db)
        try:
            src.backup(ns.conn)
        finally:
            src.close()
    if history_path:
        m = load_manual(history_path)
        ns.merge_source(m.parsed.events, m.parsed.coverage, 0)
    return ns


def coverage_gaps(ns: NewsStore, news_cfg, start: int, end: int) -> List[str]:
    """Required event classes whose calendar does not cover the whole replay span. Replaying over a hole would make the
    news gate say UNKNOWN every minute, which looks like caution but is a missing input."""
    out = []
    for cls, rule in news_cfg.classes.items():
        if not rule.required:
            continue
        spans = sorted((c.start_ts, c.end_ts) for c in ns.coverage(cls))
        lo = start
        for s, e in spans:
            if s <= lo:
                lo = max(lo, e)
        if lo < end:
            out.append("%s (%s) is covered up to %s only" % (cls, rule.title, dt.datetime.fromtimestamp(lo, UTC).strftime("%Y-%m-%d")))
    return out


def load_context(db: str, symbol: str, source: str, spread: float, end_ts: int, history: bool = True, news_config: str = "news.json") -> Context:
    cfgdir = signals_cli.CFG
    cfg = SignalConfig.from_file(os.path.join(cfgdir, "signals.json"))
    params = AnalysisParams.from_file(os.path.join(cfgdir, "analysis.json"))
    ins = load_instrument(os.path.join(cfgdir, "instrument.json"))
    chal = load_challenge(os.path.join(cfgdir, "challenge_fundedgrowx.json"))
    news_cfg = load_news_config(os.path.join(cfgdir, news_config))
    clock = MarketClock.from_file(os.path.join(cfgdir, "market_hours_dukascopy.json"))
    market = CandleStore(db)
    series = Series.load(market, symbol, source, clock, end_ts)
    ns = news_with_history(os.path.join(os.path.dirname(db), "news.sqlite"),
                           os.path.join(cfgdir, HISTORY_CALENDAR) if history else None)
    tfs = list(dict.fromkeys([cfg.context_tf] + list(cfg.bias_tfs) + [cfg.setup_tf, cfg.trigger_tf]))
    try:
        balance = float(chal.fields["phase1.starting_balance"]["value"])
    except (KeyError, TypeError, ValueError):
        balance = None
    return Context(series, cfg, params, ins, chal, clock, ns, news_cfg, market, symbol, source, spread,
                   challenge_blockers(chal), tfs, balance)


def evaluate_at(ctx: Context, now: int):
    """The Decision of the real engine as of `now`, or None when the minute is skipped (market closed, or the M1 window is
    not yet as long as a live call's)."""
    cfg = ctx.cfg
    if not ctx.clock.is_open(now):
        return None
    by_tf = ctx.series.view(now, ctx.tfs, cfg.trigger_tf, cfg.bars_m1, cfg.bars_htf)
    if len(by_tf[cfg.trigger_tf]) < cfg.bars_m1:
        return None
    news = blackout.check(ctx.news, ctx.news_cfg, now, now, cfg.max_hold_minutes)
    return evaluate(Inputs(now, by_tf, ctx.clock, news, LazyUsd(ctx.market, ctx.news_cfg, now), ctx.spread, ctx.ins, ctx.blockers,
                           ctx.params, ctx.balance, "%s %s" % (ctx.source, ctx.symbol), (signals_cli.htf_note(ctx.clock, now),)), cfg)


def scan_range(ctx: Context, t0: int, t1: int) -> Tuple[List[dict], Dict[str, Any]]:
    """Evaluate every minute m with t0 <= m < t1 (t0 on a minute). Returns the proposals and a funnel of why minutes died."""
    funnel: Dict[str, Any] = {"minutes": 0, "skipped": 0, "all_gates_ok": 0, "proposals": 0,
                              "failed_gates": Counter(), "candidate_states": Counter()}
    proposals: List[dict] = []
    with memoized_analysis():
        for now in range(t0, t1, 60):
            funnel["minutes"] += 1
            d = evaluate_at(ctx, now)
            if d is None:
                funnel["skipped"] += 1
                continue
            bad = d.failed
            for g in bad:
                funnel["failed_gates"][g.name] += 1
            if not bad:
                funnel["all_gates_ok"] += 1
                for c in d.candidates:
                    funnel["candidate_states"][c.state] += 1
            if d.proposal is not None:
                funnel["proposals"] += 1
                proposals.append(d.proposal)
    return proposals, funnel


def merge_funnels(parts: List[Dict[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"minutes": 0, "skipped": 0, "all_gates_ok": 0, "proposals": 0, "failed_gates": Counter(), "candidate_states": Counter()}
    for f in parts:
        for k in ("minutes", "skipped", "all_gates_ok", "proposals"):
            out[k] += f[k]
        out["failed_gates"].update(f["failed_gates"])
        out["candidate_states"].update(f["candidate_states"])
    return out


_CTX: Optional[Context] = None


def _work(span: Tuple[int, int]):
    started = time.time()
    p, f = scan_range(_CTX, span[0], span[1])
    return span, p, f, time.time() - started


def chunks(t0: int, t1: int, days: int = 2) -> List[Tuple[int, int]]:
    step = days * 86400
    return [(a, min(a + step, t1)) for a in range(t0, t1, step)]


def scan(ctx: Context, t0: int, t1: int, workers: int = 1, log=None) -> Tuple[List[dict], Dict[str, Any]]:
    """The whole period. With workers > 1 the period is cut into two day chunks run in forked processes that share the loaded bars."""
    global _CTX
    if t0 % 60 or t1 % 60 or t1 <= t0:
        raise ValueError("the period must be whole minutes and not empty")
    gaps = coverage_gaps(ctx.news, ctx.news_cfg, t0, t1)
    if gaps:
        raise DataError("the news calendar does not cover the replay span: %s. Run fetch-calendar, and see config/%s" % ("; ".join(gaps), HISTORY_CALENDAR))
    spans = chunks(t0, t1)
    results = []
    if workers <= 1:
        _CTX = ctx
        for sp in spans:
            r = _work(sp)
            results.append(r)
            if log:
                log("scanned %s to %s: %d proposals in %.0f s" % (_d(sp[0]), _d(sp[1]), len(r[1]), r[3]))
    else:
        _CTX = ctx
        with cf.ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("fork")) as ex:
            for r in ex.map(_work, spans):
                results.append(r)
                if log:
                    log("scanned %s to %s: %d proposals in %.0f s" % (_d(r[0][0]), _d(r[0][1]), len(r[1]), r[3]))
    results.sort(key=lambda r: r[0][0])
    proposals = [p for r in results for p in r[1]]
    proposals.sort(key=lambda p: p["as_of"])
    return proposals, merge_funnels([r[2] for r in results])


def _d(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d")
