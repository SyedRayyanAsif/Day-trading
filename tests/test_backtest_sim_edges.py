"""Phase 9, stage 2, exact edges. The tests in test_backtest_sim.py check the hand worked trades. These pin every boundary of
the fill and exit rules to the last tick, on both sides, with binary exact prices (a spread of 0.5 gives a half spread of 0.25,
and a stop slippage of 0.25), so a comparison that is off by one tick fails here.

Half spread h = 0.25, stop slippage 0.25.
  buy, stop 100, target 110, the bid is the bar price minus h:
      gap stop      the open bid is at or under the stop        open 100.25 is exactly on it
      gap target    the open bid is at or over the target       open 110.25 is exactly on it
      stop          the low bid is at or under the stop         low 100.25 is exactly on it
      target        the high bid is at or over the target       high 110.25 is exactly on it
  sell, stop 110, target 100, the ask is the bar price plus h:
      gap stop      open 109.75 is exactly on it,    stop    high 109.75,    gap target open 99.75,   target low 99.75"""
import copy
import dataclasses
import unittest

from xauusd.backtest import sim as M
from xauusd.backtest.series import Series
from xauusd.config import StatusConfig
from xauusd.risk.config import RiskConfig
from tests.risk_helpers import CHAL, CLOCK, INS, PROPOSAL, RISK, reference_risk_fields
from tests.test_backtest_sim import BASE, COSTS, FILL, QUIET, SIGNAL_BAR, TARGET_BAR, bar, hours, move, series
from tests.test_signal_engine import END

BIN = M.Costs(spread=0.5, entry_slip=0.0, stop_slip=0.25, delay_s=60)
FAR = 1 << 40


def calm(ts):
    return bar(ts, 105.0, 105.5, 104.5, 105.0)


def walk(bars, side, stop, target, hold_end=FAR, i0=0):
    return M.walk_exit(bars, i0, side, stop, target, 0.5, 0.25, hold_end)


