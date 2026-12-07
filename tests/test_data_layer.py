import contextlib
import datetime as dt
import io
import json
import os
import tempfile
import unittest

from xauusd.config import (StatusConfig, challenge_blockers, instrument_blockers, load_challenge,
                           load_instrument)
from xauusd.data import yahoo
from xauusd.data.clock import MarketClock
from xauusd.data.csv_import import parse_csv
from xauusd.data.store import CandleStore
from xauusd.data.timeframes import Candle, closed_only, resample
from xauusd.data.validate import validate
from xauusd.errors import ConfigError, DataError
from xauusd import cli

HERE = os.path.dirname(__file__)
ROOT = os.path.dirname(HERE)
FIX = os.path.join(HERE, "fixtures")
UTC = dt.timezone.utc


def E(y, m, d, hh=0, mm=0):
    return int(dt.datetime(y, m, d, hh, mm, tzinfo=UTC).timestamp())


def bars(start, n, step, base=3700.0):
    return [Candle(start + i * step, base + i, base + i + 2, base + i - 1, base + i + 1, 10, 0.2) for i in range(n)]


class TestResample(unittest.TestCase):
    def test_m1_to_m5_values(self):
        m1 = bars(E(2026, 12, 7, 10, 0), 10, 60)
        m5 = resample(m1, "M1", "M5")
        self.assertEqual(len(m5), 2)
        self.assertEqual(m5[0].ts, E(2026, 12, 7, 10, 0))
        self.assertEqual(m5[0].open, m1[0].open)
        self.assertEqual(m5[0].close, m1[4].close)
        self.assertEqual(m5[0].high, max(c.high for c in m1[:5]))
        self.assertEqual(m5[0].low, min(c.low for c in m1[:5]))
        self.assertEqual(m5[0].volume, 50)
        self.assertEqual(m5[1].open, m1[5].open)

    def test_forming_bucket_is_dropped_with_as_of(self):
        m1 = bars(E(2026, 12, 7, 10, 0), 8, 60)          # 10:00 to 10:07, the 10:05 M5 is forming
        now = E(2026, 12, 7, 10, 8)
        m5 = resample(m1, "M1", "M5", as_of=now)
        self.assertEqual([c.ts for c in m5], [E(2026, 12, 7, 10, 0)])

    def test_no_future_leak_into_closed_bars(self):
        full = bars(E(2026, 12, 7, 0, 0), 600, 60)
        cut = full[:333]
        a = resample(cut, "M1", "H1", as_of=cut[-1].ts + 60)
        b = resample(full, "M1", "H1", as_of=cut[-1].ts + 60)
        self.assertEqual(a, b)                           # more data after the cut cannot change closed bars

    def test_h4_anchor(self):
        h1 = bars(E(2026, 12, 7, 0, 0), 8, 3600)
        self.assertEqual([c.ts for c in resample(h1, "H1", "H4")], [E(2026, 12, 7, 0), E(2026, 12, 7, 4)])
        shifted = resample(h1, "H1", "H4", anchor_offset_s=3600)
        self.assertEqual(shifted[0].ts, E(2026, 12, 6, 21))

    def test_bad_ratio(self):
        with self.assertRaises(ValueError):
            resample([], "M5", "M5")
        with self.assertRaises(ValueError):
            resample([], "H1", "M5")

    def test_closed_only(self):
        c = bars(E(2026, 12, 7, 10, 0), 3, 300)
        self.assertEqual(len(closed_only(c, "M5", E(2026, 12, 7, 10, 7))), 1)


