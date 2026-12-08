"""Phase 8 commands: the account log, the challenge tracker, sizing and the risk check. Nothing here places an order.

  python3 -m xauusd.cli account open --mode practice --balance 5000
  python3 -m xauusd.cli account snapshot --balance 5000 --equity 5000          # your numbers from the terminal, every time you trade
  python3 -m xauusd.cli account snapshot --balance 5000 --equity 4991 --position "id=1,idea=A,side=buy,lots=0.03,entry=4055.1,stop=4050.9,tp=4073.8"
  python3 -m xauusd.cli account close --id 1 --idea A --side buy --lots 0.03 --entry 4055.1 --exit 4050.9 --pnl -12.6 --opened 2026-12-08T10:02:00Z --closed 2026-12-08T10:20:00Z
  python3 -m xauusd.cli account adjust --amount -0.9 --note "commission"
  python3 -m xauusd.cli account show | verify
  python3 -m xauusd.cli challenge status | confirm --to 2 --balance 5000 --confirmation "the firm's words"
  python3 -m xauusd.cli size --stop 8                                           # what each lot size risks on a stop this far from the fill
  python3 -m xauusd.cli risk-check --spread 0.6                                 # the signal, then the risk verdict and the largest size
The log lives in state/account.jsonl (not committed). Exit code of risk-check is 0 only when the check passes."""
from __future__ import annotations

import json
import os
import sys
import time
from typing import Any, Dict, List, Optional

from .config import StatusConfig, challenge_blockers, load_challenge, load_instrument
from .data.clock import MarketClock
from .errors import ConfigError, DataError
from .risk import engine as risk_engine
from .risk import render as risk_render
from .risk import tracker
from .risk.config import RiskConfig
from .risk.ledger import Ledger, LedgerError
from .risk.sizing import Limit, loss_table, size_trade
from .signals import render as signal_render
from .signals.config import SignalConfig
from .signals_cli import _ts, build_decision

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = os.path.join(ROOT, "config")
STATE = os.path.join(ROOT, "state")
POSITION_KEYS = {"id", "idea", "side", "lots", "entry", "stop", "tp"}


def _context(a):
    cfg = RiskConfig.from_file(os.path.join(CFG, "risk.json"))
    ins = load_instrument(os.path.join(CFG, "instrument.json"))
    chal = load_challenge(os.path.join(CFG, "challenge_fundedgrowx.json"))
    return cfg, ins, chal, Ledger(os.path.join(a.state, "account.jsonl"))


def _num(text: str, name: str) -> float:
    try:
        return float(text)
    except (TypeError, ValueError):
        raise DataError("%s must be a number, got %r" % (name, text))


def parse_position(spec: str) -> Dict[str, Any]:
    """'id=1,idea=A,side=buy,lots=0.03,entry=4055.1,stop=4050.9,tp=4073.8' -> a position. Anything else is an error."""
    kv: Dict[str, str] = {}
    for part in spec.split(","):
        if "=" not in part:
            raise DataError("position %r: %r is not key=value" % (spec, part))
        k, v = part.split("=", 1)
        k = k.strip()
        if k not in POSITION_KEYS or k in kv:
            raise DataError("position %r: unknown or repeated key %r (allowed: %s)" % (spec, k, ", ".join(sorted(POSITION_KEYS))))
        kv[k] = v.strip()
    for need in ("id", "side", "lots", "entry"):
        if need not in kv:
            raise DataError("position %r needs %s=" % (spec, need))
    return {"id": kv["id"], "idea": kv.get("idea") or None, "side": kv["side"], "lots": _num(kv["lots"], "lots"), "entry": _num(kv["entry"], "entry"),
            "stop": _num(kv["stop"], "stop") if kv.get("stop") else None, "take_profit": _num(kv["tp"], "tp") if kv.get("tp") else None}


def _read(ledger: Ledger, chal: StatusConfig):
    try:
        events = ledger.read()
        return tracker.compute(events, chal), events
    except LedgerError as exc:
        raise DataError("the account log cannot be used: %s" % exc)


def _append(ledger: Ledger, chal: StatusConfig, typ: str, data: Dict[str, Any], now: int, **kw):
    try:
        return ledger.append(typ, data, now, validate=lambda evs: tracker.compute(evs, chal), **kw)
    except LedgerError as exc:
        raise DataError("not recorded: %s" % exc)


def _tz(ins: StatusConfig) -> Optional[str]:
    return ins.fields.get("terminal_timezone", {}).get("value")


def _show(a, ins, cfg, chal, ledger, now) -> str:
    st, _ = _read(ledger, chal)
    nums = None
    prm, _problem, _n = risk_engine.instrument_params(ins, cfg)
    if st.state in tracker.ACTIVE and st.snapshot is not None and prm is not None and st.daily_pct is not None and st.firm_floor is not None:
        nums = risk_engine.room(st, cfg, prm, now)
    return risk_render.render_account(st, nums, now, cfg.snapshot_max_age_minutes, _tz(ins))


