"""Paper mode: what the chosen strategy says NOW, logged, and what each signal would have earned, recorded by itself. Nothing is ever placed.

State, all under `state/paper/` (plain files you can read):
  signals.jsonl   one line per check: BUY, SELL or NO TRADE, with the reason, and for a signal the entry, stop and target
  trades.jsonl    one line per finished paper trade, written when the stored bars show how it ended
  open.json       the one signal still open or waiting for its first bar

A paper trade is simulated with the very function the research used (research.sim.fill_why): the order reaches the terminal `delay_s` after
the signal and fills at the open of that minute at the ask (buy) or bid (sell), the stop fills worse by the slippage allowance, the target
fills at its price, the time exit follows. The numbers on the signal are what to type into the terminal; the paper result uses the next bar's
open, so it can differ by a point or two from what the signal line showed. Risk is `risk_pct` of the paper balance at the stop, in dollars
without lot rounding (the lots shown are rounded down to the lot grid)."""
from __future__ import annotations

import datetime as dt
import json
import os
from typing import Any, Dict, List, Optional

from .backtest.series import Series
from .data.timeframes import Candle
from .research import ideas as ID
from .research.config import ResearchConfig
from .research.sim import UNRESOLVED, allowed, costs_of, fill_why  # noqa: F401  (allowed is used by paper_cli)
from .risk import sizing

UTC = dt.timezone.utc
FRESH_S = 240                       # the last closed M1 bar may be at most 60 + this many seconds old, otherwise the feed is considered stale


def iso(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M UTC")


class Book:
    """The three files, read and appended to."""

    def __init__(self, folder: str):
        self.dir = folder
        os.makedirs(folder, exist_ok=True)
        self.signals_path = os.path.join(folder, "signals.jsonl")
        self.trades_path = os.path.join(folder, "trades.jsonl")
        self.open_path = os.path.join(folder, "open.json")

    @staticmethod
    def _read(path: str) -> List[dict]:
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [json.loads(l) for l in fh if l.strip()]

    @staticmethod
    def _append(path: str, doc: dict) -> None:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(doc, sort_keys=True) + "\n")

    def signals(self) -> List[dict]:
        return self._read(self.signals_path)

    def trades(self) -> List[dict]:
        return self._read(self.trades_path)

    def log_signal(self, doc: dict) -> None:
        self._append(self.signals_path, doc)

    def log_trade(self, doc: dict) -> None:
        self._append(self.trades_path, doc)

    def open(self) -> Optional[dict]:
        if not os.path.exists(self.open_path):
            return None
        with open(self.open_path, encoding="utf-8") as fh:
            return json.load(fh)

    def set_open(self, doc: Optional[dict]) -> None:
        if doc is None:
            if os.path.exists(self.open_path):
                os.remove(self.open_path)
            return
        with open(self.open_path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1, sort_keys=True)

    def balance(self, start: float) -> float:
        return round(start + sum(t["pnl"] for t in self.trades()), 2)


def idea_dict(i: ID.Idea) -> dict:
    return {k: v for k, v in i.__dict__.items()}


def lots_for(ins, cfg: ResearchConfig, balance: float, stop_points: float, risk_pct: Optional[float] = None,
             max_lot: Optional[float] = None) -> Dict[str, Any]:
    """Lots rounded DOWN to the lot grid so the loss at the stop stays inside the budget, with the budget, or why not.
    `risk_pct` replaces the research setting, and `max_lot` is a hard cap on the lots (the loss is then below the budget)."""
    f = ins.fields
    budget = round(balance * (cfg.risk_pct if risk_pct is None else risk_pct) / 100.0, 2)
    try:
        r = sizing.size_trade(stop_points + cfg.spread / 2.0, tick_size=f["tick_size"]["value"], tick_value_per_lot=f["tick_value_per_lot"]["value"],
                              min_lot=f["min_lot"]["value"], lot_step=f["lot_step"]["value"], slippage_points=cfg.stop_slip,
                              commission_per_lot=f["commission_per_lot_round_turn"]["value"], limits=[sizing.Limit("risk", max_loss=budget)])
    except ValueError as exc:
        return {"budget_usd": budget, "lots": 0.0, "note": str(exc)}
    lots, loss, note = r.lots, r.loss_at_lots, r.reason
    if max_lot is not None and lots > max_lot:
        step = f["lot_step"]["value"]
        capped = round(int(max_lot / step + 1e-9) * step, 8)
        loss = round(loss * capped / lots, 2) if lots else loss
        lots, note = capped, "capped at the maximum lot %s" % capped
    return {"budget_usd": budget, "lots": lots, "loss_at_lots_usd": loss, "note": note}