class TestClock(unittest.TestCase):
    def setUp(self):
        self.c = MarketClock()

    def test_winter_week_edges(self):                    # EST, 17:00 New York = 22:00 UTC
        self.assertFalse(self.c.is_open(E(2026, 12, 5, 12)))          # Saturday
        self.assertFalse(self.c.is_open(E(2026, 12, 6, 21, 59)))      # Sunday before the open
        self.assertTrue(self.c.is_open(E(2026, 12, 6, 22, 0)))        # Sunday open
        self.assertTrue(self.c.is_open(E(2026, 12, 4, 21, 59)))       # Friday still open
        self.assertFalse(self.c.is_open(E(2026, 12, 4, 22, 0)))       # Friday close

    def test_daily_break_monday_to_thursday(self):
        self.assertTrue(self.c.is_open(E(2026, 12, 7, 21, 59)))
        self.assertFalse(self.c.is_open(E(2026, 12, 7, 22, 0)))
        self.assertFalse(self.c.is_open(E(2026, 12, 7, 22, 59)))
        self.assertTrue(self.c.is_open(E(2026, 12, 7, 23, 0)))

    def test_summer_time_shifts_utc(self):               # EDT, 17:00 New York = 21:00 UTC
        self.assertFalse(self.c.is_open(E(2026, 6, 7, 20, 59)))
        self.assertTrue(self.c.is_open(E(2026, 6, 7, 21, 0)))
        self.assertTrue(self.c.is_open(E(2026, 6, 5, 20, 59)))
        self.assertFalse(self.c.is_open(E(2026, 6, 5, 21, 0)))

    def test_holiday_file_value(self):
        c = MarketClock(holidays=["2026-12-08"])
        self.assertFalse(c.is_open(E(2026, 12, 8, 15)))
        self.assertTrue(MarketClock().is_open(E(2026, 12, 8, 15)))

    def test_next_open(self):
        self.assertEqual(self.c.next_open(E(2026, 12, 5, 12)), E(2026, 12, 6, 22, 0))

    def test_sessions_follow_local_city_time(self):
        s = self.c.active_sessions(E(2026, 12, 7, 14, 0))             # 14:00 UTC
        self.assertIn("london", s)
        self.assertIn("new_york", s)
        self.assertNotIn("tokyo", s)
        self.assertEqual(self.c.active_sessions(E(2026, 12, 5, 14, 0)), [])   # Saturday

    def test_futures_week_opens_an_hour_later_than_spot(self):
        f = MarketClock.from_file(os.path.join(ROOT, "config", "market_hours_futures.json"))
        self.assertTrue(self.c.is_open(E(2026, 12, 6, 22, 30)))       # spot is open
        self.assertFalse(f.is_open(E(2026, 12, 6, 22, 30)))           # COMEX is not yet
        self.assertTrue(f.is_open(E(2026, 12, 6, 23, 0)))

    def test_config_file_loads(self):
        c = MarketClock.from_file(os.path.join(ROOT, "config", "market_hours.json"))
        self.assertTrue(c.is_open(E(2026, 12, 7, 15)))


class TestStore(unittest.TestCase):
    def test_upsert_is_idempotent_and_replaces(self):
        s = CandleStore()
        c = bars(E(2026, 12, 7, 10), 5, 300)
        s.upsert("XAUUSD", "broker", "M5", c)
        s.upsert("XAUUSD", "broker", "M5", c)
        self.assertEqual(len(s.get("XAUUSD", "broker", "M5")), 5)
        s.upsert("XAUUSD", "broker", "M5", [c[0]._replace(close=1.0)])
        self.assertEqual(s.get("XAUUSD", "broker", "M5")[0].close, 1.0)

    def test_sources_never_mix(self):
        s = CandleStore()
        s.upsert("GC=F", "yahoo", "M5", bars(E(2026, 12, 7, 10), 3, 300))
        self.assertEqual(s.get("XAUUSD", "yahoo", "M5"), [])
        self.assertEqual(s.get("GC=F", "broker", "M5"), [])

    def test_as_of_hides_open_bar(self):
        s = CandleStore()
        c = bars(E(2026, 12, 7, 10), 4, 300)
        s.upsert("X", "s", "M5", c)
        got = s.get("X", "s", "M5", as_of=E(2026, 12, 7, 10, 12))
        self.assertEqual([x.ts for x in got], [c[0].ts, c[1].ts])

    def test_range_and_series(self):
        s = CandleStore()
        c = bars(E(2026, 12, 7, 10), 4, 300)
        s.upsert("X", "s", "M5", c)
        self.assertEqual(len(s.get("X", "s", "M5", start=c[1].ts, end=c[3].ts)), 2)
        self.assertEqual(s.series()[0][3], 4)


