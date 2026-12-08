"""Loader for config/research.json (strict, see xauusd/settings.py)."""
from __future__ import annotations

from typing import Any, Callable, Dict

from ..errors import ConfigError
from ..settings import StrictSettings, num
from ..backtest.config import iso_date


def grid(lo: float, hi: float, integers: bool = False) -> Callable[[Any], bool]:
    ok = num(lo, hi, integers)
    return lambda x: isinstance(x, list) and 1 <= len(x) <= 8 and all(ok(v) for v in x) and len(set(x)) == len(x)


SPEC: Dict[str, Callable[[Any], bool]] = {
    "select_from": iso_date, "select_to": iso_date, "test_to": iso_date,
    "spread": num(0.01, 5), "stop_slip": num(0, 5), "delay_s": num(0, 299, True), "risk_pct": num(0.01, 5), "start_balance": num(100, 10 ** 7),
    "tp_r_grid": grid(0.25, 10), "hold_min_grid": grid(5, 1440, True),
    "stop_atr": num(0.2, 10), "min_stop": num(0.5, 50), "max_trades_per_day": num(1, 50, True),
    "entry_from_utc": num(0, 23, True), "entry_to_utc": num(1, 24, True),
    "news_skip_from_min": num(0, 1439, True), "news_skip_to_min": num(1, 1440, True),
    "min_trades_to_select": num(10, 100000, True), "bootstrap_resamples": num(100, 1000000, True), "seed": num(0, 2 ** 31, True),
}


class ResearchConfig(StrictSettings):
    SPEC = SPEC

    def _check_values(self) -> None:
        if not (self.select_from < self.select_to < self.test_to):
            raise ConfigError("the blocks must run in order: select_from < select_to < test_to")
        if not self.entry_from_utc < self.entry_to_utc:
            raise ConfigError("entry_from_utc must be before entry_to_utc")
        if not self.news_skip_from_min < self.news_skip_to_min:
            raise ConfigError("news_skip_from_min must be before news_skip_to_min")
