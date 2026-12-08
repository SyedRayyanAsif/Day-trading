"""Position sizing from the stop. Nothing about gold is hardcoded: contract details come in as arguments.

  loss per lot = (stop distance + slippage allowance) / tick size x tick value per lot + commission per lot
  lots         = the largest size on the lot grid whose loss at the stop fits EVERY limit, rounded DOWN

The stop distance is measured from the worst fill (the far edge of the entry zone, spread included), so the loss is
the worst the trade can cost if its stop is hit as planned, plus the slippage allowance. If even the smallest lot
risks more than a limit allows, the trade is REJECTED. The size is never rounded up to the minimum lot, and it is
never raised to match a habit.

All money arithmetic is done in decimals, losses are rounded UP to the cent and limits DOWN to the cent, so rounding
can only ever make the trade look slightly worse."""
from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, Decimal
from typing import Dict, List, Optional, Sequence

CENT = Decimal("0.01")


def D(x) -> Decimal:
    return Decimal(str(x))


@dataclass(frozen=True)
class Limit:
    """One cap on the trade: the most it may lose at its stop (USD), and/or the most lots it may carry."""
    name: str
    max_loss: Optional[float] = None
    max_lots: Optional[float] = None


@dataclass(frozen=True)
class SizeResult:
    ok: bool
    lots: float                     # 0.0 when rejected
    loss_per_lot: float
    loss_at_lots: float             # USD at the stop, rounded up to the cent
    decided_by: str                 # the limit that set the size, or that made the trade impossible
    reason: str
    rows: List[dict]                # one per limit: name, cap in USD, lots that limit allows


def loss_per_lot(risk_points: float, tick_size: float, tick_value_per_lot: float, slippage_points: float, commission_per_lot: float) -> Decimal:
    return (D(risk_points) + D(slippage_points)) / D(tick_size) * D(tick_value_per_lot) + D(commission_per_lot)


def _grid_floor(x: Decimal, min_lot: Decimal, step: Decimal) -> Decimal:
    """The largest min_lot + k x step that is at most x, or 0 when x is below the minimum lot."""
    if x < min_lot:
        return Decimal(0)
    return min_lot + ((x - min_lot) / step).to_integral_value(ROUND_FLOOR) * step


def _check(name: str, x, positive: bool = True) -> None:
    if not isinstance(x, (int, float)) or isinstance(x, bool) or not math.isfinite(x) or (x <= 0 if positive else x < 0):
        raise ValueError("%s=%r is not a usable number" % (name, x))


def size_trade(risk_points: float, *, tick_size: float, tick_value_per_lot: float, min_lot: float, lot_step: float,
               slippage_points: float, commission_per_lot: float, limits: Sequence[Limit]) -> SizeResult:
    """Largest allowed size, or a rejection saying which limit decided. Raises ValueError for numbers that cannot be used."""
    _check("stop distance", risk_points)
    _check("tick size", tick_size)
    _check("tick value per lot", tick_value_per_lot)
    _check("minimum lot", min_lot)
    _check("lot step", lot_step)
    _check("slippage allowance", slippage_points, positive=False)
    _check("commission per lot", commission_per_lot, positive=False)
    if not limits or not any(l.max_loss is not None for l in limits):
        raise ValueError("at least one loss limit is needed to size a trade")
    lpl = loss_per_lot(risk_points, tick_size, tick_value_per_lot, slippage_points, commission_per_lot)
    mn, step = D(min_lot), D(lot_step)
    rows: List[dict] = []
    best, who = None, ""
    for lim in limits:
        allow = None                                                   # lots this limit allows, unbounded when it has no cap
        cap_usd = None
        if lim.max_loss is not None:
            cap_usd = max(D(lim.max_loss), Decimal(0)).quantize(CENT, ROUND_DOWN)
            allow = _grid_floor(cap_usd / lpl, mn, step)
        if lim.max_lots is not None:
            by_lots = _grid_floor(max(D(lim.max_lots), Decimal(0)), mn, step)
            allow = by_lots if allow is None else min(allow, by_lots)
        rows.append({"limit": lim.name, "max_loss_usd": None if cap_usd is None else float(cap_usd),
                     "max_lots": None if lim.max_lots is None else lim.max_lots, "lots_allowed": float(allow)})
        if best is None or allow < best:
            best, who = allow, lim.name
    lpl_f = float(lpl)
    if best < mn:
        smallest = (mn * lpl).quantize(CENT, ROUND_CEILING)
        cap = next((r for r in rows if r["limit"] == who), {})
        why = ("the smallest lot (%s) would lose $%s at this stop, more than the %s allows%s. Not rounded up, not taken" % (
            mn.normalize(), smallest, who, " ($%.2f)" % cap["max_loss_usd"] if cap.get("max_loss_usd") is not None else ""))
        return SizeResult(False, 0.0, lpl_f, float(smallest), who, why, rows)
    lots = best
    while lots >= mn and any(lim.max_loss is not None and (lots * lpl).quantize(CENT, ROUND_CEILING) > max(D(lim.max_loss), Decimal(0)).quantize(CENT, ROUND_DOWN)
                             for lim in limits):
        lots -= step                                                   # cannot happen, because lots were floored, kept as a guard
    if lots < mn:
        return SizeResult(False, 0.0, lpl_f, float((mn * lpl).quantize(CENT, ROUND_CEILING)), who, "no size fits every limit", rows)
    loss = (lots * lpl).quantize(CENT, ROUND_CEILING)
    return SizeResult(True, float(lots), lpl_f, float(loss), who, "%s lots, set by the %s" % (lots.normalize(), who), rows)


def loss_table(risk_points: float, lots_list: Sequence[float], *, tick_size: float, tick_value_per_lot: float, slippage_points: float,
               commission_per_lot: float, balance: float) -> List[Dict[str, float]]:
    """What a stop out costs at each size: used to show the user's habitual sizes next to the sized trade."""
    lpl = loss_per_lot(risk_points, tick_size, tick_value_per_lot, slippage_points, commission_per_lot)
    out = []
    for lots in lots_list:
        usd = (D(lots) * lpl).quantize(CENT, ROUND_CEILING)
        out.append({"lots": lots, "loss_usd": float(usd), "pct_of_balance": round(float(usd) / balance * 100, 2)})
    return out
