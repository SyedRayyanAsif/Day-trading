"""Paper mode: every check is logged, a signal opens one paper trade, finished trades are recorded by themselves."""
import datetime as dt
import os
import tempfile
import unittest

from tests.test_research import CFG, CLOCK, T0, flat_m1, series_from
from xauusd import paper as P
from xauusd.config import load_instrument
from xauusd.data.timeframes import Candle
from xauusd.research import ideas as ID

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INS = load_instrument(os.path.join(HERE, "config", "instrument.json"))
IDEA = ID.Idea("mean_reversion", T0, "buy", stop_dist=6.0)


def bars_before(price=4000.0, n=30):
    return flat_m1(T0 - 60 * n, n, price)


class PaperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.book = P.Book(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, m1, now, idea=IDEA, tp=2.0, hold=60):
        return P.check(self.book, series_from(m1), CLOCK, CFG, INS, "mean_reversion", tp, hold, now, signal_idea=idea)

    def test_signal_shows_entry_stop_target_and_is_logged(self):
        doc = self.check(bars_before(), T0)
        self.assertEqual(doc["decision"], "BUY")
        self.assertAlmostEqual(doc["entry"], 4000.275)
        self.assertAlmostEqual(doc["stop"], 3994.0)
        self.assertAlmostEqual(doc["target"], 4012.0)
        self.assertEqual(doc["risk_usd"], round(5000 * CFG.risk_pct / 100, 2))
        self.assertLessEqual(doc["lots"] * (6.0 + 0.275 + 0.3) * 100, doc["risk_usd"])          # rounded down: the loss at the stop fits the budget
        self.assertEqual(len(self.book.signals()), 1)
        self.assertIsNotNone(self.book.open())

    def test_every_check_is_logged_including_no_trade(self):
        self.check(bars_before(), T0 + 0, idea=None)                                  # no setup
        self.check(bars_before(), T0 + 3600 * 6 + 60)                                 # stale: the last bar is hours old
        self.check(bars_before(), T0 + 3600 * 5, idea=None)
        s = self.book.signals()
        self.assertEqual([x["decision"] for x in s], ["NO TRADE"] * 3)
        self.assertIn("stale", s[1]["reason"])

    def test_outside_the_window_is_no_trade(self):
        late = T0 + 9 * 3600                                                           # 17:00 UTC
        doc = self.check(flat_m1(late - 1800, 30, 4000.0), late)
        self.assertEqual(doc["decision"], "NO TRADE")
        self.assertIn("window", doc["reason"])

    def test_target_is_recorded_by_itself(self):
        self.check(bars_before(), T0)
        later = bars_before() + flat_m1(T0, 5, 4000.0) + [Candle(T0 + 300, 4000.0, 4013.0, 3999.9, 4012.0)] + flat_m1(T0 + 360, 10, 4012.0)
        msg = P.settle(self.book, series_from(later), CLOCK, CFG, T0 + 3600)
        self.assertIn("CLOSED by target", msg)
        (t,) = self.book.trades()
        self.assertEqual(t["status"], "closed")
        self.assertGreater(t["r"], 1.7)
        self.assertAlmostEqual(t["pnl"], t["budget_usd"] * t["r"], delta=0.02)
        self.assertIsNone(self.book.open())
        self.assertEqual(self.book.balance(5000.0), round(5000.0 + t["pnl"], 2))

    def test_stop_is_minus_one_r_and_still_open_stays_open(self):
        self.check(bars_before(), T0)
        self.assertIsNone(P.settle(self.book, series_from(bars_before() + flat_m1(T0, 5, 4000.0)), CLOCK, CFG, T0 + 300))      # nothing decided yet
        self.assertIsNotNone(self.book.open())
        later = bars_before() + flat_m1(T0, 5, 4000.0) + [Candle(T0 + 300, 4000.0, 4000.1, 3990.0, 3991.0)] + flat_m1(T0 + 360, 10, 3991.0)
        P.settle(self.book, series_from(later), CLOCK, CFG, T0 + 3600)
        (t,) = self.book.trades()
        self.assertEqual(t["reason"], "stop")
        self.assertAlmostEqual(t["r"], -1.0, places=3)
        self.assertAlmostEqual(t["pnl"], -35.0, places=2)

    def test_a_trade_still_open_blocks_a_second_signal(self):
        self.check(bars_before(), T0)
        doc = self.check(bars_before(), T0 + 60, idea=ID.Idea("mean_reversion", T0 + 60, "sell", stop_dist=6.0))
        self.assertEqual(doc["decision"], "NO TRADE")
        self.assertIn("still open", doc["reason"])

    def test_same_signal_is_not_given_twice(self):
        self.check(bars_before(), T0)
        later = bars_before() + flat_m1(T0, 5, 4000.0) + [Candle(T0 + 300, 4000.0, 4013.0, 3999.9, 4012.0)] + flat_m1(T0 + 360, 10, 4012.0)
        P.settle(self.book, series_from(later), CLOCK, CFG, T0 + 3600)
        doc = self.check(flat_m1(T0 - 1800, 30 + 6, 4012.0), T0 + 180, idea=IDEA)
        self.assertEqual(doc["decision"], "NO TRADE")
        self.assertIn("already given", doc["reason"])

    def test_unfillable_order_is_recorded_as_not_filled(self):
        self.check(bars_before(), T0)
        gone = bars_before() + flat_m1(T0 + 1800, 5, 4000.0)                                                  # a 30 minute hole after the signal
        msg = P.settle(self.book, series_from(gone), CLOCK, CFG, T0 + 3600)
        self.assertIn("NOT FILLED", msg)
        self.assertEqual(self.book.trades()[0]["status"], "not filled")
        self.assertEqual(P.weekly(self.book.trades(), 5000.0), [])

    def test_weekly_summary(self):
        mk = lambda ts, pnl: {"status": "closed", "exit_ts": ts, "pnl": pnl, "r": pnl / 25.0}
        w = P.weekly([mk(T0, 25.0), mk(T0 + 3600, -25.0), mk(T0 + 7 * 86400, 50.0)], 5000.0)
        self.assertEqual([(r["trades"], r["wins"], r["net_pnl"]) for r in w], [(2, 1, 0.0), (1, 1, 50.0)])
        self.assertEqual(w[0]["win_rate"], 0.5)


if __name__ == "__main__":
    unittest.main()
