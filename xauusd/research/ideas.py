"""The three simple strategies. Each looks only at bars that had CLOSED at the decision time, which is the close of an M15 bar.

  trend_pullback : the H1 trend is up (EMA50 above EMA200) and an M15 bar closes back above its EMA20 after the bar before closed below it
                   (buy). The mirror image in a down trend (sell).
  range_breakout : the Asian range is the high and low of the M15 bars from 00:00 to 07:00 UTC. The first M15 close beyond it between 07:00
                   and 11:00 UTC is the trade, once a day.
  mean_reversion : an M15 close below the lower Bollinger band (20, 2) with RSI(14) under 30 is a buy, above the upper band with RSI over 70 a
                   sell. At most one idea every 4 M15 bars.

Added on 2026-12-08, after the first three came out at no edge, and fixed BEFORE their first result:
  donchian_breakout : an M15 close above the highest high of the 20 M15 bars before it with the H1 trend up (EMA50 above EMA200), or below the lowest
                      low with the trend down. At most one idea every 8 M15 bars.
  prev_day_breakout : the first M15 close between 07:00 and 17:00 UTC beyond the high or low of the previous trading day's M15 bars, once a day.
  range_fade        : the Asian range as above. A bar between 07:00 and 11:00 UTC that pokes beyond it but closes back inside is faded (a false break:
                      high beyond and close inside is a sell, low beyond and close inside is a buy), once a day.

The stop is `stop_atr` times the M15 ATR(14) at the decision, never closer than `min_stop` points. These are textbook rules fixed before any
result and never tuned. Time of day, news skip, one position at a time and the daily trade cap are applied later, in sim.py, to every strategy alike."""
from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass
from typing import List, Optional, Sequence

from .. import indicators as I
from ..data.timeframes import Candle

STRATEGIES = ("trend_pullback", "range_breakout", "mean_reversion", "donchian_breakout", "prev_day_breakout", "range_fade")


@dataclass(frozen=True)
class Idea:
    strategy: str
    as_of: int                    # the moment the idea is known: close of the M15 bar
    side: str                     # "buy" | "sell"
    stop_dist: Optional[float] = None     # points from the fill price, for the simple strategies
    stop_price: Optional[float] = None    # absolute stop, for the current signal
    target_price: Optional[float] = None  # the signal's own target, used only by its "native" setting
    zone_low: Optional[float] = None
    zone_high: Optional[float] = None
    expiry: Optional[int] = None
    max_spread: Optional[float] = None


def _stop(atr: float, stop_atr: float, min_stop: float) -> float:
    return max(min_stop, stop_atr * atr)


