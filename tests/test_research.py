"""Research: the three simple strategies, the shared fill and account rules, the selection rule."""
import datetime as dt
import os
import unittest

from xauusd.backtest.series import Series
from xauusd.data.clock import MarketClock
from xauusd.data.timeframes import Candle
from xauusd.research import ideas as ID
from xauusd.research import study
from xauusd.research.config import ResearchConfig
from xauusd.research.sim import allowed, fill, hold_end, costs_of, run
from xauusd.errors import ConfigError

UTC = dt.timezone.utc
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLOCK = MarketClock.from_file(os.path.join(HERE, "config", "market_hours_dukascopy.json"))
CFG = ResearchConfig.from_file(os.path.join(HERE, "config", "research.json"))


def ep(y, m, d, h=0, mi=0):
    return int(dt.datetime(y, m, d, h, mi, tzinfo=UTC).timestamp())


T0 = ep(2026, 3, 4, 8, 0)      # a Wednesday, 08:00 UTC, inside the entry window and outside the news skip


def flat_m1(start, n, price):
    return [Candle(start + 60 * i, price, price + 0.1, price - 0.1, price) for i in range(n)]


def series_from(m1):
    return Series({"M1": m1, "M15": [], "H1": []})


class FillTests(unittest.TestCase):
    def setUp(self):
        self.costs = costs_of(CFG)           # spread 0.55, stop slip 0.30, delay 60 s
        self.h = self.costs.spread / 2

    def idea(self, side="buy", d=5.0):
        return ID.Idea("x", T0, side, stop_dist=d)

    def test_stop_out_is_exactly_minus_one_r(self):
        m1 = flat_m1(T0, 5, 4000.0) + [Candle(T0 + 300, 4000.0, 4000.1, 3990.0, 3991.0)] + flat_m1(T0 + 360, 200, 3991.0)
        f = fill(series_from(m1), CLOCK, self.idea("buy", 5.0), self.costs, 2.0, 120)
        self.assertEqual(f[6], "stop")
        self.assertAlmostEqual(f[7], -1.0, places=6)

    def test_sell_stop_out_is_exactly_minus_one_r(self):
        m1 = flat_m1(T0, 5, 4000.0) + [Candle(T0 + 300, 4000.0, 4010.0, 3999.9, 4009.0)] + flat_m1(T0 + 360, 200, 4009.0)
        f = fill(series_from(m1), CLOCK, self.idea("sell", 5.0), self.costs, 2.0, 120)
        self.assertEqual(f[6], "stop")
        self.assertAlmostEqual(f[7], -1.0, places=6)

    def test_target_pays_target_minus_spread(self):
        m1 = flat_m1(T0, 5, 4000.0) + [Candle(T0 + 300, 4000.0, 4012.0, 3999.9, 4011.0)] + flat_m1(T0 + 360, 200, 4011.0)
        f = fill(series_from(m1), CLOCK, self.idea("buy", 5.0), self.costs, 2.0, 120)
        self.assertEqual(f[6], "target")
        d = 5.0
        self.assertAlmostEqual(f[7], (2.0 * d - self.h) / (d + self.h + 0.30), places=6)

    def test_time_exit_when_nothing_is_hit(self):
        m1 = flat_m1(T0, 300, 4000.0)
        f = fill(series_from(m1), CLOCK, self.idea("buy", 5.0), self.costs, 2.0, 60)
        self.assertEqual(f[6], "time")
        self.assertEqual(f[0], T0 + 60)
        self.assertEqual(f[4], T0 + 60 + 3600)
        self.assertLess(f[7], 0)                       # a flat price still costs the spread

    def test_hole_in_the_feed_means_no_trade(self):
        m1 = flat_m1(T0 + 30 * 60, 300, 4000.0)       # nothing for 30 minutes after the idea
        self.assertIsNone(fill(series_from(m1), CLOCK, self.idea(), self.costs, 2.0, 60))

    def test_stop_traded_before_the_order_arrived_is_discarded(self):
        m1 = [Candle(T0, 4000.0, 4000.1, 3990.0, 3995.0)] + flat_m1(T0 + 60, 300, 3995.0)
        f = fill(series_from(m1), CLOCK, ID.Idea("x", T0, "buy", stop_dist=5.0), self.costs, 2.0, 60)
        self.assertIsNone(f)      # the first bar after the idea (T0) already traded through where the stop would be? stop is set from the fill open

    def test_signal_idea_zone_and_own_target(self):
        m1 = flat_m1(T0, 5, 4000.0) + [Candle(T0 + 300, 4000.0, 4020.0, 3999.9, 4019.0)] + flat_m1(T0 + 360, 200, 4019.0)
        ok = ID.Idea("current_signal", T0, "buy", stop_price=3995.0, target_price=4015.0, zone_low=3999.0, zone_high=4001.0, expiry=T0 + 300)
        f = fill(series_from(m1), CLOCK, ok, self.costs, None, 120)
        self.assertEqual(f[6], "target")
        out = ID.Idea("current_signal", T0, "buy", stop_price=3995.0, target_price=4015.0, zone_low=4001.0, zone_high=4002.0, expiry=T0 + 300)
        self.assertIsNone(fill(series_from(m1), CLOCK, out, self.costs, None, 120))
        late = ID.Idea("current_signal", T0, "buy", stop_price=3995.0, target_price=4015.0, zone_low=3999.0, zone_high=4001.0, expiry=T0 + 60)
        self.assertIsNone(fill(series_from(m1), CLOCK, late, self.costs, None, 120))
        self.assertIsNone(fill(series_from(m1), CLOCK, ID.Idea("c", T0, "buy", stop_dist=5.0), self.costs, None, 120))      # no tp_r and no own target

    def test_wide_spread_blocks_signal_idea(self):
        m1 = flat_m1(T0, 300, 4000.0)
        i = ID.Idea("current_signal", T0, "buy", stop_price=3995.0, target_price=4015.0, max_spread=0.4, expiry=T0 + 300)
        self.assertIsNone(fill(series_from(m1), CLOCK, i, self.costs, None, 120))


