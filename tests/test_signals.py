"""Offline tests for Phase 7, the parts: settings loader, trade geometry, setups and the score.

Every expected number here was worked out by hand (the arithmetic is in the comments), not copied from the code's
output. The engine as a whole is tested in tests/test_signal_engine.py."""
import dataclasses
import json
import os
import tempfile
import types
import unittest

from xauusd.data.timeframes import Candle
from xauusd.errors import ConfigError
from xauusd.params import AnalysisParams
from xauusd.signals import geometry
from xauusd.signals.config import SignalConfig, WEIGHTS
from xauusd.signals.geometry import geometry_gates, make_geometry, round_down, round_up
from xauusd.signals.scoring import Component, Score, build_score
from xauusd.signals.setups import M1View, Zone, collect_zones, find_trigger, open_targets
from xauusd.structure import Break

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIGNALS_JSON = os.path.join(ROOT, "config", "signals.json")


def raw_settings():
    with open(SIGNALS_JSON) as fh:
        return json.load(fh)


def cfg_from(raw):
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "signals.json")
        with open(path, "w") as fh:
            json.dump(raw, fh)
        return SignalConfig.from_file(path)


def make_cfg(**values):
    """The shipped settings with some values replaced (status and evidence kept)."""
    raw = raw_settings()
    for k, v in values.items():
        raw[k]["value"] = v
    return cfg_from(raw)


CFG = SignalConfig.from_file(SIGNALS_JSON)


class TestConfig(unittest.TestCase):
    def test_shipped_file_loads_and_is_honest_about_its_status(self):
        self.assertEqual(sum(CFG.values()[w] for w in WEIGHTS), 100)
        counts = CFG.status_counts()
        self.assertEqual(set(counts), {"assumed", "stated"})                   # nothing is claimed inferred or verified
        for name in ("setup_tf", "trigger_tf", "min_rr", "usual_total_lots"):
            self.assertEqual(CFG.status(name), "stated", name)                 # only what the user said is stated
        self.assertGreater(counts["assumed"], counts["stated"])
        self.assertEqual((CFG.setup_tf, CFG.trigger_tf, CFG.min_rr), ("M15", "M1", 2.0))
        self.assertEqual(list(CFG.usual_total_lots), [0.06, 0.08])

    def test_fingerprint_changes_with_any_value(self):
        fp = CFG.fingerprint()
        self.assertRegex(fp, r"^[0-9a-f]{12}$")
        self.assertEqual(fp, SignalConfig.from_file(SIGNALS_JSON).fingerprint())
        self.assertNotEqual(fp, make_cfg(min_score=61).fingerprint())
        self.assertNotEqual(fp, make_cfg(bias_tfs=["H1"]).fingerprint())

    def test_unknown_and_missing_names_are_errors(self):
        raw = raw_settings()
        raw["min_rrr"] = {"value": 1, "status": "assumed", "evidence": "typo"}
        with self.assertRaises(ConfigError) as cm:
            cfg_from(raw)
        self.assertIn("min_rrr", str(cm.exception))
        raw = raw_settings()
        del raw["min_rr"]
        with self.assertRaises(ConfigError) as cm:
            cfg_from(raw)
        self.assertIn("min_rr", str(cm.exception))

    def test_status_must_be_a_real_known_status(self):
        for bad in ("unknown", "guess", "", None):
            raw = raw_settings()
            raw["min_rr"]["status"] = bad
            with self.assertRaises(ConfigError, msg=repr(bad)):
                cfg_from(raw)

    def test_field_shape(self):
        raw = raw_settings()
        raw["min_rr"]["extra"] = 1
        with self.assertRaises(ConfigError):
            cfg_from(raw)
        raw = raw_settings()
        raw["min_rr"] = 2.0
        with self.assertRaises(ConfigError):
            cfg_from(raw)
        raw = raw_settings()
        del raw["min_rr"]["status"]
        with self.assertRaises(ConfigError):
            cfg_from(raw)

    def test_values_are_type_and_range_checked(self):
        bad = {
            "min_rr": [True, "2", None, float("nan"), float("inf"), 0.0, 25],
            "bars_m1": [600.5, 50, 9000, True],
            "bias_tfs": [[], ["H5"], ["H4", "H4"], "H4", ["H4", "H1", "M15", "M5"]],
            "setup_tf": ["M7", 15, None],
            "rsi_buy_range": [[70, 40], [50, 50], [40], [40, 70, 80], [-1, 50], [40, 101], "40,70"],
            "vol_ok": [[1.6, 0.7], [0.7, 25]],
            "usual_total_lots": [[], [0], [0.06, "0.08"], [0.01] * 5],
            "entry_tolerance_frac": [-0.1, 1.5],
            "expiry_minutes": [0, 3.5, 500],
        }
        for name, values in bad.items():
            for v in values:
                raw = raw_settings()
                raw[name]["value"] = v
                with self.assertRaises(ConfigError, msg="%s=%r should be refused" % (name, v)):
                    cfg_from(raw)

    def test_weights_must_add_up_to_exactly_100(self):
        raw = raw_settings()
        raw["w_spread"]["value"] = 6
        with self.assertRaises(ConfigError) as cm:
            cfg_from(raw)
        self.assertIn("add up to 101", str(cm.exception))
        raw = raw_settings()
        raw["w_spread"]["value"] = 4.5
        raw["w_volatility"]["value"] = 5.5
        self.assertEqual(sum(cfg_from(raw).values()[w] for w in WEIGHTS), 100)    # a different split of 100 is fine

    def test_cross_field_rules(self):
        cases = [
            ({"vol_zero": [0.8, 2.5]}, "vol_zero"),                 # the zero point is inside the ok band
            ({"vol_zero": [0.4, 1.5]}, "vol_zero"),
            ({"vol_zero": [0.7, 2.5]}, "vol_zero"),                 # touching the ok band is not outside it
            ({"vol_zero": [0.4, 1.6]}, "vol_zero"),
            ({"rr_full": 2.0}, "rr_full"),                          # full marks must need more than the minimum
            ({"assumed_spread": 1.3}, "assumed_spread"),            # the engine could never trade on its own assumption
            ({"trigger_tf": "M15"}, "setup_tf and trigger_tf"),
        ]
        for over, word in cases:
            with self.assertRaises(ConfigError, msg=str(over)) as cm:
                make_cfg(**over)
            self.assertIn(word, str(cm.exception))
        self.assertEqual(make_cfg(assumed_spread=1.2).assumed_spread, 1.2)         # equal is allowed

    def test_unreadable_files(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ConfigError):
                SignalConfig.from_file(os.path.join(d, "missing.json"))
            bad = os.path.join(d, "bad.json")
            with open(bad, "w") as fh:
                fh.write("{not json")
            with self.assertRaises(ConfigError):
                SignalConfig.from_file(bad)

    def test_underscore_keys_are_notes_and_unknown_attributes_fail_loudly(self):
        raw = raw_settings()
        raw["_anything"] = "a note"
        self.assertEqual(cfg_from(raw).fingerprint(), CFG.fingerprint())
        with self.assertRaises(AttributeError):
            CFG.not_a_setting


