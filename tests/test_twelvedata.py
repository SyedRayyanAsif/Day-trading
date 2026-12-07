"""Offline tests for the Twelve Data adapter, the generic bar builder and the fetch-twelvedata command."""
import contextlib
import datetime as dt
import io
import json
import os
import tempfile
import types
import unittest
import urllib.error
import urllib.parse
from unittest import mock

from xauusd import cli
from xauusd.data import twelvedata
from xauusd.data.store import CandleStore
from xauusd.data.timeframes import Candle, build_full, resample
from xauusd.data.twelvedata import Client, fmt, missing_spans, parse_values
from xauusd.data.validate import validate
from xauusd.errors import DataError
from tests.test_dukascopy import http_error

UTC = dt.timezone.utc
FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
KEY = "TESTKEY123456"


def epoch(y, mo, d, h=0, mi=0, s=0):
    return int(dt.datetime(y, mo, d, h, mi, s, tzinfo=UTC).timestamp())


NOW = epoch(2026, 12, 7, 22, 14, 30)               # 22:14:30 UTC, so the 22:14 minute is still forming


def real_rows():
    with open(os.path.join(FIX, "twelvedata_xauusd_m1_2026-11-06_excerpt.json")) as fh:
        return json.load(fh)


def doc(rows):
    return {"meta": {"symbol": "XAU/USD", "interval": "1min"}, "values": rows, "status": "ok"}


def row(label, o=100.0, h=101.0, l=99.0, c=100.5):
    return {"datetime": label, "open": str(o), "high": str(h), "low": str(l), "close": str(c)}


class TestParse(unittest.TestCase):
    def test_real_excerpt(self):
        p = parse_values(doc(real_rows()), "M1", NOW)
        self.assertEqual(len(p.candles), 12)
        self.assertEqual(p.dropped, {})
        spike = [c for c in p.candles if c.ts == epoch(2026, 11, 6, 13, 30)][0]
        self.assertEqual(spike, Candle(epoch(2026, 11, 6, 13, 30), 4061.91971, 4079.24689, 4044.84372, 4073.21597, 0.0, None))
        self.assertEqual([c.ts for c in p.candles], sorted(c.ts for c in p.candles))             # oldest first even if sent newest first
        p2 = parse_values(doc(list(reversed(real_rows()))), "M1", NOW)
        self.assertEqual(p2.candles, p.candles)

    def test_the_forming_bar_is_dropped_and_counted(self):
        rows = [row("2026-12-07 22:13:00"), row("2026-12-07 22:14:00")]
        p = parse_values(doc(rows), "M1", NOW)
        self.assertEqual([c.ts for c in p.candles], [epoch(2026, 12, 7, 22, 13)])
        self.assertEqual(p.dropped, {"still forming": 1})
        p = parse_values(doc(rows), "M1", epoch(2026, 12, 7, 22, 15))                            # exactly closed counts as closed
        self.assertEqual(len(p.candles), 2)

    def test_refusals(self):
        bad = {
            "future bar (zone mix up)": [row("2026-12-08 09:07:00")],
            "off the grid": [row("2026-12-07 22:00:30")],
            "unparsable label": [row("07/12/2026 22:00")],
            "missing label": [{"open": "1", "high": "1", "low": "1", "close": "1"}],
            "conflicting duplicate": [row("2026-12-07 22:00:00"), row("2026-12-07 22:00:00", c=100.0)],
        }
        for name, rows in bad.items():
            with self.subTest(name), self.assertRaises(DataError):
                parse_values(doc(rows), "M1", NOW)
        with self.assertRaises(DataError):
            parse_values(doc([row("2026-12-07 22:07:00")]), "M5", NOW)                           # 22:07 is not a 5 minute label

    def test_bad_rows_are_dropped_and_counted_not_repaired(self):
        rows = [row("2026-12-07 21:00:00"),
                row("2026-12-07 21:01:00", h=99.0),                                               # high below the close
                row("2026-12-07 21:02:00", l=101.0),                                              # low above the open
                row("2026-12-07 21:03:00", o=0.0, h=1.0, l=0.0, c=0.5),
                {"datetime": "2026-12-07 21:04:00", "open": "x", "high": "1", "low": "1", "close": "1"},
                {"datetime": "2026-12-07 21:05:00", "open": "nan", "high": "nan", "low": "nan", "close": "nan"},
                row("2026-12-07 21:06:00"), row("2026-12-07 21:06:00")]
        p = parse_values(doc(rows), "M1", NOW)
        self.assertEqual([c.ts for c in p.candles], [epoch(2026, 12, 7, 21, 0), epoch(2026, 12, 7, 21, 6)])
        self.assertEqual(p.dropped, {"broke the high/low bracket": 2, "non positive price": 2, "missing or unreadable price": 1,
                                     "identical duplicate": 1})
        self.assertEqual(p.raw_rows, 8)

    def test_an_infinite_price_is_dropped_not_stored(self):
        rows = [row("2026-12-07 21:00:00", o="inf", h="inf", l="inf", c="inf"),
                row("2026-12-07 21:01:00", o=100.0, h="inf", l=99.0, c=100.5),
                row("2026-12-07 21:02:00")]
        p = parse_values(doc(rows), "M1", NOW)
        self.assertEqual([c.ts for c in p.candles], [epoch(2026, 12, 7, 21, 2)])
        self.assertEqual(p.dropped, {"non positive price": 2})

    def test_window_filter_and_earliest(self):
        rows = [row("2026-12-07 20:00:00"), row("2026-12-07 20:01:00"), row("2026-12-07 20:02:00")]
        p = parse_values(doc(rows), "M1", NOW, lo=epoch(2026, 12, 7, 20, 1), hi=epoch(2026, 12, 7, 20, 1))
        self.assertEqual([c.ts for c in p.candles], [epoch(2026, 12, 7, 20, 1)])
        self.assertEqual(p.dropped, {"outside the window asked for": 2})
        self.assertEqual(p.earliest, epoch(2026, 12, 7, 20, 0))                                   # paging needs the oldest row seen

    def test_error_replies(self):
        with self.assertRaisesRegex(DataError, "429.*credits"):
            parse_values({"code": 429, "message": "out of credits", "status": "error"}, "M1", NOW)
        self.assertEqual(parse_values({"code": 400, "message": "No data is available on the specified dates", "status": "error"},
                                      "M1", NOW).candles, [])
        with self.assertRaises(DataError):
            parse_values({"code": 400, "message": "symbol is missing", "status": "error"}, "M1", NOW)
        with self.assertRaises(DataError):
            parse_values({"status": "ok"}, "M1", NOW)


