"""The `gold` command: 0.5 percent lots with a hard cap, one trade at a time, the news block, the two loss stop, the short output."""
import datetime as dt
import os
import tempfile
import unittest

from tests.test_paper import INS, bars_before
from tests.test_research import CFG, CLOCK, T0, series_from
from xauusd import gold_cli as G
from xauusd import paper as P
from xauusd.research import ideas as ID

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def idea(stop):
    return ID.Idea("mean_reversion", T0, "buy", stop_dist=stop)


class GoldTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.book = P.Book(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, stop, **kw):
        args = dict(risk_pct=0.5, max_lot=0.04, balance=5000.0)
        args.update(kw)
        return P.check(self.book, series_from(bars_before()), CLOCK, CFG, INS, "mean_reversion", 1.5, 60, T0, signal_idea=idea(stop), **args)

    def test_config_file_is_the_users_settings(self):
        g = G.GoldConfig(os.path.join(HERE, "config", "gold.json"))
        self.assertEqual((g.risk_pct, g.max_lot, g.max_losses, g.balance), (0.5, 0.04, 2, 5000.0))
        self.assertEqual([s[0] for s in g.strategies], ["current_signal", "range_breakout"])

    def test_lot_fits_half_a_percent_rounded_down(self):
        doc = self.check(6.0)
        self.assertEqual(doc["decision"], "BUY")
        self.assertEqual(doc["lots"], 0.03)
        self.assertLessEqual(doc["lots"] * (6.0 + 0.275 + 0.3) * 100, 25.0)                   # $25 is 0.5 percent of $5000
        self.assertLessEqual(doc["risk_usd"], 25.0)                                          # the loss at the stop, after rounding down
        self.assertGreater(doc["risk_usd"], 15.0)

    def test_lot_is_never_above_the_cap(self):
        doc = self.check(3.0)                                                                  # a tight stop would allow far more than 0.04
        self.assertEqual(doc["lots"], 0.04)
        self.assertIn("capped", doc["lots_note"])
        op = self.book.open()
        self.assertLess(op["budget_usd"], 25.0)                                                # the real risk is below the budget

    def test_stop_too_wide_for_the_smallest_lot_is_no_trade(self):
        doc = self.check(14.0)                                                                 # the 0.02 minimum lot would risk more than $25
        self.assertEqual(doc["decision"], "NO TRADE")
        self.assertIn("too wide", doc["reason"])
        self.assertIsNone(self.book.open())

    def test_one_trade_at_a_time(self):
        self.assertEqual(self.check(6.0)["decision"], "BUY")
        second = P.check(self.book, series_from(bars_before()), CLOCK, CFG, INS, "mean_reversion", 1.5, 60, T0 + 60,
                         signal_idea=ID.Idea("mean_reversion", T0 + 60, "sell", stop_dist=6.0), risk_pct=0.5, max_lot=0.04, balance=5000.0)
        self.assertEqual(second["decision"], "NO TRADE")
        self.assertIn("still open", second["reason"])

    def test_news_block_stops_the_trade(self):
        doc = self.check(6.0, extra_block=lambda now, hold: "news block: CPI soon")
        self.assertEqual(doc["decision"], "NO TRADE")
        self.assertEqual(doc["reason"], "news block: CPI soon")
        self.assertIsNone(self.book.open())

    def test_two_losses_today_and_only_today(self):
        day = int(dt.datetime(2026, 12, 8, 10, 0, tzinfo=dt.timezone.utc).timestamp())
        loss = lambda ts: {"status": "closed", "pnl": -20.0, "exit_ts": ts}
        for ts in (day, day + 600):
            self.book.log_trade(loss(ts))
        self.book.log_trade({"status": "closed", "pnl": 30.0, "exit_ts": day + 900})
        self.book.log_trade(loss(day - 86400))                                                 # yesterday's loss does not count today
        self.assertEqual(G.losses_today(self.book, day + 3600), 2)
        self.assertEqual(G.losses_today(self.book, day + 86400), 0)

    def test_output_is_only_side_entry_sl_tp_lot_and_validity(self):
        doc = self.check(6.0)
        text = G.render_trade(doc, T0 + 60, dt.timezone.utc)
        lines = text.splitlines()
        self.assertEqual(lines[0], "BUY")
        self.assertEqual([l.split()[0] for l in lines[1:]], ["entry", "SL", "TP", "lot", "valid"])
        self.assertIn("until", lines[-1])
        self.assertEqual(len(lines), 6)

    def test_sound_never_crashes(self):
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            G.alert()
        self.assertIn("\a", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
