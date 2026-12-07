import json
import math
import os
import random
import unittest

from xauusd import indicators as ind
from xauusd.data import yahoo
from xauusd.data.clock import MarketClock
from xauusd.data.timeframes import Candle
from xauusd.mtf import build_context, full_analysis
from xauusd.params import AnalysisParams, DEFAULT
from xauusd.smc import (DealingRange, LiquidityLevel, day_levels, dealing_range, find_base_zones, find_displacements,
                        find_equal_levels, find_fvgs, find_order_blocks, find_sweeps, premium_discount, zone_status)
from xauusd.structure import Swing, find_breaks, find_divergences, find_swings, swing_bias

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T0 = 1_700_006_400            # a multiple of 3600
P2 = AnalysisParams(swing_n=2)


def C(i, o, h, l, c, step=3600, v=10.0):
    return Candle(T0 + i * step, o, h, l, c, v, None)


def zigzag(points, step=1.0, wick=0.2, start_i=0, tf_step=3600):
    """Straight legs through the waypoints, one bar per `step` of price."""
    out, prev, i = [], points[0], start_i
    for target in points[1:]:
        n = max(1, int(round(abs(target - prev) / step)))
        for k in range(1, n + 1):
            c = prev + (target - prev) * k / n
            o = out[-1].close if out else prev
            out.append(C(i, o, max(o, c) + wick, min(o, c) - wick, c, tf_step))
            i += 1
        prev = target
    return out


def flat(n, start_i=0, price=100.0, half=1.0):
    return [C(start_i + k, price, price + half, price - half, price) for k in range(n)]


class TestIndicators(unittest.TestCase):
    def test_ema_seed_and_recursion(self):
        e = ind.ema([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 3)
        self.assertEqual(e[:2], [None, None])
        self.assertAlmostEqual(e[2], 2.0)          # simple average of the first three
        self.assertAlmostEqual(e[3], 3.0)          # 4 * 0.5 + 2 * 0.5
        self.assertAlmostEqual(e[9], 9.0)          # on a ramp the EMA lags by (1 - k) / k = 1

    def test_ema_constant_and_leading_none(self):
        self.assertTrue(all(abs(x - 5) < 1e-12 for x in ind.ema([5.0] * 20, 5) if x is not None))
        e = ind.ema([None, None, 1, 2, 3, 4], 3)
        self.assertEqual(e[:4], [None, None, None, None])
        self.assertAlmostEqual(e[4], 2.0)

    def test_rsi_extremes_and_flat(self):
        self.assertAlmostEqual(ind.rsi(list(range(1, 40)), 14)[-1], 100.0)
        self.assertAlmostEqual(ind.rsi(list(range(40, 1, -1)), 14)[-1], 0.0)
        self.assertAlmostEqual(ind.rsi([7.0] * 30, 14)[-1], 50.0)

    def test_rsi_matches_definition(self):
        closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28, 46.00]
        r = ind.rsi(closes, 14)
        d = [closes[i] - closes[i - 1] for i in range(1, 15)]
        g, l = sum(max(x, 0) for x in d) / 14, sum(max(-x, 0) for x in d) / 14
        self.assertAlmostEqual(r[14], 100 - 100 / (1 + g / l))
        d15 = closes[15] - closes[14]
        g, l = (g * 13 + max(d15, 0)) / 14, (l * 13 + max(-d15, 0)) / 14
        self.assertAlmostEqual(r[15], 100 - 100 / (1 + g / l))

    def test_atr_constant_range(self):
        a = ind.atr(flat(30, half=1.0), 14)
        self.assertIsNone(a[12])
        self.assertAlmostEqual(a[13], 2.0)
        self.assertAlmostEqual(a[-1], 2.0)

    def test_atr_counts_gaps(self):
        c = [C(0, 100, 101, 99, 100), C(1, 110, 111, 109, 110)]
        self.assertEqual(ind.true_ranges(c), [2.0, 11.0])        # previous close 100 to the new high 111 beats the bar's own range 2

    def test_macd_constant_is_zero(self):
        line, sig, hist = ind.macd([50.0] * 60)
        self.assertAlmostEqual(line[-1], 0.0)
        self.assertAlmostEqual(hist[-1], 0.0)

    def test_momentum_vol_and_volume(self):
        self.assertEqual(ind.momentum([1, 2, 4, 8], 2), [None, None, 3, 6])
        self.assertAlmostEqual(ind.realized_vol([100.0] * 30, 20)[-1], 0.0)
        self.assertEqual(set(ind.volume_ratio([C(i, 1, 2, 0, 1, v=0.0) for i in range(30)])), {None})
        vr = ind.volume_ratio([C(i, 1, 2, 0, 1, v=10.0 if i < 29 else 30.0) for i in range(30)], 20)
        self.assertGreater(vr[-1], 2.0)


