"""The market brief: trend reading per timeframe, levels, dollar and news lean, the overall score, the text, and the command run offline."""
import argparse
import datetime as dt
import math
import os
import tempfile
import unittest

from xauusd import brief as B
from xauusd import brief_cli as BC
from xauusd import gold_cli as G
from xauusd.data.store import CandleStore
from xauusd.data.timeframes import Candle
from xauusd.news import interpret
from xauusd.news.config import load_news_config

UTC = dt.timezone.utc
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NEWS = load_news_config(os.path.join(HERE, "config", "news.json"))
NOW = int(dt.datetime(2026, 12, 9, 9, 0, tzinfo=UTC).timestamp())          # a Wednesday 09:00 UTC


def bars(n, drift, step=300, amp=2.0, base=4000.0, end=NOW):
    """Zigzag bars with a steady drift. Ends just before `end`."""
    out = []
    start = end - n * step
    for i in range(n):
        c = base + drift * i + amp * math.sin(i / 3.0)
        o = base + drift * (i - 1) + amp * math.sin((i - 1) / 3.0)
        out.append(Candle(start + i * step, o, max(o, c) + 0.3, min(o, c) - 0.3, c))
    return out


def trio(drift):
    return {"M5": bars(400, drift, 300), "M15": bars(400, drift, 900), "H1": bars(400, drift, 3600)}


def reader(cls, f, p, a):
    return interpret.interpret(NEWS, cls, f, p, a)


class TimeframeTests(unittest.TestCase):
    def test_uptrend_reads_bullish(self):
        v = B.tf_view(bars(400, 0.3), "M15")
        self.assertTrue(v["ok"])
        self.assertEqual((v["trend"], v["lean"]), ("up", "bullish"))

    def test_downtrend_reads_bearish(self):
        v = B.tf_view(bars(400, -0.3), "M15")
        self.assertEqual((v["trend"], v["lean"]), ("down", "bearish"))

    def test_too_few_bars_gives_no_reading(self):
        v = B.tf_view(bars(20, 0.3), "H1")
        self.assertFalse(v["ok"])
        self.assertIn("need", v["why"])

    def test_unclear_structure_is_never_called_a_direction(self):
        v = B.tf_view(bars(400, 0.3, amp=0.0), "M5")          # a straight line has no swings, so no structure
        self.assertEqual(v["trend"], "none")
        self.assertEqual(v["lean"], "neutral")
        self.assertGreaterEqual(v["score"], 2)                 # the averages alone would have said bullish


class LevelTests(unittest.TestCase):
    def test_previous_day_levels_use_only_the_last_full_day(self):
        h1 = bars(72, 0.0, 3600, amp=5.0)
        pd = B.prev_day_levels(h1, NOW)
        self.assertEqual(pd["day"], "2026-12-08")
        self.assertGreater(pd["high"], pd["low"])

    def test_nearest_levels_straddle_the_price(self):
        views = {"H1": {"ok": True, "swing_high": 4020.0, "swing_low": 3990.0},
                 "M15": {"ok": True, "swing_high": 4012.0, "swing_low": 3996.0}}
        lv = B.nearest_levels(4005.0, views, {"high": 4030.0, "low": 3980.0})
        self.assertEqual(lv["resistance"]["price"], 4012.0)
        self.assertEqual(lv["support"]["price"], 3996.0)
        self.assertEqual(lv["resistance"]["distance"], 7.0)

    def test_no_levels_is_none_not_a_guess(self):
        lv = B.nearest_levels(4005.0, {}, {"high": None, "low": None})
        self.assertEqual(lv, {"resistance": None, "support": None})


