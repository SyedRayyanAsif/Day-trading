"""Phase 9, stage 2: fills, exits and the account. Every expected number below was worked out by hand from the Phase 7 BUY story
proposal (hand checked in tests/test_signal_engine.py): zone 4054.20 to 4055.43, stop 4050.92, take profit 4073.81, risk at the
worst edge 4.7104 points, at the measured spread 0.40, so a half spread of 0.20.

  sizing with the pinned reference settings (0.5 percent = $25.00 per trade):
      loss per lot = (4.7104 + 0.30 slippage allowance) x 100 = $501.04, so 25 / 501.04 = 0.0499 lots, rounded DOWN to 0.04 lots
  the single trades below fill on a bar that opens at 4054.82 (the story's last price), so the ask is 4054.82 + 0.20 = 4055.02
      target:  the bid must reach 4073.81, so a bar high of 4074.01 or more. Result 0.04 x 100 x (4073.81 - 4055.02) = +$75.16
      stop:    the bid must fall to 4050.92, so a bar low of 4051.12 or less. It fills at 4050.92 - 0.30 = 4050.62,
               0.04 x 100 x (4050.62 - 4055.02) = -$17.60
  the walk_exit and try_fill tests use a fill bar that opens at 4054.90 instead (ask 4055.10)"""
import copy
import dataclasses
import unittest

from xauusd.backtest import sim as M
from xauusd.backtest.series import Series
from xauusd.config import StatusConfig
from xauusd.data.timeframes import Candle
from tests.risk_helpers import CHAL, CLOCK, INS, PROPOSAL, RISK
from tests.signal_story import epoch
from tests.test_signal_engine import END

COSTS = M.Costs(spread=0.40, entry_slip=0.0, stop_slip=0.30, delay_s=60)
BASE = PROPOSAL["entry"]["reference"]


def bar(ts, o, h, l, c):
    return Candle(ts, o, h, l, c, 1.0, None)


def series(*bars):
    return Series({"M1": list(bars)})


# the order arrives on the bar at END + 60, which opens inside the zone
FILL = bar(END + 60, 4054.90, 4055.50, 4054.60, 4055.40)
SIGNAL_BAR = bar(END, 4054.80, 4054.95, 4054.70, 4054.90)
QUIET = bar(END + 120, 4055.40, 4056.00, 4055.00, 4055.50)
TARGET_BAR = bar(END + 180, 4055.50, 4074.20, 4055.40, 4074.00)
STOP_BAR = bar(END + 180, 4055.50, 4055.60, 4050.50, 4051.00)