class TestStructure(unittest.TestCase):
    def test_swings_and_confirmation_delay(self):
        pts = [10, 12, 14, 12, 10, 12, 14, 16, 14, 12]
        c = [C(i, v, v + 1, v - 1, v) for i, v in enumerate(pts)]
        sw = find_swings(c, P2)
        highs = [(s.idx, s.price, s.known_idx) for s in sw if s.kind == "high"]
        lows = [(s.idx, s.price, s.known_idx) for s in sw if s.kind == "low"]
        self.assertEqual(highs, [(2, 15, 4), (7, 17, 9)])
        self.assertEqual(lows, [(4, 9, 6)])
        self.assertTrue(all(s.known_idx == s.idx + 2 for s in sw))

    def test_equal_highs_inside_the_window_give_one_swing(self):
        pts = [10, 12, 14, 14, 12, 10, 8]
        c = [C(i, v, v + 1, v - 1, v) for i, v in enumerate(pts)]
        self.assertEqual([(s.idx) for s in find_swings(c, P2) if s.kind == "high"], [2])

    def test_bos_then_choch(self):
        c = zigzag([100, 110, 104, 115, 106, 120, 108, 95], step=1.0)
        sw = find_swings(c, DEFAULT)
        br, trend = find_breaks(c, sw)
        self.assertEqual([b.kind for b in br], ["BOS", "BOS", "CHOCH"])
        self.assertEqual([b.direction for b in br], ["up", "up", "down"])
        self.assertAlmostEqual(br[0].level, 110.2)               # first swing high
        self.assertAlmostEqual(br[1].level, 115.2)
        self.assertAlmostEqual(br[2].level, 105.8)               # the higher low that was lost
        self.assertEqual(br[2].trend_after, "down")
        self.assertEqual(trend, "down")
        for b in br:                                             # the breaking bar closed through the level
            bar = c[b.known_idx]
            self.assertTrue(bar.close > b.level if b.direction == "up" else bar.close < b.level)

    def test_wick_through_is_not_a_break(self):
        c = zigzag([100, 110, 104], step=1.0)
        sw = find_swings(c, DEFAULT)
        tail = c + [C(len(c), 104, 112, 103.5, 109.5)]           # high 112 pokes above 110.2, close 109.5 does not
        br, trend = find_breaks(tail, find_swings(tail, DEFAULT))
        self.assertEqual(br, [])
        self.assertEqual(trend, "none")

    def test_swing_bias_labels(self):
        up = zigzag([100, 110, 104, 115, 107, 120], step=1.0)
        self.assertEqual(swing_bias(find_swings(up))["bias"], "up")
        dn = zigzag([120, 110, 116, 105, 112, 100], step=1.0)
        self.assertEqual(swing_bias(find_swings(dn))["bias"], "down")
        self.assertEqual(swing_bias([])["bias"], "none")

    def test_divergence_rules(self):
        c = flat(40)
        s1 = Swing("high", 10, c[10].ts, 120.0, 13)
        s2 = Swing("high", 25, c[25].ts, 125.0, 28)
        rsi_v = [50.0] * 40
        rsi_v[10], rsi_v[25] = 78.0, 66.0
        d = find_divergences(c, [s1, s2], rsi_v, "H1")
        self.assertEqual([x.kind for x in d], ["bearish"])
        self.assertEqual(d[0].known_idx, 28)
        rsi_v[25] = 79.0                                        # RSI confirms the high: no divergence
        self.assertEqual(find_divergences(c, [s1, s2], rsi_v), [])
        l1, l2 = Swing("low", 10, c[10].ts, 100.0, 13), Swing("low", 25, c[25].ts, 95.0, 28)
        rsi_v[10], rsi_v[25] = 25.0, 34.0
        self.assertEqual([x.kind for x in find_divergences(c, [l1, l2], rsi_v)], ["bullish"])
        far = Swing("high", 39, c[39].ts, 130.0, 39)
        rsi_v[39] = 10.0
        self.assertEqual([x.kind for x in find_divergences(c, [s2, far], rsi_v)], ["bearish"])   # 14 bars apart: valid
        close = Swing("high", 27, c[27].ts, 130.0, 30)
        rsi_v[27] = 10.0
        self.assertEqual(find_divergences(c, [s2, close], rsi_v), [])    # only 2 bars apart: too close
        tight = AnalysisParams(div_max_gap=10)
        self.assertEqual(find_divergences(c, [s2, far], rsi_v, "", tight), [])   # 14 bars apart: too far