class UsdTests(unittest.TestCase):
    def test_rising_dollar_and_yield_is_bearish_for_gold(self):
        u = B.usd_lean({"dxy_state": "rising", "yield_state": "rising"})
        self.assertEqual((u["lean"], u["score"]), ("bearish", -2))

    def test_falling_both_is_bullish(self):
        self.assertEqual(B.usd_lean({"dxy_state": "falling", "yield_state": "falling"})["lean"], "bullish")

    def test_one_signal_is_not_enough(self):
        self.assertEqual(B.usd_lean({"dxy_state": "rising", "yield_state": "flat"})["lean"], "neutral")

    def test_missing_data_is_neutral_with_a_reason(self):
        u = B.usd_lean(None)
        self.assertEqual(u["lean"], "neutral")
        self.assertIn("fetch-macro", u["why"][0])

    def test_a_broken_correlation_is_flagged(self):
        u = B.usd_lean({"dxy_state": "rising", "yield_state": "rising", "gold_dxy_correlation": 0.3})
        self.assertIn("trust this part less", u["note"])


class NewsTests(unittest.TestCase):
    def upcoming(self):
        return [{"cls": "NFP", "ts": NOW + 30 * 86400, "title": "Employment Situation"}, {"cls": "CPI", "ts": NOW + 20 * 3600, "title": "CPI"}]

    def test_next_release_and_scenario_before_the_figure(self):
        n = B.news_view(NEWS.raw, self.upcoming(), [], NOW, reader)
        self.assertEqual(n["next"]["cls"], "CPI")
        self.assertEqual(n["next"]["hours"], 20.0)
        self.assertIn("reads bearish", n["scenario"])
        self.assertIsNone(n["reading"])

    def test_nfp_above_forecast_reads_bearish(self):
        rec = [{"cls": "NFP", "ts": NOW - 3600, "title": "NFP", "forecast": 100.0, "previous": 80.0, "actual": 180.0}]
        n = B.news_view(NEWS.raw, [], rec, NOW, reader)
        self.assertEqual(n["reading"]["lean"], "bearish")

    def test_nfp_below_forecast_reads_bullish(self):
        rec = [{"cls": "NFP", "ts": NOW - 3600, "title": "NFP", "forecast": 100.0, "previous": 80.0, "actual": 20.0}]
        self.assertEqual(B.news_view(NEWS.raw, [], rec, NOW, reader)["reading"]["lean"], "bullish")

    def test_in_line_is_neutral(self):
        rec = [{"cls": "NFP", "ts": NOW - 3600, "title": "NFP", "forecast": 100.0, "previous": 80.0, "actual": 110.0}]
        self.assertEqual(B.news_view(NEWS.raw, [], rec, NOW, reader)["reading"]["lean"], "neutral")

    def test_no_forecast_means_no_reading_and_a_note(self):
        rec = [{"cls": "CPI", "ts": NOW - 3600, "title": "CPI", "forecast": None, "previous": 0.4, "actual": 0.3}]
        n = B.news_view(NEWS.raw, [], rec, NOW, reader)
        self.assertEqual(n["reading"]["lean"], "neutral")
        self.assertIn("no forecast", " ".join(n["reading"]["why"]))

    def test_an_old_release_is_not_read(self):
        rec = [{"cls": "NFP", "ts": NOW - 60 * 3600, "title": "NFP", "forecast": 100.0, "previous": 80.0, "actual": 180.0}]
        n = B.news_view(NEWS.raw, [], rec, NOW, reader)
        self.assertIsNone(n["reading"])
        self.assertTrue(n["notes"])