class TestWalkExit(unittest.TestCase):
    def walk(self, bars, side="buy", stop=4050.92, target=4073.81, spread=0.40, slip=0.30, hold_end=1 << 40, i0=0):
        return M.walk_exit(bars, i0, side, stop, target, spread, slip, hold_end)

    def test_a_buy_target_is_hit_when_the_bid_reaches_it(self):
        out = self.walk([FILL, QUIET, TARGET_BAR])
        self.assertEqual(out, (END + 240, 4073.81, "target"))                    # high 4074.20 - 0.20 = 4074.00, at or above 4073.81

    def test_the_target_needs_the_bid_not_the_mid(self):
        just_short = bar(END + 120, 4055.4, 4074.00, 4055.0, 4073.0)               # the mid reaches 4073.81 but the bid is 4073.80
        self.assertIsNone(self.walk([FILL, just_short]))
        exactly = bar(END + 120, 4055.4, 4074.01, 4055.0, 4073.0)                  # the bid is exactly 4073.81
        self.assertEqual(self.walk([FILL, exactly])[2], "target")

    def test_a_buy_stop_fills_at_the_stop_minus_the_slippage(self):
        out = self.walk([FILL, STOP_BAR])
        self.assertEqual((out[0], round(out[1], 6), out[2]), (END + 240, 4050.62, "stop"))

    def test_the_stop_needs_the_bid_not_the_mid(self):
        touching = bar(END + 120, 4055.4, 4056.0, 4051.12, 4055.0)                 # bid low 4050.92: exactly the stop, which counts as hit
        self.assertEqual(self.walk([FILL, touching])[2], "stop")
        just_above = bar(END + 120, 4055.4, 4056.0, 4051.13, 4055.0)
        self.assertIsNone(self.walk([FILL, just_above]))

    def test_a_bar_that_reaches_both_takes_the_stop_first(self):
        both = bar(END + 120, 4055.4, 4075.0, 4050.0, 4060.0)
        self.assertEqual(self.walk([FILL, both])[2], "stop")

    def test_the_fill_bar_itself_can_stop_the_trade_out(self):
        crash = bar(END + 60, 4054.90, 4055.0, 4050.0, 4051.0)
        out = self.walk([crash])
        self.assertEqual((out[0], out[2]), (END + 120, "stop"))

    def test_a_gap_below_the_stop_fills_at_the_open_not_at_the_stop(self):
        gap = bar(END + 120, 4049.00, 4049.50, 4048.00, 4048.50)
        out = self.walk([FILL, gap])
        self.assertEqual((out[0], round(out[1], 6), out[2]), (END + 120, 4048.50, "stop (gap)"))      # 4049.00 - 0.20 - 0.30, and at the bar's open

    def test_a_gap_over_the_target_fills_at_the_target_never_better(self):
        gap = bar(END + 120, 4080.00, 4081.0, 4079.0, 4080.5)
        self.assertEqual(self.walk([FILL, gap]), (END + 120, 4073.81, "target (gap)"))

    def test_a_trade_still_open_at_the_hold_limit_closes_at_that_bars_open_on_the_bid(self):
        flat = [bar(END + 60 * k, 4055.0, 4055.3, 4054.8, 4055.0) for k in range(1, 8)]
        out = self.walk(flat, hold_end=END + 60 * 4)
        self.assertEqual((out[0], round(out[1], 6), out[2]), (END + 240, 4054.80, "time"))

    def test_the_hold_limit_is_checked_before_the_bar_is_scanned(self):
        both = bar(END + 120, 4055.4, 4075.0, 4050.0, 4060.0)
        self.assertEqual(self.walk([FILL, both], hold_end=END + 120)[2], "time")

    def test_when_the_data_ends_first_there_is_no_answer(self):
        self.assertIsNone(self.walk([FILL, QUIET]))

    def test_a_sell_mirrors_it_on_the_ask(self):
        sell_stop, sell_tp = 4059.08, 4036.19
        up = bar(END + 120, 4054.0, 4059.00, 4053.5, 4058.0)                       # ask high 4059.20 reaches the stop
        out = self.walk([FILL, up], "sell", sell_stop, sell_tp)
        self.assertEqual((out[0], round(out[1], 6), out[2]), (END + 180, 4059.38, "stop"))
        down = bar(END + 120, 4054.0, 4054.5, 4035.90, 4036.5)                     # ask low 4036.10 reaches the target
        self.assertEqual(self.walk([FILL, down], "sell", sell_stop, sell_tp), (END + 180, 4036.19, "target"))
        both = bar(END + 120, 4054.0, 4060.0, 4030.0, 4036.5)
        self.assertEqual(self.walk([FILL, both], "sell", sell_stop, sell_tp)[2], "stop")
        gap_up = bar(END + 120, 4060.00, 4061.0, 4059.5, 4060.5)
        out = self.walk([FILL, gap_up], "sell", sell_stop, sell_tp)
        self.assertEqual((round(out[1], 6), out[2]), (4060.50, "stop (gap)"))               # 4060.00 + 0.20 + 0.30
        gap_down = bar(END + 120, 4030.00, 4031.0, 4029.0, 4030.5)
        self.assertEqual(self.walk([FILL, gap_down], "sell", sell_stop, sell_tp), (END + 120, 4036.19, "target (gap)"))


