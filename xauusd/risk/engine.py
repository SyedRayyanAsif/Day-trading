"""The risk engine. Pure, deterministic and fail closed: the same inputs always give the same verdict, anything unknown,
stale, missing or inconsistent blocks the trade, and every check is reported, not only the first to fail.

It answers: may this proposal even be considered, and what is the largest size that fits every limit? It does not
approve anything. Approval is the user's own decision (Phase 10), and challenge mode stays LOCKED while the firm items
in config/challenge_fundedgrowx.json are unknown.

Rules (all numbers in config/risk.json, all provisional):
  * one idea at a time, stacked tickets count as one idea, a position without an idea label counts as its own idea
  * every open position must have a stop. Open risk is counted as if every stop is hit (plus the slippage allowance)
  * the worst case account value is the smaller of the entered equity and the balance minus that open risk
  * daily loss is measured from EVERY candidate day start (the firm's reset time is unknown) and the worst case counts
  * the trade may lose, at its stop, at most the smallest of: the per trade risk, the room left under the internal
    daily and overall stops, the room left under the firm's limits less a safety margin
  * after a losing idea, the next one is no larger than it. After N losing ideas in a row there is a lockout
  * the size is rounded DOWN, and a trade whose smallest lot already risks too much is rejected, never rounded up"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..config import StatusConfig, instrument_blockers
from ..data.clock import MarketClock
from .config import RiskConfig
from .sizing import Limit, SizeResult, loss_table, size_trade
from .tracker import ACTIVE, BREACHED, FUNDED, NOT_STARTED, PENDING, Position, TrackerState, group_ideas

UTC = dt.timezone.utc
NEEDED = ["contract_size", "tick_size", "tick_value_per_lot", "min_lot", "lot_step"]


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


@dataclass
class RiskInputs:
    now: int
    proposal: Optional[dict]
    tracker: Optional[TrackerState]                 # None when the log could not be read
    log_error: Optional[str]
    cfg: RiskConfig
    instrument: StatusConfig
    challenge: StatusConfig
    challenge_blockers: List[Tuple[str, str]]
    clock: MarketClock
    usual_lots: Tuple[float, ...] = ()


@dataclass
class Verdict:
    passed: bool
    status: str
    as_of: int
    checks: List[Check]
    sizing: Optional[SizeResult]
    numbers: Dict[str, Any]
    usual: List[dict]
    notes: List[str]
    fingerprint: str
    proposal_fingerprint: Optional[str]
    settings_fingerprint: str

    @property
    def failed(self) -> List[Check]:
        return [c for c in self.checks if not c.ok]


def money(x: float) -> str:
    return "-$%.2f" % -x if x < 0 else "$%.2f" % x


def _fin(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def hhmm(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M UTC")


def instrument_params(ins: StatusConfig, cfg: RiskConfig) -> Tuple[Optional[Dict[str, Any]], Optional[str], List[str]]:
    """(parameters, problem, notes). A problem means no trade can be sized."""
    low = ins.below(NEEDED, "inferred")
    if low:
        return None, "not known well enough: " + ", ".join("%s (%s)" % b for b in low), []
    f = lambda n: float(ins.fields[n]["value"])
    contract, tick, tv = f("contract_size"), f("tick_size"), f("tick_value_per_lot")
    if not all(_fin(x) and x > 0 for x in (contract, tick, tv)) or abs(contract * tick - tv) > 1e-9:
        return None, "contract size x tick size (%g x %g) does not equal the tick value per lot (%g)" % (contract, tick, tv), []
    notes: List[str] = []
    if ins.status("commission_per_lot_round_turn") == "unknown":
        commission = cfg.assumed_commission_per_lot
        notes.append("commission is unknown: $%.2f per lot is ASSUMED" % commission)
    else:
        commission = f("commission_per_lot_round_turn")
    max_lot = None
    if ins.status("max_lot") in ("stated", "verified"):
        max_lot = f("max_lot")
    else:
        notes.append("the terminal's maximum lot is unknown: only the cap of %g lots in config/risk.json applies" % cfg.lots_cap)
    p = {"contract": contract, "tick": tick, "tick_value": tv, "min_lot": f("min_lot"), "step": f("lot_step"), "commission": commission,
         "max_lot": max_lot}
    if not all(_fin(p[k]) and p[k] >= 0 for k in ("min_lot", "step", "commission")) or p["min_lot"] <= 0 or p["step"] <= 0:
        return None, "minimum lot, lot step or commission is not a usable number", notes
    return p, None, notes


def day_starts(now: int, hours: List[int]) -> List[Tuple[str, int]]:
    """Every candidate start of the firm's trading day at or before now, and the rolling 24 hours."""
    midnight = now - now % 86400
    out = []
    for h in sorted(hours):
        b = midnight + h * 3600
        out.append(("%02d:00 UTC" % h, b - 86400 if b > now else b))
    out.append(("rolling 24 hours", now - 86400))
    return out


