"""Offline tests for Phase 7, the whole engine on synthetic market stories (tests/signal_story.py).

The BUY story ends on Tuesday 2026-12-01 10:41 UTC. Its expected numbers below were worked out by hand with
arithmetic that does not touch the engine (scratch check, repeated in the comments):
    last M1 close (mid)  4054.816          spread measured 0.40, so a buy fills at the ask 4055.016
    M15 ATR              2.789368          buffer = 0.15 x 2.789368 + 0.40 = 0.818405
    order block          body 4051.888 to 4053.009, candle low 4051.745 (the 07:45 M15 candle)
    pullback extreme     4052.496 (above the block's low, so the block's low is the stop reference)
    stop                 4051.745 - 0.818405 = 4050.926595, rounded DOWN to 4050.92
    risk                 4055.016 - 4050.92 = 4.096
    entry zone           4054.816 +/- 0.15 x 4.096 = 4054.2016 to 4055.4304
    worst fill           4055.4304 + 0.20 = 4055.6304, risk there 4.7104
    target               Tokyo session high 4074.213 minus the 0.40 spread, rounded down: 4073.81
    reward to risk       (4073.81 - 4055.016) / 4.096 = 4.588 at the feed price, (4073.81 - 4055.6304) / 4.7104 = 3.859 at the worst edge
    loss at the stop     0.06 lots x 100 x 4.7104 = $28.26, 0.08 lots = $37.68 (0.57 and 0.75 percent of $5,000)"""
import contextlib
import copy
import dataclasses
import io
import json
import os
import tempfile
import types
import unittest
from unittest import mock

from xauusd import cli, signals_cli
from xauusd.config import StatusConfig, load_instrument
from xauusd.data import twelvedata
from xauusd.data.clock import MarketClock
from xauusd.data.store import CandleStore
from xauusd.data.timeframes import Candle
from xauusd.news.blackout import BlackoutState
from xauusd.params import AnalysisParams
from xauusd.signals import engine
from xauusd.signals.config import SignalConfig
from xauusd.signals.engine import Gate, Inputs, _closure_near, _data_gate, closed_only, evaluate
from xauusd.signals.render import render, to_json_dict
from xauusd.signals.scoring import Component, Score
from tests.signal_story import (BUY_TAIL, STORY_START, UTC, buy_legs, buy_story, build_timeframes, epoch, m1_from_waypoints, mirror,
                                sell_story)
from tests.test_signals import SIGNALS_JSON, make_cfg, zone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG_DIR = os.path.join(ROOT, "config")
CFG = SignalConfig.from_file(SIGNALS_JSON)
PARAMS = AnalysisParams.from_file(os.path.join(CFG_DIR, "analysis.json"))
CLOCK = MarketClock.from_file(os.path.join(CFG_DIR, "market_hours_dukascopy.json"))
INS = load_instrument(os.path.join(CFG_DIR, "instrument.json"))
CLEAR = BlackoutState("CLEAR", [], [], [], [])
GATE_NAMES = ["instrument specification known", "data complete and fresh", "market open", "away from market closures",
              "news blackout clear", "spread acceptable", "higher timeframes agree"]


def inputs(by, now, **kw):
    a = dict(now=now, by_tf=by, clock=CLOCK, news=CLEAR, usd={}, spread=0.40, instrument=INS, challenge_blockers=[("x", "unknown")],
             params=PARAMS, balance=5000.0, source_note="story")
    a.update(kw)
    return Inputs(**a)


def run(by, now, cfg=CFG, **kw):
    return evaluate(inputs(by, now, **kw), cfg)


def gate(d, name):
    return next(g for g in d.gates if g.name == name)


def failed_names(d):
    return [g.name for g in d.failed]


def live(d):
    return [c for c in d.candidates if c.state != "idle"]


class GapClock:
    """The real clock with extra closed minutes, to put a closure exactly where a test wants one."""

    def __init__(self, real, closed):
        self.real, self.closed = real, set(closed)

    def is_open(self, ts):
        return ts not in self.closed and self.real.is_open(ts)

    def __getattr__(self, name):
        return getattr(self.real, name)


M1, END, BY = buy_story()
SM1, SEND, SBY = sell_story()


