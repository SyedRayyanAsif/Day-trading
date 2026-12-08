"""Plain text report of a Decision, and its JSON form."""
from __future__ import annotations

import datetime as dt
from typing import List, Optional

from .engine import Decision, hhmm


def _line(ok: bool) -> str:
    return "pass" if ok else "FAIL"


def to_json_dict(d: Decision) -> dict:
    return {
        "decision": d.decision, "as_of": d.as_of,
        "gates": [{"name": g.name, "ok": g.ok, "detail": g.detail} for g in d.gates],
        "candidates": [{"label": c.label, "state": c.state, "reason": c.reason, "score": None if c.score is None else round(c.score.total, 1),
                        "gates": [{"name": g.name, "ok": g.ok, "detail": g.detail} for g in c.gates]} for c in d.candidates],
        "watching": d.watching, "notes": d.notes, "proposal": d.proposal, "summary": d.summary,
    }


def render(d: Decision, terminal_tz: Optional[str] = None) -> str:
    out: List[str] = []
    when = "%s UTC" % hhmm(d.as_of)
    if terminal_tz:
        when += " | %s terminal" % hhmm(d.as_of, terminal_tz)
    day = dt.datetime.fromtimestamp(d.as_of, dt.timezone.utc).strftime("%a %Y-%m-%d")
    out.append("XAUUSD  %s  %s" % (day, when))
    out.append("DECISION: %s" % d.decision)
    if d.decision == "NO TRADE":
        failed = d.failed
        if failed:
            out.append("Blocked by %d hard gate(s): %s" % (len(failed), ", ".join(g.name for g in failed)))
        else:
            out.append("Every hard gate passed, but no setup is complete. NO TRADE is the default answer.")
    out.append("")
    out.append("Hard gates (any failure means NO TRADE):")
    for g in d.gates:
        out.append("  [%s] %-30s %s" % (_line(g.ok), g.name, g.detail))
    if d.candidates:
        idle = [c for c in d.candidates if c.state == "idle"]
        live = [c for c in d.candidates if c.state != "idle"]
        out.append("")
        out.append("Setups examined: %d zone(s) in the allowed direction, %d where price has not come back to it" % (len(d.candidates), len(idle)))
        for c in live:
            extra = "" if c.score is None else "  score %.1f" % c.score.total
            out.append("  - %s [%s]%s %s" % (c.label, c.state, extra, ("(" + c.reason + ")") if c.reason else ""))
    if d.watching:
        out.append("")
        out.append("Zones being watched (no trade until price retests one and the M1 break appears):")
        out += ["  - " + w for w in d.watching]
    p = d.proposal
    if p:
        e = p["entry"]
        out.append("")
        out.append("=" * 64)
        out.append("PROPOSAL %s  (fingerprint %s)" % (p["direction"], p["fingerprint"]))
        out.append("  price now        %.2f   (%s)" % (p["price_now"], p["price_note"]))
        out.append("  entry zone       %.2f to %.2f   %s" % (e["zone_low"], e["zone_high"], e["rule"]))
        out.append("  stop             %.2f   (%.2f points from the fill, spread included)" % (p["stop"], p["stop_distance_points"]))
        out.append("  take profit      %.2f   first structural target %.2f" % (p["take_profit"], p["target_level"]))
        rr = p["reward_risk"]
        out.append("  reward to risk   %.2f at the worst edge of the entry zone, %.2f at the feed price (needs %.2f)" % (rr["at_worst_edge"], rr["at_feed_price"], rr["needed"]))
        out.append("  lots             not sized. %s" % p["lots_note"])
        for l in p["indicative_loss_at_stop"]:
            pct = "" if l["pct_of_balance"] is None else " = %.2f%% of the balance" % l["pct_of_balance"]
            out.append("    for reference, %.2f lots would lose about $%.2f at the stop%s" % (l["lots"], l["loss_at_stop_usd"], pct))
        out.append("    (%s)" % p["indicative_note"])
        out.append("  higher timeframes %s" % ", ".join("%s %s" % kv for kv in p["higher_timeframe"]["trends"].items()))
        s = p["setup"]
        out.append("  setup            %s %s %.2f to %.2f on %s, %s" % (s["side"], s["kind"], s["zone_low"], s["zone_high"], s["tf"], s["detail"]))
        out.append("    retest         " + s["retest"])
        out.append("    trigger        " + s["trigger"])
        out.append("    stop basis     %.2f, %s" % (s["stop_reference"], s["stop_basis"]))
        for k in ("technical", "liquidity", "momentum", "fundamental"):
            for t in p["reasoning"][k]:
                out.append("  %-16s %s" % (k, t))
        n = p["news"]
        out.append("  news             %s%s" % (n["status"], "" if not n["next_event"] else ", next %s at %s: %s" % (n["next_event"]["class"], n["next_event"]["utc"], n["next_event"]["title"][:60])))
        sp = p["spread"]
        out.append("  spread           %.2f %s, accept at most %.2f in the terminal" % (sp["used"], "measured" if sp["measured"] else "ASSUMED, not measured", sp["max_acceptable_in_terminal"]))
        sc = p["score"]
        out.append("  score            %.1f of 100 (minimum %g). A checklist with untested weights, not a probability" % (sc["total"], sc["min_score"]))
        for c in sc["components"]:
            out.append("    %-19s %4.1f / %-3g  %s" % (c["name"], c["points"], c["weight"], c["why"]))
        out.append("  win probability  " + p["win_probability"])
        ex = p["expiry"]
        out.append("  valid until      %s%s (%d min)" % (ex["utc"], "" if not ex["terminal"] else " | %s terminal" % ex["terminal"], ex["minutes"]))
        out.append("  invalidation:")
        out += ["    - " + t for t in p["invalidation"]]
        out.append("  before you place anything:")
        out += ["    - " + t for t in p["before_you_place"]]
        out.append("  STATUS: " + p["status"])
        out.append("=" * 64)
    if d.notes:
        out.append("")
        out.append("Notes:")
        out += ["  - " + n for n in d.notes]
    return "\n".join(out)