def balance_at(st: TrackerState, ts: int) -> float:
    """Recorded balance of the phase just before ts: the starting balance plus results closed and adjustments recorded before it."""
    total = st.starting_balance + sum(t.pnl for t in st.trades if t.closed_ts < ts) + sum(a for when, a in st.adj_log if when < ts)
    return round(total, 8)


def open_risk(positions: List[Position], p: Dict[str, Any], slippage: float) -> Tuple[float, List[str]]:
    """USD lost if every open stop is hit, with the slippage allowance and commission. Positions without a stop are named."""
    total, bare = 0.0, []
    for pos in positions:
        if pos.stop is None:
            bare.append(pos.id)
            continue
        dist = pos.entry - pos.stop if pos.side == "buy" else pos.stop - pos.entry
        total += pos.lots * (p["contract"] * (max(dist, 0.0) + slippage) + p["commission"])
    return round(total, 2), bare


def room(st: TrackerState, cfg: RiskConfig, p: Dict[str, Any], now: int) -> Dict[str, Any]:
    """Every dollar number the checks and the sizing need, from the entered snapshot and the log."""
    S, snap = st.starting_balance, st.snapshot
    risk, bare = open_risk(snap["positions"], p, cfg.slippage_allowance)
    worst_now = round(min(snap["equity"], snap["balance"] - risk), 2)
    margin = cfg.firm_margin_pct * S / 100.0
    out: Dict[str, Any] = {
        "starting_balance": S, "balance": snap["balance"], "equity": snap["equity"], "open_risk": risk, "positions_without_stop": bare,
        "worst_now": worst_now, "risk_per_trade": round(cfg.risk_per_trade_pct * S / 100.0, 2),
        "internal_overall_floor": round(S * (1 - cfg.internal_overall_stop_pct / 100.0), 2),
        "firm_overall_floor": st.firm_floor, "margin": round(margin, 2),
    }
    out["overall_internal_room"] = round(worst_now - out["internal_overall_floor"], 2)
    out["overall_firm_room"] = round(worst_now - st.firm_floor - margin, 2) if st.firm_floor is not None else None
    internal_limit = cfg.internal_daily_stop_pct * S / 100.0
    firm_limit = st.daily_pct * S / 100.0 if st.daily_pct is not None else None
    days = []
    for name, b in day_starts(now, cfg.daily_boundaries_utc):
        start = balance_at(st, b)
        loss = max(0.0, round(start - worst_now, 2))
        days.append({"boundary": name, "since": b, "start_balance": start, "loss_so_far": loss,
                     "internal_room": round(internal_limit - loss, 2),
                     "firm_room": None if firm_limit is None else round(firm_limit - margin - loss, 2)})
    out["days"] = days
    out["daily_internal_worst"] = min(days, key=lambda d: d["internal_room"])
    out["daily_firm_worst"] = None if firm_limit is None else min(days, key=lambda d: d["firm_room"])
    out["internal_daily_limit"] = round(internal_limit, 2)
    out["firm_daily_limit"] = None if firm_limit is None else round(firm_limit, 2)
    return out