class TestBuyStory(unittest.TestCase):
    """The reference story: all seven gates pass and exactly one buy setup completes."""

    @classmethod
    def setUpClass(cls):
        cls.d = run(BY, END)
        cls.p = cls.d.proposal

    def test_the_story_ends_where_the_notes_say(self):
        self.assertEqual(END, epoch(2026, 12, 1, 10, 41))
        self.assertAlmostEqual(M1[-1].close, 4054.816, 9)

    def test_decision_and_gates(self):
        self.assertEqual(self.d.decision, "BUY")
        self.assertEqual([g.name for g in self.d.gates], GATE_NAMES)
        self.assertEqual(self.d.failed, [])
        self.assertIn("only buy allowed", gate(self.d, "higher timeframes agree").detail)
        self.assertIn("measured 0.40", gate(self.d, "spread acceptable").detail)

    def test_candidates(self):
        states = {c.label: c.state for c in self.d.candidates}
        self.assertEqual(states["buy OB 4051.89 to 4053.01"], "proposal")
        self.assertEqual(states["buy FVG 4053.09 to 4068.09"], "waiting")                 # touched, no M1 break back up yet
        self.assertEqual(sum(1 for s in states.values() if s == "proposal"), 1)
        self.assertTrue(all(s in ("idle", "waiting", "proposal") for s in states.values()))

    def test_hand_checked_trade_numbers(self):
        p = self.p
        self.assertEqual(p["direction"], "BUY")
        self.assertEqual(p["price_now"], 4054.82)
        self.assertEqual(p["stop"], 4050.92)
        self.assertEqual(p["take_profit"], 4073.81)
        self.assertEqual(p["target_level"], 4074.21)
        self.assertEqual(p["stop_distance_points"], 4.10)                                  # 4.096
        self.assertEqual((p["entry"]["zone_low"], p["entry"]["zone_high"]), (4054.20, 4055.43))
        self.assertEqual(p["reward_risk"]["at_worst_edge"], 3.86)
        self.assertEqual(p["reward_risk"]["at_feed_price"], 4.59)
        self.assertEqual(p["reward_risk"]["needed"], 2.0)
        self.assertEqual(p["spread"], {"used": 0.40, "measured": True, "max_acceptable_in_terminal": 0.41})   # 10 percent of 4.096
        c = next(c for c in self.d.candidates if c.state == "proposal")
        self.assertAlmostEqual(c.geometry.risk, 4.096, 6)
        self.assertAlmostEqual(c.geometry.risk_worst, 4.7104, 6)
        self.assertAlmostEqual(c.geometry.rr, (4073.81 - 4055.016) / 4.096, 6)
        self.assertAlmostEqual(c.geometry.rr_worst, (4073.81 - 4055.6304) / 4.7104, 6)

    def test_never_sized_never_approved(self):
        p = self.p
        self.assertIsNone(p["lots"])
        self.assertIn("not sized", p["lots_note"])
        self.assertIn("UNVALIDATED PROPOSAL", p["status"])
        self.assertIn("Not sized", p["status"])
        self.assertIn("not approved", p["status"])
        self.assertIn("Challenge mode LOCKED (1 blockers)", p["status"])
        self.assertTrue(p["win_probability"].startswith("not calibrated"))
        self.assertNotIn("approved size", json.dumps({k: v for k, v in p.items() if k not in ("lots_note", "status")}))

    def test_indicative_loss_at_the_sizes_the_user_trades(self):
        self.assertEqual(self.p["indicative_loss_at_stop"], [{"lots": 0.06, "loss_at_stop_usd": 28.26, "pct_of_balance": 0.57},
                                                             {"lots": 0.08, "loss_at_stop_usd": 37.68, "pct_of_balance": 0.75}])
        self.assertIn("commission unknown", self.p["indicative_note"])
        q = run(BY, END, balance=None).proposal
        self.assertEqual([x["pct_of_balance"] for x in q["indicative_loss_at_stop"]], [None, None])
        self.assertEqual([x["loss_at_stop_usd"] for x in q["indicative_loss_at_stop"]], [28.26, 37.68])

    def test_ordering_and_sides_of_the_numbers(self):
        p = self.p
        self.assertLess(p["stop"], p["entry"]["zone_low"])
        self.assertLess(p["entry"]["zone_low"], p["entry"]["reference"])
        self.assertLess(p["entry"]["reference"], p["entry"]["zone_high"])
        self.assertLess(p["entry"]["zone_high"], p["take_profit"])
        self.assertLess(p["take_profit"], p["target_level"])
        self.assertGreaterEqual(p["reward_risk"]["at_worst_edge"], CFG.min_rr)
        self.assertGreaterEqual(p["score"]["total"], CFG.min_score)

    def test_expiry_invalidation_and_instructions(self):
        p = self.p
        self.assertEqual(p["expiry"]["ts"], END + 300)
        self.assertEqual((p["expiry"]["utc"], p["expiry"]["terminal"]), ("10:46 UTC", "13:46"))          # Turkey is UTC+3
        text = " | ".join(p["invalidation"])
        for needle in ("below 4050.92", "closes below 4054.00", "after 10:46 UTC", "spread is above 0.41", "outside the entry zone"):
            self.assertIn(needle, text)
        self.assertIn("attach the stop 4050.92 and the take profit 4073.81 at once", " | ".join(p["before_you_place"]))
        self.assertIn("stacked tickets count as one idea", " | ".join(p["before_you_place"]))

    def test_the_setup_is_explained(self):
        s = self.p["setup"]
        self.assertEqual((s["kind"], s["tf"], s["side"]), ("OB", "M15", "buy"))
        self.assertIn("CHOCH break up through 4054.00, 1 bar(s) ago", s["trigger"])
        self.assertIn("first touch 9 bars ago", s["retest"])
        self.assertAlmostEqual(s["stop_reference"], 4051.745, delta=0.006)                  # the block's candle low
        self.assertIn("beyond the wick low", s["stop_basis"])
        self.assertEqual(self.p["higher_timeframe"]["direction"], "up")
        self.assertIn("H1 SESSION_HIGH at 4074.21", self.p["reasoning"]["liquidity"][0])

    def test_score_is_a_checklist_and_adds_up(self):
        sc = self.p["score"]
        self.assertEqual(sc["total"], 66.6)
        self.assertIn("not a probability", sc["note"])
        self.assertEqual([c["name"] for c in sc["components"]], ["structure", "htf_alignment", "liquidity", "zone_quality", "momentum",
                                                                 "entry_confirmation", "fundamentals", "volatility", "spread", "reward_risk"])
        self.assertEqual(round(sum(c["weight"] for c in sc["components"])), 100)
        self.assertAlmostEqual(sum(c["points"] for c in sc["components"]), sc["total"], delta=0.06)
        by = {c["name"]: c for c in sc["components"]}
        self.assertEqual(by["reward_risk"]["points"], 15.0)                                 # 3.86 is above the 3.0 that earns full marks
        self.assertEqual(by["spread"]["points"], 0.2)                                       # 9.8 percent of the stop: nearly nothing
        self.assertEqual(by["momentum"]["points"], 10.0)

    def test_the_nearest_three_zones_are_watched_nearest_first(self):
        self.assertEqual(self.d.watching, ["buy FVG 4053.09 to 4068.09 (M15, 8 bars old), 0.00 from price",
                                           "buy OB 4051.89 to 4053.01 (M15, 9 bars old), 1.81 from price",
                                           "buy FVG 4051.02 to 4051.56 (M15, 27 bars old), 3.26 from price"])

    def test_the_trigger_timeframe_window_and_the_target_reference_price(self):
        with mock.patch.object(engine, "m1_view", wraps=engine.m1_view) as mv, mock.patch.object(engine, "open_targets", wraps=engine.open_targets) as ot:
            run(BY, END)
        self.assertGreater(len(BY["M1"]), CFG.bars_m1)
        self.assertEqual(len(mv.call_args[0][0]), CFG.bars_m1)                              # only the last 600 M1 bars are analysed
        self.assertTrue(ot.called)
        for call in ot.call_args_list:
            self.assertEqual(call[0][1], M1[-1].close)                                      # targets are beyond the PRICE, not beyond the zone

    def test_news_and_fundamental_reasoning_say_what_is_missing(self):
        self.assertEqual(self.p["news"]["status"], "CLEAR")
        self.assertIsNone(self.p["news"]["next_event"])
        self.assertIn("dollar and yield context unavailable", self.p["reasoning"]["fundamental"][0])

    def test_notes_carry_the_known_limits(self):
        notes = " ".join(self.d.notes)
        self.assertIn("D1 context not used", notes)

    def test_deterministic_and_inputs_untouched(self):
        by_before = copy.deepcopy(BY)
        a, b = run(BY, END), run(BY, END)
        self.assertEqual(json.dumps(to_json_dict(a), sort_keys=True), json.dumps(to_json_dict(b), sort_keys=True))
        self.assertEqual(BY, by_before)
        self.assertEqual(a.proposal["fingerprint"], self.p["fingerprint"])
        self.assertRegex(self.p["fingerprint"], r"^[0-9a-f]{12}$")
        self.assertEqual(self.p["settings_fingerprint"], CFG.fingerprint())

    def test_fingerprint_follows_the_trade_and_the_settings(self):
        other = run(BY, END, cfg=make_cfg(expiry_minutes=7)).proposal
        self.assertNotEqual(other["fingerprint"], self.p["fingerprint"])
        self.assertNotEqual(other["settings_fingerprint"], self.p["settings_fingerprint"])

    def test_json_form_is_strict_json(self):
        text = json.dumps(to_json_dict(self.d), allow_nan=False)
        back = json.loads(text)
        self.assertEqual(back["decision"], "BUY")
        self.assertEqual([g["name"] for g in back["gates"]], GATE_NAMES)

    def test_the_text_report(self):
        text = render(self.d, "Europe/Istanbul")
        for needle in ("DECISION: BUY", "10:41 UTC | 13:41 terminal", "[pass] news blackout clear", "PROPOSAL BUY", "stop             4050.92",
                       "take profit      4073.81", "lots             not sized", "0.06 lots would lose about $28.26", "0.08 lots would lose about $37.68",
                       "not calibrated", "valid until      10:46 UTC | 13:46 terminal", "UNVALIDATED PROPOSAL", "discard if price trades below 4050.92"):
            self.assertIn(needle, text)
        self.assertNotIn("[FAIL]", text)

    def test_the_story_cut_short_has_no_proposal_at_all(self):
        for back in (2, 5, 12, 60, 120):
            now = END - back * 60
            d = run(build_timeframes(M1, now), now)
            self.assertEqual(d.decision, "NO TRADE", back)
            self.assertEqual(d.failed, [], back)
            self.assertIsNone(d.proposal)
            self.assertIn("every gate passed but no candidate completed", " ".join(d.notes))
        d = run(build_timeframes(M1, END - 120 * 60), END - 120 * 60)
        self.assertEqual(live(d), [])                                                         # price had not come back to any zone yet


