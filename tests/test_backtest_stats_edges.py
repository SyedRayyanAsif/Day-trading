"""Phase 9, exact edges of the statistics, the Monte Carlo and the shuffle test. Hand worked numbers throughout.

Shuffle trade, half spread 0.25 (spread 0.5), entry slippage 0.25, stop slippage 0.25, stop distance 2, target distance 3,
opened at 100.00. The R point denominator is stop distance + half spread + entry slippage + stop slippage = 2.75.
  sell: filled at the bid 100 - 0.25 - 0.25 = 99.50, stop 102, target 97. Covered at the target 97: +2.50, so +0.90909 R
  buy:  filled at the ask 100 + 0.25 + 0.25 = 100.50, stop 98, target 103. Covered at the target: +2.50, so +0.90909 R
        stopped at 98 - 0.25 = 97.75: -2.75 so -1.0 R"""
import inspect
import unittest
from collections import namedtuple

from xauusd.backtest import montecarlo as MC
from xauusd.backtest import shuffle as SH
from xauusd.backtest import stats as ST
from xauusd.backtest.series import Series
from xauusd.backtest.sim import Costs
from xauusd.data.timeframes import Candle

T = namedtuple("T", "id pnl r hold_min exit_ts")


def bar(ts, o, h, l, c):
    return Candle(ts, o, h, l, c, 1.0, None)


class TestQuantile(unittest.TestCase):
    def test_index_is_fraction_times_length_and_never_past_the_end(self):
        xs = list(range(1, 11))
        self.assertEqual(ST.quantile(xs, 0.0), 1)
        self.assertEqual(ST.quantile(xs, 0.5), 6)
        self.assertEqual(ST.quantile(xs, 0.9), 10)
        self.assertEqual(ST.quantile(xs, 0.95), 10)
        self.assertEqual(ST.quantile(xs, 1.0), 10)
        self.assertEqual(ST.quantile(xs, 0.05), 1)
        self.assertEqual(ST.quantile(xs, 0.1), 2)
        self.assertIsNone(ST.quantile([], 0.5))


class TestWilsonAndBootstrapEdges(unittest.TestCase):
    def test_wilson_known_values(self):
        lo, hi = ST.wilson(1, 1)
        self.assertAlmostEqual(lo, 0.2065, 3)
        self.assertEqual(hi, 1.0)
        lo, hi = ST.wilson(0, 10)
        self.assertEqual(lo, 0.0)
        self.assertAlmostEqual(hi, 3.8416 / 13.8416, 4)                          # z squared over (n + z squared)
        self.assertIsNone(ST.wilson(0, 0))

    def test_bootstrap_needs_two_values_and_two_are_enough(self):
        self.assertIsNone(ST.bootstrap_mean_ci([1.0]))
        self.assertIsNone(ST.bootstrap_mean_ci([]))
        lo, hi = ST.bootstrap_mean_ci([1.0, 3.0])
        self.assertTrue(1.0 <= lo <= hi <= 3.0)

    def test_bootstrap_of_unit_spread_data_is_about_one_point_nine_six_over_root_n(self):
        xs = [1.0, -1.0] * 50                                                    # mean 0, standard deviation 1, n = 100
        lo, hi = ST.bootstrap_mean_ci(xs)
        self.assertAlmostEqual(lo, -0.196, delta=0.03)
        self.assertAlmostEqual(hi, 0.196, delta=0.03)
        lo4, hi4 = ST.bootstrap_mean_ci(xs * 4)                                  # four times the data, half the width
        self.assertAlmostEqual((hi4 - lo4) / (hi - lo), 0.5, delta=0.08)

    def test_the_interval_is_the_24th_and_975th_of_a_thousand_sorted_resample_means(self):
        import random
        xs = [0.13 * k - 0.9 + (k % 3) * 0.07 for k in range(15)]
        rng = random.Random(5)
        means = sorted(sum(xs[rng.randrange(15)] for _ in range(15)) / 15 for _ in range(1000))
        self.assertEqual(ST.bootstrap_mean_ci(xs, 1000, 5), (means[24], means[975]))      # int(0.025 x 999) and ceil(0.975 x 999)

    def test_a_lower_level_gives_a_narrower_interval(self):
        xs = [1.0, -1.0] * 50
        lo, hi = ST.bootstrap_mean_ci(xs, level=0.5)
        self.assertAlmostEqual(hi - lo, 2 * 0.674 * 0.1, delta=0.03)

    def test_identical_values_give_a_point(self):
        self.assertEqual(ST.bootstrap_mean_ci([0.25] * 8), (0.25, 0.25))