class TestTryFill(unittest.TestCase):
    def fill(self, bars, costs=COSTS, p=PROPOSAL, hold=120):
        return M.try_fill(p, series(*bars), costs, hold)

    def test_a_buy_fills_at_the_ask_on_the_bar_the_order_arrives(self):
        got, why = self.fill([SIGNAL_BAR, FILL, QUIET, TARGET_BAR])
        self.assertEqual(why, "")
        ets, entry, xts, xpx, reason = got
        self.assertEqual((ets, round(entry, 6), xts, xpx, reason), (END + 60, 4055.10, END + 240, 4073.81, "target"))

    def test_a_delay_of_zero_fills_on_the_first_bar_after_the_signal(self):
        got, _ = self.fill([SIGNAL_BAR, FILL, QUIET, TARGET_BAR], dataclasses.replace(COSTS, delay_s=0))
        self.assertEqual((got[0], round(got[1], 6)), (END, 4055.00))                       # the signal bar opens at 4054.80, so the ask is 4055.00

    def test_entry_slippage_is_paid_on_top_of_the_spread(self):
        got, _ = self.fill([SIGNAL_BAR, FILL, QUIET, TARGET_BAR], dataclasses.replace(COSTS, entry_slip=0.25))
        self.assertEqual(round(got[1], 6), 4055.35)

    def test_a_delay_under_a_minute_still_fills_on_the_next_minutes_open(self):
        a, _ = self.fill([SIGNAL_BAR, FILL, QUIET, TARGET_BAR], dataclasses.replace(COSTS, delay_s=59))
        self.assertEqual(a[0], END)                                                          # 59 s later is still inside the bar that opens at END
        b, _ = self.fill([SIGNAL_BAR, FILL, QUIET, TARGET_BAR], dataclasses.replace(COSTS, delay_s=119))
        self.assertEqual(b[0], END + 60)

    def test_a_wider_spread_than_the_proposal_allows_means_no_order(self):
        got, why = self.fill([SIGNAL_BAR, FILL, QUIET, TARGET_BAR], dataclasses.replace(COSTS, spread=0.55))
        self.assertEqual((got, why), (None, M.SPREAD))                                       # the proposal allows 0.41

    def test_the_spread_exactly_at_the_proposals_limit_is_allowed(self):
        lim = PROPOSAL["spread"]["max_acceptable_in_terminal"]
        got, why = self.fill([SIGNAL_BAR, FILL, QUIET, TARGET_BAR], dataclasses.replace(COSTS, spread=lim))
        self.assertEqual(why, "")

    def test_an_order_that_arrives_after_the_proposal_expired_is_not_placed(self):
        got, why = self.fill([SIGNAL_BAR, FILL], dataclasses.replace(COSTS, delay_s=300))
        self.assertEqual((got, why), (None, M.LATE))
        late_fill = bar(END + 240, 4055.0, 4055.2, 4054.8, 4055.0)
        late_exit = bar(END + 300, 4055.0, 4080.0, 4054.9, 4079.0)
        got, why = self.fill([SIGNAL_BAR, FILL, QUIET, TARGET_BAR, late_fill, late_exit], dataclasses.replace(COSTS, delay_s=240))
        self.assertEqual((why, got[0], round(got[1], 6)), ("", END + 240, 4055.20))              # 4 minutes is inside the 5 minute life

    def test_a_price_outside_the_entry_zone_means_no_order(self):
        far = bar(END + 60, 4057.0, 4057.5, 4056.5, 4057.2)
        self.assertEqual(self.fill([SIGNAL_BAR, far, QUIET, TARGET_BAR]), (None, M.ZONE))
        below = bar(END + 60, 4054.0, 4054.5, 4053.5, 4054.2)
        self.assertEqual(self.fill([SIGNAL_BAR, below, QUIET, TARGET_BAR]), (None, M.ZONE))
        edge_lo = bar(END + 60, 4054.20, 4054.5, 4054.0, 4054.4)
        self.assertEqual(self.fill([SIGNAL_BAR, edge_lo, QUIET, TARGET_BAR])[1], "")            # the zone edges themselves are inside

    def test_if_the_stop_level_traded_before_the_order_arrived_the_proposal_says_discard(self):
        crash = bar(END, 4054.80, 4054.90, 4050.50, 4054.90)
        self.assertEqual(self.fill([crash, FILL, QUIET, TARGET_BAR]), (None, M.STOPPED))

    def test_no_bar_to_fill_on(self):
        self.assertEqual(self.fill([SIGNAL_BAR]), (None, M.NOBAR))
        late = bar(END + 400, 4054.9, 4055.0, 4054.8, 4054.9)
        self.assertEqual(self.fill([SIGNAL_BAR, late]), (None, M.NOBAR))                      # the next bar is after the expiry

    def test_a_trade_with_no_exit_before_the_data_ends_is_unresolved(self):
        self.assertEqual(self.fill([SIGNAL_BAR, FILL, QUIET]), (None, M.UNRESOLVED))