class RuleTests(unittest.TestCase):
    def test_allowed_window(self):
        self.assertTrue(allowed(CFG, CLOCK, ep(2026, 3, 4, 8, 0)))
        self.assertFalse(allowed(CFG, CLOCK, ep(2026, 3, 4, 6, 59)))
        self.assertFalse(allowed(CFG, CLOCK, ep(2026, 3, 4, 13, 0)))      # news skip
        self.assertFalse(allowed(CFG, CLOCK, ep(2026, 3, 4, 17, 0)))
        self.assertFalse(allowed(CFG, CLOCK, ep(2026, 3, 7, 9, 0)))       # Saturday

    def test_hold_end_stops_before_the_close(self):
        fri = ep(2026, 3, 6, 19, 30)                       # Friday: the market closes at 17:00 New York, 22:00 UTC in March
        self.assertEqual(hold_end(CLOCK, fri, 240), ep(2026, 3, 6, 21, 55))
        self.assertEqual(hold_end(CLOCK, T0, 60), T0 + 3600)

    def test_one_position_at_a_time_and_daily_cap(self):
        m1 = flat_m1(T0, 600, 4000.0)
        ids = [ID.Idea("x", T0 + 60 * k, "buy", stop_dist=5.0) for k in (0, 1, 2, 90, 120, 150, 180)]
        tr = run(series_from(m1), CLOCK, CFG, ids, 2.0, 60, T0, T0 + 86400)
        self.assertEqual(len(tr), 3)                       # the cap is 3 a day; ideas 1, 2 fall inside the first trade
        self.assertTrue(all(b.entry_ts >= a.exit_ts - 60 for a, b in zip(tr, tr[1:])))

    def test_ideas_outside_the_block_are_ignored(self):
        m1 = flat_m1(T0, 600, 4000.0)
        tr = run(series_from(m1), CLOCK, CFG, [ID.Idea("x", T0, "buy", stop_dist=5.0)], 2.0, 60, T0 + 1, T0 + 86400)
        self.assertEqual(tr, [])

    def test_compounding_uses_risk_percent_of_the_running_balance(self):
        m1 = flat_m1(T0, 5, 4000.0) + [Candle(T0 + 300, 4000.0, 4000.1, 3990.0, 3991.0)] + flat_m1(T0 + 360, 400, 3991.0)
        tr = run(series_from(m1), CLOCK, CFG, [ID.Idea("x", T0, "buy", stop_dist=5.0)], 2.0, 120, T0, T0 + 86400)
        self.assertEqual(len(tr), 1)
        self.assertAlmostEqual(tr[0].pnl, -35.0, places=1)      # 0.7 percent of 5000
        self.assertAlmostEqual(tr[0].balance, 4965.0, places=1)