class TestRounding(unittest.TestCase):
    def test_directions(self):
        self.assertEqual(round_down(3994.009, 0.01), 3994.00)
        self.assertEqual(round_up(3994.001, 0.01), 3994.01)
        self.assertEqual(round_down(-0.004, 0.01), -0.01)
        self.assertEqual(round_up(-0.004, 0.01), 0.0)

    def test_values_already_on_the_grid_do_not_move_despite_float_noise(self):
        for x in (4050.92, 4073.81, 3993.0, 4054.2, 2000.07, 4000.29, 3999.99):
            self.assertEqual(round_down(x, 0.01), x, x)
            self.assertEqual(round_up(x, 0.01), x, x)
        # prices whose division by the tick lands a hair above (4096.02) or below (4000.24) a whole number
        self.assertGreater(4096.02 / 0.01, 409602)
        self.assertLess(4000.24 / 0.01, 400024)
        for x in (4096.02, 4096.06, 4096.27, 4000.24, 4000.49, 4000.74):
            self.assertEqual(round_up(x, 0.01), x, x)
            self.assertEqual(round_down(x, 0.01), x, x)

    def test_other_tick_sizes(self):
        self.assertEqual(round_down(10.37, 0.05), 10.35)
        self.assertEqual(round_up(10.31, 0.05), 10.35)


class TestGeometry(unittest.TestCase):
    """BUY mid 4000, wick low 3994, target level 4020, spread 0.55, ATR 3.0, tick 0.01, defaults of the shipped settings:
         buffer       = 0.15 x 3.0 + 0.55            = 1.00
         stop         = 3994 - 1.00                   = 3993.00
         fill         = 4000 + 0.275                  = 4000.275      (a buy fills at the ask)
         risk         = 4000.275 - 3993.00            = 7.275
         tolerance    = 0.15 x 7.275                  = 1.09125
         worst fill   = 4000 + 1.09125 + 0.275        = 4001.36625
         target       = 4020 - 0.55                   = 4019.45       (a buy takes profit at the bid)
         reward       = 4019.45 - 4000.275            = 19.175        rr = 2.6357
         worst        = risk 8.36625, reward 18.08375, rr 2.1615"""

    def buy(self, **kw):
        a = dict(side="buy", mid=4000.0, stop_ref=3994.0, target_level=4020.0, spread=0.55, atr=3.0, cfg=CFG, tick=0.01)
        a.update(kw)
        return make_geometry(**a)

    def sell(self, **kw):
        a = dict(side="sell", mid=4000.0, stop_ref=4006.0, target_level=3980.0, spread=0.55, atr=3.0, cfg=CFG, tick=0.01)
        a.update(kw)
        return make_geometry(**a)

    def test_buy_table(self):
        g = self.buy()
        self.assertAlmostEqual(g.buffer, 1.0, 9)
        self.assertEqual(g.stop, 3993.0)
        self.assertAlmostEqual(g.risk, 7.275, 9)
        self.assertAlmostEqual(g.risk_worst, 8.36625, 9)
        self.assertEqual(g.target, 4019.45)
        self.assertAlmostEqual(g.reward, 19.175, 9)
        self.assertAlmostEqual(g.reward_worst, 18.08375, 9)
        self.assertAlmostEqual(g.rr, 19.175 / 7.275, 9)
        self.assertAlmostEqual(g.rr_worst, 18.08375 / 8.36625, 9)
        self.assertAlmostEqual(g.zone_low, 4000 - 1.09125, 9)
        self.assertAlmostEqual(g.zone_high, 4000 + 1.09125, 9)
        self.assertEqual(g.problems, [])

    def test_sell_is_the_exact_mirror(self):
        b, s = self.buy(), self.sell()
        self.assertEqual(s.stop, 4007.0)                         # 4006 + 1.00 rounded up
        self.assertEqual(s.target, 3980.55)                      # 3980 + 0.55
        for name in ("risk", "risk_worst", "reward", "reward_worst", "rr", "rr_worst", "buffer"):
            self.assertAlmostEqual(getattr(b, name), getattr(s, name), 9, name)
        self.assertAlmostEqual(s.risk, 7.275, 9)                 # fill 3999.725, stop 4007.00

    def test_rounding_only_ever_makes_the_trade_look_worse(self):
        # stop_ref 3994.003, no spread, no ATR: the buy stop goes DOWN to 3994.00, the sell stop UP to 4006.01
        self.assertEqual(self.buy(stop_ref=3994.003, spread=0.0, atr=0.0).stop, 3994.00)
        self.assertEqual(self.sell(stop_ref=4006.003, spread=0.0, atr=0.0).stop, 4006.01)
        # targets round toward the entry: a buy target 4020.009 becomes 4020.00, a sell target 3979.991 becomes 3980.00
        self.assertEqual(self.buy(target_level=4020.009, spread=0.0).target, 4020.00)
        self.assertEqual(self.sell(target_level=3979.991, spread=0.0).target, 3980.00)

    def test_spread_is_charged_on_both_sides(self):
        wide, zero = self.buy(spread=1.0), self.buy(spread=0.0)
        self.assertGreater(wide.risk, zero.risk)
        self.assertLess(wide.reward, zero.reward)
        self.assertLess(wide.rr, zero.rr)

    def test_problems_are_reported(self):
        wrong_side = self.buy(stop_ref=4010.0)                   # a stop above a buy
        self.assertTrue(wrong_side.problems)
        self.assertIn("wrong side", wrong_side.problems[0])
        self.assertEqual(wrong_side.rr, 0.0)
        not_beyond = self.buy(target_level=4000.5)               # target 3999.95 is below the worst fill
        self.assertTrue(any("not beyond" in p for p in not_beyond.problems))
        self.assertTrue(self.sell(stop_ref=3990.0).problems)
        self.assertTrue(self.sell(target_level=3999.8).problems)

    def test_a_zero_distance_is_a_problem_not_a_pass(self):
        flat = make_geometry("buy", 4000.0, 4000.0, 4040.0, 0.0, 0.0, CFG, 0.01)             # the stop is exactly at the fill
        self.assertEqual(flat.risk, 0.0)
        self.assertTrue(any("wrong side" in p for p in flat.problems))
        zero_cfg = make_cfg(entry_tolerance_frac=0.0)
        none_left = make_geometry("buy", 4000.0, 3992.0, 4000.0, 0.0, 0.0, zero_cfg, 0.01)   # the target is exactly at the worst fill
        self.assertEqual(none_left.reward_worst, 0.0)
        self.assertTrue(any("not beyond" in p for p in none_left.problems))
        flat_sell = make_geometry("sell", 4000.0, 4000.0, 3960.0, 0.0, 0.0, CFG, 0.01)
        self.assertTrue(flat_sell.problems)

    def test_reward_to_risk_equal_to_the_minimum_passes(self):
        cfg = make_cfg(entry_tolerance_frac=0.0, min_rr=5.0, rr_full=6.0)
        g = make_geometry("buy", 4000.0, 3992.0, 4040.0, 0.0, 0.0, cfg, 0.01)               # reward 40, risk 8, exactly 5
        self.assertEqual(g.rr_worst, 5.0)
        self.assertTrue(self.gates(g, atr=16.0, cfg=cfg)["reward to risk"][0])
        self.assertFalse(self.gates(g, atr=16.0, cfg=make_cfg(entry_tolerance_frac=0.0, min_rr=5.01, rr_full=6.0))["reward to risk"][0])

    def gates(self, g, atr=3.0, cfg=CFG):
        return {n: (ok, d) for n, ok, d in geometry_gates(g, atr, cfg)}

    def test_all_gates_pass_for_the_table_case(self):
        out = self.gates(self.buy())
        self.assertEqual(list(out), ["geometry sane", "stop not too tight", "stop not too wide", "spread small against the stop", "reward to risk"])
        self.assertTrue(all(ok for ok, _ in out.values()), out)

    def exact(self, **kw):
        """No spread, no ATR buffer, a power of two stop distance: 8.0 points exactly, so equality tests are not float noise."""
        a = dict(side="buy", mid=4000.0, stop_ref=3992.0, target_level=4040.0, spread=0.0, atr=0.0, cfg=CFG, tick=0.01)
        a.update(kw)
        return make_geometry(**a)

    def test_stop_not_too_tight_boundary(self):
        g = self.exact()
        self.assertEqual(g.risk, 8.0)
        self.assertTrue(self.gates(g, atr=16.0)["stop not too tight"][0])       # 0.5 x 16 = 8: equal passes
        self.assertFalse(self.gates(g, atr=16.02)["stop not too tight"][0])
        self.assertTrue(self.gates(self.buy(), atr=14.5)["stop not too tight"][0])
        self.assertFalse(self.gates(self.buy(), atr=14.6)["stop not too tight"][0])      # 7.275 against 7.3

    def test_stop_not_too_wide_boundary(self):
        g = self.exact()
        cfg = make_cfg(max_stop_atr=2.0)
        self.assertTrue(self.gates(g, atr=4.0, cfg=cfg)["stop not too wide"][0])        # 2 x 4 = 8: equal passes
        self.assertFalse(self.gates(g, atr=3.99, cfg=cfg)["stop not too wide"][0])
        self.assertTrue(self.gates(self.buy(), atr=2.43)["stop not too wide"][0])        # 3 x 2.43 = 7.29 against 7.275
        self.assertFalse(self.gates(self.buy(), atr=2.42)["stop not too wide"][0])

    def test_spread_share_boundary(self):
        g = self.buy()                                           # 0.55 / 7.275 = 7.560 percent
        self.assertTrue(self.gates(g, cfg=make_cfg(max_spread_frac=0.0757))["spread small against the stop"][0])
        self.assertFalse(self.gates(g, cfg=make_cfg(max_spread_frac=0.0756))["spread small against the stop"][0])
        e = self.exact()                                         # risk 8.0 exactly: a spread of 0.8 is exactly the 10 percent limit
        at_limit = dataclasses.replace(e, spread=0.8)
        self.assertTrue(self.gates(at_limit)["spread small against the stop"][0])
        self.assertFalse(self.gates(dataclasses.replace(e, spread=0.81))["spread small against the stop"][0])
        self.assertIn("7.6%", self.gates(g)["spread small against the stop"][1])

    def test_reward_to_risk_boundary_uses_the_worst_edge(self):
        g = self.buy()                                           # rr 2.636 at the feed price, 2.1615 at the worst edge
        self.assertTrue(self.gates(g, cfg=make_cfg(min_rr=2.16))["reward to risk"][0])
        self.assertFalse(self.gates(g, cfg=make_cfg(min_rr=2.17))["reward to risk"][0])      # would pass at the feed price (2.64)
        self.assertIn("2.16 at the worst edge", self.gates(g)["reward to risk"][1])

    def test_a_trade_with_problems_fails_every_size_gate_that_depends_on_it(self):
        out = self.gates(self.buy(stop_ref=4010.0))
        self.assertFalse(out["geometry sane"][0])
        self.assertFalse(out["stop not too tight"][0])
        self.assertFalse(out["stop not too wide"][0])
        self.assertFalse(out["reward to risk"][0])
        self.assertFalse(out["spread small against the stop"][0])           # infinite share


