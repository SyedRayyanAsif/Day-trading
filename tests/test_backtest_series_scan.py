"""Phase 9, stage 1: the in memory bars and the scan. The key promises: what the replay hands the engine is what a live call
would, nothing after the replayed minute can change the answer, and the speed ups change nothing."""
import dataclasses
import os
import tempfile
import unittest
from unittest import mock

from xauusd import signals_cli
from xauusd.backtest import scan as S
from xauusd.backtest import selfcheck
from xauusd.backtest.series import Series
from xauusd.data import htf, twelvedata
from xauusd.data.clock import MarketClock
from xauusd.data.store import CandleStore
from xauusd.data.timeframes import Candle, tf_seconds
from xauusd.errors import DataError
from xauusd.news.events import Coverage
from xauusd.news.store import NewsStore
from tests.backtest_helpers import make_ctx, news_sqlite, seed
from tests.signal_story import epoch
from tests.test_signal_engine import BY, CFG, CLOCK, END, M1, PARAMS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG_DIR = os.path.join(ROOT, "config")


def bars(n, tf="M1", start=0, step=None):
    step = step or tf_seconds(tf)
    return [Candle(start + i * step, 10.0 + i, 11.0 + i, 9.0 + i, 10.5 + i, 1.0, None) for i in range(n)]


class TestSeries(unittest.TestCase):
    def test_a_window_holds_only_bars_that_had_closed(self):
        s = Series({"M1": bars(10)})
        self.assertEqual([c.ts for c in s.window("M1", 300, 100)], [0, 60, 120, 180, 240])        # the bar at 240 closes exactly at 300
        self.assertEqual([c.ts for c in s.window("M1", 299, 100)], [0, 60, 120, 180])             # one second earlier it had not
        self.assertEqual(s.window("M1", 59, 100), [])

    def test_a_window_is_the_last_n_bars(self):
        s = Series({"M1": bars(10)})
        self.assertEqual([c.ts for c in s.window("M1", 600, 3)], [420, 480, 540])
        self.assertEqual(len(s.window("M1", 600, 100)), 10)

    def test_view_uses_the_trigger_length_for_m1_and_the_other_length_elsewhere(self):
        s = Series({"M1": bars(50), "M15": bars(50, "M15")})
        v = s.view(50 * 900, ["M1", "M15"], "M1", 7, 11)
        self.assertEqual((len(v["M1"]), len(v["M15"])), (7, 11))

    def test_first_after(self):
        s = Series({"M1": bars(5)})
        self.assertEqual(s.first_after("M1", 0), 0)
        self.assertEqual(s.first_after("M1", 1), 1)
        self.assertEqual(s.first_after("M1", 240), 4)
        self.assertIsNone(s.first_after("M1", 241))

    def test_load_needs_bars_and_names_the_fix(self):
        with tempfile.TemporaryDirectory() as d:
            store = CandleStore(os.path.join(d, "m.sqlite"))
            with self.assertRaises(DataError) as e:
                Series.load(store, "XAUUSD", twelvedata.SOURCE, CLOCK, END)
            self.assertIn("fetch-twelvedata", str(e.exception))

    def test_load_reads_the_store_and_builds_h4_and_d1_from_h1(self):
        with tempfile.TemporaryDirectory() as d:
            store = CandleStore(seed(d))
            s = Series.load(store, "XAUUSD", twelvedata.SOURCE, CLOCK, END)
            want = htf.build_htf(BY["H1"], ["H4", "D1"], END, CLOCK)
            self.assertEqual(s.bars["H4"], want["H4"])
            self.assertEqual(s.bars["D1"], want["D1"])
            self.assertEqual(s.bars["M1"], [c for c in M1 if c.ts + 60 <= END])

    def test_h4_and_d1_slices_equal_the_live_construction_at_many_moments(self):
        s = Series({"H1": BY["H1"], **htf.build_htf(BY["H1"], ["H4", "D1"], END, CLOCK)})
        for now in range(END - 6 * 86400, END + 1, 3 * 3600 + 900):
            for tf in ("H4", "D1"):
                per = tf_seconds(tf) // 3600
                h1 = [c for c in BY["H1"] if c.ts + 3600 <= now]
                live = htf.build_htf(h1[-CFG.bars_htf * per:], [tf], now, CLOCK)[tf][-CFG.bars_htf:]
                self.assertEqual(s.window(tf, now, CFG.bars_htf), live, (now, tf))

    def test_truncated_series_holds_nothing_later_and_rebuilds_h4_d1(self):
        with tempfile.TemporaryDirectory() as d:
            s = Series.load(CandleStore(seed(d)), "XAUUSD", twelvedata.SOURCE, CLOCK, END)
            now = END - 5 * 3600 - 17 * 60
            t = s.truncated(now, CLOCK)
            for tf in ("M1", "M15", "H1", "H4", "D1"):
                self.assertTrue(all(c.ts + tf_seconds(tf) <= now for c in t.bars[tf]), tf)
            self.assertEqual(t.window("H4", now, 50), s.window("H4", now, 50))
            self.assertEqual(t.window("M1", now, 600), s.window("M1", now, 600))