class OverallTests(unittest.TestCase):
    def test_all_timeframes_up_is_bullish(self):
        b = B.build(trio(0.3), None, B.news_view(NEWS.raw, [], [], NOW, reader), NOW)
        self.assertEqual(b["technical"]["lean"], "bullish")
        self.assertEqual(b["overall"]["lean"], "mixed")             # technical alone is 2 points, three are needed

    def test_technical_plus_dollar_agree_is_a_lean(self):
        usd = {"dxy_state": "falling", "yield_state": "falling"}
        b = B.build(trio(0.3), usd, B.news_view(NEWS.raw, [], [], NOW, reader), NOW)
        self.assertEqual(b["overall"]["lean"], "bullish")

    def test_conflict_between_technical_and_news_stays_mixed(self):
        rec = [{"cls": "NFP", "ts": NOW - 3600, "title": "NFP", "forecast": 100.0, "previous": 80.0, "actual": 180.0}]
        b = B.build(trio(0.3), None, B.news_view(NEWS.raw, [], rec, NOW, reader), NOW)
        self.assertEqual(b["overall"]["lean"], "mixed")
        self.assertEqual(b["overall"]["parts"]["news"], -2)

    def test_h1_down_with_m5_up_follows_the_higher_timeframe(self):
        by = {"M5": bars(400, 0.3, 300), "M15": bars(400, -0.3, 900), "H1": bars(400, -0.3, 3600)}
        self.assertEqual(B.build(by, None, B.news_view(NEWS.raw, [], [], NOW, reader), NOW)["technical"]["lean"], "bearish")

    def test_missing_timeframe_is_reported_not_guessed(self):
        by = {"M5": bars(400, 0.3, 300), "M15": bars(400, 0.3, 900), "H1": []}
        b = B.build(by, None, B.news_view(NEWS.raw, [], [], NOW, reader), NOW)
        self.assertFalse(b["views"]["H1"]["ok"])
        self.assertIn("no reading", B.render(b, UTC))


class RenderTests(unittest.TestCase):
    def brief(self):
        up = [{"cls": "NFP", "ts": NOW + 86400, "title": "Employment Situation"}]
        return B.build(trio(0.3), {"dxy_state": "falling", "yield_state": "flat"}, B.news_view(NEWS.raw, up, [], NOW, reader), NOW)

    def test_text_has_every_section_and_the_disclaimer(self):
        t = B.render(self.brief(), UTC, signal_text="NO TRADE", window_note="open")
        for word in ("Overall lean", "Trend", "Levels", "Dollar and yields", "News and NFP", "Signal", "Not financial advice", "NFP at"):
            self.assertIn(word, t)

    def test_no_dashes_as_punctuation(self):
        t = B.render(self.brief(), UTC, signal_text="NO TRADE")
        self.assertNotIn("—", t)
        self.assertNotIn("–", t)
        self.assertNotIn(" - ", t)

    def test_changes_reports_a_flip(self):
        a = self.brief()
        b = B.build(trio(-0.3), None, B.news_view(NEWS.raw, [], [], NOW, reader), NOW)
        c = B.changes(a, b)
        self.assertTrue(any("overall lean changed" in x for x in c) or any("lean changed" in x for x in c))
        self.assertEqual(B.changes(None, b), [])
        self.assertEqual(B.changes(b, b), [])


class CommandTests(unittest.TestCase):
    def test_runs_offline_on_an_empty_store_and_says_why_there_is_no_signal(self):
        with tempfile.TemporaryDirectory() as d:
            a = argparse.Namespace(db=os.path.join(d, "market.sqlite"), symbol="XAUUSD", source="twelvedata", state=os.path.join(d, "brief"),
                                   gold_state=os.path.join(d, "gold"), no_refresh=True, no_signal=False, refresh_news=False, every=None, json=False)
            store = CandleStore(a.db)
            try:
                b = BC.run_once(a, store)
                text = BC.show(a, b)
                prev = BC.save(a, b)
            finally:
                store.close()
            self.assertIsNone(prev)
            self.assertIn("no reading", text)
            self.assertIn("NO TRADE", text)
            self.assertTrue(os.path.exists(os.path.join(d, "brief", "last.json")))
            self.assertEqual(b["overall"]["lean"], "mixed")

    def test_signal_can_be_switched_off(self):
        with tempfile.TemporaryDirectory() as d:
            a = argparse.Namespace(db=os.path.join(d, "market.sqlite"), symbol="XAUUSD", source="twelvedata", state=os.path.join(d, "brief"),
                                   gold_state=os.path.join(d, "gold"), no_refresh=True, no_signal=True, refresh_news=False, every=None, json=False)
            store = CandleStore(a.db)
            try:
                text = BC.show(a, BC.run_once(a, store))
            finally:
                store.close()
            self.assertNotIn("\nSignal\n", text)


if __name__ == "__main__":
    unittest.main()
