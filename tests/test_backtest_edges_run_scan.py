"""Phase 9, exact edges of the scan, the self check and the period runner: chunk boundaries, calendar coverage boundaries, the
funnel counts against an independent count, the analysis memo, the progress lines, and the numbers a report shows."""
import os
import re
import tempfile
import unittest
from collections import Counter
from types import SimpleNamespace
from unittest import mock

from xauusd.backtest import run as R
from xauusd.backtest import scan as S
from xauusd.backtest import selfcheck
from xauusd.backtest.sim import Attempt, SimResult, Trade
from xauusd.data import twelvedata
from xauusd.data.timeframes import Candle
from xauusd import mtf
from xauusd.news.events import Coverage
from xauusd.news.store import NewsStore
from tests.backtest_helpers import make_ctx, seed
from tests.signal_story import epoch
from tests.test_backtest_run_cli import BCFG, RISK, story_with_continuation
from tests.test_signal_engine import CFG, END

DAY = 86400


class TestChunks(unittest.TestCase):
    def test_two_day_chunks_end_at_the_period_end(self):
        self.assertEqual(S.chunks(0, 5 * DAY), [(0, 2 * DAY), (2 * DAY, 4 * DAY), (4 * DAY, 5 * DAY)])
        self.assertEqual(S.chunks(0, 4 * DAY), [(0, 2 * DAY), (2 * DAY, 4 * DAY)])
        self.assertEqual(S.chunks(0, 60), [(0, 60)])

    def test_the_number_of_days_can_be_given(self):
        self.assertEqual(S.chunks(0, 7 * DAY, 3), [(0, 3 * DAY), (3 * DAY, 6 * DAY), (6 * DAY, 7 * DAY)])
        self.assertEqual(S.chunks(0, 7 * DAY, 1)[1], (DAY, 2 * DAY))


class TestCoverageEdges(unittest.TestCase):
    def store(self, spans):
        ns = NewsStore(":memory:")
        ns.merge_source([], [Coverage("fed", "NFP", a, b, "inferred", "t") for a, b in spans], 0)
        return ns

    CFG = SimpleNamespace(classes={"NFP": SimpleNamespace(required=True, title="Jobs report"), "X": SimpleNamespace(required=False, title="Optional")})

    def gaps(self, spans, start=1000, end=2000):
        return S.coverage_gaps(self.store(spans), self.CFG, start, end)

    def test_coverage_that_starts_exactly_at_the_start_and_ends_exactly_at_the_end_is_enough(self):
        self.assertEqual(self.gaps([(1000, 2000)]), [])
        self.assertEqual(self.gaps([(500, 2500)]), [])

    def test_one_second_short_at_either_end_is_a_gap(self):
        self.assertEqual(len(self.gaps([(1001, 2000)])), 1)
        self.assertEqual(len(self.gaps([(1000, 1999)])), 1)

    def test_adjacent_spans_leave_no_hole_and_a_hole_between_spans_is_one(self):
        self.assertEqual(self.gaps([(1000, 1500), (1500, 2000)]), [])
        self.assertEqual(len(self.gaps([(1000, 1500), (1501, 2000)])), 1)
        self.assertEqual(self.gaps([(1200, 2000), (900, 1300)]), [])                   # given out of order, overlapping

    def test_the_message_names_the_class_and_how_far_the_cover_goes(self):
        (g,) = self.gaps([(epoch(2026, 1, 1), epoch(2026, 6, 1))], epoch(2026, 5, 1), epoch(2026, 7, 1))
        self.assertEqual(g, "NFP (Jobs report) is covered up to 2026-06-01 only")

    def test_a_class_that_is_not_required_is_ignored_and_no_cover_at_all_is_a_gap(self):
        self.assertEqual(self.gaps([]), ["NFP (Jobs report) is covered up to 1970-01-01 only"])


