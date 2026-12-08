"""Phase 9: the statistics, the Monte Carlo and the shuffle test, each checked against numbers worked out by hand or against a
truth the test builds."""
import dataclasses
import random
import unittest

from xauusd.backtest import montecarlo as MC
from xauusd.backtest import shuffle as SH
from xauusd.backtest import stats as ST
from xauusd.backtest.series import Series
from xauusd.backtest.sim import Costs, Trade
from xauusd.data.clock import MarketClock
from xauusd.data.timeframes import Candle
from tests.signal_story import epoch


def trade(i, pnl, planned=20.0, entry_ts=0, exit_ts=None, side="buy", kind="OB", reason="stop", hold=10):
    exit_ts = exit_ts if exit_ts is not None else entry_ts + hold * 60
    return Trade("t%03d" % i, 1, entry_ts, side, kind, 70.0, 0.04, entry_ts, 4000.0, 3990.0, 4030.0, exit_ts, 4001.0, reason, pnl, planned, "f%d" % i)


class TestWilson(unittest.TestCase):
    def test_known_values(self):
        lo, hi = ST.wilson(5, 10)
        self.assertAlmostEqual(lo, 0.2366, 3)
        self.assertAlmostEqual(hi, 0.7634, 3)
        lo, hi = ST.wilson(0, 10)
        self.assertEqual(lo, 0.0)
        self.assertAlmostEqual(hi, 0.2775, 3)
        lo, hi = ST.wilson(10, 10)
        self.assertEqual(hi, 1.0)
        self.assertAlmostEqual(lo, 0.7225, 3)

    def test_no_trades_no_interval(self):
        self.assertIsNone(ST.wilson(0, 0))

    def test_a_bigger_sample_is_narrower(self):
        a, b = ST.wilson(5, 10), ST.wilson(50, 100)
        self.assertLess(b[1] - b[0], a[1] - a[0])


class TestBootstrap(unittest.TestCase):
    def test_seeded_so_repeatable(self):
        xs = [1.0, -1.0, 2.0, -0.5, 0.3, 1.1, -0.2]
        self.assertEqual(ST.bootstrap_mean_ci(xs, 2000, 5), ST.bootstrap_mean_ci(xs, 2000, 5))
        self.assertNotEqual(ST.bootstrap_mean_ci(xs, 2000, 5), ST.bootstrap_mean_ci(xs, 2000, 6))

    def test_the_interval_contains_the_mean_and_shrinks_with_more_data(self):
        rng = random.Random(3)
        small = [rng.gauss(0.2, 1) for _ in range(20)]
        big = small + [rng.gauss(0.2, 1) for _ in range(380)]
        a, b = ST.bootstrap_mean_ci(small, 3000, 1), ST.bootstrap_mean_ci(big, 3000, 1)
        self.assertLess(a[0], sum(small) / 20 < a[1] and sum(small) / 20 or 0) if False else None
        self.assertTrue(a[0] <= sum(small) / len(small) <= a[1])
        self.assertTrue(b[0] <= sum(big) / len(big) <= b[1])
        self.assertLess(b[1] - b[0], a[1] - a[0])

    def test_all_equal_values_give_a_zero_width_interval(self):
        self.assertEqual(ST.bootstrap_mean_ci([0.5] * 10, 500, 1), (0.5, 0.5))

    def test_too_few_values(self):
        self.assertIsNone(ST.bootstrap_mean_ci([1.0], 100, 1))
        self.assertIsNone(ST.bootstrap_mean_ci([], 100, 1))