class TestEquityEdges(unittest.TestCase):
    def test_table(self):
        out = ST.equity_stats([10.0, -20.0, -5.0, 0.0, -1.0, 15.0], 5000.0)
        self.assertEqual(out, {"final_balance": 4999.0, "max_drawdown_usd": 26.0, "max_drawdown_pct": 0.52, "longest_losing_streak": 2})
        # peak 5010, trough 4984: 26 / 5010 = 0.519 percent. The zero result is not a loss, so it ends the streak of 2

    def test_all_wins_have_no_drawdown_and_no_streak(self):
        self.assertEqual(ST.equity_stats([5.0, 5.0], 5000.0), {"final_balance": 5010.0, "max_drawdown_usd": 0.0, "max_drawdown_pct": 0.0, "longest_losing_streak": 0})

    def test_dollar_figures_are_rounded_to_cents(self):
        out = ST.equity_stats([0.123, -0.4567], 5000.0)
        self.assertEqual((out["final_balance"], out["max_drawdown_usd"]), (4999.67, 0.46))          # 4999.6663 and 0.4567

    def test_nothing_at_all(self):
        self.assertEqual(ST.equity_stats([], 5000.0), {"final_balance": 5000.0, "max_drawdown_usd": 0.0, "max_drawdown_pct": 0.0, "longest_losing_streak": 0})

    def test_a_loss_first_counts_from_the_starting_balance(self):
        out = ST.equity_stats([-50.0, -50.0, -50.0], 5000.0)
        self.assertEqual((out["max_drawdown_usd"], out["max_drawdown_pct"], out["longest_losing_streak"]), (150.0, 3.0, 3))