class TestScanEquivalence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.ctx = make_ctx(cls.tmp.name)
        cls.db = os.path.join(cls.tmp.name, "market.sqlite")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def live(self, now):
        store = CandleStore(self.db)
        return signals_cli.build_decision(self.db, store, "XAUUSD", twelvedata.SOURCE, 0.40, now).decision

    def test_the_replay_decision_is_the_live_decision_including_the_proposal(self):
        for now in (END, END - 5 * 60, END - 35 * 60, epoch(2026, 12, 1, 8, 50), epoch(2026, 11, 30, 14, 0)):
            a, b = S.evaluate_at(self.ctx, now), self.live(now)
            self.assertEqual(selfcheck.signature(a), selfcheck.signature(b), now)
        self.assertEqual(S.evaluate_at(self.ctx, END).decision, "BUY")

    def test_a_closed_market_minute_is_skipped(self):
        self.assertIsNone(S.evaluate_at(self.ctx, epoch(2026, 11, 28, 12, 0)))               # a Saturday

    def test_a_minute_with_a_short_m1_history_is_skipped(self):
        first = M1[0].ts
        self.assertIsNone(S.evaluate_at(self.ctx, first + 3 * 3600))                          # fewer than bars_m1 bars, and a Tuesday morning

    def test_remembering_the_analysis_changes_nothing(self):
        minutes = list(range(END - 40 * 60, END + 1, 60))
        with S.memoized_analysis():
            fast = [selfcheck.signature(S.evaluate_at(self.ctx, m)) for m in minutes]
        slow = [selfcheck.signature(S.evaluate_at(self.ctx, m)) for m in minutes]
        self.assertEqual(fast, slow)
        self.assertTrue(any(sig and sig[0] == "BUY" for sig in slow))

    def test_the_memo_is_removed_even_after_an_error(self):
        from xauusd import mtf
        orig = mtf.full_analysis
        with self.assertRaises(RuntimeError):
            with S.memoized_analysis():
                self.assertIsNot(mtf.full_analysis, orig)
                raise RuntimeError("boom")
        self.assertIs(mtf.full_analysis, orig)

    def test_nothing_after_the_minute_can_change_the_decision(self):
        r = selfcheck.lookahead_check(self.ctx, [END, END - 5 * 60, END - 35 * 60, epoch(2026, 12, 1, 8, 50), epoch(2026, 11, 30, 9, 0)])
        self.assertEqual(r["identical"], r["checked"], r)
        self.assertEqual(r["checked"], 5)

    def test_a_leaky_series_is_caught_by_the_look_ahead_check(self):
        class Leaky(Series):
            def window(self, tf, now, n):                                    # lets the engine see ten minutes into the future
                return super().window(tf, now + 600, n)
        leaky = Leaky(self.ctx.series.bars)
        ctx = dataclasses.replace(self.ctx, series=leaky)
        minutes = [END - 25 * 60, END - 20 * 60, END - 15 * 60, END - 12 * 60]
        r = selfcheck.lookahead_check(ctx, minutes)
        self.assertGreater(len(r["different_at"]), 0, "the check must flag an engine that sees the future")

    def test_sample_minutes_are_open_inside_the_period_and_include_the_extras(self):
        a, b = epoch(2026, 11, 30), epoch(2026, 12, 2)
        extra = [END, a - 60]
        m = selfcheck.sample_minutes(self.ctx, a, b, 10, 3, extra)
        self.assertIn(END, m)
        self.assertNotIn(a - 60, m)
        self.assertTrue(all(a <= x < b for x in m))
        self.assertEqual(m, selfcheck.sample_minutes(self.ctx, a, b, 10, 3, extra))             # seeded


