"""Configuration with provenance. Every value carries a status so nothing unverified is trusted silently.

status ranks: unknown < assumed < inferred < stated < verified
  assumed   a working guess
  inferred  derived from evidence such as trade history (see the field's evidence text)
  stated    read from the firm's published rules page
  verified  confirmed from the official specification or terms
A value of null is always 'unknown'. require() fails closed.
"""
from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Tuple

from .errors import ConfigError

RANK = {"unknown": 0, "assumed": 1, "inferred": 2, "stated": 3, "verified": 4}

# What a real challenge run needs before the risk engine may allow anything (checked again in Phase 8).
CHALLENGE_REQUIRED = [
    "common.reset_time", "common.reset_timezone", "common.loss_basis", "common.trading_day_definition",
    "common.automation_policy", "common.prohibited_strategies", "common.max_lot", "common.consistency_rule",
    "phase1.starting_balance", "phase1.profit_target_pct", "phase1.daily_loss_pct", "phase1.overall_loss_pct",
    "phase1.drawdown_type", "phase1.min_trading_days",
    "phase2.starting_balance", "phase2.profit_target_pct",
]
INSTRUMENT_REQUIRED = [
    "contract_size", "tick_size", "tick_value_per_lot", "min_lot", "lot_step", "max_lot",
    "commission_per_lot_round_turn", "account_currency",
]


class StatusConfig:
    def __init__(self, fields: Dict[str, Dict[str, Any]]):
        self.fields = fields

    @classmethod
    def from_file(cls, path: str) -> "StatusConfig":
        with open(path) as fh:
            raw = json.load(fh)
        flat: Dict[str, Dict[str, Any]] = {}

        def walk(prefix: str, node: Dict[str, Any]):
            for k, v in node.items():
                if k.startswith("_"):
                    continue
                name = prefix + k
                if isinstance(v, dict) and "status" in v:
                    flat[name] = v
                elif isinstance(v, dict):
                    walk(name + ".", v)
                else:
                    raise ConfigError("%s in %s must be an object with value and status" % (name, path))

        walk("", raw)
        for name, f in flat.items():
            if f["status"] not in RANK:
                raise ConfigError("%s has unknown status %r" % (name, f["status"]))
        return cls(flat)

    def status(self, name: str) -> str:
        f = self.fields.get(name)
        if f is None or f.get("value") is None:
            return "unknown"
        return f["status"]

    def get(self, name: str, min_status: str = "inferred") -> Any:
        """The value, or ConfigError if it is missing or less certain than min_status."""
        self.require([name], min_status)
        return self.fields[name]["value"]

    def below(self, names: Iterable[str], min_status: str) -> List[Tuple[str, str]]:
        need = RANK[min_status]
        return [(n, self.status(n)) for n in names if RANK[self.status(n)] < need]

    def require(self, names: Iterable[str], min_status: str = "verified") -> None:
        bad = self.below(names, min_status)
        if bad:
            raise ConfigError("not %s enough: %s" % (min_status, ", ".join("%s (%s)" % b for b in bad)))


def load_instrument(path: str) -> StatusConfig:
    return StatusConfig.from_file(path)


def load_challenge(path: str) -> StatusConfig:
    return StatusConfig.from_file(path)


def challenge_blockers(cfg: StatusConfig, min_status: str = "stated") -> List[Tuple[str, str]]:
    """Everything still preventing challenge mode: (field, current status)."""
    return cfg.below(CHALLENGE_REQUIRED, min_status)


def instrument_blockers(cfg: StatusConfig, min_status: str = "verified") -> List[Tuple[str, str]]:
    return cfg.below(INSTRUMENT_REQUIRED, min_status)