class TestValidate(unittest.TestCase):
    clock = MarketClock()

    def kinds(self, c, tf):
        return [i.kind for i in validate(c, tf, self.clock)]

    def test_clean_data(self):
        self.assertEqual(self.kinds(bars(E(2026, 12, 7, 10), 30, 300), "M5"), [])

    def test_bad_ohlc_and_nonpositive(self):
        c = bars(E(2026, 12, 7, 10), 3, 300)
        c[1] = c[1]._replace(high=c[1].low - 1)
        self.assertIn("bad_ohlc", self.kinds(c, "M5"))
        c[1] = c[1]._replace(open=0.0)
        self.assertIn("non_positive", self.kinds(c, "M5"))

    def test_spike(self):
        c = bars(E(2026, 12, 7, 10), 30, 300)
        c[20] = c[20]._replace(high=c[20].high + 200)
        self.assertIn("spike", self.kinds(c, "M5"))

    def test_gap_inside_open_market_is_flagged(self):
        c = bars(E(2026, 12, 7, 10), 10, 3600)
        del c[4]
        iss = validate(c, "H1", self.clock)
        self.assertEqual([i.kind for i in iss], ["gap"])

    def test_weekend_is_not_a_gap(self):
        fri = Candle(E(2026, 12, 4, 21), 1, 2, 1, 1.5, 1, None)      # last open hour
        sun = Candle(E(2026, 12, 6, 22), 1, 2, 1, 1.5, 1, None)      # first open hour
        self.assertEqual(validate([fri, sun], "H1", self.clock), [])

    def test_daily_break_is_not_a_gap(self):
        a = Candle(E(2026, 12, 7, 21), 1, 2, 1, 1.5, 1, None)
        b = Candle(E(2026, 12, 7, 23), 1, 2, 1, 1.5, 1, None)
        self.assertEqual(validate([a, b], "H1", self.clock), [])

    def test_negative_spread_duplicate_unsorted(self):
        c = bars(E(2026, 12, 7, 10), 3, 300)
        c[1] = c[1]._replace(spread=-1)
        self.assertIn("negative_spread", self.kinds(c, "M5"))
        self.assertIn("duplicate", self.kinds([c[0], c[0]], "M5"))
        self.assertIn("unsorted", self.kinds([c[1], c[0]], "M5"))


class TestYahoo(unittest.TestCase):
    def doc(self, name):
        with open(os.path.join(FIX, name)) as fh:
            return json.load(fh)

    def test_parse_real_fixture(self):
        meta, c = yahoo.parse_chart(self.doc("yahoo_GC_F_5m.json"), "M5", now=4e9)
        self.assertGreater(len(c), 200)
        self.assertEqual(meta.get("symbol"), "GC=F")
        bad = {"bad_ohlc", "non_positive", "duplicate", "unsorted", "negative_spread"}
        self.assertEqual([i for i in validate(c, "M5", None) if i.kind in bad], [])
        for x in c:
            self.assertGreaterEqual(x.high, max(x.open, x.close))
            self.assertLessEqual(x.low, min(x.open, x.close))

    def test_forming_bar_dropped(self):
        # Yahoo's last row is a live tick bar with an unaligned timestamp (e.g. 20:01), and the bar
        # before it (20:00) is still forming at that moment. Neither may be returned as closed.
        _, all_c = yahoo.parse_chart(self.doc("yahoo_GC_F_5m.json"), "M5", now=4e9)
        now = all_c[-1].ts + 10
        _, c = yahoo.parse_chart(self.doc("yahoo_GC_F_5m.json"), "M5", now=now)
        self.assertLess(len(c), len(all_c))
        self.assertTrue(all(x.ts + 300 <= now for x in c))
        self.assertEqual(c, [x for x in all_c if x.ts + 300 <= now])

    def test_unaligned_live_quote_row_dropped(self):
        d = {"chart": {"error": None, "result": [{"meta": {}, "timestamp": [1800, 2100, 2127],
             "indicators": {"quote": [{"open": [1, 2, 3], "high": [2, 3, 4], "low": [1, 2, 3],
                                       "close": [2, 3, 4], "volume": [1, 1, 1]}]}}]}}
        _, c = yahoo.parse_chart(d, "M5", now=1e6)            # 2127 is not a multiple of 300
        self.assertEqual([x.ts for x in c], [1800, 2100])
        _, c = yahoo.parse_chart(self.doc("yahoo_GC_F_5m.json"), "M5", now=4e9)
        self.assertTrue(all(x.ts % 300 == 0 for x in c))      # the real fixture ends with such a row

    def test_null_rows_skipped(self):
        d = {"chart": {"error": None, "result": [{"meta": {}, "timestamp": [900, 1200, 1500],
             "indicators": {"quote": [{"open": [1, None, 3], "high": [2, None, 4], "low": [1, None, 3],
                                       "close": [2, None, 4], "volume": [5, None, 7]}]}}]}}
        _, c = yahoo.parse_chart(d, "M5", now=1e6)
        self.assertEqual([x.ts for x in c], [900, 1500])

    def test_error_and_empty(self):
        with self.assertRaises(DataError):
            yahoo.parse_chart({"chart": {"error": {"description": "nope"}, "result": None}}, "M5")
        with self.assertRaises(DataError):
            yahoo.parse_chart({"chart": {"error": None, "result": None}}, "M5")

    def test_fetch_uses_injected_opener_and_h4_unsupported(self):
        seen = []

        def opener(url):
            seen.append(url)
            with open(os.path.join(FIX, "yahoo_GC_F_1d.json"), "rb") as fh:
                return fh.read()
        meta, c = yahoo.fetch("GC=F", "D1", "1mo", opener=opener)
        self.assertIn("GC%3DF", seen[0])
        self.assertIn("interval=1d", seen[0])
        self.assertGreater(len(c), 10)
        with self.assertRaises(DataError):
            yahoo.build_url("GC=F", "H4", "1mo")