class TestLazyUsd(unittest.TestCase):
    def test_it_computes_only_on_use_and_only_once(self):
        with mock.patch.object(S.usd, "usd_context", return_value={"conflict": "none"}) as m:
            u = S.LazyUsd(object(), object(), 123)
            self.assertTrue(u)
            self.assertEqual(m.call_count, 0)
            self.assertEqual(u.get("buy"), {"conflict": "none"})
            u.get("buy")
            self.assertEqual(m.call_count, 1)
            self.assertEqual(u.get("sell"), {"conflict": "none"})
            self.assertEqual(m.call_count, 2)
            self.assertEqual(m.call_args_list[0][0][2:], ("buy", 123))
            self.assertEqual(u.get("other", "x"), "x")


class TestNewsForTheReplay(unittest.TestCase):
    def test_the_shipped_history_loads_and_matches_the_dates_that_were_checked(self):
        ns = S.news_with_history(os.path.join(CFG_DIR, "nonexistent.sqlite"), os.path.join(CFG_DIR, S.HISTORY_CALENDAR))
        ev = ns.events(None, None, ["NFP", "CPI"])
        got = [(e.cls, e.day) for e in ev]
        self.assertEqual(got, [("NFP", "2026-08-07"), ("CPI", "2026-08-12"), ("NFP", "2026-09-04"), ("CPI", "2026-09-11"), ("NFP", "2026-10-02"),
                               ("CPI", "2026-10-14"), ("NFP", "2026-11-06"), ("CPI", "2026-11-10"), ("NFP", "2026-12-04")])
        import datetime as dt
        for e in ev:
            self.assertEqual(dt.datetime.fromtimestamp(e.ts, dt.timezone.utc).strftime("%M:%S"), "30:00")       # 08:30 New York, a half hour mark
            self.assertEqual(e.status, "inferred")
            self.assertEqual(e.tz, "America/New_York")
        self.assertTrue(all(dt.date.fromisoformat(e.day).weekday() < 5 for e in ev))
        self.assertTrue(all(dt.date.fromisoformat(e.day).weekday() == 4 for e in ev if e.cls == "NFP"))         # the jobs report is a Friday
        # 08:30 New York is 12:30 UTC in summer time and 13:30 UTC in winter time
        hours = {e.day: dt.datetime.fromtimestamp(e.ts, dt.timezone.utc).hour for e in ev}
        self.assertEqual(hours["2026-08-07"], 12)
        self.assertEqual(hours["2026-12-04"], 13)

    def test_the_history_is_added_next_to_the_live_manual_calendar_not_over_it(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "news.sqlite")
            ns = NewsStore(path)
            from xauusd.news.manual import load_manual
            m = load_manual(os.path.join(CFG_DIR, "calendar_manual.json"))
            ns.replace_source("manual", m.parsed.events, m.parsed.coverage, 0)
            ns.close()
            merged = S.news_with_history(path, os.path.join(CFG_DIR, S.HISTORY_CALENDAR))
            days = {e.day for e in merged.events(None, None, ["NFP", "CPI"])}
            self.assertTrue({"2026-08-07", "2026-12-10", "2027-01-08"} <= days)
            for cls in ("NFP", "CPI"):
                spans = sorted((c.start_ts, c.end_ts) for c in merged.coverage(cls))
                self.assertEqual(len(spans), 2)
                self.assertEqual(spans[0][1], spans[1][0], "the history ends exactly where the live calendar begins")

    def test_the_history_loaded_twice_does_not_duplicate(self):
        ns = S.news_with_history(":nonexistent:", os.path.join(CFG_DIR, S.HISTORY_CALENDAR))
        m = __import__("xauusd.news.manual", fromlist=["x"]).load_manual(os.path.join(CFG_DIR, S.HISTORY_CALENDAR))
        ns.merge_source(m.parsed.events, m.parsed.coverage, 0)
        self.assertEqual(len(ns.events(None, None, ["NFP", "CPI"])), 9)

    def test_gaps_in_required_coverage_are_named(self):
        with tempfile.TemporaryDirectory() as d:
            ctx = make_ctx(d)
            a, b = epoch(2026, 6, 1), epoch(2026, 8, 1)
            self.assertEqual(S.coverage_gaps(ctx.news, ctx.news_cfg, a, b), [])
            far = epoch(2027, 12, 1)
            gaps = S.coverage_gaps(ctx.news, ctx.news_cfg, a, far)
            self.assertEqual(len(gaps), 4)
            self.assertTrue(all("covered up to 2027-06-01" in g for g in gaps))
            self.assertTrue(any(g.startswith("FOMC") for g in gaps))

    def test_scan_refuses_a_period_the_calendar_does_not_cover(self):
        with tempfile.TemporaryDirectory() as d:
            ctx = make_ctx(d)
            with self.assertRaises(DataError) as e:
                S.scan(ctx, epoch(2027, 11, 1), epoch(2027, 11, 2))
            self.assertIn("does not cover", str(e.exception))
            self.assertIn("calendar_history_2026.json", str(e.exception))

    def test_scan_needs_whole_minutes_and_a_period(self):
        with tempfile.TemporaryDirectory() as d:
            ctx = make_ctx(d)
            for a, b in ((1, 120), (60, 121), (120, 60), (60, 60)):
                with self.assertRaises(ValueError):
                    S.scan(ctx, a, b)