class TestSmc(unittest.TestCase):
    def test_displacement_needs_range_and_body(self):
        base = flat(20)
        big = base + [C(20, 100, 108, 100, 107.5)]
        self.assertEqual([d.direction for d in find_displacements(big)], ["up"])
        wicky = base + [C(20, 100, 108, 99, 101)]                # big range, tiny body
        self.assertEqual(find_displacements(wicky), [])
        down = base + [C(20, 100, 100.2, 92, 92.5)]
        self.assertEqual([d.direction for d in find_displacements(down)], ["down"])

    def bull_gap(self):
        return flat(20) + [C(20, 100, 101, 99, 100), C(21, 100, 108, 100, 107), C(22, 107, 109, 103, 108)]

    def test_bullish_fvg_levels_and_known_bar(self):
        f = [x for x in find_fvgs(self.bull_gap()) if x.mid_idx == 21]
        self.assertEqual(len(f), 1)
        self.assertEqual((f[0].direction, f[0].low, f[0].high, f[0].known_idx), ("bull", 101.0, 103.0, 22))
        self.assertAlmostEqual(f[0].size, 2.0)

    def test_fvg_status_touch_fill_invalidate(self):
        c = self.bull_gap()
        f = [x for x in find_fvgs(c) if x.mid_idx == 21][0]
        t = c + [C(23, 108, 108.5, 102, 107)]                    # dips into the gap, half filled
        st = f.status(t)
        self.assertEqual((st["touched_idx"], st["filled_idx"], st["invalidated_idx"]), (23, None, None))
        self.assertAlmostEqual(st["fill_fraction"], 0.5)
        t2 = t + [C(24, 107, 107.5, 100.5, 106)]                 # trades through the gap, closes above its bottom
        st2 = f.status(t2)
        self.assertEqual((st2["filled_idx"], st2["invalidated_idx"]), (24, None))
        t3 = t2 + [C(25, 106, 106.5, 99, 100.0)]                 # closes below the gap: invalid
        self.assertEqual(f.status(t3)["invalidated_idx"], 25)
        self.assertIsNone(f.status(t3, as_of_idx=24)["invalidated_idx"])   # as of the earlier bar it was still valid

    def test_bearish_fvg_and_size_filter(self):
        c = flat(20) + [C(20, 100, 101, 99, 100), C(21, 100, 100, 92, 93), C(22, 93, 97, 91, 92)]
        f = [x for x in find_fvgs(c) if x.mid_idx == 21]
        self.assertEqual((f[0].direction, f[0].low, f[0].high), ("bear", 97.0, 99.0))
        tiny = flat(20) + [C(20, 100, 101, 99, 100), C(21, 100, 100.4, 100, 100.3), C(22, 101.05, 102, 101.05, 101.5)]
        self.assertEqual([x for x in find_fvgs(tiny) if x.mid_idx == 21], [])   # gap 0.05 < 0.1 x ATR

    def test_order_block_after_bos(self):
        c = zigzag([100, 110, 104])
        i = len(c)
        last_down = c[-1]
        self.assertLess(last_down.close, last_down.open)
        c = c + [C(i, 104.0, 116.0, 103.9, 115.5)]              # displacement through the 110.2 swing high
        sw = find_swings(c)
        br, _ = find_breaks(c, sw)
        disp = find_displacements(c)
        obs = find_order_blocks(c, br, disp)
        self.assertEqual(len(obs), 1)
        ob = obs[0]
        self.assertEqual((ob.direction, ob.candle_idx, ob.displacement_idx, ob.break_idx), ("bull", i - 1, i, i))
        self.assertAlmostEqual(ob.body_low, last_down.close)
        self.assertAlmostEqual(ob.body_high, last_down.open)
        self.assertLess(ob.wick_low, ob.body_low)
        self.assertEqual(ob.known_idx, i)
        d = ob.describe()
        self.assertIn("invalidation", d)
        self.assertIn("%.2f" % ob.body_low, d["invalidation"])

    def test_no_order_block_without_displacement(self):
        c = zigzag([100, 110, 104, 112])                         # breaks 110.2 by walking, no displacement bar
        br, _ = find_breaks(c, find_swings(c))
        self.assertTrue(br)
        self.assertEqual(find_order_blocks(c, br, find_displacements(c)), [])

    def test_base_zone(self):
        c = flat(20) + [C(20, 100, 100.6, 99.8, 100.2), C(21, 100.2, 100.7, 99.9, 100.3), C(22, 100.3, 109, 100.2, 108.5)]
        z = find_base_zones(c, find_displacements(c))
        self.assertEqual(len(z), 1)
        self.assertEqual(z[0].direction, "demand")
        self.assertEqual(z[0].base_end, 21)
        self.assertEqual(z[0].base_start, 20)                    # range 2.0 bars before it are too wide to be base candles
        self.assertEqual((z[0].low, z[0].high), (99.8, 100.7))

    def test_equal_highs_and_not_equal(self):
        c = zigzag([100, 110, 104, 110.1, 100], step=1.0)
        eq = find_equal_levels(c, find_swings(c))
        self.assertEqual([(l.kind, l.side) for l in eq], [("EQH", "buy_side")])
        self.assertAlmostEqual(eq[0].level, 110.3)
        far = zigzag([100, 110, 104, 115, 100], step=1.0)
        self.assertEqual([l for l in find_equal_levels(far, find_swings(far)) if l.kind == "EQH"], [])

    def test_equal_highs_rejected_when_something_pokes_out_between(self):
        c = zigzag([100, 110, 104, 118, 104, 110.1, 100], step=1.0)   # a much higher high sits between them
        self.assertEqual([l for l in find_equal_levels(c, find_swings(c)) if l.kind == "EQH" and abs(l.level - 110.3) < 0.01], [])

    def level(self, kind="EQH", side="buy_side", price=110.0, known=2):
        return LiquidityLevel(kind, side, price, known, T0, "test")

    def test_sweep_wick_and_reclaim(self):
        c = flat(3, price=105.0) + [C(3, 105, 111, 104, 109), C(4, 109, 109.5, 108, 108.5)]
        sw = find_sweeps(c, [self.level()])
        self.assertEqual(len(sw), 1)
        self.assertEqual((sw[0].sweep_idx, sw[0].known_idx, sw[0].extreme), (3, 3, 111))
        self.assertEqual(sw[0].describe()["direction"], "bearish")

    def test_sweep_reclaimed_a_bar_later_and_acceptance(self):
        c = flat(3, price=105.0) + [C(3, 105, 111, 105, 111), C(4, 111, 112, 109, 109.5)]
        sw = find_sweeps(c, [self.level()])
        self.assertEqual((sw[0].sweep_idx, sw[0].known_idx, sw[0].extreme), (3, 4, 112))
        held = flat(3, price=105.0) + [C(3, 105, 112, 105, 112)] + [C(4 + k, 112, 113, 111.5, 112.5) for k in range(5)]
        self.assertEqual(find_sweeps(held, [self.level()]), [])  # accepted above: breakout, not a sweep

    def test_sell_side_sweep(self):
        c = flat(3, price=105.0) + [C(3, 105, 106, 99, 101)]
        sw = find_sweeps(c, [self.level("EQL", "sell_side", 100.0)])      # low 99 < 100, close 101 back above
        self.assertEqual((sw[0].side, sw[0].extreme, sw[0].describe()["direction"]), ("sell_side", 99, "bullish"))
        held = flat(3, price=105.0) + [C(3, 105, 106, 98, 98.5)] + [C(4 + k, 98.5, 99.5, 97, 98) for k in range(5)]
        self.assertEqual(find_sweeps(held, [self.level("EQL", "sell_side", 100.0)]), [])   # accepted below

    def test_previous_day_levels_known_only_when_the_next_day_starts(self):
        c = [C(i, 100 + i, 101 + i, 99 + i, 100 + i) for i in range(48)]    # two UTC days of hourly bars, T0 is 00:00 UTC
        base = T0 - (T0 % 86400)
        c = [x._replace(ts=base + i * 3600) for i, x in enumerate(c)]
        lv = day_levels(c)
        self.assertEqual({(l.kind, l.known_idx) for l in lv}, {("PDH", 24), ("PDL", 24)})
        pdh = [l for l in lv if l.kind == "PDH"][0]
        self.assertEqual(pdh.level, max(x.high for x in c[:24]))
        self.assertEqual(day_levels(c[:23]), [])

    def test_premium_discount(self):
        r = DealingRange(100.0, 120.0, 1, 5, 8)
        self.assertEqual(premium_discount(115, r)["zone"], "premium")
        self.assertEqual(premium_discount(105, r)["zone"], "discount")
        self.assertEqual(premium_discount(110.1, r)["zone"], "equilibrium")
        out = premium_discount(125, r)
        self.assertTrue(out["outside_range"])
        self.assertAlmostEqual(out["position"], 1.25)
        self.assertIsNone(premium_discount(100, None))
        sw = [Swing("high", 5, T0, 120.0, 8), Swing("low", 9, T0, 100.0, 12)]
        self.assertEqual(dealing_range(sw).equilibrium, 110.0)
        self.assertIsNone(dealing_range([Swing("high", 5, T0, 90.0, 8), Swing("low", 9, T0, 100.0, 12)]))

    def test_zone_status_bear(self):
        c = flat(5)
        st = zone_status("bear", 110.0, 112.0, c + [C(5, 100, 111, 99, 100)], 4)
        self.assertEqual(st["touched_idx"], 5)
        self.assertAlmostEqual(st["fill_fraction"], 0.5)