class TestWalkExitEdges(unittest.TestCase):
    def check(self, side, stop, target, edge_bar, expected):
        got = walk([calm(540), edge_bar], side, stop, target)
        self.assertEqual(got, expected)

    def test_buy_gap_stop_open_bid_exactly_on_the_stop(self):
        self.check("buy", 100.0, 110.0, bar(600, 100.25, 100.5, 100.0, 100.25), (600, 99.75, "stop (gap)"))

    def test_buy_open_bid_one_tick_over_the_stop_is_not_a_gap(self):
        self.check("buy", 100.0, 110.0, bar(600, 100.5, 101.0, 100.25, 100.75), (660, 99.75, "stop"))     # the low bid 100.0 is exactly on it

    def test_buy_low_bid_one_tick_over_the_stop_does_not_stop(self):
        self.check("buy", 100.0, 110.0, bar(600, 100.5, 101.0, 100.5, 100.75), None)

    def test_buy_gap_target_open_bid_exactly_on_the_target(self):
        self.check("buy", 100.0, 110.0, bar(600, 110.25, 110.5, 110.0, 110.25), (600, 110.0, "target (gap)"))

    def test_buy_high_bid_exactly_on_the_target(self):
        self.check("buy", 100.0, 110.0, bar(600, 110.0, 110.25, 109.5, 110.0), (660, 110.0, "target"))

    def test_buy_high_bid_one_tick_under_the_target_does_not_fill(self):
        self.check("buy", 100.0, 110.0, bar(600, 110.0, 110.0, 109.5, 110.0), None)

    def test_sell_gap_stop_open_ask_exactly_on_the_stop(self):
        self.check("sell", 110.0, 100.0, bar(600, 109.75, 110.0, 109.5, 109.75), (600, 110.25, "stop (gap)"))

    def test_sell_open_ask_one_tick_under_the_stop_is_not_a_gap(self):
        self.check("sell", 110.0, 100.0, bar(600, 109.5, 109.75, 109.25, 109.5), (660, 110.25, "stop"))   # the high ask 110.0 is exactly on it

    def test_sell_high_ask_one_tick_under_the_stop_does_not_stop(self):
        self.check("sell", 110.0, 100.0, bar(600, 109.5, 109.5, 109.25, 109.5), None)

    def test_sell_gap_target_open_ask_exactly_on_the_target(self):
        self.check("sell", 110.0, 100.0, bar(600, 99.75, 100.0, 99.5, 99.75), (600, 100.0, "target (gap)"))

    def test_sell_low_ask_exactly_on_the_target(self):
        self.check("sell", 110.0, 100.0, bar(600, 100.0, 100.25, 99.75, 100.0), (660, 100.0, "target"))

    def test_sell_low_ask_one_tick_over_the_target_does_not_fill(self):
        self.check("sell", 110.0, 100.0, bar(600, 100.0, 100.25, 100.0, 100.0), None)

    def test_a_stop_is_never_better_than_the_stop_even_when_the_slippage_is_zero(self):
        got = M.walk_exit([calm(540), bar(600, 100.5, 101.0, 99.0, 100.0)], 0, "buy", 100.0, 110.0, 0.5, 0.0, FAR)
        self.assertEqual(got, (660, 100.0, "stop"))

    def test_time_exit_buy_closes_on_the_bid_and_sell_on_the_ask(self):
        self.assertEqual(walk([calm(540), calm(600)], "buy", 100.0, 110.0, hold_end=600), (600, 104.75, "time"))
        self.assertEqual(walk([calm(540), calm(600)], "sell", 110.0, 100.0, hold_end=600), (600, 105.25, "time"))

    def test_the_bar_one_minute_before_the_hold_limit_is_still_open(self):
        self.assertIsNone(walk([calm(480), calm(540)], "buy", 100.0, 110.0, hold_end=600))
        self.assertIsNone(walk([calm(480), calm(540)], "sell", 110.0, 100.0, hold_end=600))

    def test_the_time_exit_comes_before_a_gap_on_the_same_bar_for_a_sell_too(self):
        gap = bar(600, 111.0, 111.5, 110.5, 111.0)
        self.assertEqual(walk([calm(540), gap], "sell", 110.0, 100.0, hold_end=600), (600, 111.25, "time"))

    def test_bars_before_the_fill_bar_are_not_scanned(self):
        crash = bar(0, 90.0, 90.5, 89.0, 90.0)
        self.assertIsNone(walk([crash, calm(60)], "buy", 100.0, 110.0, i0=1))
        spike = bar(0, 120.0, 121.0, 119.0, 120.0)
        self.assertIsNone(walk([spike, calm(60)], "sell", 110.0, 100.0, i0=1))

    def test_the_first_bar_that_ends_the_trade_ends_it(self):
        first = bar(600, 105.0, 111.0, 104.5, 105.0)
        later = bar(660, 90.0, 90.5, 89.0, 90.0)
        self.assertEqual(walk([calm(540), first, later], "buy", 100.0, 110.0), (660, 110.0, "target"))


def sell_proposal(as_of=END, stop=4059.08, tp=4036.19):
    p = copy.deepcopy(PROPOSAL)
    p["direction"], p["stop"], p["take_profit"] = "SELL", stop, tp
    p["risk_worst_points"] = 4.95                                                # a sell's worst edge is the zone low 4054.20, so the stop is 4.88 above it
    p["as_of"], p["expiry"]["ts"] = as_of, as_of + 300
    return p


