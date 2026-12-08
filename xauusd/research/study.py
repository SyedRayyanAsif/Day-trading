"""Select on the older block, test once on the newer block.

`table` runs every strategy at every take profit and time exit of the grid on ONE block and returns plain rows. `choose` applies the rule that
was fixed in advance. The newer block is only ever passed to `table`/`one` by `research_cli test`, after the choice is written to disk."""
from __future__ import annotations

import dataclasses
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..backtest import stats
from ..backtest.series import Series
from .config import ResearchConfig
from .ideas import Idea
from .sim import RTrade, run

NATIVE = "native"


def key_of(strategy: str, tp_r: Optional[float], hold: int) -> str:
    return "%s|tp=%s|hold=%d" % (strategy, NATIVE if tp_r is None else ("%g" % tp_r), hold)


def summary(trades: Sequence[RTrade], cfg: ResearchConfig, boot: int) -> Dict[str, Any]:
    s = stats.summarize(trades, cfg.start_balance, seed=cfg.seed, boot=boot)
    return s


def row(strategy: str, tp_r: Optional[float], hold: int, trades: Sequence[RTrade], cfg: ResearchConfig, t0: int, t1: int, boot: int = 1000) -> Dict[str, Any]:
    s = summary(trades, cfg, boot)
    mid = (t0 + t1) // 2
    a = [t for t in trades if t.entry_ts < mid]
    b = [t for t in trades if t.entry_ts >= mid]
    m = lambda xs: round(sum(t.r for t in xs) / len(xs), 4) if xs else None
    return {"key": key_of(strategy, tp_r, hold), "strategy": strategy, "tp_r": NATIVE if tp_r is None else tp_r, "hold_min": hold,
            "trades": s.get("trades", 0), "win_rate": s.get("win_rate"), "expectancy_r": s.get("expectancy_r"), "net_pnl": s.get("net_pnl"),
            "profit_factor": s.get("profit_factor"), "max_drawdown_pct": s.get("max_drawdown_pct"),
            "expectancy_r_ci": s.get("expectancy_r_ci"), "first_half_r": m(a), "second_half_r": m(b), "first_half_n": len(a), "second_half_n": len(b)}


def settings_for(strategy: str, cfg: ResearchConfig) -> List[Tuple[Optional[float], int]]:
    tps: List[Optional[float]] = list(cfg.tp_r_grid) + ([None] if strategy == "current_signal" else [])
    return [(tp, h) for tp in tps for h in cfg.hold_min_grid]


def table(series: Series, clock, cfg: ResearchConfig, ideas: Dict[str, Sequence[Idea]], t0: int, t1: int) -> List[Dict[str, Any]]:
    rows = []
    for strat, ids in ideas.items():
        for tp, hold in settings_for(strat, cfg):
            rows.append(row(strat, tp, hold, run(series, clock, cfg, ids, tp, hold, t0, t1), cfg, t0, t1))
    return rows


def eligible(r: Dict[str, Any], cfg: ResearchConfig) -> Tuple[bool, str]:
    if r["trades"] < cfg.min_trades_to_select:
        return False, "fewer than %d trades" % cfg.min_trades_to_select
    if not (r["expectancy_r"] is not None and r["expectancy_r"] > 0):
        return False, "expectancy not above zero"
    if r["first_half_r"] is None or r["second_half_r"] is None or r["first_half_r"] <= 0 or r["second_half_r"] <= 0:
        return False, "not above zero in both halves of the older block"
    return True, ""


def choose(rows: Sequence[Dict[str, Any]], cfg: ResearchConfig) -> Optional[Dict[str, Any]]:
    """The eligible row with the highest expectancy in R. None when no configuration earns anything in both halves."""
    ok = [r for r in rows if eligible(r, cfg)[0]]
    return max(ok, key=lambda r: (r["expectancy_r"], r["trades"])) if ok else None


def weekly(trades: Sequence[RTrade]) -> List[Dict[str, Any]]:
    by: Dict[str, List[RTrade]] = {}
    for t in trades:
        by.setdefault(stats.week_of(t.exit_ts), []).append(t)
    out = []
    for w in sorted(by):
        ts = by[w]
        out.append({"week": w, "trades": len(ts), "wins": sum(1 for t in ts if t.pnl > 0), "net_pnl": round(sum(t.pnl for t in ts), 2),
                    "r": round(sum(t.r for t in ts), 2)})
    return out