def candle_run(n, price=105.0, start=1_800_000_000, step=60):
    return [Candle(start + i * step, price, price + 0.5, price - 0.5, price, 100.0, None) for i in range(n)]


def with_bar(candles, idx, **kw):
    c = candles[idx]
    d = c._asdict()
    d.update(kw)
    candles[idx] = Candle(**d)
    return candles


def brk(direction, known_idx, kind="BOS", level=106.0):
    return Break(kind, direction, level, known_idx - 5, 0, known_idx, 0, direction, "M1")


def view(c, breaks=(), up=(), down=()):
    return M1View(c, list(breaks), {"up": set(up), "down": set(down)})


def zone(side="buy", low=100.0, high=101.0, kind="OB", age=0, known=0, stop_ref=None, **info):
    return Zone(kind, side, low, high, (low - 1.0 if side == "buy" else high + 1.0) if stop_ref is None else stop_ref, known, age, "d", info)


class TestFindTrigger(unittest.TestCase):
    N = 60

    def candles(self):
        return candle_run(self.N)

    def touch(self, c, idx, low=100.5):
        return with_bar(c, idx, low=low)

    def test_idle_when_price_never_came_back(self):
        c = self.candles()
        t, state, why = find_trigger(zone(), view(c), CFG)
        self.assertEqual((t, state), (None, "idle"))
        self.assertIn("30 minutes", why)
        self.assertEqual(find_trigger(zone(), view([]), CFG)[1], "idle")

    def test_touch_counts_when_the_low_equals_the_zone_top_but_not_a_cent_above(self):
        c = self.touch(self.candles(), 58, low=101.0)
        self.assertEqual(find_trigger(zone(), view(c), CFG)[1], "waiting")
        c = self.touch(self.candles(), 58, low=101.01)
        self.assertEqual(find_trigger(zone(), view(c), CFG)[1], "idle")

    def test_retest_window_edge(self):
        w = CFG.retest_window_bars
        last = self.N - 1
        c = self.touch(self.candles(), last - w + 1)             # the oldest bar still inside the window
        self.assertEqual(find_trigger(zone(), view(c), CFG)[1], "waiting")
        c = self.touch(self.candles(), last - w)                 # one bar older
        self.assertEqual(find_trigger(zone(), view(c), CFG)[1], "idle")

    def test_a_touch_before_the_zone_existed_does_not_count(self):
        c = self.touch(self.candles(), 40)
        known_after = c[40].ts + 60                              # the zone's bar closed after that touch
        self.assertEqual(find_trigger(zone(known=known_after), view(c), CFG)[1], "idle")
        self.assertEqual(find_trigger(zone(known=c[40].ts), view(c), CFG)[1], "waiting")     # the same bar counts

    def test_waiting_without_a_break_and_with_a_break_the_wrong_way(self):
        c = self.touch(self.candles(), 57)
        t, state, why = find_trigger(zone(), view(c), CFG)
        self.assertEqual((t, state), (None, "waiting"))
        self.assertIn("no M1 break back up yet", why)
        self.assertEqual(find_trigger(zone(), view(c, [brk("down", 58)]), CFG)[1], "waiting")

    def test_break_must_come_at_or_after_the_last_touch(self):
        c = self.touch(self.candles(), 57)
        self.assertEqual(find_trigger(zone(), view(c, [brk("up", 56)]), CFG)[1], "waiting")
        t, state, _ = find_trigger(zone(), view(c, [brk("up", 57)]), CFG)
        self.assertEqual(state, "triggered")
        self.assertEqual((t.first_touch_idx, t.last_touch_idx, t.last_idx), (57, 57, 59))
        self.assertEqual(find_trigger(zone(), view(c, [brk("up", 59)]), CFG)[1], "triggered")

    def test_a_later_touch_makes_an_earlier_break_stale(self):
        c = self.touch(self.touch(self.candles(), 50), 58)
        self.assertEqual(find_trigger(zone(), view(c, [brk("up", 57)]), CFG)[1], "waiting")   # broke up, then price fell back in again

    def test_break_age_boundary(self):
        a = CFG.trigger_max_age_bars                             # 3 bars: ages 0, 1 and 2 are fresh
        last = self.N - 1
        c = self.touch(self.candles(), 50)
        t, state, _ = find_trigger(zone(), view(c, [brk("up", last - (a - 1))]), CFG)
        self.assertEqual(state, "triggered")
        t, state, why = find_trigger(zone(), view(c, [brk("up", last - a)]), CFG)
        self.assertEqual((t, state), (None, "waiting"))
        self.assertIn("is %d bars old, the limit is %d" % (a, a - 1), why)

    def test_newest_fresh_break_is_the_trigger(self):
        c = self.touch(self.candles(), 50)
        t, _, _ = find_trigger(zone(), view(c, [brk("up", 57, "CHOCH"), brk("up", 58, "BOS")]), CFG)
        self.assertEqual((t.brk.known_idx, t.brk.kind), (58, "BOS"))

    def test_pullback_extreme_runs_from_the_first_touch_to_now(self):
        c = self.candles()
        with_bar(c, 20, low=90.0)                                # far outside the window: must not count
        with_bar(c, 50, low=100.5)                               # first touch
        with_bar(c, 52, low=99.2)                                # the deepest point
        with_bar(c, 57, low=100.7)
        t, _, _ = find_trigger(zone(), view(c, [brk("up", 57)]), CFG)
        self.assertEqual((t.first_touch_idx, t.last_touch_idx), (50, 57))
        self.assertEqual(t.extreme, 99.2)

    def test_a_low_before_the_zone_existed_is_not_part_of_the_pullback(self):
        c = self.candles()
        with_bar(c, 40, low=90.0)                                # inside the 30 bar window, but before the zone's bar had closed
        with_bar(c, 50, low=100.5)
        known = c[45].ts
        t, state, _ = find_trigger(zone(known=known), view(c, [brk("up", 57)]), CFG)
        self.assertEqual(state, "triggered")
        self.assertEqual((t.first_touch_idx, t.extreme), (50, 100.5))

    def test_displacement_flag_is_taken_from_the_breaking_bar_in_the_right_direction(self):
        c = self.touch(self.candles(), 57)
        self.assertTrue(find_trigger(zone(), view(c, [brk("up", 58)], up=[58]), CFG)[0].displacement)
        self.assertFalse(find_trigger(zone(), view(c, [brk("up", 58)], up=[57]), CFG)[0].displacement)
        self.assertFalse(find_trigger(zone(), view(c, [brk("up", 58)], down=[58]), CFG)[0].displacement)

    def test_sell_mirror(self):
        z = zone("sell", low=110.0, high=111.0)                  # price is at 105, a sell zone sits above it
        c = self.candles()
        self.assertEqual(find_trigger(z, view(c), CFG)[1], "idle")
        with_bar(c, 57, high=110.0)                              # a high equal to the zone bottom touches it
        self.assertEqual(find_trigger(z, view(c), CFG)[1], "waiting")
        self.assertEqual(find_trigger(z, view(c, [brk("up", 58)]), CFG)[1], "waiting")        # an up break is the wrong way for a sell
        with_bar(c, 55, high=112.4)
        t, state, _ = find_trigger(z, view(c, [brk("down", 58)], down=[58]), CFG)
        self.assertEqual(state, "triggered")
        self.assertEqual(t.extreme, 112.4)                       # the highest high of the pullback
        self.assertTrue(t.displacement)
        c2 = with_bar(self.candles(), 57, high=109.99)
        self.assertEqual(find_trigger(z, view(c2), CFG)[1], "idle")