def cmd_account(a, store):
    cfg, ins, chal, ledger = _context(a)
    now = int(time.time())
    act = a.action
    if act == "open":
        ev = _append(ledger, chal, "account_open", {"mode": a.mode, "phase": 1, "starting_balance": a.balance, "note": a.note}, now)
        print("Recorded entry %d: %s account, phase 1, starting balance %.2f." % (ev["seq"], a.mode, a.balance))
        if a.mode == "challenge":
            print("Challenge mode stays LOCKED for the risk check until the firm items are known (config-check lists them).")
    elif act == "snapshot":
        pos = [parse_position(p) for p in (a.position or [])]
        ev = _append(ledger, chal, "snapshot", {"balance": a.balance, "equity": a.equity, "positions": pos}, now, ts=_ts(a.at) if a.at else None)
        print("Recorded entry %d: balance %.2f, equity %.2f, %d open position(s)." % (ev["seq"], a.balance, a.equity, len(pos)))
    elif act == "close":
        contract = float(ins.get("contract_size", "inferred"))
        data = {"id": a.id, "idea": a.idea, "side": a.side, "lots": a.lots, "entry": a.entry, "exit": a.exit, "pnl": a.pnl,
                "opened_ts": _ts(a.opened), "closed_ts": _ts(a.closed)}
        ev = _append(ledger, chal, "trade_closed", data, now, contract=contract, pnl_tolerance=cfg.pnl_tolerance_usd)
        print("Recorded entry %d: %s %s %.2f lots closed %+.2f." % (ev["seq"], a.id, a.side, a.lots, a.pnl))
        print("Now enter a fresh `account snapshot`: the numbers you entered before this result are out of date.")
    elif act == "adjust":
        ev = _append(ledger, chal, "adjustment", {"amount": a.amount, "note": a.note}, now)
        print("Recorded entry %d: adjustment %+.2f (%s). Enter a fresh `account snapshot`." % (ev["seq"], a.amount, a.note))
    elif act == "show":
        print(_show(a, ins, cfg, chal, ledger, now))
    elif act == "verify":
        try:
            events = ledger.read()
            tracker.compute(events, chal)
        except LedgerError as exc:
            print("LOG BROKEN: %s" % exc)
            return 1
        print("Log intact: %d entr%s, hash chain unbroken%s. (This catches edits and mistakes, it is not protection against a rewrite of the whole file.)" % (
            len(events), "y" if len(events) == 1 else "ies", ", last hash %s" % events[-1]["hash"][:12] if events else ""))
    return 0


def cmd_challenge(a, store):
    cfg, ins, chal, ledger = _context(a)
    now = int(time.time())
    if a.action == "status":
        print(_show(a, ins, cfg, chal, ledger, now))
        blockers = challenge_blockers(chal)
        print("\nChallenge mode: LOCKED, %d firm item(s) unknown (run config-check)" % len(blockers) if blockers else "\nChallenge mode: the firm items are all known")
    else:
        to = 2 if a.to == "2" else "funded"
        ev = _append(ledger, chal, "phase_confirmed", {"to_phase": to, "starting_balance": a.balance, "firm_confirmation": a.confirmation}, now)
        print("Recorded entry %d: phase %s confirmed by the firm, starting balance %.2f." % (ev["seq"], to, a.balance))
    return 0


def cmd_size(a, store):
    cfg = RiskConfig.from_file(os.path.join(CFG, "risk.json"))
    ins = load_instrument(os.path.join(CFG, "instrument.json"))
    sig = SignalConfig.from_file(os.path.join(CFG, "signals.json"))
    prm, problem, notes = risk_engine.instrument_params(ins, cfg)
    if prm is None:
        raise DataError("cannot size: %s" % problem)
    bal = a.balance
    budget = round(cfg.risk_per_trade_pct * bal / 100.0, 2)
    kw = dict(tick_size=prm["tick"], tick_value_per_lot=prm["tick_value"], slippage_points=cfg.slippage_allowance, commission_per_lot=prm["commission"])
    lots = sorted(set([0.02, 0.03, 0.04, 0.05, 0.06, 0.08, 0.10] + list(sig.usual_total_lots)))
    r = size_trade(a.stop, min_lot=prm["min_lot"], lot_step=prm["step"], limits=[Limit("per trade risk", max_loss=budget), Limit("lots cap", max_lots=cfg.lots_cap)], **kw)
    print("Stop %.2f points from the worst fill (spread included), slippage allowance %.2f, commission $%.2f per lot%s." % (
        a.stop, cfg.slippage_allowance, prm["commission"], " (ASSUMED)" if ins.status("commission_per_lot_round_turn") == "unknown" else ""))
    print("Per trade risk %g%% of %.0f = $%.2f.  Largest size within it: %s" % (
        cfg.risk_per_trade_pct, bal, budget, ("%.2f lots (loses $%.2f)" % (r.lots, r.loss_at_lots)) if r.ok else "NONE. " + r.reason))
    print("\n  lots   loses at the stop   % of balance   within the per trade risk")
    for row in loss_table(a.stop, lots, balance=bal, **kw):
        print("  %.2f   $%-16.2f  %-13.2f  %s" % (row["lots"], row["loss_usd"], row["pct_of_balance"], "yes" if row["loss_usd"] <= budget else "NO"))
    print("\nLongest stop (points from the worst fill) each size can carry within $%.2f:" % budget)
    for lt in lots:
        room = budget / (lt * prm["contract"]) - cfg.slippage_allowance - prm["commission"] / prm["contract"]
        print("  %.2f lots: %s" % (lt, "%.2f points" % room if room > 0 else "none"))
    for n in notes:
        print("Note: " + n)
    print("The per trade risk is %g%% (config/risk.json, status %s). Changing it is your decision: at %.1f%% the same stop could carry more lots, "
          "and the daily and overall limits still apply." % (cfg.risk_per_trade_pct, cfg.status("risk_per_trade_pct"), cfg.risk_per_trade_pct * 2))
    return 0


