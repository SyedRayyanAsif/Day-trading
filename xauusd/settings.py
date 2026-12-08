"""Strict settings files. Every setting is {"value", "status", "evidence"}. The loader refuses an unknown name, a missing
name, a wrong type or an out of range value, so a typo can never quietly loosen a rule. Used by the signal engine
(config/signals.json) and the risk engine (config/risk.json)."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Callable, Dict

from .config import RANK
from .errors import ConfigError


def _is_num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) != float("inf")


def num(lo: float = None, hi: float = None, integer: bool = False) -> Callable[[Any], bool]:
    def ok(x):
        if not _is_num(x) or (integer and not isinstance(x, int)):
            return False
        return (lo is None or x >= lo) and (hi is None or x <= hi)
    return ok


def pair(lo: float, hi: float) -> Callable[[Any], bool]:
    return lambda x: isinstance(x, list) and len(x) == 2 and all(num(lo, hi)(v) for v in x) and x[0] < x[1]


def boolean(x: Any) -> bool:
    return isinstance(x, bool)


class StrictSettings:
    SPEC: Dict[str, Callable[[Any], bool]] = {}

    def __init__(self, fields: Dict[str, Dict[str, Any]]):
        self._f = fields
        self._v = {k: v["value"] for k, v in fields.items()}

    @classmethod
    def _check_fields(cls, fields: Dict[str, Dict[str, Any]]) -> None:
        """Checks that need the raw fields, run before the object exists."""

    def _check_values(self) -> None:
        """Checks across values, run once the object exists."""

    @classmethod
    def from_file(cls, path: str):
        try:
            with open(path, encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError) as exc:
            raise ConfigError("cannot read %s: %s" % (path, exc))
        if not isinstance(raw, dict):
            raise ConfigError("%s must hold one JSON object" % path)
        fields = {k: v for k, v in raw.items() if not k.startswith("_")}
        unknown = sorted(set(fields) - set(cls.SPEC))
        missing = sorted(set(cls.SPEC) - set(fields))
        if unknown or missing:
            raise ConfigError("%s: unknown setting(s) %s, missing setting(s) %s" % (path, unknown or "none", missing or "none"))
        for name, f in fields.items():
            if not isinstance(f, dict) or set(f) - {"value", "status", "evidence"} or "value" not in f or "status" not in f:
                raise ConfigError("%s must be an object with value, status and evidence only" % name)
            if f["status"] not in RANK or f["status"] == "unknown":
                raise ConfigError("%s has status %r, expected assumed, inferred, stated or verified" % (name, f["status"]))
            if not cls.SPEC[name](f["value"]):
                raise ConfigError("%s has an invalid value %r" % (name, f["value"]))
        cls._check_fields(fields)
        c = cls(fields)
        c._check_values()
        return c

    def __getattr__(self, name: str) -> Any:
        v = self.__dict__.get("_v", {})
        if name in v:
            return v[name]
        raise AttributeError(name)

    def with_values(self, **changes: Any):
        """A copy with some values replaced (status and evidence kept). The new values are checked like a file's. Used by the
        backtest to try a risk setting without touching the file."""
        unknown = sorted(set(changes) - set(self.SPEC))
        if unknown:
            raise ConfigError("unknown setting(s) %s" % unknown)
        for name, v in changes.items():
            if not self.SPEC[name](v):
                raise ConfigError("%s has an invalid value %r" % (name, v))
        fields = {k: dict(f) for k, f in self._f.items()}
        for name, v in changes.items():
            fields[name]["value"] = v
        c = type(self)(fields)
        c._check_values()
        return c

    def status(self, name: str) -> str:
        return self._f[name]["status"]

    def status_counts(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for f in self._f.values():
            out[f["status"]] = out.get(f["status"], 0) + 1
        return out

    def fingerprint(self) -> str:
        """Short hash of every value, so a result says exactly which settings produced it."""
        blob = json.dumps(self._v, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(blob).hexdigest()[:12]

    def values(self) -> Dict[str, Any]:
        return dict(self._v)