class TestTryFillEdges(unittest.TestCase):
    def fill(self, bars, costs=COSTS, p=PROPOSAL, hold=120):
        return M.try_fill(p, series(*bars), costs, hold)

    def test_a_sell_fills_at_the_bid_minus_the_entry_slippage_and_exits_on_the_ask(self):
        down = bar(END + 180, 4055.0, 4055.1, 4035.9, 4036.0)                    # the ask low 4036.10 reaches the target 4036.19
        got, why = self.fill([SIGNAL_BAR, FILL, QUIET, down], dataclasses.replace(COSTS, entry_slip=0.25), sell_proposal())
        self.assertEqual(why, "")
        ets, entry, xts, xpx, reason = got
        self.assertEqual((ets, round(entry, 6), xts, xpx, reason), (END + 60, 4054.45, END + 240, 4036.19, "target"))   # 4054.90 - 0.20 - 0.25

    def test_a_sell_whose_stop_traded_before_the_order_arrived_is_discarded_at_the_exact_tick(self):
        p = sell_proposal(stop=4059.0)
        p["spread"]["max_acceptable_in_terminal"] = 1.0
        on = bar(END, 4054.80, 4058.75, 4054.70, 4054.90)                        # the ask high 4059.00 is exactly the stop
        under = bar(END, 4054.80, 4058.50, 4054.70, 4054.90)
        self.assertEqual(self.fill([on, FILL, QUIET, TARGET_BAR], BIN, p), (None, M.STOPPED))
        got, why = self.fill([under, FILL, QUIET, TARGET_BAR], BIN, p)
        self.assertEqual(why, "")

    def test_a_buy_whose_stop_traded_before_the_order_arrived_is_discarded_at_the_exact_tick(self):
        p = copy.deepcopy(PROPOSAL)
        p["stop"] = 4050.75
        p["spread"]["max_acceptable_in_terminal"] = 1.0
        on = bar(END, 4054.80, 4055.0, 4051.0, 4054.90)                          # the bid low 4050.75 is exactly the stop
        over = bar(END, 4054.80, 4055.0, 4051.25, 4054.90)
        self.assertEqual(self.fill([on, FILL, QUIET, TARGET_BAR], BIN, p), (None, M.STOPPED))
        self.assertEqual(self.fill([over, FILL, QUIET, TARGET_BAR], BIN, p)[1], "")

    def test_every_bar_between_the_signal_and_the_arrival_is_checked_not_only_the_first(self):
        crash = bar(END + 60, 4054.80, 4054.90, 4050.50, 4054.90)
        arrive = bar(END + 120, 4054.90, 4055.5, 4054.6, 4055.4)
        got = self.fill([SIGNAL_BAR, crash, arrive, QUIET, TARGET_BAR], dataclasses.replace(COSTS, delay_s=120))
        self.assertEqual(got, (None, M.STOPPED))

    def test_the_fill_bar_is_not_part_of_the_before_arrival_check_it_is_part_of_the_trade(self):
        stopfill = bar(END + 60, 4054.90, 4055.0, 4050.0, 4050.5)
        got, why = self.fill([SIGNAL_BAR, stopfill, QUIET])
        self.assertEqual(why, "")
        ets, entry, xts, xpx, reason = got
        self.assertEqual((ets, round(entry, 6), xts, round(xpx, 6), reason), (END + 60, 4055.10, END + 120, 4050.62, "stop"))

    def test_the_zone_edges_are_inside_and_one_cent_outside_is_not(self):
        def at(open_):
            return self.fill([SIGNAL_BAR, bar(END + 60, open_, open_ + 0.3, open_ - 0.3, open_), QUIET, TARGET_BAR])[1]
        self.assertEqual(at(4054.20), "")
        self.assertEqual(at(4055.43), "")
        self.assertEqual(at(4054.19), M.ZONE)
        self.assertEqual(at(4055.44), M.ZONE)

    def test_a_bar_exactly_at_the_expiry_is_too_late_and_one_second_before_it_is_not(self):
        costs = dataclasses.replace(COSTS, delay_s=240)
        self.assertEqual(self.fill([SIGNAL_BAR, bar(END + 300, 4055.0, 4055.2, 4054.8, 4055.0)], costs), (None, M.NOBAR))
        early = bar(END + 299, 4055.0, 4055.2, 4054.8, 4055.0)
        exit_bar = bar(END + 360, 4055.0, 4080.0, 4054.9, 4079.0)
        got, why = self.fill([SIGNAL_BAR, early, exit_bar], costs)
        self.assertEqual((why, got[0]), ("", END + 299))

    def test_an_arrival_exactly_at_the_expiry_is_late(self):
        self.assertEqual(self.fill([SIGNAL_BAR, FILL], dataclasses.replace(COSTS, delay_s=300)), (None, M.LATE))
        got, why = self.fill([SIGNAL_BAR, bar(END + 240, 4055.0, 4055.2, 4054.8, 4055.0), bar(END + 300, 4055.0, 4080.0, 4054.9, 4079.0)],
                             dataclasses.replace(COSTS, delay_s=299))
        self.assertEqual(why, "")                                                # 299 s rounds down to 240 s, still inside the 300 s life

    def test_the_hold_limit_is_counted_from_the_fill_bar(self):
        bars = [SIGNAL_BAR, FILL] + [bar(END + 120 + 60 * k, 4055.0, 4055.4, 4054.6, 4055.0) for k in range(5)]
        got, why = self.fill(bars, hold=3)
        self.assertEqual((why, got[2], round(got[3], 6), got[4]), ("", END + 60 + 180, 4054.80, "time"))     # 4055.0 open minus half the spread, three minutes after the fill