def random_walk(n, seed, step=3600, start=3700.0):
    r = random.Random(seed)
    out, price = [], start
    for i in range(n):
        o = price
        drift = 0.4 * math.sin(i / 37.0)
        c = o + r.gauss(drift, 3.0)
        h = max(o, c) + abs(r.gauss(0, 1.2))
        l = min(o, c) - abs(r.gauss(0, 1.2))
        if r.random() < 0.04:                                   # the odd displacement bar
            c = o + r.choice([-1, 1]) * r.uniform(9, 14)
            h, l = max(o, c) + 0.5, min(o, c) - 0.5
        out.append(C(i, o, h, l, c, step))
        price = c
    return out


class TestNoLookAhead(unittest.TestCase):
    """Cutting the data at bar t, or filling the future with garbage, must not change anything known by t."""
    KEYS = ["swings", "breaks", "displacements", "fvgs", "order_blocks", "base_zones", "liquidity", "sweeps", "divergences"]

    def known(self, items, t):
        return [x for x in items if x.known_idx <= t]

    def check(self, candles, cuts, clock=None):
        full = full_analysis(candles, "H1", DEFAULT, clock)
        for t in cuts:
            cut = full_analysis(candles[:t + 1], "H1", DEFAULT, clock)
            garbage = candles[:t + 1] + random_walk(len(candles) - t - 1, seed=t + 99, start=3000.0 + t)
            garbage = [g._replace(ts=candles[0].ts + k * (candles[1].ts - candles[0].ts)) for k, g in enumerate(garbage)]
            poisoned = full_analysis(garbage, "H1", DEFAULT, clock)
            for key in self.KEYS:
                want = cut[key]
                self.assertEqual(self.known(full[key], t), want, "%s differs from a cut at %d" % (key, t))
                self.assertEqual(self.known(poisoned[key], t), want, "%s changed when the future changed (%d)" % (key, t))

    def test_random_walk(self):
        c = random_walk(700, seed=7)
        self.check(c, [150, 301, 452, 600])

    def test_other_seed_and_wider_swings(self):
        c = random_walk(500, seed=21)
        self.check(c, [120, 260, 399])

    def test_with_session_levels(self):
        c = random_walk(400, seed=3)
        self.check(c, [100, 250], clock=MarketClock())

    def test_real_fixture(self):
        with open(os.path.join(ROOT, "tests", "fixtures", "yahoo_GC_F_5m.json")) as fh:
            _, c = yahoo.parse_chart(json.load(fh), "M5", now=4e9)
        self.check(c, [80, 150])

    def test_indicators_prefix_stable(self):
        c = random_walk(300, seed=5)
        closes = [x.close for x in c]
        for t in (80, 200):
            for f in (lambda s: ind.ema(s, 20), lambda s: ind.rsi(s, 14), lambda s: ind.macd(s)[2],
                      lambda s: ind.momentum(s, 10), lambda s: ind.realized_vol(s, 20)):
                self.assertEqual(f(closes)[:t + 1], f(closes[:t + 1]))
            self.assertEqual(ind.atr(c, 14)[:t + 1], ind.atr(c[:t + 1], 14))

    def test_zone_status_uses_only_bars_up_to_as_of(self):
        c = random_walk(400, seed=11)
        fv = find_fvgs(c)
        self.assertTrue(fv)
        for f in fv[:25]:
            t = f.known_idx + 40
            if t < len(c):
                self.assertEqual(f.status(c, as_of_idx=t), f.status(c[:t + 1]))

    def test_detectors_actually_find_things_in_the_walk(self):
        a = full_analysis(random_walk(700, seed=7), "H1", DEFAULT, MarketClock())
        for key in ("swings", "breaks", "displacements", "fvgs", "order_blocks", "liquidity", "sweeps"):
            self.assertTrue(a[key], key + " found nothing, the no look ahead test would be vacuous")