def move(p, dp, as_of, key):
    """The BUY story proposal shifted in price by dp and in time to as_of, with its own zone key and fingerprint."""
    q = copy.deepcopy(p)
    q["as_of"], q["expiry"]["ts"], q["fingerprint"] = as_of, as_of + 300, "fp%d" % as_of
    for path in (("entry", "zone_low"), ("entry", "zone_high"), ("entry", "reference"), ("price_now",), ("target_level",), ("stop",), ("take_profit",)):
        o = q
        for k in path[:-1]:
            o = o[k]
        o[path[-1]] = round(o[path[-1]] + dp, 4)
    q["setup"]["zone_low"], q["setup"]["zone_high"] = key, key + 1
    return q


def hours(outcomes, base=BASE, t0=END):
    """One hour of M1 bars per outcome, price continuous. The order of hour k arrives on its second bar. Returns (bars, proposals)."""
    bars, props, px = [], [], base
    for k, kind in enumerate(outcomes):
        t = t0 + 3600 * k
        props.append(move(PROPOSAL, px - BASE, t, 5000 + k * 10))
        for i in range(60):
            ts = t + 60 * i
            if i == 2 and kind == "gap":
                bars.append(bar(ts, px - 60.0, px - 59.5, px - 61.0, px - 60.0))
            elif i == 1 and kind == "stop":
                bars.append(bar(ts, px, px + 0.3, px - 6.0, px - 5.0))
            elif i == 1 and kind == "target":
                bars.append(bar(ts, px, px + 25.0, px - 0.1, px + 24.0))
            else:
                bars.append(bar(ts, px, px + 0.1, px - 0.1, px))
            if i == 2 and kind == "gap":
                px -= 60.0
            elif i == 1 and kind == "stop":
                px -= 5.0
            elif i == 1 and kind == "target":
                px += 24.0
    return bars, props


def sim(outcomes, hold=30, chal=CHAL, risk=RISK, costs=COSTS):
    bars, props = hours(outcomes)
    return M.simulate(props, Series({"M1": bars}), costs, risk_cfg=risk, ins=INS, chal=chal, blockers=[], clock=CLOCK, params=None, hold_min=hold,
                      t0=END), bars