class TestSimulateEdges(unittest.TestCase):
    def run_(self, bars, props, *, costs=COSTS, risk=RISK, chal=CHAL, hold=30, t0=END):
        return M.simulate(props, Series({"M1": bars}), costs, risk_cfg=risk, ins=INS, chal=chal, blockers=[], clock=CLOCK, params=None, hold_min=hold, t0=t0)

    def test_the_first_attempt_starts_one_second_before_the_start_given_or_before_the_first_offer(self):
        bars, props = hours(["flat"])
        self.assertEqual(self.run_(bars, props).attempts[0].start_ts, END - 1)
        self.assertEqual(self.run_(bars, props, t0=END - 600).attempts[0].start_ts, END - 601)
        self.assertEqual(self.run_(bars, props, t0=None).attempts[0].start_ts, END - 1)
        self.assertEqual(self.run_([FILL], [], t0=None).attempts[0].start_ts, -1)

    def test_a_trade_that_exits_exactly_when_the_next_offer_arrives_is_closed_not_open(self):
        bars, props = hours(["target"])
        props.append(move(PROPOSAL, 24.0, END + 120, 5010))                      # the first trade exits at END + 120, on this very second
        r = self.run_(bars, props)
        self.assertEqual([t.offer_ts for t in r.trades], [END, END + 120])
        self.assertEqual(r.skips["risk engine: open ideas below the limit"], 0)

    def test_a_trade_still_open_one_second_before_it_exits_blocks_the_next_offer(self):
        bars, props = hours(["target"])
        props.append(move(PROPOSAL, 24.0, END + 119, 5010))
        r = self.run_(bars, props)
        self.assertEqual([t.offer_ts for t in r.trades], [END])
        self.assertEqual(r.skips["risk engine: open ideas below the limit"], 1)

    def passing_chal(self):
        fields = {k: dict(v) for k, v in CHAL.fields.items()}
        fields["phase1.profit_target_pct"]["value"] = 0.5
        fields["phase1.min_trading_days"]["value"] = 1
        return StatusConfig(fields)

    def test_a_pass_reached_by_the_last_trade_is_recorded_even_with_no_later_offer(self):
        bars, props = hours(["target"])
        r = self.run_(bars, props, chal=self.passing_chal())
        a = r.attempts[-1]
        self.assertEqual((len(r.attempts), a.result, a.end_ts, a.end_balance), (1, "passed", END + 120, 5075.16))

    def test_a_breach_by_the_last_trade_is_recorded_even_with_no_later_offer(self):
        fields = {k: dict(v) for k, v in CHAL.fields.items()}
        fields["phase1.overall_loss_pct"]["value"] = 1.5
        bars, props = hours(["gap"])
        r = self.run_(bars, props, chal=StatusConfig(fields))
        a = r.attempts[-1]
        self.assertEqual((len(r.attempts), a.result, a.end_balance), (1, "breached", 4757.2))
        self.assertEqual(a.end_ts, r.trades[0].exit_ts)

    def test_a_rollover_is_stamped_with_the_time_of_the_offer_that_found_the_pass(self):
        bars, props = hours(["target", "stop"])
        r = self.run_(bars, props, chal=self.passing_chal())
        first, second = r.attempts
        self.assertEqual((first.result, first.end_ts, first.end_balance), ("passed", END + 3600, 5075.16))
        self.assertEqual((second.index, second.start_ts), (2, END + 3600 - 1))
        self.assertEqual([t.attempt for t in r.trades], [1, 2])

    def sell_run(self, risk=RISK):
        bars = [bar(END + 60 * k, BASE, BASE + 0.1, BASE - 0.1, BASE) for k in range(60)]
        bars[1] = bar(END + 60, BASE, BASE + 0.3, BASE - 25.0, BASE - 24.0)      # the ask low 4029.82 + 0.20 is far past the target
        p = sell_proposal()
        p["fingerprint"] = "fp-sell"
        return self.run_(bars, [p], risk=risk)

    def test_a_sell_trade_has_the_hand_worked_numbers(self):
        r = self.sell_run()
        t = r.trades[0]
        self.assertEqual((t.side, t.reason, t.entry_ts, t.exit_ts), ("sell", "target", END + 60, END + 120))
        self.assertEqual((round(t.entry, 3), t.exit), (4054.62, 4036.19))                      # sold at the bid, 4054.82 - 0.20, covered at the target
        self.assertEqual(t.pnl, round(t.lots * 100 * (4054.62 - 4036.19), 2))
        self.assertGreater(t.pnl, 0)
        self.assertEqual(t.lots, 0.04)
        self.assertEqual(t.pnl, 73.72)                                                          # 0.04 x 100 x 18.43

    def test_commission_per_lot_is_charged_on_top_of_the_price_move(self):
        fields = reference_risk_fields()
        fields["assumed_commission_per_lot"] = dict(fields["assumed_commission_per_lot"], value=10.0)
        bars, props = hours(["target"])
        r = self.run_(bars, props, risk=RiskConfig(fields))
        t = r.trades[0]
        self.assertEqual(t.lots, 0.04)
        self.assertEqual(t.pnl, 74.76)                                                          # 75.16 less 10 x 0.04 lots
        self.assertEqual(t.planned_loss, 20.45)                                                 # 0.04 x (501.04 + 10), rounded up