class IdeaTests(unittest.TestCase):
    def m15(self, closes, start=T0 - 40 * 900):
        return [Candle(start + 900 * i, c, c + 1.0, c - 1.0, c) for i, c in enumerate(closes)]

    def test_mean_reversion_buy_after_a_sharp_drop(self):
        closes = [4000.0 + (0.5 if i % 2 else -0.5) for i in range(40)] + [3990.0]
        out = ID.build("mean_reversion", self.m15(closes), [], 1.5, 3.0)
        self.assertEqual([i.side for i in out], ["buy"])
        self.assertEqual(out[0].as_of, self.m15(closes)[-1].ts + 900)

    def test_mean_reversion_cooldown(self):
        closes = [4000.0 + (0.5 if i % 2 else -0.5) for i in range(40)] + [3990.0, 3980.0, 3970.0]
        self.assertEqual(len(ID.build("mean_reversion", self.m15(closes), [], 1.5, 3.0)), 1)

    def test_range_breakout_once_a_day(self):
        day = ep(2026, 3, 4)
        bars = [Candle(day + 900 * i, 4000.0, 4001.0, 3999.0, 4000.0) for i in range(28)]            # 00:00 to 06:45 range 3999 to 4001
        bars.append(Candle(day + 7 * 3600, 4000.0, 4005.0, 4000.0, 4004.0))                             # 07:00 closes above
        bars.append(Candle(day + 7 * 3600 + 900, 4004.0, 4009.0, 4003.0, 4008.0))                       # a second break the same day
        out = ID.build("range_breakout", bars, [], 1.5, 3.0)
        self.assertEqual([i.side for i in out], ["buy"])                                               # the second break the same day is ignored
        out = ID.build("range_breakout", bars[:28] + [Candle(day + 7 * 3600, 4000.0, 4000.5, 3995.0, 3996.0)], [], 1.5, 3.0)
        self.assertEqual([i.side for i in out], ["sell"])

    def test_trend_pullback_needs_the_hourly_trend(self):
        h1 = [Candle(T0 - 400 * 3600 + 3600 * i, 3000.0 + i, 3001.0 + i, 2999.0 + i, 3000.0 + i) for i in range(400)]     # steady up trend
        closes = [3400.0 + 0.2 * i for i in range(60)]
        m15 = self.m15(closes, start=h1[-1].ts + 3600)
        # one dip below the EMA20 and a close back above it
        dip = list(closes)
        dip[40] = dip[40] - 6.0
        out = ID.build("trend_pullback", self.m15(dip, start=h1[-1].ts + 3600), h1, 1.5, 3.0)
        self.assertTrue(out and all(i.side == "buy" for i in out))
        down = [Candle(h.ts, 6000.0 - i, 6001.0 - i, 5999.0 - i, 6000.0 - i) for i, h in enumerate(h1)]
        out2 = ID.build("trend_pullback", self.m15(dip, start=h1[-1].ts + 3600), down, 1.5, 3.0)
        self.assertTrue(all(i.side == "sell" for i in out2))

    def test_donchian_needs_trend_and_a_new_channel_high(self):
        h1 = [Candle(T0 - 400 * 3600 + 3600 * i, 3000.0 + i, 3001.0 + i, 2999.0 + i, 3000.0 + i) for i in range(400)]
        closes = [3400.0 + 0.1 * (i % 3) for i in range(30)] + [3410.0]
        m15 = self.m15(closes, start=h1[-1].ts + 3600)
        out = ID.build("donchian_breakout", m15, h1, 1.5, 3.0)
        self.assertEqual([i.side for i in out], ["buy"])
        down = [Candle(h.ts, 6000.0 - i, 6001.0 - i, 5999.0 - i, 6000.0 - i) for i, h in enumerate(h1)]
        self.assertEqual(ID.build("donchian_breakout", m15, down, 1.5, 3.0), [])        # a break up against a down trend is not taken

    def test_prev_day_breakout_uses_the_day_before_only(self):
        day = ep(2026, 3, 4)
        prev = [Candle(day - 86400 + 900 * i, 4000.0, 4002.0, 3998.0, 4000.0) for i in range(96)]
        today = [Candle(day + 900 * i, 4000.0, 4001.0, 3999.0, 4000.0) for i in range(28)]
        today.append(Candle(day + 7 * 3600, 4000.0, 4004.0, 3999.5, 4001.0))               # above today's own range, still inside yesterday's
        today.append(Candle(day + 7 * 3600 + 900, 4001.0, 4005.0, 4000.5, 4003.0))         # closes above yesterday's high 4002
        out = ID.build("prev_day_breakout", prev + today, [], 1.5, 3.0)
        self.assertEqual([(i.side, i.as_of) for i in out], [("buy", day + 7 * 3600 + 1800)])

    def test_range_fade_sells_a_false_break_up(self):
        day = ep(2026, 3, 4)
        bars = [Candle(day + 900 * i, 4000.0, 4001.0, 3999.0, 4000.0) for i in range(28)]
        bars.append(Candle(day + 7 * 3600, 4000.0, 4003.0, 3999.5, 4000.5))                  # pokes above 4001, closes back inside
        out = ID.build("range_fade", bars, [], 1.5, 3.0)
        self.assertEqual([i.side for i in out], ["sell"])
        bars[-1] = Candle(day + 7 * 3600, 4000.0, 4003.0, 3999.5, 4002.5)                    # closes outside: a break, not a fade
        self.assertEqual(ID.build("range_fade", bars, [], 1.5, 3.0), [])

    def test_only_closed_bars_are_used(self):
        closes = [4000.0 + (0.5 if i % 2 else -0.5) for i in range(40)] + [3990.0]
        full = ID.build("mean_reversion", self.m15(closes), [], 1.5, 3.0)
        cut = ID.build("mean_reversion", self.m15(closes + [4100.0, 4200.0]), [], 1.5, 3.0)
        self.assertEqual(full, [i for i in cut if i.as_of <= full[-1].as_of])