def recent_series(store, symbol: str, source: str, now: int) -> Series:
    """The last bars that had closed by `now`: enough for every indicator of the simple strategies."""
    def last(tf, n):
        return store.get(symbol, source, tf, start=now - n * {"M1": 60, "M15": 900, "H1": 3600}[tf], as_of=now)
    return Series({"M1": last("M1", 6000), "M15": last("M15", 800), "H1": last("H1", 900)})


def settle(book: Book, series: Series, clock, cfg: ResearchConfig, now: int) -> Optional[str]:
    """Close the open paper trade when the stored bars show it ended. Returns a line to print, or None."""
    op = book.open()
    if not op:
        return None
    idea = ID.Idea(**op["idea"])
    tp = op["tp_r"]
    f, why = fill_why(series, clock, idea, costs_of(cfg), tp, op["hold_min"])
    if f is None and why == UNRESOLVED:
        return None                                                       # still open, or the fill bar has not arrived
    book.set_open(None)
    if f is None:
        book.log_trade({"id": op["id"], "strategy": op["strategy"], "side": idea.side, "signal_ts": idea.as_of, "status": "not filled", "pnl": 0.0, "r": 0.0,
                        "note": "the order could not have been placed: price left the entry zone, the stop traded first, or the feed had a hole"})
        return "%s %s NOT FILLED (order could not have been placed)" % (op["strategy"], idea.side.upper())
    ets, entry, stop, target, xts, xpx, reason, r = f
    pnl = round(op["budget_usd"] * r, 2)
    doc = {"id": op["id"], "strategy": op["strategy"], "side": idea.side, "signal_ts": idea.as_of, "signal_time": iso(idea.as_of), "entry_ts": ets, "entry_time": iso(ets),
           "entry": round(entry, 3), "stop": round(stop, 3), "target": round(target, 3), "exit_ts": xts, "exit_time": iso(xts), "exit": round(xpx, 3),
           "reason": reason, "r": round(r, 4), "pnl": pnl, "budget_usd": op["budget_usd"], "lots": op.get("lots"), "status": "closed"}
    book.log_trade(doc)
    return "%s %s CLOSED by %s at %.2f: %+.2f R, %+.2f USD" % (op["strategy"], idea.side.upper(), reason, xpx, r, pnl)