class TestSummaryEdges(unittest.TestCase):
    def trades(self, rows):
        return [T("t%d" % k, pnl, r, hold, 1000 + k) for k, (pnl, r, hold) in enumerate(rows)]

    def test_counts_rounding_and_the_flat_trade(self):
        # wins 10.126 and 0.5, losses -3.333 and -0.5, one flat trade
        out = ST.summarize(self.trades([(10.126, 0.5, 10.0), (-3.333, -0.25, 20.55), (0.0, 0.0, 30.0), (0.5, 0.0123, 5.0), (-0.5, -0.0001, 5.0)]), boot=200)
        self.assertEqual((out["trades"], out["wins"], out["losses"], out["flat"]), (5, 2, 2, 1))
        self.assertEqual(out["win_rate"], 0.4)
        self.assertEqual(out["net_pnl"], 6.79)                                     # 6.793
        self.assertEqual(out["avg_win"], 5.31)                                     # (10.126 + 0.5) / 2 = 5.313
        self.assertEqual(out["avg_loss"], -1.92)                                   # (-3.333 - 0.5) / 2 = -1.9165
        self.assertEqual(out["profit_factor"], 2.772)                              # 10.626 / 3.833
        self.assertEqual(out["expectancy_usd"], 1.36)                              # 6.793 / 5 = 1.3586
        self.assertEqual(out["expectancy_r"], 0.0524)                              # 0.2622 / 5 = 0.05244
        self.assertEqual(out["avg_hold_min"], 14.1)                                # 70.55 / 5 = 14.11

    def test_win_rate_is_rounded_to_four_places(self):
        out = ST.summarize(self.trades([(1.0, 1.0, 1.0), (-1.0, -1.0, 1.0), (-1.0, -1.0, 1.0)]), boot=100)
        self.assertEqual(out["win_rate"], 0.3333)

    def test_no_wins_and_no_losses(self):
        losing = ST.summarize(self.trades([(-0.5, -1.0, 1.0)]), boot=100)
        self.assertEqual((losing["avg_win"], losing["avg_loss"], losing["profit_factor"]), (0.0, -0.5, 0.0))
        winning = ST.summarize(self.trades([(0.5, 1.0, 1.0)]), boot=100)
        self.assertEqual((winning["avg_win"], winning["avg_loss"], winning["profit_factor"]), (0.5, 0.0, None))

    def test_the_starting_balance_and_the_seed_are_used(self):
        rows = self.trades([(-100.0, -1.0, 1.0), (50.0, 0.5, 1.0)])
        self.assertEqual(ST.summarize(rows, start=1000.0, boot=100)["final_balance"], 950.0)
        self.assertEqual(ST.summarize(rows, boot=100)["final_balance"], 4950.0)
        rows = self.trades([(-1.0, -1.0, 1.0), (2.0, 2.0, 1.0), (-1.0, -1.0, 1.0), (3.0, 3.0, 1.0)])
        a = ST.summarize(rows, seed=1, boot=300)["expectancy_r_ci"]
        self.assertEqual(a, ST.bootstrap_mean_ci([-1.0, 2.0, -1.0, 3.0], 300, 1))
        self.assertEqual(ST.summarize(rows, boot=300)["expectancy_r_ci"], a)

    def test_the_default_number_of_resamples_and_the_seed_are_ten_thousand_and_one(self):
        rs = [0.13 * k - 0.9 + (k % 3) * 0.07 for k in range(15)]                  # fifteen different values, so the interval depends on the draws
        rows = self.trades([(r * 20, r, 1.0) for r in rs])
        self.assertEqual(ST.summarize(rows)["expectancy_r_ci"], ST.bootstrap_mean_ci(rs, 10000, 1))
        self.assertEqual(ST.bootstrap_mean_ci(rs), ST.bootstrap_mean_ci(rs, 10000, 1))
        self.assertNotEqual(ST.bootstrap_mean_ci(rs, 10000, 1), ST.bootstrap_mean_ci(rs, 10000, 2))
        for fn, expected in ((ST.bootstrap_mean_ci, {"n": 10000, "seed": 1, "level": 0.95}), (ST.summarize, {"start": 5000.0, "seed": 1, "boot": 10000})):
            params = inspect.signature(fn).parameters
            self.assertEqual({k: params[k].default for k in expected}, expected)        # the printed defaults, whatever the random draws give

    def test_trades_are_taken_in_exit_order_not_list_order(self):
        rows = [T("a", -100.0, -1.0, 1.0, 2000), T("b", 100.0, 1.0, 1.0, 1000)]
        out = ST.summarize(rows, boot=100)
        self.assertEqual(out["max_drawdown_usd"], 100.0)                           # +100 first (peak 5100), then -100

    def test_group_counts_wins_with_strictly_positive_results_and_rounds_r_to_three_places(self):
        rows = self.trades([(10.126, 0.12345, 1.0), (0.0, 0.0, 1.0), (-1.0, -0.5, 1.0), (0.5, 0.0, 1.0)])
        g = ST.group(rows, lambda t: "x")
        self.assertEqual(g, {"x": {"trades": 4, "wins": 2, "net_pnl": 9.63, "expectancy_r": -0.094}})    # 9.626, and (0.12345 - 0.5) / 4 = -0.0941

    def test_verdict_with_no_trades_key_is_not_enough_even_for_a_minimum_of_one(self):
        self.assertEqual(ST.verdict({}, 1)[0], "NOT ENOUGH TRADES")
        self.assertEqual(ST.verdict({"trades": 1, "expectancy_r_ci": (0.1, 0.2)}, 1)[0], "POSITIVE EXPECTANCY SUPPORTED")

    def test_week_of_is_the_monday(self):
        self.assertEqual(ST.week_of(1796121660), "2026-11-30")                     # Tuesday 2026-12-01
        self.assertEqual(ST.week_of(1796083200), "2026-11-30")                     # Tuesday 00:00, still the same week
        self.assertEqual(ST.week_of(1796083200 - 86400), "2026-11-30")             # Monday
        self.assertEqual(ST.week_of(1796083200 - 2 * 86400), "2026-11-23")         # Sunday belongs to the week before