def _proposal_problem(pr: dict, now: int) -> Optional[str]:
    try:
        side = pr["direction"]
        z = pr["entry"]
        lo, hi, ref = z["zone_low"], z["zone_high"], z["reference"]
        stop, tp, risk_worst = pr["stop"], pr["take_profit"], pr["risk_worst_points"]
        asof = pr["as_of"]
    except (KeyError, TypeError):
        return "the proposal is missing a field the risk engine needs (it was not produced by the Phase 7 engine of this version)"
    if side not in ("BUY", "SELL"):
        return "direction %r is not BUY or SELL" % (side,)
    if not all(_fin(x) and x > 0 for x in (lo, hi, ref, stop, tp, risk_worst)) or not _fin(asof) or lo > hi:
        return "a price in the proposal is missing, not a number or not positive"
    if asof > now + 60:
        return "the proposal is dated after now"
    buy = side == "BUY"
    if (buy and not (stop < lo and tp > hi)) or (not buy and not (stop > hi and tp < lo)):
        return "the stop and target are not on the right sides of the entry zone"
    worst_edge = hi if buy else lo
    least = (worst_edge - stop) if buy else (stop - worst_edge)
    if risk_worst + 0.011 < least:
        return "risk_worst_points %.4f is smaller than the distance from the worst edge of the zone to the stop (%.4f)" % (risk_worst, least)
    return None