MT5 = ("<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\t<VOL>\t<SPREAD>\n"
       "2026.12.07\t10:00:00\t3770.10\t3772.00\t3769.00\t3771.50\t120\t0\t25\n"
       "2026.12.07\t10:05:00\t3771.50\t3773.00\t3770.00\t3772.50\t90\t0\t30\n")


class TestCsvImport(unittest.TestCase):
    def test_mt5_format_timezone_and_spread(self):
        r = parse_csv(MT5, "Etc/GMT-2", "points", 0.01)         # file is UTC+2
        self.assertEqual(r.rejected, [])
        self.assertEqual(r.candles[0].ts, E(2026, 12, 7, 8, 0))
        self.assertAlmostEqual(r.candles[0].spread, 0.25)
        self.assertEqual(r.candles[0].volume, 120)

    def test_timezone_is_required(self):
        with self.assertRaises(DataError):
            parse_csv(MT5, None, "points", 0.01)
        with self.assertRaises(DataError):
            parse_csv(MT5, "Not/AZone", "points", 0.01)

    def test_points_spread_needs_point_size(self):
        with self.assertRaises(DataError):
            parse_csv(MT5, "UTC", "points", None)

    def test_generic_formats(self):
        text = ("time,open,high,low,close,volume,spread\n2026-12-07T10:00:00Z,1,2,0.5,1.5,10,0.3\n"
                "%d,1,2,0.5,1.5,10,0.3\n" % E(2026, 12, 7, 10, 0))
        r = parse_csv(text, "UTC", "price")
        self.assertEqual(len(r.candles), 2)
        self.assertEqual(r.candles[0].ts, r.candles[1].ts)          # ISO with Z and epoch agree
        self.assertEqual(r.candles[0].ts, E(2026, 12, 7, 10, 0))
        self.assertEqual(r.candles[0].spread, 0.3)

    def test_dst_ambiguous_and_missing_times_rejected(self):
        text = ("time,open,high,low,close\n2026-11-01 01:30:00,1,2,1,2\n2026-03-08 02:30:00,1,2,1,2\n"
                "2026-11-01 03:30:00,1,2,1,2\n")
        r = parse_csv(text, "America/New_York")
        self.assertEqual(len(r.candles), 1)
        self.assertEqual(len(r.rejected), 2)

    def test_bad_rows_reported_not_hidden(self):
        r = parse_csv("time,open,high,low,close\n2026-12-07 10:00,1,2,1,x\n2026-12-07 10:05,1,2,1,2\n", "UTC")
        self.assertEqual(len(r.candles), 1)
        self.assertEqual(r.rejected[0][0], 2)

    def test_missing_columns(self):
        with self.assertRaises(DataError):
            parse_csv("time,open\n1,2\n", "UTC")