def ob(direction="bull", known_idx=150, body=(100.0, 101.0), wick=(99.0, 102.0), kind="BOS", invalidated=None, fill=0.0):
    return types.SimpleNamespace(direction=direction, known_idx=known_idx, body_low=body[0], body_high=body[1], wick_low=wick[0], wick_high=wick[1],
                                 ts_known=1_800_000_000 + known_idx * 900, break_kind=kind,
                                 status=lambda candles, i=invalidated, f=fill: {"invalidated_idx": i, "fill_fraction": f})


def fvg(direction="bull", known_idx=150, low=100.0, high=102.0, invalidated=None, fill=0.0):
    return types.SimpleNamespace(direction=direction, known_idx=known_idx, low=low, high=high, size=high - low, ts_known=1_800_000_000 + known_idx * 900,
                                 status=lambda candles, i=invalidated, f=fill: {"invalidated_idx": i, "fill_fraction": f})


def sweep(side="sell_side", known_idx=190, extreme=98.0, level=100.0, level_kind="PDL"):
    return types.SimpleNamespace(side=side, known_idx=known_idx, extreme=extreme, level=level, level_kind=level_kind, ts_known=1_800_000_000 + known_idx * 900)


def zone_view(obs=(), fvgs=(), sweeps=()):
    return {"order_blocks": list(obs), "fvgs": list(fvgs), "sweeps": list(sweeps)}