class TestSimulate(unittest.TestCase):
    def test_a_winning_trade_has_the_hand_worked_numbers(self):
        r, _ = sim(["target", "flat"])
        t = r.trades[0]
        self.assertEqual((t.lots, t.side, t.reason), (0.04, "buy", "target"))
        self.assertEqual((round(t.entry, 3), t.exit, t.pnl), (4055.02, 4073.81, 75.16))
        self.assertEqual((t.entry_ts, t.exit_ts), (END + 60, END + 120))
        self.assertEqual(t.planned_loss, 20.05)                                                 # 0.04 lots x $501.04 = 20.0416, rounded UP to the cent
        self.assertAlmostEqual(t.r, 75.16 / 20.05, 4)
        self.assertEqual(t.hold_min, 1.0)

    def test_a_losing_trade_pays_the_slippage_and_the_spread(self):
        r, _ = sim(["stop"])
        t = r.trades[0]
        self.assertEqual((t.reason, round(t.exit, 3), t.pnl), ("stop", 4050.62, -17.60))
        self.assertLess(t.r, 0)
        self.assertGreater(t.r, -1.0)                                                           # sized for 0.30 slippage, so the loss is inside the planned one

    def test_the_size_is_the_risk_engines_never_a_habit(self):
        r, _ = sim(["target"])
        self.assertEqual(r.trades[0].lots, 0.04)

    def test_trade_fields_for_the_ledger_are_consistent(self):
        r, _ = sim(["target"])
        t = r.trades[0]
        self.assertEqual(t.id, "bt-0001")
        self.assertEqual(t.attempt, 1)
        self.assertEqual(t.offer_ts, END)
        self.assertEqual(t.kind, PROPOSAL["setup"]["kind"])
        self.assertEqual(t.score, PROPOSAL["score"]["total"])

    def test_an_order_in_flight_blocks_a_second_idea_and_an_open_trade_does_too(self):
        bars, props = hours(["flat", "flat", "flat", "flat"])
        r = M.simulate(props, Series({"M1": bars}), COSTS, risk_cfg=RISK, ins=INS, chal=CHAL, blockers=[], clock=CLOCK, params=None, hold_min=90, t0=END)
        self.assertEqual([t.offer_ts for t in r.trades], [END, END + 7200])                     # a 90 minute trade from minute 1 is still open at hour 1 and over by hour 2
        self.assertEqual(r.skips["risk engine: open ideas below the limit"], 2)                 # hours 1 and 3

    def test_three_losses_in_a_row_lock_the_account_for_a_day(self):
        r, _ = sim(["stop", "stop", "stop", "target", "target"])
        self.assertEqual([t.reason for t in r.trades], ["stop", "stop", "stop"])
        self.assertEqual(r.skips["risk engine: no loss lockout"], 2)

    def test_a_win_resets_the_losing_streak(self):
        r, _ = sim(["stop", "stop", "target", "stop", "target"])
        self.assertEqual(len(r.trades), 5)

    def test_after_a_loss_the_next_trade_is_not_larger(self):
        r, _ = sim(["stop", "target"])
        self.assertLessEqual(r.trades[1].lots, r.trades[0].lots)

    def test_a_proposal_that_persists_is_one_offer(self):
        bars, props = hours(["target"])
        props = props + [move(PROPOSAL, 0.0, END + 60 * k, 5000) for k in (1, 2, 3)]            # the same zone, on the next three minutes
        r = M.simulate(props, Series({"M1": bars}), COSTS, risk_cfg=RISK, ins=INS, chal=CHAL, blockers=[], clock=CLOCK, params=None, hold_min=30, t0=END)
        self.assertEqual(r.offers, 1)
        self.assertEqual(len(r.trades), 1)

    def test_a_miss_is_counted_by_its_reason_and_costs_nothing(self):
        bars, props = hours(["target"])
        wide = dataclasses.replace(COSTS, spread=0.9)
        r = M.simulate(props, Series({"M1": bars}), wide, risk_cfg=RISK, ins=INS, chal=CHAL, blockers=[], clock=CLOCK, params=None, hold_min=30, t0=END)
        self.assertEqual(r.trades, [])
        self.assertEqual(dict(r.skips), {"missed: " + M.SPREAD: 1})

    def test_an_unresolved_trade_is_dropped_and_counted(self):
        bars, props = hours(["flat"])
        r = M.simulate(props, Series({"M1": bars[:5]}), COSTS, risk_cfg=RISK, ins=INS, chal=CHAL, blockers=[], clock=CLOCK, params=None, hold_min=30, t0=END)
        self.assertEqual((r.trades, r.unresolved), ([], 1))

    def test_a_passed_attempt_ends_and_a_new_one_starts_at_the_starting_balance(self):
        fields = {k: dict(v) for k, v in CHAL.fields.items()}
        fields["phase1.profit_target_pct"]["value"] = 0.5                                       # $25: one win passes
        fields["phase1.min_trading_days"]["value"] = 1
        r, _ = sim(["target", "stop", "stop"], chal=StatusConfig(fields))
        self.assertEqual([a.result for a in r.attempts][:1], ["passed"])
        self.assertEqual(len(r.attempts), 2)
        self.assertEqual([t.attempt for t in r.trades], [1, 2, 2])
        self.assertAlmostEqual(r.attempts[0].end_balance, 5075.16, 2)
        # the second attempt sizes from a fresh $5,000, not from the 5,075.16
        self.assertEqual(r.trades[1].lots, 0.04)

    def test_the_last_attempt_reports_its_final_balance(self):
        r, _ = sim(["target", "stop"])
        self.assertEqual(r.attempts[-1].result, "open")
        self.assertAlmostEqual(r.attempts[-1].end_balance, 5000 + 75.16 - 17.60, 2)

    def test_a_breach_ends_an_attempt_only_through_a_gap_because_the_engine_protects_the_floor(self):
        fields = {k: dict(v) for k, v in CHAL.fields.items()}
        fields["phase1.overall_loss_pct"]["value"] = 1.5                                        # a floor of $4,925, and the 1 percent margin leaves $25 of room
        r, _ = sim(["gap", "flat"], chal=StatusConfig(fields))
        t = r.trades[0]
        self.assertEqual((t.reason, round(t.exit, 3), t.pnl), ("stop (gap)", 3994.32, -242.80))      # 3994.82 - 0.20 - 0.30, against a 4055.02 fill
        self.assertEqual([a.result for a in r.attempts], ["breached", "open"])
        self.assertEqual(r.attempts[0].end_balance, 4757.2)
        self.assertEqual((len(r.attempts[1].trades), r.attempts[1].end_balance), (1, 4998.4))    # the flat hour: a fresh $5,000 less the 0.40 spread on 0.04 lots

    def test_without_a_gap_the_engine_stops_trading_before_the_floor_is_reached(self):
        fields = {k: dict(v) for k, v in CHAL.fields.items()}
        fields["phase1.overall_loss_pct"]["value"] = 1.5
        r, _ = sim(["stop", "stop", "flat"], chal=StatusConfig(fields))
        self.assertEqual(len(r.trades), 1)                                                      # after one loss only $7.40 of room is left, under the minimum lot
        self.assertEqual(r.attempts[0].result, "open")
        self.assertEqual(r.skips["risk engine: size fits every limit"], 2)

    def test_the_instrument_must_be_sizable(self):
        bad = StatusConfig({k: dict(v) for k, v in INS.fields.items() if k != "min_lot"} | {"min_lot": dict(INS.fields["min_lot"], value=None, status="unknown")})
        bars, props = hours(["target"])
        with self.assertRaises(ValueError):
            M.simulate(props, Series({"M1": bars}), COSTS, risk_cfg=RISK, ins=bad, chal=CHAL, blockers=[], clock=CLOCK, params=None, hold_min=30)

    def test_no_proposals_no_trades(self):
        r = M.simulate([], Series({"M1": [FILL]}), COSTS, risk_cfg=RISK, ins=INS, chal=CHAL, blockers=[], clock=CLOCK, params=None, hold_min=30, t0=END)
        self.assertEqual((r.trades, r.offers, len(r.attempts)), ([], 0, 1))