class TestScanRange(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.ctx = make_ctx(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_it_finds_the_proposal_and_counts_why_other_minutes_died(self):
        t0, t1 = END - 60 * 60, END + (CFG.max_data_age_s + 300)
        props, f = S.scan_range(self.ctx, t0, t1)
        self.assertTrue(props, "the BUY story has a proposal in its last hour")
        self.assertTrue(all(p["direction"] == "BUY" for p in props))
        self.assertEqual(f["minutes"], (t1 - t0) // 60)
        self.assertEqual(f["proposals"], len(props))
        self.assertGreater(f["all_gates_ok"], 0)
        self.assertIn("data complete and fresh", f["failed_gates"])                       # after the story ends the bars go stale
        self.assertIn("proposal", f["candidate_states"])

    def test_parallel_and_serial_scans_agree(self):
        t0, t1 = END - 90 * 60, END + 10 * 60
        with mock.patch.object(S, "chunks", lambda a, b, days=2: [(x, min(x + 1800, b)) for x in range(a, b, 1800)]):
            s_props, s_f = S.scan(self.ctx, t0, t1, workers=1)
            p_props, p_f = S.scan(self.ctx, t0, t1, workers=2)
        self.assertEqual([p["fingerprint"] for p in s_props], [p["fingerprint"] for p in p_props])
        self.assertEqual(S.merge_funnels([s_f]), S.merge_funnels([p_f]))
        self.assertTrue(s_props)

    def test_chunks_cover_the_period_exactly_once(self):
        ch = S.chunks(600, 600 + 5 * 86400 + 120)
        self.assertEqual(ch[0][0], 600)
        self.assertEqual(ch[-1][1], 600 + 5 * 86400 + 120)
        self.assertTrue(all(a[1] == b[0] for a, b in zip(ch, ch[1:])))

    def test_merge_funnels_adds_everything(self):
        from collections import Counter
        a = {"minutes": 2, "skipped": 1, "all_gates_ok": 1, "proposals": 0, "failed_gates": Counter({"x": 2}), "candidate_states": Counter({"idle": 3})}
        b = {"minutes": 5, "skipped": 0, "all_gates_ok": 4, "proposals": 2, "failed_gates": Counter({"x": 1, "y": 1}), "candidate_states": Counter({"idle": 1, "proposal": 2})}
        m = S.merge_funnels([a, b])
        self.assertEqual((m["minutes"], m["skipped"], m["all_gates_ok"], m["proposals"]), (7, 1, 5, 2))
        self.assertEqual(m["failed_gates"], {"x": 3, "y": 1})
        self.assertEqual(m["candidate_states"], {"idle": 4, "proposal": 2})


if __name__ == "__main__":
    unittest.main()