def check(book: Book, series: Series, clock, cfg: ResearchConfig, ins, strategy: str, tp_r: Optional[float], hold_min: int, now: int,
          signal_idea: Optional[ID.Idea] = None, risk_pct: Optional[float] = None, max_lot: Optional[float] = None,
          balance: Optional[float] = None, extra_block: Optional[Any] = None, sizer: Optional[Any] = None,
          max_stop: Optional[float] = None, tp_min_dist: Optional[float] = None) -> Dict[str, Any]:
    """One check of the strategy at `now`. Logs it, and opens a paper trade when there is a signal. Returns the logged line."""
    m1 = series.bars["M1"]
    base = {"checked_ts": now, "checked": iso(now), "strategy": strategy, "tp_r": "native" if tp_r is None else tp_r, "hold_min": hold_min}

    def say(decision: str, reason: str, **extra) -> Dict[str, Any]:
        doc = dict(base, decision=decision, reason=reason, **extra)
        book.log_signal(doc)
        return doc

    if not m1 or now - (m1[-1].ts + 60) > FRESH_S:
        return say("NO TRADE", "the stored prices are stale (last closed bar %s), so nothing can be judged" % (iso(m1[-1].ts) if m1 else "none"))
    op = book.open()
    if op:
        return say("NO TRADE", "a paper trade is still open (%s %s since %s)" % (op["strategy"], op["idea"]["side"].upper(), iso(op["idea"]["as_of"])))
    if not allowed(cfg, clock, now):
        return say("NO TRADE", "outside the trading window (UTC %d:00 to %d:00, market open, weekdays, no new trade %s to %s UTC around the 08:30 New York releases)" % (
            cfg.entry_from_utc, cfg.entry_to_utc, "%02d:%02d" % divmod(cfg.news_skip_from_min, 60), "%02d:%02d" % divmod(cfg.news_skip_to_min, 60)))
    today = dt.datetime.fromtimestamp(now, UTC).date().isoformat()
    n_today = sum(1 for t in book.trades() if t.get("entry_ts") and dt.datetime.fromtimestamp(t["entry_ts"], UTC).date().isoformat() == today)
    if n_today >= cfg.max_trades_per_day:
        return say("NO TRADE", "%d paper trades already taken today, the daily cap" % n_today)
    if signal_idea is not None:
        fresh = [signal_idea]
    else:
        fresh = [i for i in ID.build(strategy, series.bars["M15"], series.bars["H1"], cfg.stop_atr, cfg.min_stop) if now - 300 <= i.as_of <= now]
    if not fresh:
        return say("NO TRADE", "no setup: %s has no signal at the last closed M15 bar" % strategy)
    idea = fresh[-1]
    seen = {s.get("idea_ts") for s in book.signals() if s.get("decision") in ("BUY", "SELL") and s.get("strategy") == strategy}
    if idea.as_of in seen:
        return say("NO TRADE", "the signal of %s was already given" % iso(idea.as_of))
    last = m1[-1]
    h = cfg.spread / 2.0
    buy = idea.side == "buy"
    d = idea.stop_dist if idea.stop_dist is not None else abs(last.close - idea.stop_price)
    stop = idea.stop_price if idea.stop_price is not None else (last.close - d if buy else last.close + d)
    if max_stop is not None and d > max_stop:
        return say("NO TRADE", "the stop (%.2f) is wider than the allowed maximum (%.2f)" % (d, max_stop))
    if tp_r is not None and tp_min_dist is not None and tp_r * d < tp_min_dist:
        tp_r = tp_min_dist / d                                             # the target is never closer than the minimum distance
    target = (last.close + tp_r * d if buy else last.close - tp_r * d) if tp_r is not None else idea.target_price
    entry = last.close + h if buy else last.close - h
    if extra_block is not None:
        why = extra_block(now, hold_min)                                   # e.g. the live news calendar: a reason to stand aside, or None
        if why:
            return say("NO TRADE", why)
    if balance is None:
        balance = book.balance(cfg.start_balance)
    sz = sizer(d) if sizer is not None else lots_for(ins, cfg, balance, d, risk_pct, max_lot)
    if (max_lot is not None or sizer is not None) and sz["lots"] <= 0:
        return say("NO TRADE", "the stop is too wide for the risk budget at the smallest lot: %s" % sz["note"])
    if (max_lot is not None or sizer is not None) and sz.get("loss_at_lots_usd"):
        sz["budget_usd"] = sz["loss_at_lots_usd"]                          # the real risk after rounding and the cap
    op = {"id": "paper-%d" % idea.as_of, "strategy": strategy, "idea": idea_dict(idea), "tp_r": tp_r, "hold_min": hold_min, "budget_usd": sz["budget_usd"], "lots": sz["lots"]}
    book.set_open(op)
    return say(idea.side.upper(), "%s signal" % strategy, tp_r_used=None if tp_r is None else round(tp_r, 3), idea_ts=idea.as_of, entry=round(entry, 3), stop=round(stop, 3), target=None if target is None else round(target, 3),
               stop_points=round(d, 2), risk_usd=sz["budget_usd"], lots=sz["lots"], lots_note=sz["note"], valid_until=iso(idea.as_of + 300),
               hold_until=iso(idea.as_of + 60 + hold_min * 60), price_now=last.close)


def weekly(trades: List[dict], start: float, signals: Optional[List[dict]] = None) -> List[Dict[str, Any]]:
    from .backtest import stats
    by: Dict[str, List[dict]] = {}
    for t in trades:
        if t.get("status") == "closed":
            by.setdefault(stats.week_of(t["exit_ts"]), []).append(t)
    out = []
    for w in sorted(by):
        ts = by[w]
        wins = sum(1 for t in ts if t["pnl"] > 0)
        out.append({"week": w, "trades": len(ts), "wins": wins, "win_rate": round(wins / len(ts), 4), "net_pnl": round(sum(t["pnl"] for t in ts), 2), "r": round(sum(t["r"] for t in ts), 2)})
    return out