class TestOffersAndMarks(unittest.TestCase):
    def prop(self, t, side="BUY", kind="FVG", lo=1.0, hi=2.0):
        return {"as_of": t, "direction": side, "setup": {"kind": kind, "zone_low": lo, "zone_high": hi}}

    def test_consecutive_minutes_for_the_same_zone_are_one_offer(self):
        ps = [self.prop(60 * k) for k in range(5)]
        self.assertEqual([p["as_of"] for p in M.offers(ps)], [0])

    def test_a_gap_of_more_than_a_minute_starts_a_new_offer(self):
        ps = [self.prop(0), self.prop(60), self.prop(180), self.prop(240)]
        self.assertEqual([p["as_of"] for p in M.offers(ps)], [0, 180])

    def test_a_different_zone_side_or_kind_is_its_own_offer(self):
        ps = [self.prop(0), self.prop(0, side="SELL"), self.prop(0, kind="OB"), self.prop(0, lo=1.5)]
        self.assertEqual(len(M.offers(ps)), 4)

    def test_offers_come_out_in_time_order(self):
        ps = [self.prop(300, lo=3), self.prop(0), self.prop(120, lo=2)]
        self.assertEqual([p["as_of"] for p in M.offers(ps)], [0, 120, 300])

    def test_open_profit_is_marked_at_the_closing_side_of_the_spread(self):
        t = M.Trade("x", 1, END, "buy", "OB", 70, 0.04, END + 60, 4055.10, 4050.92, 4073.81, END + 999, 0, "", 0, 20, "f")
        s = series(bar(END + 60, 4055.0, 4055.2, 4049.8, 4050.0), bar(END + 120, 4050.0, 4050.2, 4049.0, 4049.5))
        self.assertAlmostEqual(M.floating(t, s, END + 120, 0.40, 100), (4050.0 - 0.20 - 4055.10) * 0.04 * 100, 6)
        sell = dataclasses.replace(t, side="sell", entry=4054.9)
        self.assertAlmostEqual(M.floating(sell, s, END + 120, 0.40, 100), (4054.9 - (4050.0 + 0.20)) * 0.04 * 100, 6)

    def test_an_order_that_has_not_filled_has_no_open_profit(self):
        t = M.Trade("x", 1, END, "buy", "OB", 70, 0.04, END + 60, 4055.10, 4050.92, 4073.81, END + 999, 0, "", 0, 20, "f")
        self.assertEqual(M.floating(t, series(SIGNAL_BAR, FILL), END + 60, 0.40, 100), 0.0)


if __name__ == "__main__":
    unittest.main()