class TestSellMirror(unittest.TestCase):
    """The same story with every price reflected around 8000. The engine must not prefer one side."""

    @classmethod
    def setUpClass(cls):
        cls.b = run(BY, END).proposal
        cls.s = run(SBY, SEND).proposal

    def test_sell_proposal_is_the_mirror_of_the_buy_proposal(self):
        s, b = self.s, self.b
        self.assertEqual(s["direction"], "SELL")
        self.assertAlmostEqual(s["stop"], 8000 - b["stop"], 6)                  # 3949.08
        self.assertAlmostEqual(s["take_profit"], 8000 - b["take_profit"], 6)    # 3926.19
        self.assertAlmostEqual(s["price_now"], 8000 - b["price_now"], 6)
        self.assertAlmostEqual(s["entry"]["zone_low"], 8000 - b["entry"]["zone_high"], 2)
        self.assertAlmostEqual(s["entry"]["zone_high"], 8000 - b["entry"]["zone_low"], 2)
        for k in ("stop_distance_points",):
            self.assertAlmostEqual(s[k], b[k], 6)
        self.assertEqual(s["reward_risk"], b["reward_risk"])
        self.assertEqual(s["score"]["total"], b["score"]["total"])
        self.assertEqual([c["points"] for c in s["score"]["components"]], [c["points"] for c in b["score"]["components"]])
        self.assertEqual(s["indicative_loss_at_stop"], b["indicative_loss_at_stop"])

    def test_sell_side_of_the_numbers(self):
        s = self.s
        self.assertGreater(s["stop"], s["entry"]["zone_high"])
        self.assertGreater(s["entry"]["zone_low"], s["take_profit"])
        self.assertEqual(s["higher_timeframe"]["direction"], "down")
        self.assertIn("above 3949.08", " | ".join(s["invalidation"]))
        self.assertIn("beyond the wick high", s["setup"]["stop_basis"])

    def test_only_the_sell_side_is_allowed(self):
        d = run(SBY, SEND)
        self.assertIn("only sell allowed", gate(d, "higher timeframes agree").detail)
        self.assertTrue(all(c.zone.side == "sell" for c in d.candidates))