class TestMonteCarloEdges(unittest.TestCase):
    P = dict(start=5000.0, target_pct=8.0, daily_pct=5.0, overall_pct=8.0, min_days=5, paths=300, max_days=100, seed=1)

    def test_the_daily_limit_is_a_percentage_of_the_starting_balance_and_binds_on_day_one(self):
        r = MC.run_paths([[-260.0]], **{**self.P, "max_days": 1})                  # 5 percent of 5000 is 250: day one is enough, the floor (-400) is not reached
        self.assertEqual((r["breach"], r["unfinished"]), (1.0, 0.0))
        r = MC.run_paths([[-100.0, -100.0, -60.0]], **{**self.P, "max_days": 1})
        self.assertEqual(r["breach"], 1.0)
        r = MC.run_paths([[-100.0]], **{**self.P, "daily_pct": 2.0, "max_days": 1})        # 2 percent of 5000 is 100
        self.assertEqual(r["breach"], 1.0)
        r = MC.run_paths([[-99.0]], **{**self.P, "daily_pct": 2.0, "max_days": 1})
        self.assertEqual((r["breach"], r["unfinished"]), (0.0, 1.0))
        r = MC.run_paths([[-99.0]], **{**self.P, "daily_pct": 2.0, "start": 10000.0, "max_days": 1})   # 2 percent of 10,000 is 200
        self.assertEqual((r["breach"], r["unfinished"]), (0.0, 1.0))

    def test_the_overall_floor_is_a_breach_exactly_on_it_and_not_a_cent_above(self):
        wide = {**self.P, "daily_pct": 50.0, "max_days": 1}                          # the daily limit is out of the way
        self.assertEqual(MC.run_paths([[-400.0]], **wide)["breach"], 1.0)             # 8 percent of 5000: the floor is 4600
        self.assertEqual(MC.run_paths([[-399.99]], **wide)["breach"], 0.0)

    def test_the_overall_floor_and_the_target_scale_with_the_starting_balance(self):
        r = MC.run_paths([[-250.0]], **{**self.P, "start": 10000.0, "daily_pct": 50.0, "overall_pct": 2.0, "max_days": 1})   # the floor is -200
        self.assertEqual(r["breach"], 1.0)
        r = MC.run_paths([[-150.0]], **{**self.P, "start": 10000.0, "daily_pct": 50.0, "overall_pct": 2.0, "max_days": 1})
        self.assertEqual(r["breach"], 0.0)
        r = MC.run_paths([[400.0]], **{**self.P, "start": 5000.0, "min_days": 1, "max_days": 1})        # 8 percent of 5000
        self.assertEqual(r["pass"], 1.0)
        r = MC.run_paths([[400.0]], **{**self.P, "start": 10000.0, "min_days": 1, "max_days": 1})       # 8 percent of 10,000 is 800
        self.assertEqual(r["pass"], 0.0)

    def test_the_pass_day_quantiles_come_from_the_sorted_pass_days(self):
        days = [[], [500.0]]                                                       # half the weekdays win the target outright: the pass day is geometric
        r = MC.run_paths(days, **{**self.P, "min_days": 1, "paths": 4000})
        self.assertEqual(r["pass"], 1.0)
        self.assertIn(r["weekdays_to_pass_median"], (1, 2))
        self.assertTrue(3 <= r["weekdays_to_pass_p90"] <= 5)                       # 1 - 0.5 ** d reaches 0.9 at d = 3.3

    def test_the_result_names_its_inputs(self):
        r = MC.run_paths([[1.0], []], **self.P)
        self.assertEqual((r["paths"], r["max_days"], r["seed"], r["days_sampled_from"], r["days_with_trades"]), (300, 100, 1, 2, 1))


class FakeClock:
    def __init__(self, open_at=lambda ts: True):
        self.open_at = open_at

    def is_open(self, ts):
        return self.open_at(ts)