class TestMemoAndFunnel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.ctx = make_ctx(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def candles(self, n, start=0, step=900):
        return [Candle(start + i * step, 10.0, 11.0, 9.0, 10.0, 1.0, None) for i in range(n)]

    def test_the_same_window_is_analysed_once_and_a_different_one_again(self):
        calls = []

        def fake(candles, tf, p=None, clock=None):
            calls.append((tf, candles[0].ts, candles[-1].ts, len(candles)))
            return {"n": len(calls)}

        with mock.patch.object(mtf, "full_analysis", fake):
            with S.memoized_analysis():
                a = self.candles(5)
                first = mtf.full_analysis(a, "M15")
                self.assertIs(mtf.full_analysis(a, "M15"), first)                        # remembered
                self.assertEqual(len(calls), 1)
                mtf.full_analysis(self.candles(5, start=900), "M15")                      # one bar later
                self.assertEqual(len(calls), 2)
                mtf.full_analysis(self.candles(6), "M15")                                 # the same start, a longer window ending later
                self.assertEqual(len(calls), 3)
                changed_start = self.candles(5)
                changed_start[0] = Candle(-900, 10.0, 11.0, 9.0, 10.0, 1.0, None)         # only the first bar differs
                mtf.full_analysis(changed_start, "M15")
                self.assertEqual(len(calls), 4)
                mtf.full_analysis(self.candles(5), "H1")                                  # another timeframe has its own entry
                self.assertEqual(len(calls), 5)
                mtf.full_analysis(self.candles(5), "M15")                                 # only the latest per timeframe is kept
                self.assertEqual(len(calls), 6)

    def test_the_funnel_equals_an_independent_count_of_the_same_minutes(self):
        t0, t1 = END - 40 * 60, END + CFG.max_data_age_s + 300
        props, f = S.scan_range(self.ctx, t0, t1)
        minutes = skipped = ok = nprops = 0
        failed, states = Counter(), Counter()
        for now in range(t0, t1, 60):
            minutes += 1
            d = S.evaluate_at(self.ctx, now)
            if d is None:
                skipped += 1
                continue
            for g in d.failed:
                failed[g.name] += 1
            if not d.failed:
                ok += 1
                for c in d.candidates:
                    states[c.state] += 1
            if d.proposal is not None:
                nprops += 1
        self.assertEqual((f["minutes"], f["skipped"], f["all_gates_ok"], f["proposals"]), (minutes, skipped, ok, nprops))
        self.assertEqual(f["failed_gates"], failed)
        self.assertEqual(f["candidate_states"], states)
        self.assertEqual(len(props), nprops)
        self.assertGreater(ok, 0)
        self.assertGreater(len(failed), 0)

    def test_minutes_with_a_short_history_are_counted_as_skipped_exactly_once_each(self):
        first = self.ctx.series.bars["M1"][0].ts
        t0, t1 = first, first + 640 * 60                                                 # the first 600 minutes cannot fill the M1 window
        props, f = S.scan_range(self.ctx, t0, t1)
        independent = sum(1 for now in range(t0, t1, 60) if S.evaluate_at(self.ctx, now) is None)
        self.assertGreater(independent, 500)
        self.assertEqual((f["minutes"], f["skipped"]), (640, independent))

    def test_progress_lines_show_each_chunks_own_start_and_end_dates_in_both_modes(self):
        spans = [(epoch(2026, 11, 30, 22), epoch(2026, 12, 1, 2)), (epoch(2026, 12, 1, 2), epoch(2026, 12, 2, 2))]
        empty = S.merge_funnels([])
        for workers in (1, 2):
            lines = []
            with mock.patch.object(S, "chunks", lambda a, b, days=2: spans), mock.patch.object(S, "scan_range", return_value=([], empty)):
                S.scan(self.ctx, spans[0][0], spans[-1][1], workers=workers, log=lines.append)
            self.assertEqual(len(lines), 2)
            self.assertRegex(lines[0], r"^scanned 2026-11-30 to 2026-12-01: 0 proposals in \d+ s$")
            self.assertRegex(lines[1], r"^scanned 2026-12-01 to 2026-12-02: 0 proposals in \d+ s$")

    def test_progress_lines_name_the_chunk_the_proposals_and_the_seconds_in_both_modes(self):
        t0, t1 = END - 60 * 60, END + 60
        for workers in (1, 2):
            lines = []
            with mock.patch.object(S, "chunks", lambda a, b, days=2: [(x, min(x + 1800, b)) for x in range(a, b, 1800)]):
                props, _ = S.scan(self.ctx, t0, t1, workers=workers, log=lines.append)
            self.assertEqual(len(lines), 3)
            pat = re.compile(r"^scanned (\d{4}-\d\d-\d\d) to (\d{4}-\d\d-\d\d): (\d+) proposals in (\d+) s$")
            got = [pat.match(x) for x in lines]
            self.assertTrue(all(got), lines)
            self.assertEqual(sum(int(m.group(3)) for m in got), len(props))
            self.assertTrue(all(int(m.group(4)) < 600 for m in got), lines)               # seconds spent, not a clock reading
            self.assertEqual(got[0].group(1), "2026-12-01")

    def test_the_default_context_adds_the_hand_entered_history_and_history_false_does_not(self):
        with tempfile.TemporaryDirectory() as d:
            db = seed(d)
            os.remove(os.path.join(d, "news.sqlite"))                                    # no live calendar at all, so only the history can fill it
            with_history = S.load_context(db, "XAUUSD", twelvedata.SOURCE, 0.4, END + 3600)
            self.assertEqual(len(with_history.news.events(None, None, ["NFP", "CPI"])), 9)
            without = S.load_context(db, "XAUUSD", twelvedata.SOURCE, 0.4, END + 3600, history=False)
            self.assertEqual(len(without.news.events(None, None, ["NFP", "CPI"])), 0)


class TestSampleMinutesEdges(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.ctx = make_ctx(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_with_room_to_spare_every_open_minute_is_taken(self):
        a, b = epoch(2026, 12, 1, 9), epoch(2026, 12, 1, 12)
        self.assertEqual(selfcheck.sample_minutes(self.ctx, a, b, 10 ** 6, 1), list(range(a, b, 60)))

    def test_an_extra_minute_exactly_at_the_start_counts_and_exactly_at_the_end_does_not(self):
        a, b = epoch(2026, 12, 1, 9), epoch(2026, 12, 1, 12)
        got = selfcheck.sample_minutes(self.ctx, a, b, 0, 1, [a, b, a - 1, b - 1])
        self.assertEqual(got, [a, b - 1])

    def test_the_number_sampled_is_the_number_asked_for(self):
        a, b = epoch(2026, 12, 1, 9), epoch(2026, 12, 1, 12)
        self.assertEqual(len(selfcheck.sample_minutes(self.ctx, a, b, 7, 1)), 7)


class TestRunEdges(unittest.TestCase):
    def test_a_period_ending_at_midnight_does_not_include_that_day_and_one_second_more_does(self):
        self.assertEqual(R.weekdays(epoch(2026, 12, 7), epoch(2026, 12, 8)), ["2026-12-07"])
        self.assertEqual(R.weekdays(epoch(2026, 12, 7), epoch(2026, 12, 8) + 1), ["2026-12-07", "2026-12-08"])

    def test_the_end_of_the_data_is_the_minute_after_the_last_bar(self):
        with tempfile.TemporaryDirectory() as d:
            ctx = make_ctx(d)
            self.assertEqual(R.data_end(ctx), ctx.series.bars["M1"][-1].ts + 60)

    def test_a_trade_is_written_with_four_places_of_r_and_one_of_hold_minutes(self):
        t = Trade("x", 1, END, "buy", "OB", 70.0, 0.04, END + 60, 4055.1, 4050.9, 4073.8, END + 155, 4060.0, "time", 1.0, 3.0, "f")
        d = R.trade_dict(t)
        self.assertEqual((d["r"], d["hold_min"]), (0.3333, 1.6))                         # 1 / 3, and 95 seconds
        self.assertEqual((d["pnl"], d["side"], d["fingerprint"]), (1.0, "buy", "f"))

    def test_the_sensitivity_rows_count_passed_and_breached_attempts_and_show_zero_for_no_trades(self):
        att = [Attempt(1, 0, [], "passed"), Attempt(2, 1, [], "breached"), Attempt(3, 2, [], "open"), Attempt(4, 3, [], "open"), Attempt(5, 4, [], "passed")]
        fake = SimResult([], att, 0, Counter(), 0, R.Costs())
        with mock.patch.object(R, "simulate_period", return_value=fake):
            b = BCFG.with_values(sens_spreads=[0.3], sens_delays_s=[60], sens_stop_slips=[0.3], sens_holds_min=[120], sens_risk_pcts=[0.7])
            rows = R.sensitivity(None, [], 0, R.Costs(), b, RISK, 120, 5000.0)
        self.assertEqual([r["knob"] for r in rows], ["execution spread", "order delay (s)", "stop slippage", "max hold (min)", "risk per trade (%)"])
        row = rows[0]
        self.assertEqual((row["knob"], row["value"], row["trades"], row["net_pnl"], row["passed"], row["breached"]), ("execution spread", 0.3, 0, 0.0, 2, 1))


class TestRunPeriodDefaults(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.ctx = story_with_continuation(make_ctx(cls.tmp.name))
        cls.t0, cls.t1 = END - 3600, END + 600
        cls.res = R.run_period(cls.ctx, "dev", cls.t0, cls.t1, BCFG, RISK, spread=0.40)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_sensitivity_is_off_unless_asked_for(self):
        self.assertNotIn("sensitivity", self.res)

    def test_the_shuffle_test_uses_the_settings_seed_plus_six(self):
        self.assertEqual(self.res["shuffle"]["seed"], BCFG.seed + 6)
        self.assertEqual(self.res["shuffle"]["runs"], BCFG.shuffle_runs)

    def test_the_first_attempt_is_dated_at_the_start_of_the_period_and_an_open_one_has_no_end(self):
        a = self.res["attempts"][0]
        self.assertEqual(a["start"], R.iso(self.t0))
        self.assertEqual((a["index"], a["result"], a["end"]), (1, "open", None))
        self.assertEqual(a["trades"], len(self.res["trades"]))
        self.assertEqual(a["end_balance"], self.res["summary"]["final_balance"])

    def test_the_period_is_described_in_whole_minutes_and_weekdays(self):
        self.assertEqual((self.res["from"], self.res["to"], self.res["weekdays"]), (R.iso(self.t0), R.iso(self.t1), 1))
        self.assertEqual((self.res["starting_balance"], self.res["hold_minutes"]), (5000.0, self.ctx.cfg.max_hold_minutes))


if __name__ == "__main__":
    unittest.main()