class TestClient(unittest.TestCase):
    def client(self, script, **kw):
        self.sleeps, self.calls = [], []
        script = list(script)

        def opener(url):
            self.calls.append(url)
            out = script.pop(0)
            if isinstance(out, BaseException):
                raise out
            return out if isinstance(out, bytes) else json.dumps(out).encode()

        kw.setdefault("pause", 2.0)
        self.lines = []
        return Client(KEY, opener=opener, sleep=self.sleeps.append, log=self.lines.append, **kw)

    OK = doc([row("2026-12-07 21:00:00")])

    def test_a_missing_key_is_refused_before_any_request(self):
        for key in ("", "   ", None):
            with self.assertRaisesRegex(DataError, "TWELVEDATA_API_KEY"):
                Client(key)

    def test_the_request_asks_for_utc_and_carries_the_key_only_in_the_url(self):
        c = self.client([self.OK])
        c.get({"symbol": "XAU/USD", "interval": "1min", "timezone": "UTC"})
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.calls[0]).query)
        self.assertEqual((q["symbol"], q["interval"], q["timezone"], q["apikey"]), (["XAU/USD"], ["1min"], ["UTC"], [KEY]))

    def test_the_key_never_reaches_a_message(self):
        c = self.client([urllib.error.URLError("failed for " + KEY)] * 2, retries=2)
        with self.assertRaises(DataError) as cm:
            c.get({"symbol": "XAU/USD"})
        self.assertNotIn(KEY, str(cm.exception))
        self.assertTrue(self.lines)
        self.assertTrue(all(KEY not in line for line in self.lines))
        c = self.client([{"code": 400, "message": "bad key %s" % KEY, "status": "error"}])
        with self.assertRaises(DataError) as cm:
            c.get({})
        self.assertNotIn(KEY, str(cm.exception))

    def test_rate_limit_is_waited_out_and_retried(self):
        c = self.client([{"code": 429, "message": "You have run out of API credits for the current minute", "status": "error"}, self.OK])
        self.assertEqual(c.get({})["status"], "ok")
        self.assertEqual(self.sleeps, [twelvedata.RATE_WAIT, 2.0])                                # the wait, then the normal pause
        c = self.client([http_error(429), self.OK])
        self.assertEqual(c.get({})["status"], "ok")
        self.assertEqual(self.sleeps[0], twelvedata.RATE_WAIT)

    def test_the_daily_limit_stops_the_run_at_once(self):
        c = self.client([{"code": 429, "message": "You have run out of API credits for the day", "status": "error"}] * 3)
        with self.assertRaisesRegex(DataError, "daily credit limit"):
            c.get({})
        self.assertEqual(len(self.calls), 1)

    def test_refusals_are_not_retried(self):
        for code in (401, 403, 404):
            c = self.client([http_error(code)] * 3)
            with self.assertRaises(DataError):
                c.get({})
            self.assertEqual(len(self.calls), 1, code)
        c = self.client([{"code": 401, "message": "apikey is invalid", "status": "error"}] * 3)
        with self.assertRaisesRegex(DataError, "401"):
            c.get({})
        self.assertEqual(len(self.calls), 1)

    def test_a_refused_key_says_so_and_names_the_status(self):
        for code in (401, 403):
            c = self.client([http_error(code)])
            with self.assertRaisesRegex(DataError, "refused the request.*HTTP %d.*check the key" % code):
                c.get({})
        c = self.client([http_error(404)])
        with self.assertRaises(DataError) as cm:
            c.get({})
        self.assertNotIn("check the key", str(cm.exception))                                       # only a key problem gets the key advice

    def test_the_rate_limit_wait_outlasts_the_minute(self):
        self.assertGreaterEqual(twelvedata.RATE_WAIT, 60.0)                                        # the plan allows 8 requests per minute

    def test_every_transient_path_doubles_its_wait_on_each_attempt(self):
        kinds = {"http 503": lambda: http_error(503),
                 "json error 503": lambda: {"code": 503, "message": "busy", "status": "error"},
                 "connection reset": lambda: ConnectionResetError("x"),
                 "not json": lambda: b"not json"}
        for name, make in kinds.items():
            with self.subTest(name):
                c = self.client([make(), make(), make(), self.OK], retries=4)
                self.assertEqual(c.get({})["status"], "ok")
                self.assertEqual(self.sleeps, [15.0, 2.0, 30.0, 2.0, 60.0, 2.0])

    def test_transient_failures_back_off_then_succeed(self):
        c = self.client([http_error(503), ConnectionResetError("x"), b"not json", self.OK], retries=4)
        self.assertEqual(c.get({})["status"], "ok")
        self.assertEqual(self.sleeps, [15.0, 2.0, 30.0, 2.0, 60.0, 2.0])
        self.assertEqual(len(self.lines), 3)

    def test_exhaustion_and_pacing(self):
        c = self.client([http_error(503)] * 3, retries=3)
        with self.assertRaisesRegex(DataError, "after 3 attempts"):
            c.get({})
        c = self.client([self.OK, self.OK])
        c.get({})
        c.get({})
        self.assertEqual(self.sleeps, [2.0])                                                       # no pause before the first request