class TestCollectZones(unittest.TestCase):
    CANDLES = candle_run(200, step=900)                          # last index 199

    def zones(self, v, sides=("buy", "sell"), cfg=CFG):
        return collect_zones(v, self.CANDLES, sides, cfg)

    def test_order_block_fields(self):
        (z,) = self.zones(zone_view(obs=[ob()]))
        self.assertEqual((z.kind, z.side, z.low, z.high, z.stop_ref), ("OB", "buy", 100.0, 101.0, 99.0))
        self.assertEqual(z.age_bars, 49)                         # 199 - 150
        self.assertEqual(z.known_close_ts, 1_800_000_000 + 150 * 900 + 900)       # known when the bar CLOSED, not when it opened
        (z,) = self.zones(zone_view(obs=[ob("bear")]))
        self.assertEqual((z.side, z.stop_ref), ("sell", 102.0))

    def test_fvg_and_sweep_fields(self):
        (z,) = self.zones(zone_view(fvgs=[fvg()]))
        self.assertEqual((z.kind, z.side, z.low, z.high, z.stop_ref), ("FVG", "buy", 100.0, 102.0, 100.0))
        self.assertEqual(z.known_close_ts, 1_800_000_000 + 150 * 900 + 900)
        (z,) = self.zones(zone_view(fvgs=[fvg("bear")]))
        self.assertEqual((z.side, z.stop_ref), ("sell", 102.0))
        (z,) = self.zones(zone_view(sweeps=[sweep()]))
        self.assertEqual((z.kind, z.side, z.low, z.high, z.stop_ref), ("SWEEP", "buy", 98.0, 100.0, 98.0))
        self.assertEqual(z.known_close_ts, 1_800_000_000 + 190 * 900 + 900)    # sell side liquidity taken: bullish
        (z,) = self.zones(zone_view(sweeps=[sweep("buy_side", extreme=110.0, level=108.0)]))
        self.assertEqual((z.side, z.low, z.high, z.stop_ref), ("sell", 108.0, 110.0, 110.0))

    def test_only_the_allowed_sides(self):
        v = zone_view(obs=[ob(), ob("bear")], fvgs=[fvg(), fvg("bear")], sweeps=[sweep(), sweep("buy_side")])
        self.assertEqual({z.side for z in self.zones(v, ("buy",))}, {"buy"})
        self.assertEqual(len(self.zones(v, ("buy",))), 3)
        self.assertEqual(self.zones(v, ()), [])

    def test_age_limits_are_inclusive(self):
        m = CFG.zone_max_age_bars                                # 96
        self.assertEqual(len(self.zones(zone_view(obs=[ob(known_idx=199 - m)]))), 1)
        self.assertEqual(len(self.zones(zone_view(obs=[ob(known_idx=199 - m - 1)]))), 0)
        self.assertEqual(len(self.zones(zone_view(fvgs=[fvg(known_idx=199 - m)]))), 1)
        self.assertEqual(len(self.zones(zone_view(fvgs=[fvg(known_idx=199 - m - 1)]))), 0)
        s = CFG.sweep_max_age_bars                               # 16
        self.assertEqual(len(self.zones(zone_view(sweeps=[sweep(known_idx=199 - s)]))), 1)
        self.assertEqual(len(self.zones(zone_view(sweeps=[sweep(known_idx=199 - s - 1)]))), 0)

    def test_invalidated_blocks_and_gaps_are_dropped(self):
        self.assertEqual(self.zones(zone_view(obs=[ob(invalidated=170)])), [])
        self.assertEqual(self.zones(zone_view(fvgs=[fvg(invalidated=0)])), [])               # index 0 is still an invalidation

    def test_a_sweep_dies_when_a_later_close_goes_beyond_its_extreme(self):
        c = candle_run(200, price=105.0, step=900)
        v = zone_view(sweeps=[sweep(known_idx=190, extreme=98.0)])
        self.assertEqual(len(collect_zones(v, c, ("buy",), CFG)), 1)
        c2 = candle_run(200, price=105.0, step=900)
        with_bar(c2, 195, close=97.99)                           # closes below the extreme: the reclaim failed
        self.assertEqual(collect_zones(v, c2, ("buy",), CFG), [])
        c3 = candle_run(200, price=105.0, step=900)
        with_bar(c3, 195, close=98.0)                            # a close exactly at it is not beyond
        self.assertEqual(len(collect_zones(v, c3, ("buy",), CFG)), 1)
        c4 = candle_run(200, price=105.0, step=900)
        with_bar(c4, 190, close=50.0)                            # the sweep bar itself is not "later"
        self.assertEqual(len(collect_zones(v, c4, ("buy",), CFG)), 1)
        vs = zone_view(sweeps=[sweep("buy_side", known_idx=190, extreme=112.0, level=110.0)])
        c5 = candle_run(200, price=105.0, step=900)
        with_bar(c5, 196, close=112.01)
        self.assertEqual(collect_zones(vs, c5, ("sell",), CFG), [])
        self.assertEqual(len(collect_zones(vs, c, ("sell",), CFG)), 1)

    def test_newest_first_and_stable_order(self):
        v = zone_view(obs=[ob(known_idx=120), ob(known_idx=180)], fvgs=[fvg(known_idx=150)], sweeps=[sweep(known_idx=195)])
        self.assertEqual([(z.kind, z.age_bars) for z in self.zones(v)], [("SWEEP", 4), ("OB", 19), ("FVG", 49), ("OB", 79)])


def li(side, level, known_idx, kind="PDH"):
    return types.SimpleNamespace(side=side, level=level, known_idx=known_idx, kind=kind, detail="detail")


def sw(kind, price, idx):
    return types.SimpleNamespace(kind=kind, price=price, idx=idx)


