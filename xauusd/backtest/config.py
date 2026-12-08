"""Loader for config/backtest.json (strict, see xauusd/settings.py)."""
from __future__ import annotations

import datetime as dt
from typing import Any, Callable, Dict

from ..errors import ConfigError
from ..settings import StrictSettings, num


def iso_date(x: Any) -> bool:
    try:
        return isinstance(x, str) and dt.date.fromisoformat(x).isoformat() == x
    except ValueError:
        return False


def numbers(lo: float, hi: float) -> Callable[[Any], bool]:
    ok = num(lo, hi)
    return lambda x: isinstance(x, list) and 1 <= len(x) <= 8 and all(ok(v) for v in x) and len(set(x)) == len(x)


SPEC: Dict[str, Callable[[Any], bool]] = {
    "dev_from": iso_date, "dev_to": iso_date, "validation_to": iso_date,
    "spread": num(0.01, 5), "entry_slip": num(0, 5), "delay_s": num(0, 299, True),
    "min_trades_for_verdict": num(2, 100000, True), "bootstrap_resamples": num(100, 1000000, True),
    "mc_paths": num(100, 1000000, True), "mc_max_weekdays": num(5, 2000, True), "shuffle_runs": num(50, 100000, True),
    "seed": num(0, 2 ** 31, True),
    "sens_spreads": numbers(0.01, 5), "sens_delays_s": numbers(0, 299), "sens_stop_slips": numbers(0, 5), "sens_holds_min": numbers(1, 1440), "sens_risk_pcts": numbers(0.01, 5),
}


class BacktestConfig(StrictSettings):
    SPEC = SPEC

    def _check_values(self) -> None:
        if not (self.dev_from < self.dev_to < self.validation_to):
            raise ConfigError("the periods must run in order: dev_from < dev_to < validation_to")
