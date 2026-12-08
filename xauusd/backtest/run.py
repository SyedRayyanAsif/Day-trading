"""One backtest period from end to end: scan, simulate, summarise, then the Monte Carlo and shuffle checks. Pure data in and
out (no printing, no files), so the command line and the tests share it."""
from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..errors import DataError
from . import montecarlo, scan as S, shuffle, stats
from .config import BacktestConfig
from .sim import Costs, SimResult, simulate

UTC = dt.timezone.utc


def day_ts(text: str) -> int:
    return int(dt.datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp())


def iso(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M")


def data_end(ctx: S.Context) -> int:
    """The minute after the last stored M1 bar: the first moment nothing is known about."""
    return ctx.series.bars["M1"][-1].ts + 60


def bounds(b: BacktestConfig, end_ts: int) -> Dict[str, Tuple[int, int]]:
    a, c, d = day_ts(b.dev_from), day_ts(b.dev_to), day_ts(b.validation_to)
    return {"dev": (a, c), "validation": (c, d), "final": (d, end_ts // 60 * 60)}


def costs_from(b: BacktestConfig, risk_cfg, **over) -> Costs:
    base = Costs(spread=b.spread, entry_slip=b.entry_slip, stop_slip=risk_cfg.slippage_allowance, delay_s=b.delay_s)
    return dataclasses.replace(base, **over) if over else base


def weekdays(t0: int, t1: int) -> List[str]:
    out, d = [], dt.datetime.fromtimestamp(t0, UTC).date()
    end = dt.datetime.fromtimestamp(t1 - 1, UTC).date()
    while d <= end:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


def trade_dict(t) -> Dict[str, Any]:
    d = dataclasses.asdict(t)
    d["r"] = round(t.r, 4)
    d["hold_min"] = round(t.hold_min, 1)
    return d


def simulate_period(ctx: S.Context, proposals: Sequence[dict], t0: int, costs: Costs, risk_cfg, hold_min: int, start: float) -> SimResult:
    return simulate(list(proposals), ctx.series, costs, risk_cfg=risk_cfg, ins=ctx.ins, chal=ctx.chal, blockers=ctx.blockers, clock=ctx.clock,
                    params=ctx.params, hold_min=hold_min, start=start, t0=t0)


def challenge_params(chal, phase: str) -> Dict[str, float]:
    g = lambda n: chal.fields["phase%s.%s" % (phase, n)]["value"]
    return {"target_pct": g("profit_target_pct"), "daily_pct": g("daily_loss_pct"), "overall_pct": g("overall_loss_pct"), "min_days": g("min_trading_days")}


def sensitivity(ctx: S.Context, proposals: Sequence[dict], t0: int, base: Costs, b: BacktestConfig, risk_cfg, hold_min: int, start: float) -> List[Dict[str, Any]]:
    """Move one cost or risk number at a time. The signal's own spread input is NOT moved here (that needs a rescan): it moves
    only how much the fills and exits cost, as if the real spread were different from the one the signal was told."""
    rows = []

    def one(knob: str, value, costs: Costs, cfg, hold: int = hold_min) -> None:
        r = simulate_period(ctx, proposals, t0, costs, cfg, hold, start)
        s = stats.summarize(r.trades, start, seed=b.seed, boot=500)
        rows.append({"knob": knob, "value": value, "trades": s.get("trades", 0), "net_pnl": s.get("net_pnl", 0.0), "win_rate": s.get("win_rate"),
                     "expectancy_r": s.get("expectancy_r"), "max_drawdown_pct": s.get("max_drawdown_pct"),
                     "passed": sum(1 for a in r.attempts if a.result == "passed"), "breached": sum(1 for a in r.attempts if a.result == "breached")})

    for v in b.sens_spreads:
        one("execution spread", v, dataclasses.replace(base, spread=v), risk_cfg)
    for v in b.sens_delays_s:
        one("order delay (s)", v, dataclasses.replace(base, delay_s=v), risk_cfg)
    for v in b.sens_stop_slips:
        one("stop slippage", v, dataclasses.replace(base, stop_slip=v), risk_cfg)
    for v in b.sens_holds_min:
        one("max hold (min)", v, base, risk_cfg, hold=v)
    for v in b.sens_risk_pcts:
        one("risk per trade (%)", v, base, risk_cfg.with_values(risk_per_trade_pct=v))
    return rows


def run_period(ctx: S.Context, name: str, t0: int, t1: int, b: BacktestConfig, risk_cfg, *, workers: int = 1, log=None,
               do_sensitivity: bool = False, proposals: Optional[List[dict]] = None, funnel: Optional[dict] = None,
               spread: Optional[float] = None) -> Dict[str, Any]:
    if t1 <= t0:
        raise DataError("period %s is empty (%s to %s): the data does not reach it" % (name, iso(t0), iso(t1)))
    hold = ctx.cfg.max_hold_minutes
    start = float(ctx.chal.fields["phase1.starting_balance"]["value"])
    if proposals is None:
        proposals, funnel = S.scan(ctx, t0, t1, workers=workers, log=log)
    costs = costs_from(b, risk_cfg) if spread is None else costs_from(b, risk_cfg, spread=spread)
    res = simulate_period(ctx, proposals, t0, costs, risk_cfg, hold, start)
    summ = stats.summarize(res.trades, start, seed=b.seed, boot=b.bootstrap_resamples)
    label, why = stats.verdict(summ, b.min_trades_for_verdict)
    days = weekdays(t0, t1)
    date_of = lambda ts: dt.datetime.fromtimestamp(ts, UTC).date().isoformat()
    dres = montecarlo.day_results(res.trades, days, date_of)
    mc = {ph: montecarlo.run_paths(dres, start=start, paths=b.mc_paths, max_days=b.mc_max_weekdays, seed=b.seed, **challenge_params(ctx.chal, ph))
          for ph in ("1", "2")}
    by_fp = {p["fingerprint"]: p for p in proposals}
    taken = [(by_fp[t.fingerprint], ctx.series.first_after("M1", t.entry_ts)) for t in res.trades]
    sh = shuffle.timing_test(ctx.series, ctx.clock, [p for p, _ in taken], [i for _, i in taken], costs, hold, t0, t1,
                             n=b.shuffle_runs, seed=b.seed + 6)
    out: Dict[str, Any] = {
        "period": name, "from": iso(t0), "to": iso(t1), "weekdays": len(days), "starting_balance": start,
        "costs": dataclasses.asdict(costs), "hold_minutes": hold,
        "funnel": {k: (dict(v) if hasattr(v, "items") else v) for k, v in (funnel or {}).items()},
        "offers": res.offers, "skips": dict(res.skips), "trades": [trade_dict(t) for t in res.trades],
        "attempts": [{"index": a.index, "start": iso(a.start_ts + 1), "result": a.result, "trades": len(a.trades),
                      "end_balance": a.end_balance, "end": iso(a.end_ts) if a.end_ts else None} for a in res.attempts],
        "summary": summ, "verdict": [label, why],
        "by_side": stats.group(res.trades, lambda t: t.side), "by_setup": stats.group(res.trades, lambda t: t.kind),
        "by_exit": stats.group(res.trades, lambda t: t.reason), "by_week": stats.group(res.trades, lambda t: stats.week_of(t.exit_ts)),
        "montecarlo": mc, "shuffle": sh,
        "settings": {"backtest": b.fingerprint(), "signals": ctx.cfg.fingerprint(), "risk": risk_cfg.fingerprint()},
    }
    if do_sensitivity:
        out["sensitivity"] = sensitivity(ctx, proposals, t0, costs, b, risk_cfg, hold, start)
    return out