def build(strategy: str, m15: Sequence[Candle], h1: Sequence[Candle], stop_atr: float, min_stop: float) -> List[Idea]:
    if strategy not in STRATEGIES:
        raise ValueError("unknown strategy %r" % strategy)
    closes = [c.close for c in m15]
    atr = I.atr(m15, 14)
    out: List[Idea] = []
    if strategy == "trend_pullback":
        e20 = I.ema(closes, 20)
        h1c = [c.close for c in h1]
        e50, e200 = I.ema(h1c, 50), I.ema(h1c, 200)
        h1_end = [c.ts + 3600 for c in h1]
        for i in range(1, len(m15)):
            if atr[i] is None or e20[i] is None or e20[i - 1] is None:
                continue
            as_of = m15[i].ts + 900
            j = bisect_right(h1_end, as_of) - 1             # the last H1 bar closed by then
            if j < 0 or e50[j] is None or e200[j] is None:
                continue
            d = _stop(atr[i], stop_atr, min_stop)
            if e50[j] > e200[j] and closes[i - 1] < e20[i - 1] and closes[i] > e20[i]:
                out.append(Idea(strategy, as_of, "buy", stop_dist=d))
            elif e50[j] < e200[j] and closes[i - 1] > e20[i - 1] and closes[i] < e20[i]:
                out.append(Idea(strategy, as_of, "sell", stop_dist=d))
    elif strategy == "range_breakout":
        day, hi, lo, done = None, None, None, False
        for i, c in enumerate(m15):
            d0 = c.ts - c.ts % 86400
            if d0 != day:
                day, hi, lo, done = d0, None, None, False
            sec = c.ts - d0
            if sec < 7 * 3600:
                hi = c.high if hi is None else max(hi, c.high)
                lo = c.low if lo is None else min(lo, c.low)
                continue
            if done or hi is None or atr[i] is None or sec >= 11 * 3600:
                continue
            if c.close > hi:
                out.append(Idea(strategy, c.ts + 900, "buy", stop_dist=_stop(atr[i], stop_atr, min_stop)))
                done = True
            elif c.close < lo:
                out.append(Idea(strategy, c.ts + 900, "sell", stop_dist=_stop(atr[i], stop_atr, min_stop)))
                done = True
    elif strategy == "donchian_breakout":
        h1c = [c.close for c in h1]
        e50, e200 = I.ema(h1c, 50), I.ema(h1c, 200)
        h1_end = [c.ts + 3600 for c in h1]
        last = -10 ** 9
        for i in range(20, len(m15)):
            if atr[i] is None or i - last < 8:
                continue
            as_of = m15[i].ts + 900
            j = bisect_right(h1_end, as_of) - 1
            if j < 0 or e50[j] is None or e200[j] is None:
                continue
            hh = max(c.high for c in m15[i - 20:i])
            ll = min(c.low for c in m15[i - 20:i])
            d = _stop(atr[i], stop_atr, min_stop)
            if e50[j] > e200[j] and closes[i] > hh:
                out.append(Idea(strategy, as_of, "buy", stop_dist=d))
                last = i
            elif e50[j] < e200[j] and closes[i] < ll:
                out.append(Idea(strategy, as_of, "sell", stop_dist=d))
                last = i
    elif strategy == "prev_day_breakout":
        day, cur_hi, cur_lo, pre_hi, pre_lo, done = None, None, None, None, None, False
        for i, c in enumerate(m15):
            d0 = c.ts - c.ts % 86400
            if d0 != day:
                if cur_hi is not None:
                    pre_hi, pre_lo = cur_hi, cur_lo
                day, cur_hi, cur_lo, done = d0, None, None, False
            sec = c.ts - d0
            if pre_hi is not None and not done and atr[i] is not None and 7 * 3600 <= sec < 17 * 3600:
                if c.close > pre_hi:
                    out.append(Idea(strategy, c.ts + 900, "buy", stop_dist=_stop(atr[i], stop_atr, min_stop)))
                    done = True
                elif c.close < pre_lo:
                    out.append(Idea(strategy, c.ts + 900, "sell", stop_dist=_stop(atr[i], stop_atr, min_stop)))
                    done = True
            cur_hi = c.high if cur_hi is None else max(cur_hi, c.high)      # the day's own range grows only after the bar is judged
            cur_lo = c.low if cur_lo is None else min(cur_lo, c.low)
    elif strategy == "range_fade":
        day, hi, lo, done = None, None, None, False
        for i, c in enumerate(m15):
            d0 = c.ts - c.ts % 86400
            if d0 != day:
                day, hi, lo, done = d0, None, None, False
            sec = c.ts - d0
            if sec < 7 * 3600:
                hi = c.high if hi is None else max(hi, c.high)
                lo = c.low if lo is None else min(lo, c.low)
                continue
            if done or hi is None or atr[i] is None or sec >= 11 * 3600:
                continue
            if c.high > hi and c.close < hi:
                out.append(Idea(strategy, c.ts + 900, "sell", stop_dist=_stop(atr[i], stop_atr, min_stop)))
                done = True
            elif c.low < lo and c.close > lo:
                out.append(Idea(strategy, c.ts + 900, "buy", stop_dist=_stop(atr[i], stop_atr, min_stop)))
                done = True
    else:
        r = I.rsi(closes, 14)
        last = -10 ** 9
        for i in range(20, len(m15)):
            if atr[i] is None or r[i] is None or i - last < 4:
                continue
            w = closes[i - 19:i + 1]
            m = sum(w) / 20.0
            sd = math.sqrt(sum((x - m) ** 2 for x in w) / 20.0)
            if closes[i] < m - 2 * sd and r[i] < 30:
                out.append(Idea(strategy, m15[i].ts + 900, "buy", stop_dist=_stop(atr[i], stop_atr, min_stop)))
                last = i
            elif closes[i] > m + 2 * sd and r[i] > 70:
                out.append(Idea(strategy, m15[i].ts + 900, "sell", stop_dist=_stop(atr[i], stop_atr, min_stop)))
                last = i
    return out


def from_proposals(offers: Sequence[dict]) -> List[Idea]:
    """The current signal engine's offers (one per run of the same zone, see backtest.sim.offers) as ideas."""
    out = []
    for p in offers:
        z = p["entry"]
        out.append(Idea("current_signal", p["as_of"], p["direction"].lower(), stop_price=p["stop"], target_price=p["take_profit"],
                        zone_low=z["zone_low"], zone_high=z["zone_high"], expiry=p["expiry"]["ts"],
                        max_spread=p.get("spread", {}).get("max_acceptable_in_terminal")))
    return out