def cmd_risk_check(a, store):
    cfg, ins, chal, ledger = _context(a)
    now = int(time.time())
    b = build_decision(a.db, store, a.symbol, a.source, a.spread, now)
    d = b.decision
    try:
        st, err = tracker.compute(ledger.read(), chal), None
    except LedgerError as exc:
        st, err = None, str(exc)
    sig = SignalConfig.from_file(os.path.join(CFG, "signals.json"))
    v = risk_engine.check(risk_engine.RiskInputs(now, d.proposal, st, err, cfg, ins, chal, challenge_blockers(chal), b.clock, tuple(sig.usual_total_lots)))
    if a.json:
        print(json.dumps({"signal": signal_render.to_json_dict(d), "risk": risk_render.to_json_dict(v)}, indent=2, sort_keys=True))
    else:
        print(signal_render.render(d, _tz(ins)))
        print("\n" + "#" * 64)
        print(risk_render.render(v, _tz(ins)))
    return 0 if v.passed else 1


def register(sub) -> None:
    def state(p):
        p.add_argument("--state", default=STATE, help="folder of the account log (default: state/ in the repository, not committed)")

    s = sub.add_parser("account", help="Phase 8: the account log (your numbers from the terminal). Nothing here reaches the broker")
    acts = s.add_subparsers(dest="action", required=True)
    p = acts.add_parser("open", help="start an account: practice or challenge")
    p.add_argument("--mode", choices=["practice", "challenge"], required=True)
    p.add_argument("--balance", type=float, required=True, help="starting balance")
    p.add_argument("--note", default=None)
    p = acts.add_parser("snapshot", help="enter the balance, equity and open positions you read in the terminal")
    p.add_argument("--balance", type=float, required=True)
    p.add_argument("--equity", type=float, required=True)
    p.add_argument("--position", action="append", help="id=..,idea=..,side=buy|sell,lots=..,entry=..,stop=..,tp=.. (repeat for each open position)")
    p.add_argument("--at", default=None, help="the time the numbers were read, ISO (default now)")
    p = acts.add_parser("close", help="record a closed trade")
    for k, t in (("id", str), ("side", str), ("lots", float), ("entry", float), ("exit", float), ("pnl", float), ("opened", str), ("closed", str)):
        p.add_argument("--" + k, type=t, required=True)
    p.add_argument("--idea", default=None, help="the idea this ticket belongs to (stacked tickets share one)")
    p = acts.add_parser("adjust", help="record a fee, swap, commission or deposit that explains a balance difference")
    p.add_argument("--amount", type=float, required=True)
    p.add_argument("--note", required=True)
    acts.add_parser("show", help="the state, the numbers and the room left")
    acts.add_parser("verify", help="check that the log has not been edited")
    for p in [s] + list(acts.choices.values()):
        state(p)
    s.set_defaults(fn=cmd_account)

    s = sub.add_parser("challenge", help="Phase 8: challenge tracker status, and recording the firm's confirmation of a phase")
    acts = s.add_subparsers(dest="action", required=True)
    acts.add_parser("status")
    p = acts.add_parser("confirm", help="record that the FIRM confirmed the pass and gave the next phase's starting balance")
    p.add_argument("--to", choices=["2", "funded"], required=True)
    p.add_argument("--balance", type=float, required=True, help="the next phase's starting balance, from the firm")
    p.add_argument("--confirmation", required=True, help="the firm's confirmation in its own words")
    for p in [s] + list(acts.choices.values()):
        state(p)
    s.set_defaults(fn=cmd_challenge)

    s = sub.add_parser("size", help="Phase 8: what each lot size risks on a stop this far from the fill, and the largest size within the per trade risk")
    s.add_argument("--stop", type=float, required=True, help="points from the worst fill to the stop, spread included (the proposal's risk_worst_points)")
    s.add_argument("--balance", type=float, default=5000.0)
    s.set_defaults(fn=cmd_size)

    s = sub.add_parser("risk-check", help="Phase 8: run the signal, then the risk engine: PASSED with a size ceiling, or BLOCKED. Not an approval")
    s.add_argument("--symbol", default="XAUUSD")
    s.add_argument("--source", default="twelvedata")
    s.add_argument("--spread", type=float, default=None, help="the spread you read in the terminal, in price points (required to pass)")
    s.add_argument("--json", action="store_true")
    state(s)
    s.set_defaults(fn=cmd_risk_check)