class TestGates(unittest.TestCase):
    """Every gate fails closed, every failure is reported together, and no candidate is searched behind a failed gate."""

    def assert_blocked(self, d, *names):
        self.assertEqual(d.decision, "NO TRADE")
        self.assertIsNone(d.proposal)
        self.assertEqual(d.candidates, [])
        self.assertEqual(failed_names(d), list(names))

    def test_instrument_not_known_well_enough(self):
        for status, value in (("assumed", 0.01), ("unknown", None)):
            fields = copy.deepcopy(INS.fields)
            fields["tick_size"] = {"value": value, "status": status}
            d = run(BY, END, instrument=StatusConfig(fields))
            self.assert_blocked(d, "instrument specification known")
            self.assertIn("tick_size (%s)" % status, gate(d, "instrument specification known").detail)
        for name in ("contract_size", "min_lot", "lot_step"):
            fields = copy.deepcopy(INS.fields)
            fields[name] = {"value": None, "status": "unknown"}
            self.assert_blocked(run(BY, END, instrument=StatusConfig(fields)), "instrument specification known")

    def test_news_blocked_unknown_or_missing(self):
        for state, word in ((BlackoutState("UNKNOWN", ["no calendar coverage for NFP"], [], [], []), "UNKNOWN: no calendar coverage for NFP"),
                            (BlackoutState("BLOCKED", ["CPI at 13:30 UTC inside the next 120 min"], [], [], []), "BLOCKED: CPI at 13:30 UTC")):
            d = run(BY, END, news=state)
            self.assert_blocked(d, "news blackout clear")
            self.assertIn(word, gate(d, "news blackout clear").detail)
        d = run(BY, END, news=None)
        self.assert_blocked(d, "news blackout clear")
        self.assertIn("counts as UNKNOWN", gate(d, "news blackout clear").detail)

    def test_news_with_a_warning_but_clear_still_trades_and_shows_the_warning(self):
        d = run(BY, END, news=BlackoutState("CLEAR", [], [], ["PCE in 3 days"], []))
        self.assertEqual(d.decision, "BUY")
        self.assertEqual(d.proposal["news"]["warnings"], ["PCE in 3 days"])

    def test_spread_gate(self):
        for sp in (1.21, 5.0, 0.0, -0.1):
            d = run(BY, END, spread=sp)
            self.assert_blocked(d, "spread acceptable")
        self.assertIn("measured 1.21, limit 1.20", gate(run(BY, END, spread=1.21), "spread acceptable").detail)
        self.assertTrue(gate(run(BY, END, spread=1.2), "spread acceptable").ok)           # the limit itself passes the gate (a stop this tight then fails the shape gate)
        self.assertTrue(gate(run(BY, END, spread=0.01), "spread acceptable").ok)

    def test_assumed_spread_is_used_and_said_so_and_a_tight_stop_then_fails_the_shape_gate(self):
        d = run(BY, END, spread=None)
        g = gate(d, "spread acceptable")
        self.assertTrue(g.ok)
        self.assertIn("NOT MEASURED: assuming 0.55", g.detail)
        self.assertFalse(d.summary["spread_measured"])
        self.assertEqual(d.decision, "NO TRADE")                                           # 0.55 is 12.7 percent of the 4.3 point stop
        c = next(c for c in live(d) if c.zone.kind == "OB")
        self.assertEqual(c.state, "rejected")
        self.assertIn("spread small against the stop", c.reason)
        self.assertIn("12.", c.reason)

    def test_assumed_spread_caps_the_spread_score_for_a_trade_that_otherwise_passes(self):
        cfg = make_cfg(max_spread_frac=0.2)
        a = run(BY, END, cfg=cfg, spread=None)
        self.assertEqual(a.decision, "BUY")
        sp = next(c for c in a.proposal["score"]["components"] if c["name"] == "spread")
        self.assertIn("ASSUMED", sp["why"])
        self.assertLessEqual(sp["raw"], 0.5)
        self.assertFalse(a.proposal["spread"]["measured"])

    def test_data_gate_freshness_boundary(self):
        limit = 60 + CFG.max_data_age_s                                                     # a M1 bar plus 240 s: 300 s after the last bar closed
        d = run(BY, END + limit)
        self.assertTrue(gate(d, "data complete and fresh").ok)
        d = run(BY, END + limit + 1)
        self.assert_blocked(d, "data complete and fresh", "higher timeframes agree")
        self.assertIn("M1 last closed bar is 5 min old (limit 5.0 min)", gate(d, "data complete and fresh").detail)
        self.assertIn("not checked: the data gate failed", gate(d, "higher timeframes agree").detail)

    def test_data_gate_missing_and_short_series(self):
        short = dict(BY)
        short["M15"] = BY["M15"][-59:]
        d = run(short, END)
        self.assert_blocked(d, "data complete and fresh", "higher timeframes agree")
        self.assertIn("M15 has 59 bars (needs 60)", gate(d, "data complete and fresh").detail)
        ok = dict(BY)
        ok["M15"] = BY["M15"][-60:]
        self.assertTrue(gate(run(ok, END), "data complete and fresh").ok)
        for tf in ("M1", "M15", "H1", "H4"):
            gone = {k: v for k, v in BY.items() if k != tf}
            d = run(gone, END)
            self.assertFalse(gate(d, "data complete and fresh").ok, tf)
            self.assertIn("%s has 0 bars" % tf, gate(d, "data complete and fresh").detail)
        d = run({k: v for k, v in BY.items() if k != "D1"}, END)                           # D1 is context only and may be absent
        self.assertEqual(d.decision, "BUY")

    def test_every_failing_gate_is_reported_not_just_the_first(self):
        d = run(BY, END + 3600, news=None, spread=9.0)
        self.assertEqual(failed_names(d), ["data complete and fresh", "news blackout clear", "spread acceptable", "higher timeframes agree"])
        self.assertIn("Blocked by 4 hard gate(s)", render(d))

    def test_market_closed_on_the_weekend(self):
        start = STORY_START + 4 * 86400                                                     # the same story, ending on Saturday 2026-12-05 10:41 UTC
        m1, end, by = buy_story(start)
        self.assertEqual(end, epoch(2026, 12, 5, 10, 41))
        d = run(by, end)
        self.assert_blocked(d, "market open", "away from market closures")
        self.assertIn("The terminal draws no candles on weekends but does draw them in the daily break", gate(d, "market open").detail)

    def test_the_gate_flags_the_week_open_and_the_daily_break_with_the_real_clock(self):
        fri = epoch(2026, 12, 4)                                                            # winter: the close is 22:00 UTC
        self.assertIsNone(_closure_near(CLOCK, fri + 21 * 3600 + 29 * 60, 30, 60))
        self.assertEqual(_closure_near(CLOCK, fri + 21 * 3600 + 30 * 60, 30, 60), fri + 22 * 3600)
        sun = epoch(2026, 12, 6)                                                            # opens at 23:00 UTC
        self.assertEqual(_closure_near(CLOCK, sun + 23 * 3600 + 59 * 60, 30, 60), sun + 22 * 3600 + 59 * 60)
        self.assertIsNone(_closure_near(CLOCK, sun + 24 * 3600, 30, 60))
        tue = epoch(2026, 12, 1)                                                            # daily break 22:00 to 23:00 UTC
        self.assertIsNone(_closure_near(CLOCK, tue + 21 * 3600 + 29 * 60, 30, 60))
        self.assertIsNotNone(_closure_near(CLOCK, tue + 21 * 3600 + 30 * 60, 30, 60))
        self.assertIsNotNone(_closure_near(CLOCK, tue + 23 * 3600 + 59 * 60, 30, 60))
        self.assertIsNone(_closure_near(CLOCK, tue + 24 * 3600, 30, 60))

    def test_closure_window_edges_on_the_story(self):
        before, after = CFG.rollover_before_min, CFG.rollover_after_min
        for t, blocked in ((END + before * 60, True), (END + (before + 1) * 60, False), (END - after * 60, True), (END - (after + 1) * 60, False)):
            d = run(BY, END, clock=GapClock(CLOCK, [t]))
            self.assertEqual(not gate(d, "away from market closures").ok, blocked, (t - END) // 60)
            self.assertEqual(d.decision == "NO TRADE", blocked)
            self.assertTrue(gate(d, "market open").ok)
        d = run(BY, END, clock=GapClock(CLOCK, [END + before * 60]))
        self.assertIn("a closure at 11:11 UTC is inside the 30 min before / 60 min after window", gate(d, "away from market closures").detail)

    def test_closure_check_is_skipped_for_minutes_not_on_the_grid_by_rounding_down(self):
        self.assertEqual(_closure_near(GapClock(CLOCK, [END]), END + 45, 0, 0), END)         # now is mid minute: the current minute is checked

    def test_higher_timeframes_disagree(self):
        by = dict(BY)
        by["H1"] = mirror(BY["H1"])                                                         # H4 still up, H1 now down
        d = run(by, END)
        self.assert_blocked(d, "higher timeframes agree")
        self.assertEqual(gate(d, "higher timeframes agree").detail, "higher timeframes disagree: H4 up, H1 down")
        self.assertTrue(gate(d, "data complete and fresh").ok)
        self.assertEqual(d.watching, [])                                                    # no side is allowed, so no zone is watched
        self.assertIn("no side is allowed by the higher timeframes", d.notes)

    def test_both_higher_timeframes_down_allows_only_sells_and_a_buy_zone_is_never_considered(self):
        both = dict(BY)
        both["H1"], both["H4"] = mirror(BY["H1"]), mirror(BY["H4"])
        d = run(both, END)
        self.assertEqual(d.failed, [])
        self.assertIn("only sell allowed", gate(d, "higher timeframes agree").detail)
        self.assertEqual(d.decision, "NO TRADE")                                            # the M1 and M15 charts are still the buy story
        self.assertTrue(d.candidates and all(c.zone.side == "sell" for c in d.candidates))
        self.assertTrue(all(w.startswith("sell") for w in d.watching))

    def test_one_failed_gate_means_no_candidates_even_when_a_setup_exists(self):
        self.assertEqual(run(BY, END).decision, "BUY")
        d = run(BY, END, news=BlackoutState("BLOCKED", ["x"], [], [], []))
        self.assertEqual(d.candidates, [])
        self.assertIsNone(d.proposal)
        self.assertTrue(d.watching)                                                         # it still tells you what it is watching

    def test_no_decision_other_than_buy_sell_or_no_trade(self):
        for d in (run(BY, END), run(SBY, SEND), run(BY, END, news=None)):
            self.assertIn(d.decision, ("BUY", "SELL", "NO TRADE"))


class TestShapeGatesAndScoreOnTheStory(unittest.TestCase):
    def test_score_below_the_minimum_gives_no_trade_and_says_so(self):
        d = run(BY, END, cfg=make_cfg(min_score=90))
        self.assertEqual(d.decision, "NO TRADE")
        c = next(c for c in d.candidates if c.zone.kind == "OB")
        self.assertEqual(c.state, "low score")
        self.assertEqual(c.reason, "score 66.6 is below the minimum 90")
        self.assertIn("every gate passed but no candidate completed", " ".join(d.notes))

    def test_score_boundary_is_inclusive(self):
        total = run(BY, END).proposal["score"]["total"]
        raw_total = next(c for c in run(BY, END).candidates if c.state == "proposal").score.total
        self.assertEqual(run(BY, END, cfg=make_cfg(min_score=raw_total)).decision, "BUY")
        self.assertEqual(run(BY, END, cfg=make_cfg(min_score=raw_total + 1e-9)).decision, "NO TRADE")
        self.assertEqual(total, round(raw_total, 1))

    def test_reward_to_risk_floor_blocks_the_trade(self):
        d = run(BY, END, cfg=make_cfg(min_rr=3.9, rr_full=4.5))                              # the story has 3.86 at the worst edge
        self.assertEqual(d.decision, "NO TRADE")
        c = next(c for c in d.candidates if c.zone.kind == "OB")
        self.assertEqual(c.state, "rejected")
        self.assertIn("reward to risk: 3.86 at the worst edge", c.reason)
        # (the reward component of the score is scaled by min_rr and rr_full, so keep rr_full just above to isolate the gate)
        self.assertEqual(run(BY, END, cfg=make_cfg(min_rr=3.85, rr_full=3.86)).decision, "BUY")

    def test_stop_size_gates_block_the_trade(self):
        tight = run(BY, END, cfg=make_cfg(min_stop_atr=2.0))                                  # 4.096 against 2 x 2.789
        self.assertEqual(tight.decision, "NO TRADE")
        self.assertIn("stop not too tight", next(c for c in tight.candidates if c.zone.kind == "OB").reason)
        wide = run(BY, END, cfg=make_cfg(max_stop_atr=1.4))                                   # 1.4 x 2.789 = 3.9 against 4.096
        self.assertEqual(wide.decision, "NO TRADE")
        self.assertIn("stop not too wide", next(c for c in wide.candidates if c.zone.kind == "OB").reason)

    def test_trigger_must_be_fresh(self):
        d = run(BY, END, cfg=make_cfg(trigger_max_age_bars=1))                                # the break is one bar old, so age limit 1 means only age 0
        ob = next(c for c in d.candidates if c.zone.kind == "OB")
        self.assertEqual(ob.state, "waiting")
        self.assertIn("1 bars old, the limit is 0", ob.reason)
        self.assertEqual(run(BY, END, cfg=make_cfg(trigger_max_age_bars=2)).decision, "BUY")

    def test_without_a_structural_target_the_candidate_is_rejected(self):
        with mock.patch.object(engine, "open_targets", return_value=[]):
            d = run(BY, END)
        self.assertEqual(d.decision, "NO TRADE")
        self.assertTrue(any(c.state == "rejected" and "no open structural target" in c.reason for c in d.candidates))

    def test_next_event_lowers_the_fundamentals_points_and_is_shown(self):
        ev = types.SimpleNamespace(ts=END + 120 * 60, cls="CPI", title="CPI m/m")
        p = run(BY, END, news=BlackoutState("CLEAR", [], [], [], [ev])).proposal
        self.assertEqual(p["news"]["next_event"], {"class": "CPI", "title": "CPI m/m", "ts": END + 7200, "utc": "12:41 UTC"})
        f = next(c for c in p["score"]["components"] if c["name"] == "fundamentals")
        self.assertEqual(f["points"], 2.5)                                                    # 5 x (0.4 x 0.5 + 0.6 x 0.5)
        self.assertIn("next scheduled release in 120 min", f["why"])

    def test_dollar_context_enters_the_reasoning_and_the_score(self):
        usd = {"buy": {"conflict": "strong", "conflict_detail": "the dollar index rose 0.6 percent", "notes": ["yields up"]}}
        p = run(BY, END, usd=usd).proposal
        f = next(c for c in p["score"]["components"] if c["name"] == "fundamentals")
        self.assertEqual(f["points"], 2.0)                                                    # 5 x (0.4 x 1 + 0.6 x 0)
        self.assertEqual(p["reasoning"]["fundamental"], ["the dollar index rose 0.6 percent", "yields up"])

    def test_a_pullback_that_goes_beyond_the_block_moves_the_stop_further_out(self):
        # hand arithmetic for a BUY whose pullback low was 4050.00, below the block's low 4051.745:
        #   stop = 4050.00 - 0.818405 = 4049.181595 rounded down to 4049.18, risk = 4055.016 - 4049.18 = 5.836
        #   tolerance 0.15 x 5.836 = 0.8754, worst fill 4054.816 + 0.8754 + 0.20 = 4055.8914, reward 4073.81 - 4055.8914 = 17.9186,
        #   risk at the worst edge 6.7114, so reward to risk 2.670
        real = engine.find_trigger

        def deeper(z, v, cfg):
            t, st, why = real(z, v, cfg)
            return (dataclasses.replace(t, extreme=4050.0 if z.side == "buy" else 3950.0), st, why) if t else (t, st, why)
        with mock.patch.object(engine, "find_trigger", deeper):
            b = run(BY, END).proposal
            s = run(SBY, SEND).proposal
        self.assertEqual(b["stop"], 4049.18)
        self.assertEqual(b["setup"]["stop_reference"], 4050.0)
        self.assertEqual(b["stop_distance_points"], 5.84)
        self.assertEqual(b["reward_risk"]["at_worst_edge"], 2.67)
        self.assertEqual(s["stop"], 3950.82)                                                # the mirror: 3950 + 0.818405 rounded up
        self.assertEqual(s["setup"]["stop_reference"], 3950.0)

    def test_the_daily_structure_is_used_when_it_exists(self):
        by = {k: list(v) for k, v in BY.items()}
        by["D1"] = [Candle(END - (80 - i) * 86400, 3700.0 + 5 * i, 3710.0 + 5 * i, 3695.0 + 5 * i, 3708.0 + 5 * i + (6 if i % 3 else -6), 1.0, None) for i in range(80)]
        d = run(by, END)
        self.assertNotIn("D1 context not used", " ".join(d.notes))
        self.assertEqual(d.decision, "BUY")
        why = next(c["why"] for c in d.proposal["score"]["components"] if c["name"] == "htf_alignment")
        self.assertIn("D1 trend", why)                                                      # the daily chart was read, even if it was unclear
        self.assertNotIn("not available", why)

    def test_no_blockers_does_not_claim_a_lock(self):
        p = run(BY, END, challenge_blockers=[]).proposal
        self.assertNotIn("LOCKED", p["status"])
        self.assertIn("UNVALIDATED PROPOSAL", p["status"])
        self.assertIn("not enabled", p["status"])
        self.assertIn("(5 blockers)", run(BY, END, challenge_blockers=[("a", "b")] * 5).proposal["status"])


class TestBestCandidate(unittest.TestCase):
    """Which candidate is proposed when several complete: the highest score, then the smaller risk, then the younger zone."""

    def cand(self, label, total, risk, age, state="proposal", side="buy"):
        sc = Score([Component("x", 100.0, total / 100.0, "")], 60.0)
        return engine.CandidateReport(label, zone(side, age=age), state, "", [], sc, types.SimpleNamespace(risk=risk), None, None)

    def pick(self, *cands):
        with mock.patch.object(engine, "_candidates", return_value=list(cands)), \
                mock.patch.object(engine, "_proposal", side_effect=lambda c, *a, **k: {"picked": c.label}):
            return run(BY, END)

    def test_higher_score_wins(self):
        d = self.pick(self.cand("a", 70, 3.0, 5), self.cand("b", 80, 9.0, 50), self.cand("c", 75, 1.0, 1))
        self.assertEqual(d.proposal, {"picked": "b"})
        self.assertEqual(d.decision, "BUY")

    def test_equal_score_smaller_risk_then_younger_zone(self):
        self.assertEqual(self.pick(self.cand("a", 70, 3.0, 5), self.cand("b", 70, 2.0, 50)).proposal, {"picked": "b"})
        self.assertEqual(self.pick(self.cand("a", 70, 3.0, 5), self.cand("b", 70, 3.0, 4)).proposal, {"picked": "b"})

    def test_only_complete_candidates_compete(self):
        d = self.pick(self.cand("a", 99, 1.0, 1, state="low score"), self.cand("b", 99, 1.0, 1, state="rejected"), self.cand("c", 61, 5.0, 9))
        self.assertEqual(d.proposal, {"picked": "c"})
        d = self.pick(self.cand("a", 99, 1.0, 1, state="low score"), self.cand("b", 99, 1.0, 1, state="waiting"))
        self.assertEqual((d.decision, d.proposal), ("NO TRADE", None))

    def test_direction_follows_the_zone_side(self):
        with mock.patch.object(engine, "_candidates", return_value=[self.cand("a", 70, 3.0, 5, side="sell")]), \
                mock.patch.object(engine, "_proposal", return_value={"picked": "a"}):
            self.assertEqual(run(BY, END).decision, "SELL")


class TestNoLookAhead(unittest.TestCase):
    """The engine may only use bars that had closed by `now`. Bars after it, forming bars and garbage must change nothing."""

    TAIL = BUY_TAIL + [(30, 4030.0), (30, 4120.0)]                                          # after the story: a crash, then a spike

    @classmethod
    def setUpClass(cls):
        cls.full_m1 = m1_from_waypoints(STORY_START, 3800.0, buy_legs(cls.TAIL))
        cls.full_end = cls.full_m1[-1].ts + 60

    def strip(self, d):
        j = to_json_dict(d)
        j.pop("notes")                                                                      # the notes say how many future bars were dropped
        return json.dumps(j, sort_keys=True)

    def test_the_extended_story_really_starts_with_the_same_bars(self):
        self.assertEqual(self.full_m1[:len(M1)], M1)
        self.assertGreater(self.full_m1[-1].close, 4100)                                    # and its future is wild

    def test_future_bars_in_every_timeframe_change_nothing(self):
        full = build_timeframes(self.full_m1, self.full_end)
        self.assertGreater(len(full["M1"]), len(BY["M1"]))
        self.assertGreater(len(full["M15"]), len(BY["M15"]))
        d_full, d_cut = run(full, END), run(BY, END)
        self.assertEqual(self.strip(d_full), self.strip(d_cut))
        self.assertEqual(d_full.decision, "BUY")
        self.assertTrue(any("had not closed" in n for n in d_full.notes))

    def test_every_minute_of_the_last_hour_gives_the_same_answer_with_or_without_the_future(self):
        full = build_timeframes(self.full_m1, self.full_end)
        for back in range(0, 61, 3):
            now = END - back * 60
            self.assertEqual(self.strip(run(full, now)), self.strip(run(build_timeframes(M1, now), now)), back)

    def test_a_bar_that_is_still_forming_is_invisible(self):
        by = {tf: list(cs) for tf, cs in BY.items()}
        for tf, secs in (("M1", 60), ("M15", 900), ("H1", 3600)):
            last = by[tf][-1]
            open_ts = last.ts + secs                                                        # the next bar opens at or before END and is not complete
            while open_ts + secs <= END:
                open_ts += secs
            by[tf].append(Candle(open_ts, 1.0, 9999.0, 0.5, 9999.0, 1.0, None))
        d = run(by, END)
        self.assertEqual(d.decision, "BUY")
        self.assertEqual(self.strip(d), self.strip(run(BY, END)))

    def test_garbage_bars_after_now_are_ignored(self):
        by = {tf: list(cs) for tf, cs in BY.items()}
        for tf, secs in (("M1", 60), ("M15", 900), ("H1", 3600), ("H4", 14400), ("D1", 86400)):
            for k in range(1, 4):
                by[tf].append(Candle(END + k * secs, 5000.0 * k, 9000.0, 1.0, 1.0, 1.0, None))
        self.assertEqual(self.strip(run(by, END)), self.strip(run(BY, END)))

    def test_closed_only_uses_the_close_time_exactly(self):
        c = [Candle(0, 1, 1, 1, 1), Candle(60, 2, 2, 2, 2), Candle(120, 3, 3, 3, 3)]
        out, dropped = closed_only({"M1": c}, 120)                                          # the bar opened at 60 closes at exactly 120
        self.assertEqual([x.ts for x in out["M1"]], [0, 60])
        self.assertEqual(dropped, {"M1": 1})
        out, dropped = closed_only({"M1": c}, 119)
        self.assertEqual([x.ts for x in out["M1"]], [0])
        self.assertEqual(dropped, {"M1": 2})
        out, dropped = closed_only({"M1": c}, 180)
        self.assertEqual(len(out["M1"]), 3)
        self.assertEqual(dropped, {})

    def test_a_replay_in_the_future_data_never_leaks_into_the_zones_either(self):
        # at 08:50 the spike has not happened in the story: the first zones must come only from earlier bars
        now = epoch(2026, 12, 1, 8, 50)
        full = build_timeframes(self.full_m1, self.full_end)
        a, b = run(full, now), run(build_timeframes(M1, now), now)
        self.assertEqual([c.label for c in a.candidates], [c.label for c in b.candidates])
        self.assertEqual(a.watching, b.watching)


class TestSignalCli(unittest.TestCase):
    ISO = "2026-12-01T10:41:00Z"

    def make_db(self, d, by=None):
        db = os.path.join(d, "m.sqlite")
        store = CandleStore(db)
        for tf, cs in (by or BY).items():
            store.upsert("XAUUSD", twelvedata.SOURCE, tf, cs)
        store.close()
        return db

    def run_cli(self, db, *args, clear=False):
        out, err = io.StringIO(), io.StringIO()
        patches = [mock.patch.object(signals_cli.blackout, "check", return_value=CLEAR)] if clear else []
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            code = cli.main(["--db", db, "signal"] + list(args))
        return code, out.getvalue(), err.getvalue()

    def test_clear_news_gives_a_buy_proposal_and_exit_code_zero(self):
        with tempfile.TemporaryDirectory() as d:
            db = self.make_db(d)
            code, out, err = self.run_cli(db, "--at", self.ISO, "--spread", "0.40", clear=True)
            self.assertEqual(code, 0, out + err)
            for needle in ("DECISION: BUY", "PROPOSAL BUY", "stop             4050.92", "take profit      4073.81", "UNVALIDATED PROPOSAL",
                           "REPLAY of 2026-12-01 10:41 UTC", "numbers are assumptions", "not the FundedGrowX feed"):
                self.assertIn(needle, out)

    def test_json_output(self):
        with tempfile.TemporaryDirectory() as d:
            code, out, _ = self.run_cli(self.make_db(d), "--at", self.ISO, "--spread", "0.4", "--json", clear=True)
            self.assertEqual(code, 0)
            j = json.loads(out)
            self.assertEqual(j["decision"], "BUY")
            self.assertEqual(j["proposal"]["stop"], 4050.92)
            self.assertIsNone(j["proposal"]["lots"])
            self.assertEqual([g["name"] for g in j["gates"]], GATE_NAMES)
            self.assertEqual(j["proposal"]["indicative_loss_at_stop"][0]["loss_at_stop_usd"], 28.26)
            self.assertEqual(j["proposal"]["indicative_loss_at_stop"][0]["pct_of_balance"], 0.57)       # the $5,000 balance comes from the challenge config

    def test_with_nothing_known_about_the_news_it_is_no_trade_and_exit_code_one(self):
        with tempfile.TemporaryDirectory() as d:
            code, out, _ = self.run_cli(self.make_db(d), "--at", self.ISO, "--spread", "0.4", "--json")
            self.assertEqual(code, 1)
            j = json.loads(out)
            self.assertEqual(j["decision"], "NO TRADE")
            self.assertIsNone(j["proposal"])
            news = next(g for g in j["gates"] if g["name"] == "news blackout clear")
            self.assertFalse(news["ok"])
            self.assertTrue(news["detail"].startswith("UNKNOWN"))

    def test_the_blackout_is_asked_about_the_whole_holding_period(self):
        with tempfile.TemporaryDirectory() as d:
            db = self.make_db(d)
            with mock.patch.object(signals_cli.blackout, "check", return_value=CLEAR) as chk:
                self.run_cli(db, "--at", self.ISO, "--spread", "0.4", "--json")
            args = chk.call_args[0]
            self.assertEqual((args[2], args[3], args[4]), (END, END, CFG.max_hold_minutes))

    def test_an_unmeasured_spread_is_declared(self):
        with tempfile.TemporaryDirectory() as d:
            code, out, _ = self.run_cli(self.make_db(d), "--at", self.ISO, clear=True)
            self.assertEqual(code, 1)                                                       # 0.55 against this 4.3 point stop
            self.assertIn("NOT MEASURED: assuming 0.55", out)

    def test_a_bad_spread_blocks(self):
        with tempfile.TemporaryDirectory() as d:
            db = self.make_db(d)
            for sp in ("0", "-1", "2.5"):
                code, out, _ = self.run_cli(db, "--at", self.ISO, "--spread", sp, "--json", clear=True)
                self.assertEqual(code, 1, sp)
                self.assertEqual(json.loads(out)["decision"], "NO TRADE")

    def test_no_stored_bars_is_an_error_not_a_guess(self):
        with tempfile.TemporaryDirectory() as d:
            code, out, err = self.run_cli(os.path.join(d, "empty.sqlite"), "--at", self.ISO)
            self.assertEqual(code, 2)
            self.assertIn("no H1 bars of XAUUSD/twelvedata stored", err)
            self.assertEqual(out, "")

    def test_h4_and_d1_come_from_h1_on_the_terminal_grid_not_from_stored_rows(self):
        poisoned = dict(BY)
        poisoned["H4"] = mirror(BY["H4"])                                                   # stored 4 hour and daily rows are ignored, so garbage there changes nothing
        poisoned["D1"] = mirror(BY["D1"])
        with tempfile.TemporaryDirectory() as d:
            code, out, err = self.run_cli(self.make_db(d, poisoned), "--at", self.ISO, "--spread", "0.40", clear=True)
            self.assertEqual(code, 0, out + err)
            self.assertIn("stop             4050.92", out)
            self.assertIn("4 hour candles open at 00:00, 04:00, 08:00 UTC and so on and daily candles at 00:00 UTC", out)

    def test_replay_only_sees_bars_closed_by_the_replay_time(self):
        with tempfile.TemporaryDirectory() as d:
            db = self.make_db(d)
            code, out, _ = self.run_cli(db, "--at", "2026-12-01T09:10:00Z", "--spread", "0.4", "--json", clear=True)
            j = json.loads(out)
            self.assertEqual(j["as_of"], epoch(2026, 12, 1, 9, 10))
            self.assertEqual(code, 1)
            self.assertIsNone(j["proposal"])

    def test_there_is_no_option_that_skips_or_loosens_a_gate(self):
        import argparse
        p = argparse.ArgumentParser()
        sub = p.add_subparsers()
        signals_cli.register(sub)
        opts = {o for a in sub.choices["signal"]._actions for o in a.option_strings}
        self.assertEqual(opts, {"-h", "--help", "--symbol", "--source", "--spread", "--at", "--json"},
                         "a new option on the signal command needs a deliberate decision: it must not skip or loosen a gate")


if __name__ == "__main__":
    unittest.main()
