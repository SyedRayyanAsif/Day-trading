"""A Monte Carlo estimate of how a challenge attempt would go, from the days a backtest produced.

Method: resample whole weekdays WITH replacement from the period (days with no trade included, so a quiet day costs
time exactly as it did), apply each day's trade results in order to a fresh account, and stop at the first of
  pass     balance at or above the target with at least `min_days` days that had a trade
  breach   balance at or below the static overall floor, or the day's loss from its starting balance at or above the daily limit
  cap      `max_days` weekdays without either
The limits come from config/challenge_fundedgrowx.json. The firm's real daily reset time and loss basis are UNKNOWN, so the
daily limit here is measured from the day's starting balance on closed results only, which is a simplification.

What this is not: a prediction. It reuses the period's own days, so it cannot know a regime the period did not contain,
and with few days the answer is only as good as those days. Seeded, so a run can be repeated."""
from __future__ import annotations

import random
from typing import Dict, List, Sequence

from .stats import quantile


def run_paths(days: Sequence[Sequence[float]], *, start: float, target_pct: float, daily_pct: float, overall_pct: float, min_days: int,
              paths: int, max_days: int, seed: int) -> Dict[str, object]:
    if not days:
        return {"paths": 0}
    rng = random.Random(seed)
    target = start * (1 + target_pct / 100.0)
    floor = start * (1 - overall_pct / 100.0)
    daily = start * daily_pct / 100.0
    passed, breached, capped = 0, 0, 0
    pass_days: List[int] = []
    for _ in range(paths):
        bal, traded = start, 0
        end = None
        for d in range(1, max_days + 1):
            day = days[rng.randrange(len(days))]
            if day:
                traded += 1
            day_start = bal
            for x in day:
                bal += x
                if bal <= floor + 1e-9 or day_start - bal >= daily - 1e-9:
                    end = "breach"
                    break
                if bal >= target - 1e-9 and traded >= min_days:
                    end = "pass"
                    break
            if end:
                break
        if end == "pass":
            passed += 1
            pass_days.append(d)
        elif end == "breach":
            breached += 1
        else:
            capped += 1
    pass_days.sort()
    q = lambda f: quantile(pass_days, f)
    return {"paths": paths, "pass": passed / paths, "breach": breached / paths, "unfinished": capped / paths,
            "weekdays_to_pass_median": q(0.5), "weekdays_to_pass_p90": q(0.9), "max_days": max_days, "seed": seed,
            "days_sampled_from": len(days), "days_with_trades": sum(1 for d in days if d)}


def day_results(trades: Sequence, weekdays: Sequence[str], date_of) -> List[List[float]]:
    """Per weekday, the pnl of the trades closed that day, in order. `weekdays` is every Monday to Friday of the period."""
    by: Dict[str, List[float]] = {d: [] for d in weekdays}
    for t in sorted(trades, key=lambda t: (t.exit_ts, t.id)):
        d = date_of(t.exit_ts)
        if d in by:
            by[d].append(t.pnl)
    return [by[d] for d in weekdays]
