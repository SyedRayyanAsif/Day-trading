"""The account log: an append only file of what YOU tell this system about the account.

Nothing here reads the broker. The numbers are typed in by the user (balance, equity, open positions, closed trades),
so every verdict that depends on them shows when they were last updated, and a stale or inconsistent log blocks new
proposals instead of being guessed around.

Format: one JSON object per line. Each line carries its sequence number, its time, its type, its data, the hash of the
previous line and its own hash (SHA-256 over all of those). Editing, deleting, reordering or inserting a line breaks the
chain and the log refuses to load. That catches accidents and careless edits. It is NOT protection against someone who
rewrites the whole file and every hash after the change, because there is no secret key here. A log that fails to load
is never repaired automatically: every check that needs it fails closed.

Event types (any other, or any extra field, is refused):
  account_open     mode practice|challenge, phase 1, starting_balance, note
  snapshot         balance, equity, positions [{id, idea, side, lots, entry, stop, take_profit}]
  trade_closed     id, idea, side, lots, entry, exit, pnl, opened_ts, closed_ts
  adjustment       amount, note   (a fee, swap, commission or deposit that explains a balance difference)
  phase_confirmed  to_phase 2|"funded", starting_balance, firm_confirmation (the firm's own words)"""
from __future__ import annotations

import hashlib
import json
import math
import os
from typing import Any, Dict, List, Optional

GENESIS = "0" * 64
TYPES = ("account_open", "snapshot", "trade_closed", "adjustment", "phase_confirmed")
MODES = ("practice", "challenge")
SIDES = ("buy", "sell")
MAX_MONEY = 1e7
FUTURE_GRACE_S = 120


class LedgerError(Exception):
    """The log is corrupt, or an event is invalid, or a phase change is not allowed. Always fail closed."""