class TestContextAndParams(unittest.TestCase):
    def up(self, n=200, step=3600):
        pts = [100.0]
        for k in range(30):
            pts += [pts[-1] + 10, pts[-1] + 5]
        return zigzag(pts, step=1.0)[:n]

    def down(self):
        return [Candle(c.ts, 400 - c.open, 400 - c.low, 400 - c.high, 400 - c.close, c.volume, None) for c in self.up()]

    def test_both_up_allows_buy_only(self):
        ctx = build_context({"H4": self.up(), "H1": self.up()})
        self.assertEqual((ctx.htf_direction, ctx.allowed_sides), ("up", ["buy"]))

    def test_both_down_allows_sell_only(self):
        ctx = build_context({"H4": self.down(), "H1": self.down()})
        self.assertEqual((ctx.htf_direction, ctx.allowed_sides), ("down", ["sell"]))

    def test_disagreement_means_no_side(self):
        ctx = build_context({"H4": self.up(), "H1": self.down()})
        self.assertEqual((ctx.htf_direction, ctx.allowed_sides), ("none", []))
        self.assertTrue(any("disagree" in n for n in ctx.notes))

    def test_missing_or_short_higher_timeframe_means_no_side(self):
        ctx = build_context({"H1": self.up()})
        self.assertEqual(ctx.allowed_sides, [])
        self.assertTrue(any("H4" in n for n in ctx.notes))
        ctx = build_context({"H4": self.up()[:20], "H1": self.up()})
        self.assertEqual(ctx.allowed_sides, [])

    def test_real_fixture_smoke(self):
        with open(os.path.join(ROOT, "tests", "fixtures", "yahoo_GC_F_5m.json")) as fh:
            _, c = yahoo.parse_chart(json.load(fh), "M5", now=4e9)
        a = full_analysis(c, "M5", DEFAULT, MarketClock())
        lo, hi = min(x.low for x in c), max(x.high for x in c)
        for f in a["fvgs"]:
            self.assertTrue(lo <= f.low < f.high <= hi)
        for o in a["order_blocks"]:
            self.assertTrue(lo <= o.body_low <= o.body_high <= hi)
            self.assertIn("invalidation", o.describe())
        for s in a["swings"]:
            self.assertTrue(lo <= s.price <= hi)

    def test_params_file_matches_defaults_and_rejects_typos(self):
        self.assertEqual(AnalysisParams.from_file(os.path.join(ROOT, "config", "analysis.json")), DEFAULT)
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.json")
            with open(p, "w") as fh:
                json.dump({"swing_nn": 3}, fh)
            with self.assertRaises(ValueError):
                AnalysisParams.from_file(p)


if __name__ == "__main__":
    unittest.main()
