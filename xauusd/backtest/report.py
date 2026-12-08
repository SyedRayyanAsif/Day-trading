"""Plain text report of one backtest period. Says what the numbers are and what they are not."""
from __future__ import annotations

from typing import Any, Dict, List


def _pct(x) -> str:
    return "n/a" if x is None else "%.1f%%" % (100 * x)


def _ci(ci, fmt="%+.2f") -> str:
    return "n/a" if not ci else (fmt + " to " + fmt) % (ci[0], ci[1])


def _table(rows: Dict[str, Dict[str, Any]], title: str) -> List[str]:
    if not rows:
        return []
    out = ["  %s" % title]
    for k, v in rows.items():
        out.append("    %-34s %4d trades, %3d won, net %9.2f, expectancy %+.2f R" % (k[:34], v["trades"], v["wins"], v["net_pnl"], v["expectancy_r"]))
    return out


def render(r: Dict[str, Any]) -> str:
    c, s, f = r["costs"], r["summary"], r["funnel"]
    L: List[str] = []
    L.append("BACKTEST %s: %s to %s UTC (%d weekdays). Each period starts a fresh $%.0f practice account." % (r["period"].upper(), r["from"], r["to"], r["weekdays"], r["starting_balance"]))
    L.append("Settings fingerprints: backtest %(backtest)s, signals %(signals)s, risk %(risk)s. Prices are Twelve Data MID prices, not the FundedGrowX feed." % r["settings"])
    L.append("Assumed costs: spread %.2f, order delay %d s, stop slippage %.2f, entry slippage %.2f, trade closed after %d minutes. The terminal's real spread is unknown." % (
        c["spread"], c["delay_s"], c["stop_slip"], c["entry_slip"], r["hold_minutes"]))
    L.append("")
    L.append("STAGE 1, the signal engine on every open minute")
    L.append("  %d minutes, %d skipped (market closed, or fewer M1 bars than a live call would have)" % (f.get("minutes", 0), f.get("skipped", 0)))
    L.append("  %d minutes where every hard gate passed, %d minutes with a proposal" % (f.get("all_gates_ok", 0), f.get("proposals", 0)))
    if f.get("candidate_states"):
        L.append("  candidate minutes by state: " + ", ".join("%s %d" % kv for kv in sorted(f["candidate_states"].items(), key=lambda kv: -kv[1])))
    if f.get("failed_gates"):
        L.append("  gates that stopped minutes: " + ", ".join("%s %d" % kv for kv in sorted(f["failed_gates"].items(), key=lambda kv: -kv[1])))
    L.append("")
    L.append("STAGE 2, offers to trades (one offer per run of proposals for the same zone)")
    L.append("  %d offers, %d trades taken" % (r["offers"], s.get("trades", 0)))
    for k, v in sorted(r["skips"].items(), key=lambda kv: -kv[1]):
        L.append("    not taken: %s, %d" % (k, v))
    L.append("")
    label, why = r["verdict"]
    L.append("RESULT: %s" % label)
    L.append("  %s" % why)
    if s.get("trades"):
        L.append("  %d trades, %d won, %d lost, win rate %s (95%% interval %s)" % (s["trades"], s["wins"], s["losses"], _pct(s["win_rate"]), _ci(s["win_rate_ci"] and [100 * x for x in s["win_rate_ci"]], "%.0f%%")))
        L.append("  net %.2f USD, expectancy %+.2f USD and %+.3f R per trade (95%% interval of R: %s)" % (s["net_pnl"], s["expectancy_usd"], s["expectancy_r"], _ci(s["expectancy_r_ci"])))
        L.append("  average win %.2f, average loss %.2f, profit factor %s, average hold %.0f min" % (s["avg_win"], s["avg_loss"], s["profit_factor"], s["avg_hold_min"]))
        L.append("  closed trade drawdown %.2f USD (%.2f%%), longest losing streak %d, final balance %.2f" % (s["max_drawdown_usd"], s["max_drawdown_pct"], s["longest_losing_streak"], s["final_balance"]))
        L += _table(r["by_side"], "by side") + _table(r["by_setup"], "by setup") + _table(r["by_exit"], "by exit") + _table(r["by_week"], "by week (week start)")
    L.append("  challenge attempts on this period (a new $%.0f account after each pass or breach): %s" % (r["starting_balance"], ", ".join(
        "#%d %s with %d trades, balance %s" % (a["index"], a["result"], a["trades"], a["end_balance"]) for a in r["attempts"])))
    L.append("")
    L.append("MONTE CARLO (resampled weekdays of this period, daily limit measured from the day's starting balance, firm reset time unknown)")
    for ph, m in r["montecarlo"].items():
        if not m.get("paths"):
            L.append("  Phase %s: no days to sample" % ph)
            continue
        L.append("  Phase %s: pass %s, breach %s, unfinished %s of %d paths, median %s weekdays to pass (90%%: %s). Built from %d weekdays, %d with a trade" % (
            ph, _pct(m["pass"]), _pct(m["breach"]), _pct(m["unfinished"]), m["paths"], m["weekdays_to_pass_median"], m["weekdays_to_pass_p90"], m["days_sampled_from"], m["days_with_trades"]))
    sh = r["shuffle"]
    L.append("")
    L.append("SHUFFLE TEST (same sides and distances, entries moved to random open minutes)")
    if sh.get("runs"):
        L.append("  real mean %.3f R points over %d trades, random timing %.3f (5%% to 95%%: %.3f to %.3f), p = %.3f" % (
            sh["real_mean_r"], sh["trades"], sh["null_mean_r"], sh["null_p5"], sh["null_p95"], sh["p_value"]))
        L.append("  test of the test: an oracle that picks the better side after seeing the outcome gets %.3f R, p = %.3f (a test with enough trades flags it). "
                 "A coin flip at the real entry times: median p = %.2f, flagged in %s of flips (must be rare)" % (
                     sh["cheat_mean_r"] or 0.0, sh["cheat_p_value"] or 1.0, sh["coin_flip_p_values_median"], _pct(sh["coin_flip_share_below_0.05"])))
        if (sh["cheat_p_value"] or 1.0) > 0.05:
            L.append("  NOTE: the oracle was NOT flagged at p = 0.05, so with %d trades this test cannot tell skill from luck. Read its p value as weak evidence only" % sh["trades"])
    else:
        L.append("  not run: %s" % (sh.get("error") or "no trades"))
    if r.get("sensitivity"):
        L.append("")
        L.append("SENSITIVITY (one number moved at a time, everything else as in the base case)")
        for row in r["sensitivity"]:
            L.append("  %-20s %-6s %3d trades, net %9.2f, win %s, %+.3f R, drawdown %s%%, passed %d, breached %d" % (
                row["knob"], row["value"], row["trades"], row["net_pnl"], _pct(row["win_rate"]), row["expectancy_r"] or 0.0, row["max_drawdown_pct"], row["passed"], row["breached"]))
    L.append("")
    L.append("LIMITS: mid prices and an assumed spread, so real fills differ. The calendar is judged fresh at every replayed minute. The dollar index exists only from 2026-09-28, "
             "so before that the fundamentals part of the score is blank. A proposal is acted on at its first minute, one idea at a time. Nothing here is a forecast.")
    return "\n".join(L)