def _finite(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _need(data: Dict[str, Any], keys: List[str], optional: List[str] = ()) -> None:
    extra = sorted(set(data) - set(keys) - set(optional))
    missing = sorted(set(keys) - set(data))
    if extra or missing:
        raise LedgerError("fields not accepted: %s; fields missing: %s" % (extra or "none", missing or "none"))


def _number(data, k, lo=None, hi=None, lo_open=False) -> float:
    x = data.get(k)
    if not _finite(x) or (lo is not None and (x <= lo if lo_open else x < lo)) or (hi is not None and x > hi):
        raise LedgerError("%s=%r is not an acceptable number" % (k, x))
    return float(x)


def _text(data, k, lo, hi, optional=False) -> Optional[str]:
    x = data.get(k)
    if x is None and optional:
        return None
    if not isinstance(x, str) or not (lo <= len(x.strip()) <= hi) or any(ord(ch) < 32 for ch in x):
        raise LedgerError("%s must be text of %d to %d characters on one line" % (k, lo, hi))
    return x.strip()


def _epoch(data, k) -> int:
    x = data.get(k)
    if not isinstance(x, int) or isinstance(x, bool) or not (946684800 <= x <= 4102444800):
        raise LedgerError("%s=%r is not a UTC epoch second between 2000 and 2100" % (k, x))
    return x


def _position(p: Any) -> dict:
    if not isinstance(p, dict):
        raise LedgerError("a position must be an object")
    _need(p, ["id", "side", "lots", "entry"], ["idea", "stop", "take_profit"])
    side = p["side"]
    if side not in SIDES:
        raise LedgerError("position side must be buy or sell, got %r" % (side,))
    out = {"id": _text(p, "id", 1, 40), "idea": _text(p, "idea", 1, 40, optional=True), "side": side,
           "lots": _number(p, "lots", 0, 100, lo_open=True), "entry": _number(p, "entry", 0, 1e6, lo_open=True)}
    for k in ("stop", "take_profit"):
        out[k] = None if p.get(k) is None else _number(p, k, 0, 1e6, lo_open=True)
    return out


def clean(typ: str, data: Dict[str, Any], contract: Optional[float] = None, pnl_tolerance: Optional[float] = None) -> Dict[str, Any]:
    """The event data as it will be stored, or LedgerError. Nothing unknown is let through."""
    if typ not in TYPES:
        raise LedgerError("unknown event type %r" % (typ,))
    if not isinstance(data, dict):
        raise LedgerError("event data must be an object")
    if typ == "account_open":
        _need(data, ["mode", "phase", "starting_balance"], ["note"])
        if data["mode"] not in MODES:
            raise LedgerError("mode must be practice or challenge")
        if data["phase"] != 1 or isinstance(data["phase"], bool):
            raise LedgerError("an account always opens in phase 1")
        return {"mode": data["mode"], "phase": 1, "starting_balance": _number(data, "starting_balance", 0, MAX_MONEY, lo_open=True),
                "note": _text(data, "note", 1, 200, optional=True)}
    if typ == "snapshot":
        _need(data, ["balance", "equity", "positions"])
        pos = data["positions"]
        if not isinstance(pos, list) or len(pos) > 20:
            raise LedgerError("positions must be a list of at most 20")
        cleaned = [_position(p) for p in pos]
        if len({p["id"] for p in cleaned}) != len(cleaned):
            raise LedgerError("two open positions share an id")
        return {"balance": _number(data, "balance", 0, MAX_MONEY), "equity": _number(data, "equity", 0, MAX_MONEY), "positions": cleaned}
    if typ == "trade_closed":
        _need(data, ["id", "idea", "side", "lots", "entry", "exit", "pnl", "opened_ts", "closed_ts"])
        if data["side"] not in SIDES:
            raise LedgerError("side must be buy or sell")
        out = {"id": _text(data, "id", 1, 40), "idea": _text(data, "idea", 1, 40, optional=True), "side": data["side"],
               "lots": _number(data, "lots", 0, 100, lo_open=True), "entry": _number(data, "entry", 0, 1e6, lo_open=True),
               "exit": _number(data, "exit", 0, 1e6, lo_open=True), "pnl": _number(data, "pnl", -MAX_MONEY, MAX_MONEY),
               "opened_ts": _epoch(data, "opened_ts"), "closed_ts": _epoch(data, "closed_ts")}
        if out["closed_ts"] < out["opened_ts"]:
            raise LedgerError("the trade closed before it opened")
        if contract is not None and pnl_tolerance is not None:
            move = out["exit"] - out["entry"] if out["side"] == "buy" else out["entry"] - out["exit"]
            implied = move * out["lots"] * contract
            if abs(out["pnl"] - implied) > max(pnl_tolerance, 0.3 * abs(implied)):
                raise LedgerError("pnl %.2f does not fit the prices: a %s of %g lots from %.2f to %.2f implies about %.2f (tolerance %.2f). "
                                  "If the sign or a digit is wrong, correct it; fees go in as an adjustment" % (
                                      out["pnl"], out["side"], out["lots"], out["entry"], out["exit"], implied, max(pnl_tolerance, 0.3 * abs(implied))))
        return out
    if typ == "adjustment":
        _need(data, ["amount", "note"])
        amount = _number(data, "amount", -MAX_MONEY, MAX_MONEY)
        if amount == 0:
            raise LedgerError("an adjustment of zero records nothing")
        return {"amount": amount, "note": _text(data, "note", 1, 200)}
    _need(data, ["to_phase", "starting_balance", "firm_confirmation"])
    if data["to_phase"] not in (2, "funded") or isinstance(data["to_phase"], bool):
        raise LedgerError("to_phase must be 2 or funded")
    return {"to_phase": data["to_phase"], "starting_balance": _number(data, "starting_balance", 0, MAX_MONEY, lo_open=True),
            "firm_confirmation": _text(data, "firm_confirmation", 3, 500)}


def line_hash(prev: str, seq: int, ts: int, typ: str, data: Dict[str, Any]) -> str:
    blob = json.dumps({"prev": prev, "seq": seq, "ts": ts, "type": typ, "data": data}, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(blob.encode()).hexdigest()


class Ledger:
    def __init__(self, path: str):
        self.path = path

    def read(self, contract: Optional[float] = None) -> List[dict]:
        """Every event, oldest first, after checking the chain, the schemas and the order. An absent file is an empty log.
        Any problem raises LedgerError, naming the line."""
        if not os.path.exists(self.path):
            return []
        try:
            with open(self.path, encoding="utf-8") as fh:
                lines = fh.read().split("\n")
        except (OSError, UnicodeDecodeError) as exc:
            raise LedgerError("cannot read %s: %s" % (self.path, exc))
        if lines and lines[-1] == "":
            lines.pop()
        events: List[dict] = []
        prev, last_ts = GENESIS, 0
        for n, raw in enumerate(lines, 1):
            try:
                ev = json.loads(raw)
            except ValueError:
                raise LedgerError("line %d is not valid JSON (an interrupted write or a manual edit)" % n)
            if not isinstance(ev, dict) or set(ev) != {"seq", "ts", "type", "data", "prev", "hash"}:
                raise LedgerError("line %d does not have the fields of a log entry" % n)
            if ev["seq"] != n or ev["prev"] != prev:
                raise LedgerError("line %d breaks the chain (a line was removed, inserted or moved)" % n)
            if not isinstance(ev["ts"], int) or isinstance(ev["ts"], bool) or ev["ts"] < last_ts:
                raise LedgerError("line %d has a time that goes backwards" % n)
            try:
                stored = clean(ev["type"], ev["data"])
                ok = stored == ev["data"] and ev["hash"] == line_hash(prev, ev["seq"], ev["ts"], ev["type"], ev["data"])
            except LedgerError as exc:
                raise LedgerError("line %d is not a valid %s entry: %s" % (n, ev.get("type"), exc))
            except (TypeError, ValueError):
                ok = False
            if not ok:
                raise LedgerError("line %d does not match its hash (it was edited after it was written)" % n)
            prev, last_ts = ev["hash"], ev["ts"]
            events.append(ev)
        return events

    def append(self, typ: str, data: Dict[str, Any], now: int, *, validate=None, contract: Optional[float] = None,
               pnl_tolerance: Optional[float] = None, ts: Optional[int] = None) -> dict:
        """Add one event. `validate(events_with_new)` is called before anything is written and may raise LedgerError,
        which is how phase changes are refused. `ts` is the time the event is recorded as (default now); it may not be
        before the previous entry nor later than now plus two minutes."""
        events = self.read()
        when = int(now if ts is None else ts)
        if when > now + FUTURE_GRACE_S:
            raise LedgerError("an entry cannot be dated in the future")
        if events and when < events[-1]["ts"]:
            raise LedgerError("an entry cannot be older than the one before it (%d)" % events[-1]["ts"])
        body = clean(typ, data, contract, pnl_tolerance)
        prev = events[-1]["hash"] if events else GENESIS
        ev = {"seq": len(events) + 1, "ts": when, "type": typ, "data": body, "prev": prev, "hash": line_hash(prev, len(events) + 1, when, typ, body)}
        if validate is not None:
            validate(events + [ev])
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return ev