def check(inp: RiskInputs) -> Verdict:
    cfg, now, st, pr = inp.cfg, inp.now, inp.tracker, inp.proposal
    checks: List[Check] = []
    notes: List[str] = []
    numbers: Dict[str, Any] = {}

    def add(name: str, ok: bool, detail: str) -> bool:
        checks.append(Check(name, bool(ok), detail))
        return bool(ok)

    def skip(name: str, why: str) -> None:
        checks.append(Check(name, False, "not checked: " + why))

    log_ok = add("account log intact", inp.log_error is None and st is not None,
                 "the log reads and its chain is unbroken" if inp.log_error is None and st is not None else
                 "the log cannot be trusted: %s. Nothing is guessed, so no trade" % (inp.log_error or "no state"))
    state_ok = False
    if log_ok:
        state_ok = add("account state allows trading", st.state in ACTIVE,
                       "%s, %s mode, phase %s" % (st.state, st.mode, st.phase) if st.state in ACTIVE else
                       {NOT_STARTED: "no account is recorded: run `account open` first",
                        FUNDED: "a funded account is recorded and its limits are not known to this system",
                        BREACHED: "the account is BREACHED: %s" % st.breach_reason}.get(
                           st.state, "PASSED on the numbers you recorded. Wait for the firm's confirmation and record it with `challenge confirm`" if st.state in PENDING else st.state))
        rules = all(x is not None for x in (st.target_pct, st.daily_pct, st.overall_pct, st.min_days)) if st.phase in ("1", "2") else False
        if state_ok:
            state_ok = add("phase rules known", rules, "target %g%%, daily %g%%, overall %g%%, %d trading days (config/challenge_fundedgrowx.json)" % (
                st.target_pct, st.daily_pct, st.overall_pct, st.min_days) if rules else "a limit of this phase is missing from the challenge config")
    else:
        skip("account state allows trading", "the log failed")
    if not state_ok and not (log_ok and st.state in ACTIVE):
        skip("phase rules known", "there is no active account")

    prm, problem, inotes = instrument_params(inp.instrument, cfg)
    notes += inotes
    add("instrument specification usable", prm is not None, "contract size, tick, tick value, minimum lot and lot step are known and consistent" if prm else problem)

    if state_ok and st.mode == "challenge":
        extra = instrument_blockers(inp.instrument)
        blockers = list(inp.challenge_blockers) + extra
        mismatch = st.phase == "1" and inp.challenge.fields.get("phase1.starting_balance", {}).get("value") != st.starting_balance
        add("challenge mode unlocked", not blockers and not mismatch,
            "every firm item and instrument field needed for a challenge is known" if not blockers and not mismatch else
            "LOCKED: %d item(s) unknown or unverified (%s)%s" % (len(blockers), ", ".join(n for n, _ in blockers[:12]) + (" ..." if len(blockers) > 12 else ""),
                                                              "; the recorded starting balance differs from the firm's stated one" if mismatch else ""))
    elif state_ok:
        add("challenge mode unlocked", True, "PRACTICE mode: the checks are the same, but nothing here counts as a challenge approval. Challenge mode is LOCKED (%d firm items unknown)" % len(inp.challenge_blockers))
    else:
        skip("challenge mode unlocked", "no usable account state")

    # ---- the proposal
    pr_ok = False
    if pr is None:
        add("proposal present and valid", False, "no proposal: the signal engine said NO TRADE, or none was given")
        skip("proposal not expired", "no proposal")
        skip("news clear", "no proposal")
        skip("spread acceptable", "no proposal")
    else:
        why = _proposal_problem(pr, now)
        pr_ok = add("proposal present and valid", why is None, "%s %s, stop %s, take profit %s" % (pr.get("direction"), pr.get("instrument"), pr.get("stop"), pr.get("take_profit")) if why is None else why)
        if pr_ok:
            exp = pr.get("expiry", {}).get("ts") if isinstance(pr.get("expiry"), dict) else None
            add("proposal not expired", _fin(exp) and now <= exp, "valid until %s" % hhmm(exp) if _fin(exp) and now <= exp else
                ("expired at %s" % hhmm(exp) if _fin(exp) else "the proposal has no expiry time"))
            news = pr.get("news", {}).get("status") if isinstance(pr.get("news"), dict) else None
            add("news clear", news == "CLEAR", "the proposal's news state is CLEAR" if news == "CLEAR" else "news state is %r, not CLEAR" % (news,))
            sp = pr.get("spread") if isinstance(pr.get("spread"), dict) else {}
            used, measured = sp.get("used"), sp.get("measured")
            good = _fin(used) and 0 < used <= cfg.max_spread and (measured is True or not cfg.require_measured_spread)
            add("spread acceptable", good, "spread %.2f (%s), limit %.2f" % (used, "measured" if measured else "ASSUMED", cfg.max_spread) if good else
                ("spread %r is missing or outside 0 to %.2f" % (used, cfg.max_spread) if not (_fin(used) and 0 < used <= cfg.max_spread) else
                 "the spread was not measured. Read it in the terminal and pass it with --spread"))
        else:
            for n in ("proposal not expired", "news clear", "spread acceptable"):
                skip(n, "the proposal is not valid")
    add("market open", inp.clock.is_open(now), "spot gold is trading (open hours clock)" if inp.clock.is_open(now) else "closed: weekend or daily break")

    # ---- the account numbers
    nums: Optional[Dict[str, Any]] = None
    snap_ok = False
    if state_ok and st.snapshot is not None:
        snap = st.snapshot
        age = (now - snap["ts"]) / 60.0
        fresh = 0 <= age <= cfg.snapshot_max_age_minutes
        add("account numbers fresh", fresh, "entered %.0f min ago (limit %d)" % (age, cfg.snapshot_max_age_minutes) if fresh else
            ("entered %.0f min ago, over the %d minute limit. Update with `account snapshot`" % (age, cfg.snapshot_max_age_minutes) if age >= 0 else "the snapshot is dated in the future"))
        diff = snap["balance"] - st.balance
        clean = not st.changes_after_snapshot and abs(diff) <= cfg.ledger_tolerance_usd
        snap_ok = add("account numbers agree with the log", clean,
                      "balance %.2f entered, %.2f from the starting balance and recorded results (difference %+.2f, tolerance %.2f)" % (snap["balance"], st.balance, diff, cfg.ledger_tolerance_usd) if clean else
                      ("a result or adjustment was recorded after the last snapshot: enter a new snapshot" if st.changes_after_snapshot else
                       "balance %.2f entered but %.2f from the log (difference %+.2f, tolerance %.2f): record the missing trade or the fee as an adjustment" % (snap["balance"], st.balance, diff, cfg.ledger_tolerance_usd)))
        snap_ok = snap_ok and fresh
    elif state_ok:
        add("account numbers fresh", False, "no account numbers entered yet: run `account snapshot`")
        skip("account numbers agree with the log", "no snapshot")
    else:
        skip("account numbers fresh", "no usable account state")
        skip("account numbers agree with the log", "no usable account state")

    limits: List[Limit] = []
    if snap_ok and prm is not None:
        nums = room(st, cfg, prm, now)
        numbers = nums
        add("every open position has a stop", not nums["positions_without_stop"], "no open position, or every one has a stop" if not nums["positions_without_stop"] else
            "no stop on position(s) %s: a stop is mandatory, add one or close it, then update the snapshot" % ", ".join(nums["positions_without_stop"]))
        ideas_open = {p.idea_key for p in st.snapshot["positions"]}
        add("open ideas below the limit", len(ideas_open) < cfg.max_open_ideas, "%d open idea(s), at most %d" % (len(ideas_open), cfg.max_open_ideas) if len(ideas_open) < cfg.max_open_ideas else
            "%d idea(s) already open (limit %d): stacked tickets count as one idea, close or finish it first" % (len(ideas_open), cfg.max_open_ideas))
        done = [i for i in group_ideas(st.trades) if i.key not in ideas_open]
        streak = 0
        for i in reversed(done):
            if i.pnl < 0:
                streak += 1
            else:
                break
        locked_until = done[-1].closed_ts + cfg.lockout_hours * 3600 if streak >= cfg.max_consecutive_losses else None
        numbers["loss_streak"] = streak
        add("no loss lockout", locked_until is None or now >= locked_until, "%d losing idea(s) in a row (lockout at %d)" % (streak, cfg.max_consecutive_losses) if locked_until is None or now >= locked_until else
            "%d losing ideas in a row: no new trade until %s" % (streak, hhmm(locked_until)))
        if not nums["positions_without_stop"]:
            d_int, d_firm = nums["daily_internal_worst"], nums["daily_firm_worst"]
            add("daily loss room", d_int["internal_room"] > 0 and d_firm["firm_room"] > 0,
                "worst case today (day start %s): lost %s so far, %s left under the internal %.1f%% stop, %s under the firm's %g%% limit less the margin" % (
                    d_int["boundary"], money(d_int["loss_so_far"]), money(d_int["internal_room"]), cfg.internal_daily_stop_pct, money(d_firm["firm_room"]), st.daily_pct)
                if d_int["internal_room"] > 0 and d_firm["firm_room"] > 0 else
                "no room left today: %s (day start %s) leaves %s under the internal stop and %s under the firm's limit less the margin" % (
                    money(d_int["loss_so_far"]), d_int["boundary"], money(d_int["internal_room"]), money(d_firm["firm_room"])))
            ok_o = nums["overall_internal_room"] > 0 and nums["overall_firm_room"] > 0
            add("overall loss room", ok_o, "%s above the internal floor %s and %s above the firm's %s plus margin" % (
                money(nums["overall_internal_room"]), money(nums["internal_overall_floor"]), money(nums["overall_firm_room"]), money(st.firm_floor)) if ok_o else
                "no room left: %s above the internal floor %s, %s above the firm's floor plus margin" % (
                    money(nums["overall_internal_room"]), money(nums["internal_overall_floor"]), money(nums["overall_firm_room"])))
            limits = [Limit("per trade risk (%g%% = %s)" % (cfg.risk_per_trade_pct, money(nums["risk_per_trade"])), max_loss=nums["risk_per_trade"]),
                      Limit("internal daily stop (day start %s)" % d_int["boundary"], max_loss=d_int["internal_room"]),
                      Limit("firm daily limit less margin (day start %s)" % d_firm["boundary"], max_loss=d_firm["firm_room"]),
                      Limit("internal overall stop", max_loss=nums["overall_internal_room"]),
                      Limit("firm overall limit less margin", max_loss=nums["overall_firm_room"]),
                      Limit("lots cap in config/risk.json", max_lots=cfg.lots_cap)]
            if prm["max_lot"] is not None:
                limits.append(Limit("terminal maximum lot", max_lots=prm["max_lot"]))
            if done and done[-1].pnl < 0:
                limits.append(Limit("no size increase after a loss (last idea %g lots)" % done[-1].lots, max_lots=done[-1].lots))
        else:
            for n in ("daily loss room", "overall loss room"):
                skip(n, "a position has no stop, so the open risk is unbounded")
    else:
        for n in ("every open position has a stop", "open ideas below the limit", "no loss lockout", "daily loss room", "overall loss room"):
            skip(n, "the account numbers or the instrument specification are not usable")

    # ---- the size
    sizing: Optional[SizeResult] = None
    usual: List[dict] = []
    if pr_ok and limits and prm is not None:
        try:
            sizing = size_trade(float(pr["risk_worst_points"]), tick_size=prm["tick"], tick_value_per_lot=prm["tick_value"], min_lot=prm["min_lot"],
                                lot_step=prm["step"], slippage_points=cfg.slippage_allowance, commission_per_lot=prm["commission"], limits=limits)
            add("size fits every limit", sizing.ok, "%s lots, loses %s at the stop (%.2f%% of the starting balance)" % (
                ("%.2f" % sizing.lots).rstrip("0").rstrip("."), money(sizing.loss_at_lots), 100.0 * sizing.loss_at_lots / st.starting_balance) + ", set by the %s" % sizing.decided_by if sizing.ok else sizing.reason)
            budget = min(l.max_loss for l in limits if l.max_loss is not None)
            for r in loss_table(float(pr["risk_worst_points"]), list(inp.usual_lots), tick_size=prm["tick"], tick_value_per_lot=prm["tick_value"],
                                slippage_points=cfg.slippage_allowance, commission_per_lot=prm["commission"], balance=st.starting_balance):
                r["within_limits"] = r["loss_usd"] <= budget + 1e-9
                usual.append(r)
        except ValueError as exc:
            add("size fits every limit", False, "cannot size: %s" % exc)
    else:
        skip("size fits every limit", "an earlier check failed, so there is no stop distance or no set of limits")

    passed = all(c.ok for c in checks) and sizing is not None and sizing.ok
    if st is not None and st.mode == "challenge":
        label = "RISK CHECK PASSED (challenge mode)"
    else:
        label = "RISK CHECK PASSED (PRACTICE, not a challenge approval)"
    status = label if passed else "BLOCKED"
    fp_core = {"proposal": pr.get("fingerprint") if isinstance(pr, dict) else None, "settings": cfg.fingerprint(), "lots": sizing.lots if sizing else None,
               "passed": passed, "seq": st.events if st else None, "failed": [c.name for c in checks if not c.ok]}
    fp = hashlib.sha256(json.dumps(fp_core, sort_keys=True).encode()).hexdigest()[:12]
    return Verdict(passed, status, now, checks, sizing, numbers, usual, notes, fp,
                   pr.get("fingerprint") if isinstance(pr, dict) else None, cfg.fingerprint())