class TestOpenTargets(unittest.TestCase):
    def bars(self, highs=None, lows=None, n=30):
        c = candle_run(n)
        for i, h in (highs or {}).items():
            with_bar(c, i, high=h)
        for i, l in (lows or {}).items():
            with_bar(c, i, low=l)
        return c

    def run_targets(self, side, ref, levels=(), swings=(), c=None, tfs=("M15",)):
        c = c or self.bars()
        v = {"M15": {"liquidity": list(levels), "swings": list(swings)}}
        return open_targets(side, ref, v, {"M15": c}, tfs)

    def test_a_level_nothing_has_traded_through_is_a_target(self):
        out = self.run_targets("buy", 100.0, levels=[li("buy_side", 110.0, 5)], c=self.bars(highs={20: 109.9}))
        self.assertEqual([(t.level, t.kind, t.tf) for t in out], [(110.0, "PDH", "M15")])

    def test_a_level_a_later_bar_traded_through_is_used_up(self):
        self.assertEqual(self.run_targets("buy", 100.0, levels=[li("buy_side", 110.0, 5)], c=self.bars(highs={20: 110.1})), [])

    def test_touching_the_level_exactly_is_not_trading_through(self):
        self.assertEqual(len(self.run_targets("buy", 100.0, levels=[li("buy_side", 110.0, 5)], c=self.bars(highs={20: 110.0}))), 1)

    def test_a_bar_before_the_level_was_known_does_not_use_it_up(self):
        self.assertEqual(len(self.run_targets("buy", 100.0, levels=[li("buy_side", 110.0, 5)], c=self.bars(highs={4: 120.0}))), 1)
        self.assertEqual(self.run_targets("buy", 100.0, levels=[li("buy_side", 110.0, 5)], c=self.bars(highs={6: 120.0})), [])

    def test_level_must_be_strictly_beyond_the_reference_price(self):
        self.assertEqual(self.run_targets("buy", 110.0, levels=[li("buy_side", 110.0, 5)]), [])
        self.assertEqual(len(self.run_targets("buy", 109.99, levels=[li("buy_side", 110.0, 5)])), 1)
        self.assertEqual(self.run_targets("sell", 100.0, levels=[li("sell_side", 100.0, 5)]), [])

    def test_wrong_side_liquidity_is_ignored(self):
        self.assertEqual(self.run_targets("buy", 100.0, levels=[li("sell_side", 110.0, 5)]), [])
        self.assertEqual(self.run_targets("sell", 100.0, levels=[li("buy_side", 90.0, 5)]), [])

    def test_swings_count_when_not_exceeded_since(self):
        out = self.run_targets("buy", 100.0, swings=[sw("high", 108.0, 10), sw("low", 120.0, 10)])
        self.assertEqual([(t.level, t.kind) for t in out], [(108.0, "swing_high")])
        used = self.run_targets("buy", 100.0, swings=[sw("high", 108.0, 10)], c=self.bars(highs={25: 108.5}))
        self.assertEqual(used, [])

    def test_nearest_first_across_timeframes(self):
        v = {"M15": {"liquidity": [li("buy_side", 120.0, 5)], "swings": [sw("high", 112.0, 8)]},
             "H1": {"liquidity": [li("buy_side", 106.0, 3, "SESSION_HIGH")], "swings": []}}
        c = {"M15": self.bars(), "H1": self.bars()}
        out = open_targets("buy", 100.0, v, c, ["M15", "H1"])
        self.assertEqual([t.level for t in out], [106.0, 112.0, 120.0])
        self.assertEqual(out[0].tf, "H1")

    def test_sell_mirror_and_missing_timeframes(self):
        out = self.run_targets("sell", 100.0, levels=[li("sell_side", 92.0, 5, "PDL")], swings=[sw("low", 95.0, 10)], c=self.bars(lows={20: 95.5}))
        self.assertEqual([(t.level, t.kind) for t in out], [(95.0, "swing_low"), (92.0, "PDL")])        # nearest first
        traded = self.run_targets("sell", 100.0, swings=[sw("low", 95.0, 10)], c=self.bars(lows={20: 94.9}))
        self.assertEqual(traded, [])
        used = self.run_targets("sell", 100.0, levels=[li("sell_side", 92.0, 5)], c=self.bars(lows={20: 91.9}))
        self.assertEqual(used, [])
        self.assertEqual(open_targets("buy", 100.0, {}, {"M15": self.bars()}, ["M15", "H4"]), [])
        self.assertEqual(open_targets("buy", 100.0, {"M15": {"liquidity": [li("buy_side", 110.0, 1)], "swings": []}}, {"M15": []}, ["M15"]), [])


def v15(trend="up", pd=None, sweeps=(), ema20=2.0, ema50=1.0, rsi=55.0):
    return {"trend": trend, "premium_discount": pd, "sweeps": list(sweeps), "ema20": ema20, "ema50": ema50, "rsi": rsi}


DISCOUNT = {"zone": "discount", "position": 0.3}
PREMIUM = {"zone": "premium", "position": 0.8}
TRIG = types.SimpleNamespace(brk=types.SimpleNamespace(kind="CHOCH"), displacement=False)
N_BARS = {"M15": 200, "H1": 100, "H4": 100, "D1": 30}


def score_of(side="buy", z=None, trig=TRIG, spread=0.3, risk=10.0, rr_worst=3.0, views=None, all_zones=(), macd="default", vol=1.0, nxt=None,
             usd="none", measured=True, cfg=CFG):
    macd = (1.0 if side == "buy" else -1.0) if macd == "default" else macd
    z = z or zone(side=side, kind="OB", age=0, break_kind="CHOCH")
    geo = types.SimpleNamespace(spread=spread, risk=risk, rr_worst=rr_worst)
    views = views or {"M15": v15("up" if side == "buy" else "down", DISCOUNT if side == "buy" else PREMIUM,
                                 ema20=2.0 if side == "buy" else 1.0, ema50=1.0 if side == "buy" else 2.0, rsi=55.0),
                      "H1": v15("up" if side == "buy" else "down", DISCOUNT if side == "buy" else PREMIUM),
                      "D1": v15("up" if side == "buy" else "down")}
    return build_score(side, z, trig, geo, views, list(all_zones), macd, vol, nxt, usd, measured, N_BARS, cfg)


def comp(score, name):
    return next(c for c in score.components if c.name == name)