class Server:
    """Behaves like the real endpoint as measured: both dates inclusive, a full page is the NEWEST rows of the window."""

    def __init__(self, first, last, tf_s=60, key=KEY):
        self.rows = [(t, 1000.0 + (t // tf_s) % 50) for t in range(first, last + 1, tf_s)]
        self.requests = []
        self.key = key

    def __call__(self, url, timeout=60.0):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
        self.requests.append(q)
        assert len(self.requests) <= 200, "runaway paging: the same windows are being asked for again and again"
        assert q["apikey"] == self.key and q["timezone"] == "UTC" and q["format"] == "JSON"
        lo = dt.datetime.strptime(q["start_date"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC).timestamp()
        hi = dt.datetime.strptime(q["end_date"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC).timestamp()
        sel = [(t, p) for t, p in self.rows if lo <= t <= hi][-int(q["outputsize"]):]
        if not sel:
            return json.dumps({"code": 400, "message": "No data is available on the specified dates", "status": "error"}).encode()
        return json.dumps(doc([{"datetime": fmt(t), "open": str(p), "high": str(p + 1), "low": str(p - 1), "close": str(p)}
                               for t, p in sel])).encode()


FIRST = epoch(2026, 11, 20)
LAST = epoch(2026, 11, 28, 12, 0)                                                                  # 8.5 days is 12241 bars with both ends


class TestSeries(unittest.TestCase):
    def client(self, server):
        return Client(KEY, opener=server, pause=0, sleep=lambda s: None)

    def test_a_long_span_comes_back_whole_in_bounded_windows(self):
        srv = Server(FIRST, LAST)
        bars, dropped = self.client(srv).series("XAUUSD", "M1", FIRST, LAST, NOW)
        self.assertEqual([b.ts for b in bars], [t for t, _ in srv.rows])
        self.assertEqual(dropped, {})
        self.assertEqual(len(srv.requests), 3)                                                     # 5000 + 5000 + 2241 minutes, both ends inclusive
        want = [(FIRST, FIRST + 4999 * 60), (FIRST + 5000 * 60, FIRST + 9999 * 60), (FIRST + 10000 * 60, LAST)]
        self.assertEqual([(r["start_date"], r["end_date"]) for r in srv.requests], [(fmt(a), fmt(b)) for a, b in want])
        self.assertTrue(all(r["outputsize"] == "5000" and r["interval"] == "1min" and r["symbol"] == "XAU/USD" for r in srv.requests))

    def test_no_window_ever_holds_more_than_a_page_so_none_is_cut_short(self):
        srv = Server(FIRST, LAST)
        self.client(srv).series("XAUUSD", "M1", FIRST, LAST, NOW)
        for r in srv.requests:
            lo = dt.datetime.strptime(r["start_date"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC).timestamp()
            hi = dt.datetime.strptime(r["end_date"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC).timestamp()
            self.assertLessEqual((hi - lo) / 60 + 1, 5000)

    def test_newest_first_gives_the_same_bars_in_the_opposite_window_order(self):
        srv = Server(FIRST, LAST)
        pages = list(self.client(srv).pages("XAUUSD", "M1", FIRST, LAST, NOW, newest_first=True))
        self.assertEqual((srv.requests[0]["start_date"], srv.requests[0]["end_date"]), (fmt(LAST - 4999 * 60), fmt(LAST)))   # a full page first
        self.assertEqual((srv.requests[-1]["start_date"], srv.requests[-1]["end_date"]), (fmt(FIRST), fmt(LAST - 10000 * 60)))
        self.assertEqual([len(page) for page, _ in pages], [5000, 5000, 2241])
        self.assertEqual(sorted(c.ts for page, _ in pages for c in page), [t for t, _ in srv.rows])

    def test_pages_arrive_one_request_at_a_time(self):
        srv = Server(FIRST, LAST)
        gen = self.client(srv).pages("XAUUSD", "M1", FIRST, LAST, NOW)
        first_page, _ = next(gen)
        self.assertEqual((len(first_page), len(srv.requests)), (5000, 1))                          # nothing is fetched ahead of use

    def test_the_window_edges_are_inclusive(self):
        srv = Server(FIRST, FIRST + 100 * 60)
        bars, _ = self.client(srv).series("XAUUSD", "M1", FIRST + 10 * 60, FIRST + 20 * 60, NOW)
        self.assertEqual((bars[0].ts, bars[-1].ts, len(bars), len(srv.requests)), (FIRST + 600, FIRST + 1200, 11, 1))

    def test_a_window_with_no_data_is_skipped_not_an_error(self):
        srv = Server(FIRST + 7000 * 60, LAST)
        bars, _ = self.client(srv).series("XAUUSD", "M1", FIRST, LAST, NOW)
        self.assertEqual(bars[0].ts, FIRST + 7000 * 60)
        self.assertEqual(len(srv.requests), 3)

    def test_the_forming_bar_and_future_are_never_asked_for(self):
        srv = Server(epoch(2026, 12, 7, 21, 0), NOW)                                               # a server that even offers the forming minute
        bars, dropped = self.client(srv).series("XAUUSD", "M1", epoch(2026, 12, 7, 21, 0), NOW + 3600, NOW)
        self.assertEqual(bars[-1].ts, epoch(2026, 12, 7, 22, 13))
        self.assertEqual(srv.requests[0]["end_date"], fmt(epoch(2026, 12, 7, 22, 13)))
        self.assertEqual(dropped, {})

    def test_a_span_entirely_in_the_future_asks_for_nothing(self):
        srv = Server(FIRST, LAST)
        self.assertEqual(self.client(srv).series("XAUUSD", "M1", NOW, NOW + 3600, NOW), ([], {}))
        self.assertEqual(srv.requests, [])

    def test_drop_counts_add_up_across_pages(self):
        srv = Server(FIRST, FIRST + 6000 * 60)
        srv.rows = [(t, p) if t % 600 else (t, -1.0) for t, p in srv.rows]                          # every tenth minute has a negative price
        bars, dropped = self.client(srv).series("XAUUSD", "M1", FIRST, FIRST + 6000 * 60, NOW)
        self.assertEqual(dropped, {"non positive price": 601})
        self.assertEqual(len(bars), 6001 - 601)

    def test_rows_outside_the_asked_window_are_not_kept(self):
        page = json.dumps(doc([row(fmt(FIRST - 60)), row(fmt(FIRST)), row(fmt(FIRST + 60))])).encode()
        bars, dropped = Client(KEY, opener=lambda url, timeout=60: page, pause=0, sleep=lambda s: None).series(
            "XAUUSD", "M1", FIRST, FIRST, NOW)
        self.assertEqual([b.ts for b in bars], [FIRST])
        self.assertEqual(dropped, {"outside the window asked for": 2})

    def test_unsupported_requests_are_refused(self):
        c = self.client(Server(FIRST, LAST))
        for sym, tf in (("EURUSD", "M1"), ("XAUUSD", "H4"), ("XAUUSD", "D1")):
            with self.assertRaises(DataError):
                c.series(sym, tf, FIRST, LAST, NOW)


class TestMissingSpans(unittest.TestCase):
    def test_table(self):
        n = 60
        self.assertEqual(missing_spans(None, None, 100, 500, n), [(100, 500)])
        self.assertEqual(missing_spans(None, None, 500, 100, n), [])
        self.assertEqual(missing_spans(300, 400, 300, 400, n), [])                                  # all held
        self.assertEqual(missing_spans(300, 400, 100, 400, n), [(100, 240)])                         # older part only
        self.assertEqual(missing_spans(300, 400, 300, 700, n), [(460, 700)])                         # newer part only
        self.assertEqual(missing_spans(300, 400, 100, 700, n), [(100, 240), (460, 700)])
        self.assertEqual(missing_spans(300, 400, 350, 380, n), [])                                   # inside what is held
        self.assertEqual(missing_spans(300, 400, 100, 200, n), [(100, 200)])                         # entirely older, nothing joined to it
        self.assertEqual(missing_spans(300, 400, 500, 900, n), [(500, 900)])                         # entirely newer


def minute_bars(start, count, skip=()):
    return [Candle(start + 60 * i, 100.0 + i, 101.0 + i, 99.0 + i, 100.5 + i) for i in range(count) if i not in skip]


class TestBuildFull(unittest.TestCase):
    T0 = epoch(2026, 12, 7, 0, 0)

    def test_complete_buckets_match_plain_resampling(self):
        base = minute_bars(self.T0, 120)
        built, skipped = build_full(base, "M1", ["M15", "H1"], self.T0, self.T0 + 7200, self.T0 + 7200)
        self.assertEqual(built["M15"], resample(base, "M1", "M15"))
        self.assertEqual(built["H1"], resample(base, "M1", "H1"))
        self.assertEqual(skipped, {"M15": 0, "H1": 0})
        b = built["M15"][0]
        self.assertEqual((b.open, b.high, b.low, b.close), (100.0, 115.0, 99.0, 114.5))

    def test_a_bucket_with_a_missing_minute_is_skipped_and_counted(self):
        base = minute_bars(self.T0, 120, skip=(20,))
        built, skipped = build_full(base, "M1", ["M15", "H1"], self.T0, self.T0 + 7200, self.T0 + 7200)
        self.assertEqual([c.ts for c in built["M15"]], [self.T0 + 900 * i for i in range(8) if i != 1])
        self.assertEqual([c.ts for c in built["H1"]], [self.T0 + 3600])
        self.assertEqual(skipped, {"M15": 1, "H1": 1})

    def test_edges_and_forming_buckets_are_left_out(self):
        base = minute_bars(self.T0, 120)
        built, skipped = build_full(base, "M1", ["M15"], self.T0 + 60, self.T0 + 7200 - 60, self.T0 + 5400)
        self.assertEqual([c.ts for c in built["M15"]], [self.T0 + 900 * i for i in range(1, 6)])   # 00:00 starts before the range, 01:30 is still forming, 01:45 too
        self.assertEqual(skipped, {"M15": 0})                                                       # cut off edge buckets are out of range, not "incomplete"

    def test_h4_and_d1_follow_the_anchor_and_lower_timeframes_do_not(self):
        base = minute_bars(self.T0, 3 * 1440)
        built, _ = build_full(base, "M1", ["H1", "H4", "D1"], self.T0, self.T0 + 3 * 86400, self.T0 + 3 * 86400, anchor_offset_s=3 * 3600)
        self.assertEqual(built["H1"][0].ts, self.T0)
        self.assertEqual(built["H4"][0].ts, self.T0 + 3 * 3600)
        self.assertEqual(len(built["D1"]), 2)                                                       # the days that start before or end after the data are out
        self.assertEqual(built["D1"][0].ts, self.T0 + 3 * 3600)

    def test_an_anchor_that_fits_no_other_timeframe_moves_only_h4_and_d1(self):
        base = minute_bars(self.T0, 3 * 1440)
        built, _ = build_full(base, "M1", ["M15", "H1", "H4", "D1"], self.T0, self.T0 + 3 * 86400, self.T0 + 3 * 86400,
                              anchor_offset_s=600)
        self.assertEqual(built["M15"][0].ts, self.T0)                                              # 10 minutes is no multiple of 15 or 60,
        self.assertEqual(built["H1"][0].ts, self.T0)                                               # so an anchor leaking in would show
        self.assertEqual(len(built["M15"]), 288)
        self.assertEqual(len(built["H1"]), 72)
        self.assertEqual(built["H4"][0].ts, self.T0 + 600)
        self.assertEqual(built["D1"][0].ts, self.T0 + 600)

    def test_market_hours_excuse_missing_bars_only_while_the_market_is_closed(self):
        class Hours:                                           # closed 22:00 to 22:59 each day, like a spot daily break
            def is_open(self, ts):
                return dt.datetime.fromtimestamp(ts, UTC).hour != 22

        day = [Candle(self.T0 + 3600 * h, 1.0, 2.0, 0.5, 1.5) for h in range(24)]
        no_break = [c for c in day if dt.datetime.fromtimestamp(c.ts, UTC).hour != 22]
        for clock, want, skipped in ((None, [], 1), (Hours(), [self.T0], 0)):
            built, sk = build_full(no_break, "H1", ["D1"], self.T0, self.T0 + 86400, self.T0 + 86400, clock=clock)
            self.assertEqual(([c.ts for c in built["D1"]], sk["D1"]), (want, skipped))
        missing_open_hour = [c for c in no_break if dt.datetime.fromtimestamp(c.ts, UTC).hour != 10]
        built, sk = build_full(missing_open_hour, "H1", ["D1"], self.T0, self.T0 + 86400, self.T0 + 86400, clock=Hours())
        self.assertEqual((built["D1"], sk["D1"]), ([], 1))                                          # a hole while open is still a hole
        built, sk = build_full(day, "H1", ["D1"], self.T0, self.T0 + 86400, self.T0 + 86400, clock=Hours())
        self.assertEqual(([c.ts for c in built["D1"]], sk["D1"]), ([self.T0], 0))                   # a feed that quotes in the break is kept as given
        self.assertEqual(built["D1"][0].high, 2.0)

    def test_a_bucket_that_is_wholly_closed_and_only_partly_present_is_skipped(self):
        class Never:
            def is_open(self, ts):
                return False

        base = [Candle(self.T0 + 3600 * h, 1.0, 2.0, 0.5, 1.5) for h in range(2)]                  # two of four hours of an H4 bucket
        built, sk = build_full(base, "H1", ["H4"], self.T0, self.T0 + 14400, self.T0 + 14400, clock=Never())
        self.assertEqual((built["H4"], sk["H4"]), ([], 1))

    def test_a_coarser_base_works_too(self):
        base = [Candle(self.T0 + 900 * i, 1.0, 2.0, 0.5, 1.5) for i in range(16)]
        built, skipped = build_full(base, "M15", ["H1", "H4"], self.T0, self.T0 + 16 * 900, self.T0 + 16 * 900)
        self.assertEqual((len(built["H1"]), len(built["H4"]), skipped["H4"]), (4, 1, 0))


class TestValidationUsesSpotHours(unittest.TestCase):
    def test_clock_for_gives_this_feed_the_observed_spot_hours(self):
        c = cli.clock_for("twelvedata")
        self.assertFalse(c.is_open(epoch(2026, 12, 5, 22, 30)))                                     # Friday after the close
        self.assertFalse(c.is_open(epoch(2026, 12, 8, 22, 30)))                                     # the daily break
        self.assertTrue(c.is_open(epoch(2026, 12, 6, 23, 30)))                                      # Sunday after the open

    def test_a_missing_bar_counts_only_while_the_market_is_open(self):
        c = cli.clock_for("twelvedata")
        base = epoch(2026, 12, 8, 21, 55)                                                           # Tuesday, break from 22:00 to 22:59 UTC
        closed = [Candle(base, 1.0, 2.0, 0.5, 1.5), Candle(base + 3600 * 1 + 300, 1.0, 2.0, 0.5, 1.5)]
        self.assertEqual(validate(closed, "M5", c), [])                                             # the hole is the break
        opened = [Candle(base - 7200, 1.0, 2.0, 0.5, 1.5), Candle(base - 7200 + 900, 1.0, 2.0, 0.5, 1.5)]
        self.assertEqual([i.kind for i in validate(opened, "M5", c)], ["gap"])                      # a hole in open hours


class TestCli(unittest.TestCase):
    def run_cli(self, db, *args, now=NOW, server=None, env=KEY):
        out, err = io.StringIO(), io.StringIO()
        fixed = types.SimpleNamespace(time=lambda: now, sleep=lambda s: None)
        env_patch = mock.patch.dict(os.environ, {twelvedata.KEY_ENV: env} if env else {}, clear=False)
        if not env:
            env_patch = mock.patch.dict(os.environ, {k: v for k, v in os.environ.items() if k != twelvedata.KEY_ENV}, clear=True)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), env_patch, mock.patch.object(cli, "time", fixed), \
                mock.patch.object(twelvedata, "http_get", server or mock.Mock(side_effect=AssertionError("no network allowed"))):
            code = cli.main(["--db", db] + list(args))
        return code, out.getvalue(), err.getvalue()

    def test_fetch_stores_m1_builds_higher_timeframes_and_never_shows_the_key(self):
        start = epoch(2026, 12, 7, 0, 0)
        srv = Server(start, NOW)
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "m.sqlite")
            code, out, err = self.run_cli(db, "fetch-twelvedata", "--from", "2026-12-07", "--build", "M5,M15,H1,H4,D1", "--pause", "0", server=srv)
            self.assertEqual(code, 0, out + err)
            self.assertNotIn(KEY, out + err)
            self.assertIn("1 request(s) used", out)
            st = CandleStore(db)
            self.addCleanup(st.close)
            m1 = st.get("XAUUSD", "twelvedata", "M1")
            self.assertEqual((m1[0].ts, m1[-1].ts, len(m1)), (start, epoch(2026, 12, 7, 22, 13), 22 * 60 + 14))
            h1 = st.get("XAUUSD", "twelvedata", "H1")
            self.assertEqual((h1[0].ts, h1[-1].ts), (start, epoch(2026, 12, 7, 21)))                 # 22:00 is not finished at 22:14
            self.assertEqual(len(st.get("XAUUSD", "twelvedata", "M5")), 22 * 12 + 2)                  # to the 22:05 bar, 22:10 is not finished
            self.assertEqual(st.get("XAUUSD", "twelvedata", "D1"), [])                                # day not finished
            self.assertEqual(st.get("XAUUSD", "twelvedata", "H4")[-1].ts, epoch(2026, 12, 7, 16))
            self.assertEqual(validate(m1, "M1", cli.clock_for("twelvedata")), [])                  # contiguous
            self.assertIn("not the FundedGrowX feed", out)

    def test_a_second_run_asks_only_for_what_is_missing(self):
        srv = Server(epoch(2026, 12, 6), NOW + 3600)
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "m.sqlite")
            self.run_cli(db, "fetch-twelvedata", "--from", "2026-12-07", "--pause", "0", server=srv)
            first_calls = len(srv.requests)
            later = NOW + 1800
            code, out, _ = self.run_cli(db, "fetch-twelvedata", "--from", "2026-12-07", "--pause", "0", server=srv, now=later)
            self.assertEqual(code, 0)
            newer = srv.requests[first_calls:]
            self.assertEqual(len(newer), 1)
            self.assertEqual(newer[0]["start_date"], fmt(epoch(2026, 12, 7, 22, 14)))                 # right after the last stored bar
            before = len(srv.requests)
            code, out, _ = self.run_cli(db, "fetch-twelvedata", "--from", "2026-12-06", "--pause", "0", server=srv, now=later)
            self.assertEqual(len(srv.requests), before + 1)
            self.assertEqual((srv.requests[-1]["start_date"], srv.requests[-1]["end_date"]),
                             (fmt(epoch(2026, 12, 6)), fmt(epoch(2026, 12, 6, 23, 59))))             # only the older part, ending right before what is held

    def test_no_key_a_bad_build_and_a_too_big_request_are_refused_before_the_network(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "m.sqlite")
            code, _, err = self.run_cli(db, "fetch-twelvedata", "--days", "1", env="")
            self.assertEqual(code, 2)
            self.assertIn("TWELVEDATA_API_KEY", err)
            code, _, err = self.run_cli(db, "fetch-twelvedata", "--days", "1", "--build", "M1")
            self.assertEqual(code, 2)
            code, _, err = self.run_cli(db, "fetch-twelvedata", "--days", "400", "--max-calls", "5")
            self.assertEqual(code, 2)
            self.assertIn("--max-calls", err)
            code, _, err = self.run_cli(db, "fetch-twelvedata")
            self.assertEqual(code, 2)
            self.assertIn("--from DATE or --days N", err)

    def test_a_failure_keeps_every_page_already_received_and_the_run_resumes(self):
        start = epoch(2026, 11, 25)
        total = (epoch(2026, 12, 7, 22, 14) - start) // 60                                         # minutes up to the last closed one
        srv = Server(start, NOW)
        calls = []

        def flaky(url, timeout=60.0):
            calls.append(url)
            if len(calls) == 3:
                raise http_error(403)
            return srv(url)

        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "m.sqlite")
            code, out, err = self.run_cli(db, "fetch-twelvedata", "--from", "2026-11-25", "--pause", "0", server=flaky)
            self.assertEqual(code, 2)
            self.assertIn("refused the request", err)
            self.assertIn("continues from there", err)
            self.assertNotIn(KEY, out + err)
            st = CandleStore(db)
            self.addCleanup(st.close)
            held = st.get("XAUUSD", "twelvedata", "M1")
            self.assertEqual((held[0].ts, len(held)), (start, 10000))                                # two full pages from the start, contiguous
            self.assertEqual(validate(held, "M1", cli.clock_for("twelvedata")), [])
            code, out, err = self.run_cli(db, "fetch-twelvedata", "--from", "2026-11-25", "--pause", "0", server=srv)
            self.assertEqual(code, 0, err)
            held = st.get("XAUUSD", "twelvedata", "M1")
            self.assertEqual(len(held), total)
            self.assertEqual(validate(held, "M1", cli.clock_for("twelvedata")), [])

    def test_an_older_span_is_paged_newest_first_so_a_stop_leaves_no_hole(self):
        srv = Server(epoch(2026, 11, 1), NOW)
        calls = []

        def flaky(url, timeout=60.0):
            calls.append(url)
            if len(calls) == 3:                                                                       # two older pages arrive, the third is refused
                raise http_error(403)
            return srv(url)

        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "m.sqlite")
            self.run_cli(db, "fetch-twelvedata", "--from", "2026-12-07", "--pause", "0", server=srv)
            st = CandleStore(db)
            self.addCleanup(st.close)
            recent = len(st.get("XAUUSD", "twelvedata", "M1"))
            code, _, _ = self.run_cli(db, "fetch-twelvedata", "--from", "2026-11-20", "--pause", "0", server=flaky)
            self.assertEqual(code, 2)
            held = st.get("XAUUSD", "twelvedata", "M1")
            self.assertEqual(len(held), recent + 10000)                                               # the two newest older pages
            self.assertEqual(held[-1].ts, epoch(2026, 12, 7, 22, 13))
            self.assertEqual(validate(held, "M1", cli.clock_for("twelvedata")), [])                                          # they join what was held, no hole


if __name__ == "__main__":
    unittest.main()
