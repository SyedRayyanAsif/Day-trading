"""Plain text and JSON for a Verdict and for the account state."""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from .engine import Verdict, hhmm, money
from .tracker import TrackerState, describe


def _when(ts: int, tz: Optional[str]) -> str:
    s = hhmm(ts)
    return s + (" | %s terminal" % dt.datetime.fromtimestamp(ts, dt.timezone.utc).astimezone(ZoneInfo(tz)).strftime("%H:%M") if tz else "")


def to_json_dict(v: Verdict) -> Dict[str, Any]:
    s = v.sizing
    return {"passed": v.passed, "status": v.status, "as_of": v.as_of, "fingerprint": v.fingerprint, "proposal_fingerprint": v.proposal_fingerprint,
            "settings_fingerprint": v.settings_fingerprint,
            "checks": [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in v.checks],
            "sizing": None if s is None else {"ok": s.ok, "lots": s.lots, "loss_at_stop_usd": s.loss_at_lots, "loss_per_lot_usd": s.loss_per_lot,
                                              "decided_by": s.decided_by, "reason": s.reason, "limits": s.rows},
            "usual_sizes": v.usual, "numbers": v.numbers, "notes": v.notes}


def render_numbers(n: Dict[str, Any]) -> List[str]:
    if not n:
        return []
    out = ["Account numbers (as you entered them):",
           "  balance %s, equity %s, starting balance %s" % (money(n["balance"]), money(n["equity"]), money(n["starting_balance"])),
           "  open risk if every stop is hit %s, so the worst case account value is %s" % (money(n["open_risk"]), money(n["worst_now"])),
           "  per trade risk budget %s | internal overall floor %s | firm overall floor %s (margin %s)" % (
               money(n["risk_per_trade"]), money(n["internal_overall_floor"]), money(n["firm_overall_floor"]) if n["firm_overall_floor"] is not None else "unknown", money(n["margin"])),
           "  daily loss so far, measured from each possible day start (the firm's reset time is unknown):"]
    for d in n["days"]:
        out.append("    from %-16s start balance %s, lost %s, room %s internal / %s firm" % (
            d["boundary"], money(d["start_balance"]), money(d["loss_so_far"]), money(d["internal_room"]),
            money(d["firm_room"]) if d["firm_room"] is not None else "unknown"))
    return out


def render(v: Verdict, tz: Optional[str] = None) -> str:
    out = ["RISK CHECK  %s" % _when(v.as_of, tz), "RESULT: %s" % v.status]
    if v.failed:
        out.append("Blocked by %d check(s): %s" % (len(v.failed), ", ".join(c.name for c in v.failed)))
    out.append("")
    out.append("Checks (any failure blocks the trade, and every check is shown):")
    for c in v.checks:
        out.append("  [%s] %-34s %s" % ("pass" if c.ok else "FAIL", c.name, c.detail))
    s = v.sizing
    if s is not None:
        out.append("")
        if s.ok:
            out.append("=" * 64)
            out.append("MAXIMUM SIZE: %.2f lots in total (stacked tickets count together), one idea" % s.lots)
            out.append("  loses %s at the stop (slippage allowance and commission included), set by the %s" % (money(s.loss_at_lots), s.decided_by))
            out.append("  This is a CEILING, not an instruction. A smaller size is always allowed, a larger one never.")
        else:
            out.append("NO SIZE: %s" % s.reason)
        out.append("  limits:")
        for r in s.rows:
            cap = []
            if r["max_loss_usd"] is not None:
                cap.append("may lose %s" % money(r["max_loss_usd"]))
            if r["max_lots"] is not None:
                cap.append("at most %g lots" % r["max_lots"])
            out.append("    %-62s %-26s -> %.2f lots" % (r["limit"], ", ".join(cap), r["lots_allowed"]))
    if v.usual:
        out.append("")
        out.append("Your usual sizes against this stop (information only):")
        for u in v.usual:
            out.append("  %.2f lots would lose %s at the stop (%.2f%% of the starting balance): %s" % (
                u["lots"], money(u["loss_usd"]), u["pct_of_balance"], "within every limit" if u["within_limits"] else "OVER the limits, not allowed"))
    num = render_numbers(v.numbers)
    if num:
        out.append("")
        out += num
    if v.notes:
        out.append("")
        out.append("Notes:")
        out += ["  - " + n for n in v.notes]
    out.append("")
    out.append("This is a risk check, not an approval. Approval is your own decision (Phase 10). Settings fingerprint %s, verdict %s." % (v.settings_fingerprint, v.fingerprint))
    return "\n".join(out)


def render_account(st: TrackerState, nums: Optional[Dict[str, Any]], now: int, snapshot_max_min: int, tz: Optional[str] = None) -> str:
    out = describe(st)
    if st.snapshot is not None:
        age = (now - st.snapshot["ts"]) / 60.0
        out.append("Last account numbers entered %s (%.0f min ago, %s)" % (_when(st.snapshot["ts"], tz), age, "fresh" if 0 <= age <= snapshot_max_min else "STALE, update before trading"))
        if st.changes_after_snapshot:
            out.append("A result or adjustment was recorded after that snapshot: enter a new one.")
        for p in st.snapshot["positions"]:
            out.append("  open: %s %s %s lots at %.2f, stop %s, take profit %s, idea %s" % (
                p.id, p.side, p.lots, p.entry, "NONE" if p.stop is None else "%.2f" % p.stop, "none" if p.take_profit is None else "%.2f" % p.take_profit, p.idea or "(none)"))
    elif st.state != "NOT_STARTED":
        out.append("No account numbers entered yet. Run: account snapshot --balance B --equity E")
    if nums:
        out += render_numbers(nums)
    if st.trades:
        out.append("Closed trades recorded in this phase: %d" % len(st.trades))
    return "\n".join(out)