class TestScoring(unittest.TestCase):
    def test_a_perfect_buy_scores_100_and_every_component_is_listed_once(self):
        s = score_of()
        self.assertEqual([c.name for c in s.components], ["structure", "htf_alignment", "liquidity", "zone_quality", "momentum", "entry_confirmation",
                                                          "fundamentals", "volatility", "spread", "reward_risk"])
        for c in s.components:
            self.assertTrue(0.0 <= c.raw <= 1.0, c.name)
        # liquidity earns 0.3 of 10 with no sweep (7 points short) and entry confirmation 0.7 of 10 without a displacement bar (3 short)
        self.assertAlmostEqual(s.total, 100 - 7 - 3, 9)
        self.assertEqual(round(sum(c.weight for c in s.components)), 100)

    def test_a_perfect_sell_scores_exactly_like_a_perfect_buy(self):
        self.assertAlmostEqual(score_of("sell").total, score_of("buy").total, 9)

    def test_structure(self):
        def raw(trend, pd, side="buy"):
            views = {"M15": v15(trend), "H1": v15("up", pd)}
            return comp(score_of(side, views=views), "structure").raw
        self.assertAlmostEqual(raw("up", DISCOUNT), 1.0)                          # 0.6 x 1 + 0.4 x 1
        self.assertAlmostEqual(raw("none", DISCOUNT), 0.7)                        # 0.6 x 0.5 + 0.4
        self.assertAlmostEqual(raw("down", PREMIUM), 0.15)                        # 0.6 x 0.25 + 0
        self.assertAlmostEqual(raw("up", None), 0.8)                              # no dealing range: 0.4 x 0.5
        self.assertAlmostEqual(raw("up", {"zone": "equilibrium", "position": 0.5}), 0.8)
        self.assertAlmostEqual(raw("up", PREMIUM), 0.6)                           # buying in premium earns nothing for position
        self.assertAlmostEqual(raw("down", PREMIUM, "sell"), 1.0)
        self.assertAlmostEqual(raw("down", DISCOUNT, "sell"), 0.6)
        self.assertIn("against it", comp(score_of(views={"M15": v15("up"), "H1": v15("up", PREMIUM)}), "structure").why)

    def test_htf_alignment(self):
        def raw(d1, side="buy"):
            views = {"M15": v15(), "H1": v15("up", DISCOUNT)}
            if d1 is not None:
                views["D1"] = v15(d1)
            return comp(score_of(side, views=views), "htf_alignment")
        self.assertAlmostEqual(raw(None).raw, 0.7)
        self.assertIn("not available", raw(None).why)
        self.assertAlmostEqual(raw("up").raw, 1.0)
        self.assertAlmostEqual(raw("down").raw, 0.4)
        self.assertIn("against", raw("down").why)
        self.assertAlmostEqual(raw("none").raw, 0.7)
        self.assertAlmostEqual(raw("down", "sell").raw, 1.0)

    def test_liquidity(self):
        def raw(views_sweeps=(), h1_sweeps=(), z=None):
            views = {"M15": v15(sweeps=views_sweeps), "H1": v15("up", DISCOUNT, sweeps=h1_sweeps)}
            return comp(score_of(views=views, z=z), "liquidity").raw
        self.assertAlmostEqual(raw(), 0.3)
        self.assertAlmostEqual(raw(z=zone(kind="SWEEP")), 1.0)
        last = N_BARS["M15"] - 1
        s = CFG.sweep_max_age_bars
        wanted = types.SimpleNamespace(side="sell_side", known_idx=last - s)
        stale = types.SimpleNamespace(side="sell_side", known_idx=last - s - 1)
        wrong = types.SimpleNamespace(side="buy_side", known_idx=last)
        self.assertAlmostEqual(raw([wanted]), 1.0)
        self.assertAlmostEqual(raw([stale]), 0.3)
        self.assertAlmostEqual(raw([wrong]), 0.3)                                 # the other side's liquidity does not help a buy
        lh = N_BARS["H1"] - 1
        h = max(1, s // 4)
        self.assertAlmostEqual(raw(h1_sweeps=[types.SimpleNamespace(side="sell_side", known_idx=lh - h)]), 0.8)
        self.assertAlmostEqual(raw(h1_sweeps=[types.SimpleNamespace(side="sell_side", known_idx=lh - h - 1)]), 0.3)

    def test_zone_quality(self):
        def raw(z, others=()):
            return comp(score_of(z=z, all_zones=others), "zone_quality").raw
        self.assertAlmostEqual(raw(zone(kind="OB", break_kind="CHOCH")), 1.0)
        self.assertAlmostEqual(raw(zone(kind="OB", break_kind="BOS")), 0.8)
        self.assertAlmostEqual(raw(zone(kind="OB", break_kind="CHOCH", age=48)), 0.75)        # half of 96 bars old: x (1 - 0.5 x 0.5)
        self.assertAlmostEqual(raw(zone(kind="OB", break_kind="CHOCH", age=96)), 0.5)
        self.assertAlmostEqual(raw(zone(kind="FVG", fill_fraction=0.0)), 1.0)
        self.assertAlmostEqual(raw(zone(kind="FVG", fill_fraction=1.0)), 0.6)
        self.assertAlmostEqual(raw(zone(kind="FVG", fill_fraction=0.5)), 0.8)
        self.assertAlmostEqual(raw(zone(kind="SWEEP", age=16)), 0.4)                          # 0.8 x (1 - 0.5 x 16/16)
        z = zone(kind="OB", break_kind="BOS")
        overlap = zone(kind="FVG", low=100.5, high=103.0)
        self.assertAlmostEqual(raw(z, [overlap]), 1.0)                                        # (0.8 + 0.2)
        self.assertAlmostEqual(raw(zone(kind="OB", break_kind="BOS"), [zone(kind="FVG", low=101.0, high=103.0)]), 1.0)     # touching edges overlap
        self.assertAlmostEqual(raw(z, [zone(kind="FVG", low=101.01, high=103.0)]), 0.8)       # a cent apart does not
        self.assertAlmostEqual(raw(z, [zone(kind="OB", low=100.5, high=103.0)]), 0.8)         # the same kind does not count
        self.assertAlmostEqual(raw(z, [zone("sell", kind="FVG", low=100.5, high=103.0)]), 0.8)    # the other side does not count
        self.assertAlmostEqual(raw(zone(kind="OB", break_kind="CHOCH"), [overlap]), 1.0)      # clamped, never above 1

    def test_momentum(self):
        def raw(side="buy", ema20=2.0, ema50=1.0, rsi=55.0, macd=1.0):
            views = {"M15": v15("up" if side == "buy" else "down", DISCOUNT, ema20=ema20, ema50=ema50, rsi=rsi), "H1": v15("up", DISCOUNT)}
            return comp(score_of(side, views=views, macd=macd), "momentum")
        self.assertAlmostEqual(raw().raw, 1.0)
        self.assertAlmostEqual(raw(ema20=1.0).raw, 0.6)                           # equal EMAs earn nothing
        self.assertAlmostEqual(raw(ema20=0.5).raw, 0.6)
        self.assertAlmostEqual(raw(rsi=40).raw, 1.0)                              # band edges are inside
        self.assertAlmostEqual(raw(rsi=70).raw, 1.0)
        self.assertAlmostEqual(raw(rsi=39.99).raw, 0.7)
        self.assertAlmostEqual(raw(rsi=70.01).raw, 0.7)
        self.assertAlmostEqual(raw(rsi=None).raw, 0.7)
        self.assertAlmostEqual(raw(macd=0.0).raw, 0.7)
        self.assertAlmostEqual(raw(macd=-0.1).raw, 0.7)
        self.assertAlmostEqual(raw(macd=None).raw, 0.7)
        self.assertAlmostEqual(raw(ema20=0.5, rsi=10, macd=-1).raw, 0.0)
        self.assertEqual(raw(ema20=0.5, rsi=10, macd=-1).why, "no momentum point earned")
        self.assertAlmostEqual(raw("sell", ema20=1.0, ema50=2.0, rsi=30, macd=-0.5).raw, 1.0)
        self.assertAlmostEqual(raw("sell", ema20=1.0, ema50=2.0, rsi=60.01, macd=-0.5).raw, 0.7)
        self.assertAlmostEqual(raw("sell", ema20=2.0, ema50=1.0, rsi=45, macd=0.5).raw, 0.3)
        self.assertAlmostEqual(raw("sell", ema20=1.0, ema50=1.0, rsi=45, macd=-0.5).raw, 0.6)     # equal EMAs earn nothing for a sell either
        self.assertAlmostEqual(raw("sell", ema20=1.0, ema50=2.0, rsi=45, macd=0.0).raw, 0.7)      # a flat histogram earns nothing for a sell either

    def test_entry_confirmation(self):
        def raw(kind, disp):
            t = types.SimpleNamespace(brk=types.SimpleNamespace(kind=kind), displacement=disp)
            return comp(score_of(trig=t), "entry_confirmation").raw
        self.assertAlmostEqual(raw("CHOCH", False), 0.7)
        self.assertAlmostEqual(raw("CHOCH", True), 1.0)                           # 1.0 after the clamp
        self.assertAlmostEqual(raw("BOS", False), 0.5)
        self.assertAlmostEqual(raw("BOS", True), 0.8)

    def test_fundamentals(self):
        def raw(nxt=None, usd="none"):
            return comp(score_of(nxt=nxt, usd=usd), "fundamentals").raw
        self.assertAlmostEqual(raw(), 1.0)                                        # 0.4 x 1 + 0.6 x 1
        self.assertAlmostEqual(raw(usd="unknown"), 0.7)
        self.assertAlmostEqual(raw(usd="partial"), 0.4 + 0.6 * 0.6)
        self.assertAlmostEqual(raw(usd="mixed"), 0.4 + 0.6 * 0.4)
        self.assertAlmostEqual(raw(usd="strong"), 0.4)
        self.assertAlmostEqual(raw(usd="something new"), 0.7)                      # an unrecognised label is treated as unknown
        self.assertAlmostEqual(raw(nxt=120.0), 0.4 * 0.5 + 0.6)                   # horizon 240 min: halfway
        self.assertAlmostEqual(raw(nxt=CFG.quiet_horizon_min), 1.0)
        self.assertAlmostEqual(raw(nxt=10_000), 1.0)
        self.assertAlmostEqual(raw(nxt=0.0), 0.6)
        self.assertAlmostEqual(raw(nxt=-5.0), 0.6)

    def test_volatility(self):
        def raw(ratio):
            return comp(score_of(vol=ratio), "volatility").raw
        for r in (0.7, 1.0, 1.6):
            self.assertAlmostEqual(raw(r), 1.0, msg=r)
        self.assertAlmostEqual(raw(0.55), 0.5)                                    # halfway between 0.4 (zero) and 0.7 (full)
        self.assertAlmostEqual(raw(0.4), 0.0)
        self.assertAlmostEqual(raw(0.1), 0.0)
        self.assertAlmostEqual(raw(2.05), 0.5)                                    # halfway between 1.6 and 2.5
        self.assertAlmostEqual(raw(2.5), 0.0)
        self.assertAlmostEqual(raw(9.0), 0.0)
        self.assertAlmostEqual(raw(None), 0.5)

    def test_spread(self):
        def raw(spread, risk=10.0, measured=True):
            return comp(score_of(spread=spread, risk=risk, measured=measured), "spread")
        self.assertAlmostEqual(raw(0.30).raw, 1.0)                                # 3 percent of the stop: full
        self.assertAlmostEqual(raw(0.10).raw, 1.0)                                # even smaller is capped at full
        self.assertAlmostEqual(raw(0.65).raw, 0.5)                                # 6.5 percent: halfway
        self.assertAlmostEqual(raw(1.00).raw, 0.0)                                # 10 percent: nothing
        self.assertAlmostEqual(raw(2.00).raw, 0.0)
        self.assertAlmostEqual(raw(0.30, measured=False).raw, 0.5)                # an assumed spread is capped at half
        self.assertIn("ASSUMED", raw(0.30, measured=False).why)
        self.assertAlmostEqual(raw(1.00, measured=False).raw, 0.0)
        self.assertAlmostEqual(raw(0.30, risk=0.0).raw, 0.0)                      # no valid stop: nothing

    def test_reward_risk(self):
        def raw(rr):
            return comp(score_of(rr_worst=rr), "reward_risk").raw
        self.assertAlmostEqual(raw(2.0), 0.4)
        self.assertAlmostEqual(raw(2.5), 0.7)
        self.assertAlmostEqual(raw(3.0), 1.0)
        self.assertAlmostEqual(raw(9.0), 1.0)
        self.assertAlmostEqual(raw(1.5), 0.1)
        self.assertAlmostEqual(raw(0.0), 0.0)

    def test_the_score_never_exceeds_100_or_goes_below_0(self):
        best = score_of(z=zone(kind="OB", break_kind="CHOCH"), all_zones=[zone(kind="FVG", low=100.5, high=103.0)],
                        trig=types.SimpleNamespace(brk=types.SimpleNamespace(kind="CHOCH"), displacement=True),
                        views={"M15": v15("up", DISCOUNT, [types.SimpleNamespace(side="sell_side", known_idx=199)]), "H1": v15("up", DISCOUNT), "D1": v15("up")})
        self.assertAlmostEqual(best.total, 100.0, 9)
        worst = score_of(rr_worst=0.0, spread=5.0, risk=10.0, vol=9.0, usd="strong", macd=-1, nxt=0.0,
                         views={"M15": v15("down", PREMIUM, ema20=0.5, rsi=5), "H1": v15("up", PREMIUM), "D1": v15("down")})
        self.assertGreaterEqual(worst.total, 0.0)
        self.assertLess(worst.total, 40.0)

    def test_pass_mark_is_inclusive_and_to_dict_is_a_checklist_not_a_probability(self):
        s = Score([Component("a", 60, 0.5, "x"), Component("b", 40, 0.75, "y")], 60.0)
        self.assertAlmostEqual(s.total, 60.0)
        self.assertTrue(s.passed)                                                 # exactly the minimum passes
        self.assertFalse(Score(s.components, 60.001).passed)
        d = s.to_dict()
        self.assertEqual(d["total"], 60.0)
        self.assertIn("not a probability", d["note"])
        self.assertEqual([c["name"] for c in d["components"]], ["a", "b"])
        self.assertEqual(d["components"][0]["points"], 30.0)

    def test_weights_in_the_settings_are_what_the_score_uses(self):
        cfg = make_cfg(w_spread=0, w_volatility=10)
        s = score_of(cfg=cfg)
        self.assertEqual(comp(s, "spread").weight, 0)
        self.assertEqual(comp(s, "volatility").weight, 10)


if __name__ == "__main__":
    unittest.main()