class TestSummary(unittest.TestCase):
    def test_hand_worked(self):
        # results in time order: +30, -10, -10, +20, -20: net +10, drawdown from 5030 to 5010 is 20, then 5010 to 4990 wait: 5030,5020,5010,5030,5010
        ts = [trade(1, 30.0, exit_ts=100), trade(2, -10.0, exit_ts=200), trade(3, -10.0, exit_ts=300), trade(4, 20.0, exit_ts=400), trade(5, -20.0, exit_ts=500)]
        s = ST.summarize(ts, 5000.0, seed=1, boot=200)
        self.assertEqual((s["trades"], s["wins"], s["losses"], s["flat"]), (5, 2, 3, 0))
        self.assertEqual(s["win_rate"], 0.4)
        self.assertEqual(s["net_pnl"], 10.0)
        self.assertEqual((s["avg_win"], s["avg_loss"]), (25.0, -13.33))
        self.assertEqual(s["profit_factor"], 1.25)                                # 50 won, 40 lost
        self.assertEqual(s["expectancy_usd"], 2.0)
        self.assertEqual(s["expectancy_r"], round(10.0 / 5 / 20.0, 4))
        self.assertEqual(s["max_drawdown_usd"], 20.0)                              # 5030 down to 5010, and later 5030 down to 5010
        self.assertEqual(s["longest_losing_streak"], 2)
        self.assertEqual(s["final_balance"], 5010.0)

    def test_order_follows_the_exit_time_not_the_list(self):
        a = [trade(1, 30.0, exit_ts=100), trade(2, -30.0, exit_ts=200)]
        b = list(reversed(a))
        self.assertEqual(ST.summarize(a)["max_drawdown_usd"], ST.summarize(b)["max_drawdown_usd"])

    def test_no_losses_no_profit_factor(self):
        s = ST.summarize([trade(1, 5.0), trade(2, 7.0)], boot=100)
        self.assertIsNone(s["profit_factor"])
        self.assertEqual(s["avg_loss"], 0.0)

    def test_empty(self):
        self.assertEqual(ST.summarize([]), {"trades": 0})

    def test_drawdown_in_percent_uses_the_peak(self):
        e = ST.equity_stats([100.0, -150.0], 1000.0)
        self.assertEqual(e["max_drawdown_usd"], 150.0)
        self.assertAlmostEqual(e["max_drawdown_pct"], 150 / 1100 * 100, 2)

    def test_group_and_week(self):
        ts = [trade(1, 10.0, side="buy"), trade(2, -5.0, side="sell"), trade(3, 4.0, side="buy")]
        g = ST.group(ts, lambda t: t.side)
        self.assertEqual(g["buy"], {"trades": 2, "wins": 2, "net_pnl": 14.0, "expectancy_r": 0.35})
        self.assertEqual(g["sell"]["wins"], 0)
        self.assertEqual(ST.week_of(epoch(2026, 12, 3, 12)), "2026-11-30")           # a Thursday belongs to the week of Monday 30 November
        self.assertEqual(ST.week_of(epoch(2026, 11, 30)), "2026-11-30")
        self.assertEqual(ST.week_of(epoch(2026, 12, 6, 23)), "2026-11-30")           # Sunday
        self.assertEqual(ST.week_of(epoch(2026, 12, 7)), "2026-12-07")


class TestVerdict(unittest.TestCase):
    def s(self, n, lo, hi):
        return {"trades": n, "expectancy_r_ci": (lo, hi)}

    def test_too_few_trades_is_never_a_verdict_whatever_the_sign(self):
        for lo, hi in ((0.5, 0.9), (-0.9, -0.5)):
            label, why = ST.verdict(self.s(99, lo, hi), 100)
            self.assertEqual(label, "NOT ENOUGH TRADES")
            self.assertIn("99 trades", why)
            self.assertIn("100 are needed", why)

    def test_enough_trades_the_interval_decides(self):
        self.assertEqual(ST.verdict(self.s(100, 0.01, 0.4), 100)[0], "POSITIVE EXPECTANCY SUPPORTED")
        self.assertEqual(ST.verdict(self.s(100, -0.4, -0.01), 100)[0], "NEGATIVE EXPECTANCY")
        self.assertEqual(ST.verdict(self.s(100, -0.1, 0.2), 100)[0], "INCONCLUSIVE")
        self.assertEqual(ST.verdict(self.s(100, 0.0, 0.2), 100)[0], "INCONCLUSIVE")           # an interval that touches zero is not above it
        self.assertEqual(ST.verdict(self.s(100, -0.2, 0.0), 100)[0], "INCONCLUSIVE")

    def test_no_trades(self):
        self.assertEqual(ST.verdict({"trades": 0}, 100)[0], "NOT ENOUGH TRADES")