COSTS = Costs(spread=0.5, entry_slip=0.25, stop_slip=0.25, delay_s=0)
FLAT = bar(0, 100.0, 100.5, 99.5, 100.0)


def ser(*bars):
    return Series({"M1": list(bars)})


class TestShuffleEdges(unittest.TestCase):
    def one(self, side, second):
        return SH.run_one(ser(FLAT, second), 0, side, 2.0, 3.0, COSTS, 120)

    def test_a_sell_enters_at_the_bid_less_the_entry_slippage(self):
        down = bar(60, 100.0, 100.5, 96.75, 97.0)                                  # the ask low 97.00 is exactly the target
        self.assertAlmostEqual(self.one("sell", down), 2.5 / 2.75, 9)

    def test_a_buy_enters_at_the_ask_plus_the_entry_slippage(self):
        up = bar(60, 100.0, 103.25, 99.5, 103.0)                                   # the bid high 103.00 is exactly the target
        self.assertAlmostEqual(self.one("buy", up), 2.5 / 2.75, 9)

    def test_a_stop_costs_the_stop_slippage_and_the_denominator_includes_every_cost(self):
        crash = bar(60, 100.0, 100.0, 98.25, 98.5)                                 # the bid low 98.00 is exactly the stop, filled at 97.75
        self.assertAlmostEqual(self.one("buy", crash), -1.0, 9)                  # entry 100.50, exit 97.75: -2.75 over 2.75

    def test_no_answer_when_the_data_ends_first(self):
        self.assertIsNone(SH.run_one(ser(FLAT), 0, "buy", 2.0, 3.0, COSTS, 120))

    def test_the_shape_of_a_proposal_is_measured_from_its_reference_price(self):
        p = {"direction": "SELL", "entry": {"reference": 4054.5}, "stop": 4059.0, "take_profit": 4036.0}
        self.assertEqual(SH.shape(p), ("sell", 4.5, 18.5))

    def test_eligible_bars_are_open_inside_the_period_and_early_enough_to_finish(self):
        bars = [bar(60 * k, 100.0, 100.5, 99.5, 100.0) for k in range(10)]        # ts 0 to 540
        s = ser(*bars)
        clock = FakeClock()
        self.assertEqual(SH.eligible(s, clock, 0, 10 ** 6, 2), list(range(8)))     # last_ts = 540 - 120 = 420, inclusive
        self.assertEqual(SH.eligible(s, clock, 0, 300, 2), [0, 1, 2, 3, 4])        # a bar at the end of the period (300) is outside it
        self.assertEqual(SH.eligible(s, clock, 60, 10 ** 6, 2), list(range(1, 8)))  # the start is inclusive
        self.assertEqual(SH.eligible(s, clock, 61, 10 ** 6, 2), list(range(2, 8)))
        self.assertEqual(SH.eligible(s, clock, 10 ** 6, 10 ** 7, 2), [])
        self.assertEqual(SH.eligible(s, FakeClock(lambda ts: ts % 120 == 0), 0, 10 ** 6, 2), [0, 2, 4, 6])
        self.assertEqual(SH.eligible(s, clock, 0, 10 ** 6, 9), [0])                # only bar 0 can run nine minutes

    def test_with_no_hold_every_bar_up_to_the_last_is_eligible(self):
        s = ser(*[bar(60 * k, 100.0, 100.5, 99.5, 100.0) for k in range(5)])
        self.assertEqual(SH.eligible(s, FakeClock(), 0, 10 ** 6, 0), [0, 1, 2, 3, 4])

    def test_mean_r_averages_the_trades_that_finished_and_skips_the_rest(self):
        down = bar(60, 100.0, 100.5, 96.75, 97.0)
        quiet = bar(120, 100.0, 100.5, 99.5, 100.0)
        s = ser(FLAT, down, quiet)
        picks = [(0, "sell", 2.0, 3.0), (2, "buy", 2.0, 3.0)]                      # the second never reaches an exit before the data ends
        self.assertAlmostEqual(SH.mean_r(s, picks, COSTS, 120), 2.5 / 2.75, 9)
        self.assertIsNone(SH.mean_r(s, [(2, "buy", 2.0, 3.0)], COSTS, 120))
        self.assertIsNone(SH.mean_r(s, [], COSTS, 120))

    def test_p_value_counts_runs_at_least_as_good_plus_the_real_one(self):
        self.assertEqual(SH.p_value(5.0, [1.0, 2.0, 5.0, 7.0]), 3 / 5)
        self.assertEqual(SH.p_value(9.0, [1.0, 2.0]), 1 / 3)
        self.assertEqual(SH.p_value(0.0, [1.0, 2.0]), 1.0)

    def test_the_defaults_are_five_hundred_runs_and_seed_seven(self):
        bars = [bar(60 * k, 100.0, 100.5, 99.5, 100.0) for k in range(400)]
        p = {"direction": "BUY", "entry": {"reference": 100.0}, "stop": 98.0, "take_profit": 103.0}
        out = SH.timing_test(ser(*bars), FakeClock(), [p], [0], COSTS, 120, 0, 10 ** 6)
        self.assertEqual((out["runs"], out["seed"], out["trades"]), (500, 7, 1))
        for key in ("real_mean_r", "null_mean_r", "null_p5", "null_p95", "p_value", "cheat_mean_r", "cheat_p_value", "coin_flip_p_values_median"):
            self.assertIn(key, out)
        self.assertLessEqual(out["null_p5"], out["null_mean_r"] + 1e-9)
        self.assertLessEqual(out["null_mean_r"], out["null_p95"] + 1e-9)

    def rising(self, n=400):
        """A market that goes up two points a minute: every buy reaches its target and every sell is stopped out."""
        return ser(*[bar(60 * k, 100.0 + 2 * k, 100.5 + 2 * k, 99.5 + 2 * k, 100.0 + 2 * k) for k in range(n)])

    def test_the_oracle_keeps_the_better_side_of_each_trade_and_averages_them(self):
        up = bar(60, 100.0, 103.25, 99.5, 103.0)
        down = bar(180, 100.0, 100.5, 96.75, 97.0)
        s = ser(FLAT, up, bar(120, 100.0, 100.5, 99.5, 100.0), down, *[bar(60 * k, 100.0, 100.5, 99.5, 100.0) for k in range(4, 20)])
        shapes = [{"direction": "BUY", "entry": {"reference": 100.0}, "stop": 98.0, "take_profit": 103.0}] * 2
        out = SH.timing_test(s, FakeClock(), shapes, [0, 2], COSTS, 5, 0, 10 ** 6, n=20)
        self.assertAlmostEqual(out["cheat_mean_r"], 2.5 / 2.75, 9)                 # buy wins the first, sell wins the second: both +0.909, mean +0.909

    def test_the_coin_flip_share_counts_flips_that_beat_random_timing(self):
        import random
        s = self.rising()
        shapes = [{"direction": "SELL", "entry": {"reference": 100.0}, "stop": 102.0, "take_profit": 97.0}] * 2
        out = SH.timing_test(s, FakeClock(), shapes, [0, 1], COSTS, 1, 0, 60 * 300, n=50)
        flags = []
        for k in range(20):
            r2 = random.Random(7 * 1000 + k)
            buys = sum(1 for _ in range(2) if r2.random() < 0.5)
            flags.append(buys > 0)                                                  # all sells loses like the null does (p = 1), any buy beats it (p = 1 / 51)
        self.assertEqual(out["coin_flip_share_below_0.05"], sum(flags) / 20)
        self.assertLess(out["coin_flip_share_below_0.05"], 1.0)                      # the seeds give at least one flip of two sells
        self.assertGreater(out["coin_flip_share_below_0.05"], 0.0)

    def test_the_coin_flip_median_p_is_the_middle_one_of_twenty(self):
        import random
        s = ser(*[bar(60 * k, 100.0 - 2 * k, 100.5 - 2 * k, 99.5 - 2 * k, 100.0 - 2 * k) for k in range(400)])      # falling: buys lose, sells win
        shapes = [{"direction": "BUY", "entry": {"reference": 100.0}, "stop": 98.0, "take_profit": 103.0}]
        out = SH.timing_test(s, FakeClock(), shapes, [0], COSTS, 1, 0, 60 * 300, n=50)
        ps = []
        for k in range(20):
            sells = 0 if random.Random(7000 + k).random() < 0.5 else 1                # one trade: buy when the draw is under one half
            ps.append(1 / 51 if sells else 1.0)                                      # all buys equals the null (p = 1), a sell beats it (p = 1 / 51)
        ps.sort()
        self.assertEqual(sum(1 for x in ps if x < 0.5), 9)                           # 9 of 20 flips are sells with these seeds
        self.assertAlmostEqual(out["coin_flip_p_values_median"], ps[10], 9)          # the eleventh of twenty: one, not the seventh
        self.assertEqual(out["coin_flip_share_below_0.05"], 9 / 20)

    def test_the_null_is_the_mean_of_random_picks_from_the_eligible_bars(self):
        import random
        rng0 = random.Random(11)
        px, bars = 100.0, []
        for k in range(300):                                                          # a seeded random walk with real ranges
            o = px
            px += rng0.uniform(-1.5, 1.5)
            bars.append(bar(60 * k, o, max(o, px) + rng0.uniform(0, 1), min(o, px) - rng0.uniform(0, 1), px))
        s = ser(*bars)
        clock = FakeClock()
        shapes = [{"direction": d, "entry": {"reference": 100.0}, "stop": 80.0 if d == "BUY" else 120.0, "take_profit": 130.0 if d == "BUY" else 70.0}
                  for d in ("BUY", "SELL", "BUY")]                                    # far stops and targets: the ten minute time exit decides, so results are not tied
        out = SH.timing_test(s, clock, shapes, [3, 40, 90], COSTS, 10, 0, 60 * 250, n=120, seed=3)
        pool = SH.eligible(s, clock, 0, 60 * 250, 10)
        rng = random.Random(3)
        null = []
        for _ in range(120):
            picks = [(pool[rng.randrange(len(pool))], side, sd, td) for side, sd, td in [SH.shape(p) for p in shapes]]
            m = SH.mean_r(s, picks, COSTS, 10)
            if m is not None:
                null.append(m)
        null.sort()
        self.assertEqual(out["runs"], len(null))
        self.assertAlmostEqual(out["null_mean_r"], sum(null) / len(null), 9)
        self.assertAlmostEqual(out["null_p5"], null[int(0.05 * len(null))], 9)
        self.assertAlmostEqual(out["null_p95"], null[int(0.95 * len(null))], 9)
        self.assertLess(out["null_p5"], out["null_p95"])
        self.assertNotEqual(null[int(0.05 * len(null))], null[int(0.10 * len(null))])      # the test can tell the 5th percentile from the 10th
        self.assertNotEqual(null[int(0.95 * len(null))], null[len(null) - 1])               # and the 95th from the maximum
        real = SH.mean_r(s, [(3, "buy", 20.0, 30.0), (40, "sell", 20.0, 30.0), (90, "buy", 20.0, 30.0)], COSTS, 10)
        self.assertAlmostEqual(out["real_mean_r"], real, 9)
        self.assertEqual(out["p_value"], SH.p_value(real, null))
        self.assertEqual(out["seed"], 3)

    def test_no_trades_and_no_eligible_bars(self):
        s = ser(FLAT, bar(60, 100, 100, 100, 100))
        self.assertEqual(SH.timing_test(s, FakeClock(), [], [], COSTS, 120, 0, 10 ** 6), {"trades": 0})
        p = {"direction": "BUY", "entry": {"reference": 100.0}, "stop": 98.0, "take_profit": 103.0}
        out = SH.timing_test(s, FakeClock(lambda ts: False), [p], [0], COSTS, 1, 0, 10 ** 6)
        self.assertEqual(out["error"], "no eligible bars")


if __name__ == "__main__":
    unittest.main()