class TestCostsAndTradeEdges(unittest.TestCase):
    def trade(self, pnl, planned):
        return M.Trade("x", 1, END, "buy", "OB", 70, 0.04, END + 60, 4055.10, 4050.92, 4073.81, END + 180, 4073.81, "target", pnl, planned, "f")

    def test_the_default_costs_are_the_documented_ones_and_cannot_be_changed_in_place(self):
        c = M.Costs()
        self.assertEqual((c.spread, c.entry_slip, c.stop_slip, c.delay_s), (0.55, 0.0, 0.30, 60))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            c.spread = 1.0

    def test_r_is_the_result_over_the_planned_loss_and_zero_when_nothing_was_planned(self):
        self.assertAlmostEqual(self.trade(10.0, 20.0).r, 0.5, 9)
        self.assertAlmostEqual(self.trade(-0.25, 0.5).r, -0.5, 9)                      # a planned loss under one dollar still counts
        self.assertEqual(self.trade(10.0, 0.0).r, 0.0)
        self.assertEqual(self.trade(10.0, -1.0).r, 0.0)

    def test_hold_is_in_minutes(self):
        self.assertEqual(self.trade(1.0, 1.0).hold_min, 2.0)                           # 60 s after the entry to 180 s


class TestSimulateRoundingAndTies(unittest.TestCase):
    def run_(self, bars, props, costs=COSTS):
        return M.simulate(props, Series({"M1": bars}), costs, risk_cfg=RISK, ins=INS, chal=CHAL, blockers=[], clock=CLOCK, params=None, hold_min=30, t0=END)

    def test_stored_prices_are_rounded_to_three_places(self):
        bars, props = hours(["stop"])
        t = self.run_(bars, props, dataclasses.replace(COSTS, entry_slip=0.1234, stop_slip=0.1234)).trades[0]
        self.assertEqual(t.entry, 4055.143)                                            # 4054.82 + 0.20 + 0.1234 = 4055.1434
        self.assertEqual(t.exit, 4050.797)                                             # 4050.92 - 0.1234 = 4050.7966

    def test_two_offers_in_the_same_second_are_one_idea_at_a_time(self):
        bars, props = hours(["target"])
        twin = move(PROPOSAL, 0.0, END, 5555)                                          # another zone, the same second
        r = self.run_(bars, [props[0], twin])
        self.assertEqual(len(r.trades), 1)
        self.assertEqual(r.skips["risk engine: open ideas below the limit"], 1)


if __name__ == "__main__":
    unittest.main()