PARAMS = dict(start=5000.0, target_pct=8.0, daily_pct=5.0, overall_pct=8.0, min_days=5, paths=200, max_days=100, seed=1)


class TestMonteCarlo(unittest.TestCase):
    def test_a_steady_winner_always_passes_on_the_first_day_it_may(self):
        days = [[50.0, 50.0]] * 10                                                 # +100 a day, 400 needed, so day 4, but 5 trading days are required
        r = MC.run_paths(days, **PARAMS)
        self.assertEqual((r["pass"], r["breach"], r["unfinished"]), (1.0, 0.0, 0.0))
        self.assertEqual(r["weekdays_to_pass_median"], 5)

    def test_the_minimum_days_rule_holds_back_a_pass(self):
        days = [[500.0]]                                                           # the target is met on day 1
        self.assertEqual(MC.run_paths(days, **PARAMS)["weekdays_to_pass_median"], 5)
        self.assertEqual(MC.run_paths(days, **{**PARAMS, "min_days": 1})["weekdays_to_pass_median"], 1)

    def test_a_day_without_a_trade_is_not_a_trading_day_but_costs_time(self):
        days = [[], [200.0]]
        r = MC.run_paths(days, **{**PARAMS, "paths": 500, "max_days": 400})
        self.assertEqual(r["days_with_trades"], 1)
        self.assertEqual(r["pass"], 1.0)
        self.assertGreater(r["weekdays_to_pass_median"], 5)                         # 2 winning days per 3 weekdays on average would be 7, with luck of the draw

    def test_the_daily_limit_breaches_on_the_day(self):
        r = MC.run_paths([[-250.0]], **PARAMS)                                     # 5 percent of 5000 is exactly 250: reaching it is a breach
        self.assertEqual((r["breach"], r["pass"]), (1.0, 0.0))
        r = MC.run_paths([[-249.0]], **{**PARAMS, "paths": 50, "max_days": 1})
        self.assertEqual((r["breach"], r["unfinished"]), (0.0, 1.0))               # a cent under the daily limit on one day is not a breach
        r = MC.run_paths([[-249.0]], **{**PARAMS, "paths": 50, "max_days": 2})
        self.assertEqual(r["breach"], 1.0)                                         # but two such days reach the overall floor (-400)

    def test_the_daily_limit_counts_the_whole_day_not_one_trade(self):
        r = MC.run_paths([[-100.0, -100.0, -60.0]], **PARAMS)                      # -260 inside one day
        self.assertEqual(r["breach"], 1.0)
        r = MC.run_paths([[-100.0, 100.0, -100.0, 100.0]], **{**PARAMS, "paths": 50, "max_days": 2})
        self.assertEqual(r["breach"], 0.0)                                         # a day that goes down 100 and back never reaches 250 down

    def test_the_overall_floor_breaches(self):
        r = MC.run_paths([[-200.0]], **PARAMS)                                     # 200 a day never hits the daily limit, 2 days reach 400 (the floor is -400)
        self.assertEqual((r["breach"], r["unfinished"]), (1.0, 0.0))
        self.assertEqual(r["pass"], 0.0)

    def test_the_target_exactly_met_passes_and_a_cent_short_does_not(self):
        r = MC.run_paths([[400.0]], **{**PARAMS, "min_days": 1})
        self.assertEqual(r["pass"], 1.0)
        r = MC.run_paths([[399.99]], **{**PARAMS, "min_days": 1, "paths": 20, "max_days": 1})
        self.assertEqual((r["pass"], r["unfinished"]), (0.0, 1.0))

    def test_never_finishing_is_reported_as_unfinished(self):
        r = MC.run_paths([[0.0]], **PARAMS)
        self.assertEqual((r["pass"], r["breach"], r["unfinished"]), (0.0, 0.0, 1.0))
        self.assertIsNone(r["weekdays_to_pass_median"])

    def test_seeded_and_the_seed_matters(self):
        days = [[30.0, -40.0], [], [60.0], [-80.0], [10.0, 10.0]]
        a, b = MC.run_paths(days, **PARAMS), MC.run_paths(days, **PARAMS)
        self.assertEqual(a, b)
        c = MC.run_paths(days, **{**PARAMS, "seed": 2})
        self.assertNotEqual((a["pass"], a["breach"]), (c["pass"], c["breach"]))

    def test_the_fractions_add_to_one(self):
        r = MC.run_paths([[30.0, -40.0], [], [60.0], [-80.0]], **PARAMS)
        self.assertAlmostEqual(r["pass"] + r["breach"] + r["unfinished"], 1.0, 9)

    def test_no_days_no_paths(self):
        self.assertEqual(MC.run_paths([], **PARAMS), {"paths": 0})

    def test_day_results_groups_by_exit_day_in_order_and_keeps_empty_days(self):
        date_of = lambda ts: "d%d" % (ts // 100)
        ts = [trade(1, 5.0, exit_ts=250), trade(2, -3.0, exit_ts=120), trade(3, 7.0, exit_ts=110), trade(4, 1.0, exit_ts=999)]
        out = MC.day_results(ts, ["d1", "d2", "d3"], date_of)
        self.assertEqual(out, [[7.0, -3.0], [5.0], []])                           # sorted by exit time inside a day, outside days dropped


def line_series(start, minutes, f):
    """M1 bars along price f(minute), each opening at the previous close, with a wick of 0.1."""
    bars, prev = [], f(0)
    for k in range(minutes):
        c = f(k + 1)
        bars.append(Candle(start + 60 * k, prev, max(prev, c) + 0.1, min(prev, c) - 0.1, c, 1.0, None))
        prev = c
    return Series({"M1": bars})


CLOCK_ALWAYS = type("C", (), {"is_open": staticmethod(lambda ts: True)})()
SC = Costs(spread=0.0, entry_slip=0.0, stop_slip=0.0, delay_s=0)


class TestShuffleParts(unittest.TestCase):
    def test_a_trade_on_a_steady_rise_is_hand_checkable(self):
        s = line_series(0, 400, lambda k: 4000.0 + 0.5 * k)                       # +0.5 a minute
        # a buy at bar 10 (open 4005.0) with a 10 point stop and a 5 point target: the high of bar 19 is 4010.1, so the target is hit
        r = SH.run_one(s, 10, "buy", 10.0, 5.0, SC, 120)
        self.assertAlmostEqual(r, 5.0 / 10.0, 6)                                  # +5 points over a 10 point stop distance
        # a sell on the same rise, 10 point stop: the high reaches 4015 in 20 bars, so the stop is hit
        self.assertAlmostEqual(SH.run_one(s, 10, "sell", 10.0, 5.0, SC, 120), -1.0, 6)

    def test_costs_enter_the_r_value(self):
        s = line_series(0, 400, lambda k: 4000.0 + 0.5 * k)
        costs = Costs(spread=0.4, entry_slip=0.1, stop_slip=0.3, delay_s=0)
        r = SH.run_one(s, 10, "buy", 10.0, 5.0, costs, 120)
        # fill at 4005.0 + 0.2 + 0.1 = 4005.3, the target is the open + 5 = 4010.0 (the bid reaches it), move 4.7, over a stop distance of 10 + 0.2 + 0.1 + 0.3
        self.assertAlmostEqual(r, 4.7 / 10.6, 6)

    def test_no_answer_when_the_data_ends(self):
        s = line_series(0, 30, lambda k: 4000.0)
        self.assertIsNone(SH.run_one(s, 5, "buy", 10.0, 20.0, SC, 120))

    def test_eligible_bars_are_open_inside_the_period_and_early_enough(self):
        s = line_series(0, 600, lambda k: 4000.0)
        shut = type("C", (), {"is_open": staticmethod(lambda ts: not (6000 <= ts < 7200))})()
        got = SH.eligible(s, shut, 600, 30000, 60)
        self.assertTrue(all(600 <= s.bars["M1"][i].ts < 30000 for i in got))
        self.assertTrue(all(not (6000 <= s.bars["M1"][i].ts < 7200) for i in got))
        self.assertTrue(all(s.bars["M1"][i].ts <= s.bars["M1"][-1].ts - 3600 for i in got))
        self.assertEqual(got[0], 10)

    def test_p_value(self):
        self.assertEqual(SH.p_value(1.0, [0.0] * 9), 1 / 10)
        self.assertEqual(SH.p_value(0.0, [0.0] * 9), 1.0)                         # a tie counts against the strategy
        self.assertEqual(SH.p_value(-1.0, [0.0] * 9), 1.0)

    def test_shape_is_measured_from_the_mid(self):
        p = {"direction": "SELL", "entry": {"reference": 4000.0}, "stop": 4008.0, "take_profit": 3970.0}
        self.assertEqual(SH.shape(p), ("sell", 8.0, 30.0))


class TestShuffleHarness(unittest.TestCase):
    """The test of the test: it must flag a strategy that sees the future and leave a strategy with no skill alone."""

    @classmethod
    def setUpClass(cls):
        rng = random.Random(11)
        px, closes = 4000.0, []
        for _ in range(6000):
            px += rng.gauss(0, 0.25)
            closes.append(px)
        cls.series = line_series(0, 6000, lambda k: ([4000.0] + closes)[k])
        cls.t0, cls.t1 = 600, 6000 * 60
        cls.pool = SH.eligible(cls.series, CLOCK_ALWAYS, cls.t0, cls.t1, 60)

    def proposals(self, picks, side="buy"):
        out = []
        for i in picks:
            ref = self.series.bars["M1"][i].open
            out.append({"direction": side.upper(), "entry": {"reference": ref}, "stop": ref - 5.0, "take_profit": ref + 5.0})
        return out

    def run_test(self, picks, side="buy", n=300, seed=7):
        return SH.timing_test(self.series, CLOCK_ALWAYS, self.proposals(picks, side), picks, SC, 60, self.t0, self.t1, n=n, seed=seed)

    def test_random_timing_is_not_flagged_across_many_draws(self):
        flagged = 0
        for k in range(12):
            rng = random.Random(100 + k)
            picks = [self.pool[rng.randrange(len(self.pool))] for _ in range(60)]
            flagged += self.run_test(picks, n=200, seed=k)["p_value"] < 0.05
        self.assertLessEqual(flagged, 2)                                          # about 5 percent of 12 draws would be flagged by chance

    def test_a_strategy_that_picks_entries_with_the_future_in_hand_is_flagged(self):
        bars = self.series.bars["M1"]
        good = [i for i in self.pool if bars[min(i + 20, len(bars) - 1)].close > bars[i].open + 1.0][:60]   # buys placed only where price then rose
        self.assertGreaterEqual(len(good), 40)
        r = self.run_test(good, "buy")
        self.assertLess(r["p_value"], 0.02)
        self.assertGreater(r["real_mean_r"], r["null_p95"])

    def test_the_oracle_cheat_is_flagged_with_enough_trades(self):
        rng = random.Random(5)
        picks = [self.pool[rng.randrange(len(self.pool))] for _ in range(80)]
        r = self.run_test(picks, "buy")
        self.assertLess(r["cheat_p_value"], 0.02)
        self.assertGreater(r["cheat_mean_r"], r["real_mean_r"])

    def test_a_coin_flip_is_rarely_flagged(self):
        rng = random.Random(6)
        picks = [self.pool[rng.randrange(len(self.pool))] for _ in range(80)]
        r = self.run_test(picks, "buy")
        self.assertLessEqual(r["coin_flip_share_below_0.05"], 0.15)
        self.assertGreater(r["coin_flip_p_values_median"], 0.2)

    def test_the_result_is_repeatable_and_names_its_counts(self):
        picks = self.pool[:30]
        a, b = self.run_test(picks, n=100), self.run_test(picks, n=100)
        self.assertEqual(a, b)
        self.assertEqual((a["trades"], a["runs"]), (30, 100))

    def test_no_trades_and_no_bars(self):
        self.assertEqual(SH.timing_test(self.series, CLOCK_ALWAYS, [], [], SC, 60, self.t0, self.t1, n=10), {"trades": 0})
        r = SH.timing_test(self.series, CLOCK_ALWAYS, self.proposals([10]), [10], SC, 60, 10 ** 9, 10 ** 9 + 60, n=10)
        self.assertEqual(r["error"], "no eligible bars")


if __name__ == "__main__":
    unittest.main()