class TestConfig(unittest.TestCase):
    def setUp(self):
        self.ins = load_instrument(os.path.join(ROOT, "config", "instrument.json"))
        self.ch = load_challenge(os.path.join(ROOT, "config", "challenge_fundedgrowx.json"))

    def test_inferred_values_usable_but_not_verified(self):
        self.assertEqual(self.ins.get("contract_size", "inferred"), 100)
        with self.assertRaises(ConfigError):
            self.ins.get("contract_size", "verified")

    def test_null_is_unknown_and_fails_closed(self):
        self.assertEqual(self.ins.status("max_lot"), "unknown")
        with self.assertRaises(ConfigError):
            self.ins.get("max_lot", "assumed")

    def test_challenge_blockers(self):
        names = [n for n, _ in challenge_blockers(self.ch)]
        for must in ("common.reset_time", "common.loss_basis", "common.automation_policy", "phase2.starting_balance"):
            self.assertIn(must, names)
        self.assertNotIn("phase1.profit_target_pct", names)
        self.assertEqual(self.ch.get("phase1.daily_loss_pct", "stated"), 5)
        self.assertEqual(self.ch.get("phase1.overall_loss_pct", "stated"), 8)

    def test_instrument_not_ready_for_challenge(self):
        self.assertTrue(instrument_blockers(self.ins))

    def test_bad_status_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.json")
            with open(p, "w") as fh:
                json.dump({"a": {"value": 1, "status": "certain"}}, fh)
            with self.assertRaises(ConfigError):
                StatusConfig.from_file(p)
            with open(p, "w") as fh:
                json.dump({"a": 1}, fh)
            with self.assertRaises(ConfigError):
                StatusConfig.from_file(p)


class TestTerminalHistoryContract(unittest.TestCase):
    """The inferred contract size must reproduce every closed trade on the terminal's History screen."""

    def test_profit_matches_100_oz_contract(self):
        with open(os.path.join(FIX, "terminal_history_2026-12-07.json")) as fh:
            h = json.load(fh)
        size = load_instrument(os.path.join(ROOT, "config", "instrument.json")).get("contract_size", "inferred")
        total = 0.0
        for t in h["trades"]:
            move = (t["close"] - t["open"]) if t["side"] == "buy" else (t["open"] - t["close"])
            calc = move * t["lots"] * size
            tol = t["lots"] * size * 0.01 + 0.01          # displayed prices are rounded to the cent
            self.assertAlmostEqual(calc, t["profit"], delta=tol, msg=str(t))
            total += t["profit"]
        self.assertAlmostEqual(total, h["screen_totals"]["profit"], places=2)

    def test_balance_gap_is_noted_not_assumed_away(self):
        with open(os.path.join(FIX, "terminal_history_2026-12-07.json")) as fh:
            h = json.load(fh)
        gap = h["screen_totals"]["balance"] - (5000 + h["screen_totals"]["profit"])
        self.assertAlmostEqual(gap, -63.84, places=2)     # unexplained, to be clarified with the user


class TestCli(unittest.TestCase):
    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(list(args))
        return code, out.getvalue()

    def test_import_validate_stats_clock_config(self):
        with tempfile.TemporaryDirectory() as d:
            db, f = os.path.join(d, "m.sqlite"), os.path.join(d, "x.csv")
            with open(f, "w") as fh:
                fh.write(MT5)
            code, out = self.run_cli("--db", db, "import-csv", f, "--source", "broker", "--tf", "M5",
                                     "--tz", "UTC", "--point", "0.01")
            self.assertEqual(code, 0)
            self.assertIn("Imported 2 bars", out)
            code, out = self.run_cli("--db", db, "validate", "--symbol", "XAUUSD", "--source", "broker", "--tf", "M5")
            self.assertEqual(code, 0)
            code, out = self.run_cli("--db", db, "stats")
            self.assertIn("XAUUSD", out)
            code, out = self.run_cli("--db", db, "clock", "--at", "2026-12-05T12:00:00Z")
            self.assertIn("CLOSED", out)
            self.assertIn("2026-12-06 22:00", out)
            code, out = self.run_cli("--db", db, "config-check")
            self.assertIn("LOCKED", out)

    def test_import_without_tz_errors(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "x.csv")
            with open(f, "w") as fh:
                fh.write(MT5)
            with self.assertRaises(SystemExit):
                self.run_cli("--db", os.path.join(d, "m.sqlite"), "import-csv", f, "--source", "b", "--tf", "M5")


if __name__ == "__main__":
    unittest.main()
