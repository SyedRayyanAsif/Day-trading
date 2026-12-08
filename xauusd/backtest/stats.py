"""Plain statistics for a list of simulated trades. Nothing here is tuned. Small samples get wide intervals and the
verdict says "not enough trades" instead of pretending."""
from __future__ import annotations

import datetime as dt
import math
import random
from collections import defaultdict
from typing import Callable, Dict, List, Optional, Sequence, Tuple

UTC = dt.timezone.utc


def quantile(xs_sorted: Sequence[float], f: float) -> Optional[float]:
    """The value at fraction f of an ascending list: index int(f x length), never past the last one. None for an empty list."""
    if not xs_sorted:
        return None
    return xs_sorted[min(len(xs_sorted) - 1, int(f * len(xs_sorted)))]


def wilson(k: int, n: int, z: float = 1.96) -> Optional[Tuple[float, float]]:
    """95 percent Wilson interval for a proportion k of n."""
    if n <= 0:
        return None
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, centre - half), min(1.0, centre + half)


def bootstrap_mean_ci(xs: Sequence[float], n: int = 10000, seed: int = 1, level: float = 0.95) -> Optional[Tuple[float, float]]:
    """Percentile bootstrap interval for the mean. Seeded, so the same trades always give the same interval."""
    if len(xs) < 2:
        return None
    rng = random.Random(seed)
    m = len(xs)
    means = sorted(sum(xs[rng.randrange(m)] for _ in range(m)) / m for _ in range(n))
    lo, hi = (1 - level) / 2, 1 - (1 - level) / 2
    return means[int(lo * (n - 1))], means[int(math.ceil(hi * (n - 1)))]


def equity_stats(pnls: Sequence[float], start: float) -> Dict[str, float]:
    """Drawdown of the closed trade balance, in time order."""
    bal, peak, dd, worst_pct, streak, longest = start, start, 0.0, 0.0, 0, 0
    for x in pnls:
        bal += x
        peak = max(peak, bal)
        dd = max(dd, peak - bal)
        worst_pct = max(worst_pct, (peak - bal) / peak * 100.0)
        streak = streak + 1 if x < 0 else 0
        longest = max(longest, streak)
    return {"final_balance": round(bal, 2), "max_drawdown_usd": round(dd, 2), "max_drawdown_pct": round(worst_pct, 2), "longest_losing_streak": longest}


def summarize(trades: Sequence, start: float = 5000.0, seed: int = 1, boot: int = 10000) -> Dict[str, object]:
    """Counts, win rate with its interval, expectancy in dollars and in R, profit factor and drawdown. `trades` need
    pnl, r, hold_min and exit_ts."""
    n = len(trades)
    if n == 0:
        return {"trades": 0}
    ordered = sorted(trades, key=lambda t: (t.exit_ts, t.id))
    pnls = [t.pnl for t in ordered]
    rs = [t.r for t in ordered]
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x < 0]
    gross_w, gross_l = sum(wins), -sum(losses)
    out: Dict[str, object] = {
        "trades": n, "wins": len(wins), "losses": len(losses), "flat": n - len(wins) - len(losses),
        "win_rate": round(len(wins) / n, 4), "win_rate_ci": wilson(len(wins), n),
        "net_pnl": round(sum(pnls), 2), "avg_win": round(gross_w / len(wins), 2) if wins else 0.0,
        "avg_loss": round(-gross_l / len(losses), 2) if losses else 0.0,
        "profit_factor": round(gross_w / gross_l, 3) if gross_l > 0 else None,
        "expectancy_usd": round(sum(pnls) / n, 2), "expectancy_r": round(sum(rs) / n, 4),
        "expectancy_r_ci": bootstrap_mean_ci(rs, boot, seed), "avg_hold_min": round(sum(t.hold_min for t in ordered) / n, 1),
    }
    out.update(equity_stats(pnls, start))
    return out


def group(trades: Sequence, key: Callable) -> Dict[str, Dict[str, object]]:
    by: Dict[str, List] = defaultdict(list)
    for t in trades:
        by[key(t)].append(t)
    return {k: _brief(v) for k, v in sorted(by.items())}


def _brief(ts: Sequence) -> Dict[str, object]:
    n = len(ts)
    return {"trades": n, "wins": sum(1 for t in ts if t.pnl > 0), "net_pnl": round(sum(t.pnl for t in ts), 2),
            "expectancy_r": round(sum(t.r for t in ts) / n, 3)}


def week_of(ts: int) -> str:
    d = dt.datetime.fromtimestamp(ts, UTC).date()
    return (d - dt.timedelta(days=d.weekday())).isoformat()


def verdict(summary: Dict[str, object], min_trades: int) -> Tuple[str, str]:
    """Fixed in advance (config/backtest.json): with fewer than min_trades there is no verdict, whatever the sign. With enough
    trades the 95 percent bootstrap interval of the expectancy in R decides: all above zero, all below zero, or inconclusive."""
    n = int(summary.get("trades", 0))
    if n < min_trades:
        return "NOT ENOUGH TRADES", "%d trades, and %d are needed before a result means anything. The numbers below describe this sample only" % (n, min_trades)
    lo, hi = summary["expectancy_r_ci"]
    if lo > 0:
        return "POSITIVE EXPECTANCY SUPPORTED", "the 95%% interval of the expectancy is %+.2f to %+.2f R, all above zero (still only this period, mid prices, assumed costs)" % (lo, hi)
    if hi < 0:
        return "NEGATIVE EXPECTANCY", "the 95%% interval of the expectancy is %+.2f to %+.2f R, all below zero" % (lo, hi)
    return "INCONCLUSIVE", "the 95%% interval of the expectancy is %+.2f to %+.2f R, which includes zero" % (lo, hi)