class SelectionTests(unittest.TestCase):
    def row(self, **kw):
        base = {"key": "k", "strategy": "s", "tp_r": 2.0, "hold_min": 60, "trades": 150, "win_rate": 0.4, "expectancy_r": 0.1, "net_pnl": 100.0,
                "first_half_r": 0.1, "second_half_r": 0.05, "expectancy_r_ci": (0.0, 0.2), "max_drawdown_pct": 5.0}
        base.update(kw)
        return base

    def test_choose_requires_trades_and_both_halves(self):
        rows = [self.row(trades=99, expectancy_r=0.9, key="few"), self.row(second_half_r=-0.01, expectancy_r=0.8, key="lopsided"),
                self.row(expectancy_r=-0.1, first_half_r=-0.1, key="loser"), self.row(expectancy_r=0.3, key="good"), self.row(expectancy_r=0.2, key="ok")]
        self.assertEqual(study.choose(rows, CFG)["key"], "good")

    def test_nothing_profitable_gives_none(self):
        self.assertIsNone(study.choose([self.row(expectancy_r=-0.05, first_half_r=-0.1)], CFG))
        self.assertIsNone(study.choose([], CFG))

    def test_signal_gets_a_native_target(self):
        self.assertIn((None, 120), study.settings_for("current_signal", CFG))
        self.assertNotIn((None, 120), study.settings_for("mean_reversion", CFG))
        self.assertEqual(len(study.settings_for("mean_reversion", CFG)), len(CFG.tp_r_grid) * len(CFG.hold_min_grid))

    def test_config_rejects_bad_order(self):
        with self.assertRaises(ConfigError):
            CFG.with_values(select_to="2024-01-01")


if __name__ == "__main__":
    unittest.main()
