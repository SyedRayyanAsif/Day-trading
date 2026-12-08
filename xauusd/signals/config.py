"""Loader for config/signals.json. Every setting is {"value", "status", "evidence"}. The loader is strict: an unknown
name, a missing name, a wrong type or weights that do not add up to 100 are errors, so a typo cannot quietly loosen
a gate."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Callable, Dict

from ..config import RANK
from ..errors import ConfigError

TFS = ("M1", "M5", "M15", "H1", "H4", "D1")
WEIGHTS = ("w_structure", "w_htf_alignment", "w_liquidity", "w_zone_quality", "w_momentum", "w_entry_confirmation",
           "w_fundamentals", "w_volatility", "w_spread", "w_reward_risk")


def _is_num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) != float("inf")


def num(lo: float = None, hi: float = None, integer: bool = False) -> Callable[[Any], bool]:
    def ok(x):
        if not _is_num(x) or (integer and not isinstance(x, int)):
            return False
        return (lo is None or x >= lo) and (hi is None or x <= hi)
    return ok


def one_tf(x: Any) -> bool:
    return isinstance(x, str) and x in TFS


def tf_list(x: Any) -> bool:
    return isinstance(x, list) and 1 <= len(x) <= 3 and all(one_tf(t) for t in x) and len(set(x)) == len(x)


def pair(lo: float, hi: float) -> Callable[[Any], bool]:
    return lambda x: isinstance(x, list) and len(x) == 2 and all(num(lo, hi)(v) for v in x) and x[0] < x[1]


def lots(x: Any) -> bool:
    return isinstance(x, list) and 1 <= len(x) <= 4 and all(num(0.001, 1000)(v) for v in x)


SPEC: Dict[str, Callable[[Any], bool]] = {
    "bias_tfs": tf_list, "context_tf": one_tf, "setup_tf": one_tf, "trigger_tf": one_tf,
    "bars_m1": num(100, 5000, True), "bars_htf": num(100, 5000, True),
    "max_data_age_s": num(0, 3600),
    "rollover_before_min": num(0, 240, True), "rollover_after_min": num(0, 240, True),
    "max_hold_minutes": num(1, 1440, True), "quiet_horizon_min": num(1, 2880, True),
    "zone_max_age_bars": num(1, 1000, True), "sweep_max_age_bars": num(1, 1000, True),
    "retest_window_bars": num(1, 500, True), "trigger_max_age_bars": num(1, 50, True),
    "stop_buffer_atr": num(0, 5), "min_stop_atr": num(0, 10),
    "max_stop_atr": num(0.1, 20), "min_rr": num(0.5, 20), "rr_full": num(0.5, 50),
    "entry_tolerance_frac": num(0, 1), "expiry_minutes": num(1, 120, True),
    "assumed_spread": num(0, 50), "max_spread": num(0, 50), "max_spread_frac": num(0, 1), "spread_full_frac": num(0, 1),
    "min_score": num(0, 100),
    "rsi_buy_range": pair(0, 100), "rsi_sell_range": pair(0, 100), "vol_ok": pair(0, 20), "vol_zero": pair(0, 20),
    "usual_total_lots": lots,
}
SPEC.update({w: num(0, 100) for w in WEIGHTS})


class SignalConfig:
    def __init__(self, fields: Dict[str, Dict[str, Any]]):
        self._f = fields
        self._v = {k: v["value"] for k, v in fields.items()}

    @classmethod
    def from_file(cls, path: str) -> "SignalConfig":
        try:
            with open(path, encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError) as exc:
            raise ConfigError("cannot read %s: %s" % (path, exc))
        fields = {k: v for k, v in raw.items() if not k.startswith("_")}
        unknown = sorted(set(fields) - set(SPEC))
        missing = sorted(set(SPEC) - set(fields))
        if unknown or missing:
            raise ConfigError("%s: unknown setting(s) %s, missing setting(s) %s" % (path, unknown or "none", missing or "none"))
        for name, f in fields.items():
            if not isinstance(f, dict) or set(f) - {"value", "status", "evidence"} or "value" not in f or "status" not in f:
                raise ConfigError("%s must be an object with value, status and evidence only" % name)
            if f["status"] not in RANK or f["status"] == "unknown":
                raise ConfigError("%s has status %r, expected assumed, inferred, stated or verified" % (name, f["status"]))
            if not SPEC[name](f["value"]):
                raise ConfigError("%s has an invalid value %r" % (name, f["value"]))
        total = sum(fields[w]["value"] for w in WEIGHTS)
        if abs(total - 100) > 1e-9:
            raise ConfigError("the score weights add up to %s, they must add up to 100" % total)
        c = cls(fields)
        if c.vol_zero[0] >= c.vol_ok[0] or c.vol_zero[1] <= c.vol_ok[1]:
            raise ConfigError("vol_zero must lie outside vol_ok on both sides")
        if c.rr_full <= c.min_rr:
            raise ConfigError("rr_full must be above min_rr")
        if c.max_spread < c.assumed_spread:
            raise ConfigError("assumed_spread is above max_spread, so the engine could never trade on its own assumption")
        if c.setup_tf == c.trigger_tf:
            raise ConfigError("setup_tf and trigger_tf must differ")
        return c

    def __getattr__(self, name: str) -> Any:
        v = self.__dict__.get("_v", {})
        if name in v:
            return v[name]
        raise AttributeError(name)

    def status(self, name: str) -> str:
        return self._f[name]["status"]

    def status_counts(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for f in self._f.values():
            out[f["status"]] = out.get(f["status"], 0) + 1
        return out

    def fingerprint(self) -> str:
        """Short hash of every value, so a proposal says exactly which settings produced it."""
        blob = json.dumps(self._v, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(blob).hexdigest()[:12]

    def values(self) -> Dict[str, Any]:
        return dict(self._v)
