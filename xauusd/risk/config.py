"""Loader for config/risk.json (strict, see xauusd/settings.py)."""
from __future__ import annotations

from typing import Any, Callable, Dict

from ..errors import ConfigError
from ..settings import StrictSettings, boolean, num


def hours(x: Any) -> bool:
    return (isinstance(x, list) and 1 <= len(x) <= 24 and all(isinstance(h, int) and not isinstance(h, bool) and 0 <= h <= 23 for h in x)
            and len(set(x)) == len(x))


SPEC: Dict[str, Callable[[Any], bool]] = {
    "risk_per_trade_pct": num(0.01, 5),
    "internal_daily_stop_pct": num(0.1, 5),
    "internal_overall_stop_pct": num(0.1, 8),
    "firm_margin_pct": num(0, 5),
    "max_open_ideas": num(1, 5, True),
    "max_consecutive_losses": num(1, 10, True),
    "lockout_hours": num(1, 168),
    "max_spread": num(0.01, 50),
    "require_measured_spread": boolean,
    "slippage_allowance": num(0, 20),
    "assumed_commission_per_lot": num(0, 100),
    "lots_cap": num(0.01, 100),
    "snapshot_max_age_minutes": num(1, 1440),
    "ledger_tolerance_usd": num(0, 100),
    "pnl_tolerance_usd": num(0, 1000),
    "daily_boundaries_utc": hours,
}


class RiskConfig(StrictSettings):
    SPEC = SPEC

    def _check_values(self) -> None:
        if self.risk_per_trade_pct > self.internal_daily_stop_pct:
            raise ConfigError("risk_per_trade_pct is above the internal daily stop, so one trade could end the day")
        if self.internal_daily_stop_pct > self.internal_overall_stop_pct:
            raise ConfigError("internal_daily_stop_pct is above internal_overall_stop_pct")
