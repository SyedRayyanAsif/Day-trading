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


def idea(stop, ts=T0):
    return ID.Idea("mean_reversion", ts, "buy", stop_dist=stop)


class GoldTests(unittest.TestCase):
    def setUp(self):
        self.n = 0
        self.tmp = tempfile.TemporaryDirectory()
        self.book = P.Book(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def next(self):
        self.n += 1
        return self.n

    def gcfg(self):
        return G.GoldConfig(os.path.join(HERE, "config", "gold.json"))

    def check(self, stop, tp=2.0, **kw):
        g = self.gcfg()
        args = dict(sizer=G.make_sizer(g, CFG, INS), max_stop=g.sl_max_pips * g.pip, tp_min_dist=g.tp_min_pips * g.pip)
        args.update(kw)
        return P.check(self.book, series_from(bars_before()), CLOCK, CFG, INS, "mean_reversion", tp, 60, T0, signal_idea=idea(stop, T0 - 60 * self.next()), **args)

    def test_config_file_is_the_users_settings(self):
        g = self.gcfg()
        self.assertEqual((g.sl_max_pips, g.tp_min_pips, g.lot_min, g.lot_max, g.max_losses, g.balance), (100, 100, 0.02, 0.05, 2, 5000.0))
        self.assertEqual(g.risk_cap_pct, 0.5)
        self.assertEqual([(s[0], s[1]) for s in g.strategies], [("current_signal", 3.0), ("range_breakout", 2.0)])

    def test_lot_is_the_largest_from_005_to_002_that_fits_25_dollars(self):
        for stop, lots in ((4.0, 0.05), (5.0, 0.04), (7.0, 0.03), (10.0, 0.02)):
            self.book.set_open(None)
            doc = self.check(stop, tp=2.0)
            self.assertEqual((doc["decision"], doc["lots"]), ("BUY", lots), stop)
            self.assertLessEqual(doc["risk_usd"], 25.0)                                        # never above $25, counting the spread and slippage
            self.assertAlmostEqual(doc["risk_usd"], lots * (stop + 0.275 + 0.3) * 100, places=1)
            self.book.log_signal({"decision": "x"})

    def test_no_trade_when_even_002_lots_would_lose_more_than_25(self):
        g = self.gcfg()
        size = G.make_sizer(g, CFG, INS)
        self.assertEqual(size(11.9)["lots"], 0.02)
        self.assertEqual(size(12.0)["lots"], 0.0)                                              # 0.02 x (12.0 + 0.575) x 100 = 25.15
        self.assertIn("more than the cap", size(12.0)["note"])

    def test_stop_wider_than_100_pips_is_no_trade(self):
        doc = self.check(10.5)
        self.assertEqual(doc["decision"], "NO TRADE")
        self.assertIn("wider", doc["reason"])
        self.assertIsNone(self.book.open())

    def test_target_is_never_closer_than_100_pips(self):
        doc = self.check(4.0, tp=1.0)                                                          # 1:1 would be 40 pips
        self.assertAlmostEqual(doc["target"] - doc["entry"], 10.0 - 0.275, places=2)           # 100 pips from the price the stop is measured from
        self.assertAlmostEqual(doc["tp_r_used"], 2.5)
        self.assertEqual(self.book.open()["tp_r"], 2.5)                                        # the paper result uses the same target
        self.book.set_open(None)
        far = self.check(5.0, tp=3.0)                                                          # 1:3 is 150 pips: kept
        self.assertEqual(far["tp_r_used"], 3.0)

    def test_one_trade_at_a_time(self):
        self.assertEqual(self.check(4.0)["decision"], "BUY")
        second = P.check(self.book, series_from(bars_before()), CLOCK, CFG, INS, "mean_reversion", 1.5, 60, T0 + 60,
                         signal_idea=ID.Idea("mean_reversion", T0 + 60, "sell", stop_dist=4.0), sizer=G.make_sizer(self.gcfg(), CFG, INS))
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
        doc = self.check(4.0)
        text = G.render_trade(doc, T0 + 60, dt.timezone.utc)
        lines = text.splitlines()
        self.assertEqual(lines[0], "BUY")
        self.assertEqual([l.split()[0] for l in lines[1:]], ["entry", "SL", "TP", "lot", "valid"])
        self.assertIn("pips", lines[2])
        self.assertIn("1:", lines[3])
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
