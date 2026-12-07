"""Offline tests for the Dukascopy adapter. No network: a fake opener plays the server."""
import contextlib
import datetime as dt
import http.client
import io
import json
import lzma
import os
import struct
import tempfile
import types
import unittest
from unittest import mock

from xauusd import cli
from xauusd.data import dukascopy
from xauusd.data.dukascopy import Downloader, build_timeframes, decode_candles, day_url, with_spread
from xauusd.data.store import CandleStore
from xauusd.errors import DataError

import urllib.error

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
REC = struct.Struct(">IIIIIf")
D = dt.date


def epoch(y, mo, d, h=0, mi=0):
    return int(dt.datetime(y, mo, d, h, mi, tzinfo=dt.timezone.utc).timestamp())


def encode(rows):
    return lzma.compress(b"".join(REC.pack(*r) for r in rows), format=lzma.FORMAT_ALONE)


def real_rows():
    with open(os.path.join(FIX, "dukascopy_xauusd_2026-12-04_bid_excerpt.json")) as fh:
        doc = json.load(fh)
    return [tuple(r) for r in doc["records"]]


def synth(minutes, shift=0):
    """Valid rows for the given minutes of a day. Closed minutes (None marker) come as flat zero volume filler."""
    rows = []
    for m in minutes:
        if m < 0:                                   # filler
            p = 3790000 + shift
            rows.append((-m * 60, p, p, p, p, 0.0))
            continue
        o = 3700000 + 100 * (m % 50) + shift
        rows.append((m * 60, o, o + 50, o - 30, o + 90, 0.05))
    return rows


def http_error(code, headers=None):
    return urllib.error.HTTPError("http://x", code, "err", headers or {}, None)


class Recorder:
    """Fake server and fake clock in one: records requests and sleeps."""

    def __init__(self, script=None, files=None):
        self.calls = []
        self.sleeps = []
        self.script = list(script or [])          # outcomes played first, in order
        self.files = files or {}                  # url -> bytes, or an exception to raise

    def open(self, url):
        self.calls.append(url)
        if self.script:
            out = self.script.pop(0)
        else:
            out = self.files.get(url, http_error(404))
        if isinstance(out, BaseException):
            raise out
        return out

    def sleep(self, s):
        self.sleeps.append(s)


NOW = epoch(2026, 12, 7, 12, 0) + 30              # 12:00:30 UTC on 2026-12-07


def downloader(rec, cache=None, **kw):
    return Downloader(cache_dir=cache, opener=rec.open, sleep=rec.sleep, now=lambda: NOW, **kw)


class TestDecode(unittest.TestCase):
    def test_real_excerpt_decodes_and_drops_filler(self):
        res = decode_candles(encode(real_rows()), D(2026, 12, 4), 1000)
        self.assertEqual(len(res.candles), 9)
        self.assertEqual(res.padded, 3)                       # 22:00, 22:01, 22:02 are flat and zero volume
        spike = [c for c in res.candles if c.ts == epoch(2026, 12, 4, 13, 30)][0]
        self.assertEqual((spike.open, spike.high, spike.low, spike.close), (3638.48, 3692.595, 3637.0, 3690.01))
        self.assertTrue(all(c.volume == 0.0 and c.spread is None for c in res.candles))
        self.assertEqual(res.candles[-1].ts, epoch(2026, 12, 4, 21, 59))

    def test_empty_file_is_an_empty_day(self):
        self.assertEqual(decode_candles(b"", D(2026, 12, 6), 1000), ([], 0))

    def test_bad_files_raise(self):
        day = D(2026, 12, 4)
        good = real_rows()
        bad = {
            "not lzma": b"this is not a bi5 file",
            "html": b"<html><body><h1>503 Service Unavailable</h1></body></html>",
            "partial record": lzma.compress(REC.pack(*good[0]) + b"\x00" * 5, format=lzma.FORMAT_ALONE),
            "offset not a minute": encode([(61,) + good[0][1:]]),
            "offset past the day": encode([(86400,) + good[0][1:]]),
            "time goes backwards": encode([good[1], good[0]]),
            "duplicate minute": encode([good[0], good[0]]),
            "low above high": encode([(0, 3700000, 3700000, 3800000, 3600000, 1.0)]),
            "zero price": encode([(0, 0, 0, 0, 0, 1.0)]),
        }
        for name, raw in bad.items():
            with self.subTest(name):
                with self.assertRaises(DataError):
                    decode_candles(raw, day, 1000)

    def test_truncated_stream_raises(self):
        raw = encode(real_rows())
        with self.assertRaises(DataError):
            decode_candles(raw[: len(raw) // 2], D(2026, 12, 4), 1000)

    def test_a_real_bar_with_zero_volume_but_a_range_is_kept(self):
        res = decode_candles(encode([(0, 3700000, 3700500, 3699500, 3701000, 0.0)]), D(2026, 12, 1), 1000)
        self.assertEqual(len(res.candles), 1)
        self.assertEqual(res.padded, 0)


class TestUrlAndSpread(unittest.TestCase):
    def test_month_in_url_is_zero_based(self):
        self.assertEqual(day_url("XAUUSD", D(2026, 12, 4), "BID"),
                         "https://datafeed.dukascopy.com/datafeed/XAUUSD/2026/11/04/BID_candles_min_1.bi5")
        self.assertTrue(day_url("XAUUSD", D(2026, 1, 31), "ASK").endswith("/2026/00/31/ASK_candles_min_1.bi5"))
        with self.assertRaises(ValueError):
            day_url("XAUUSD", D(2026, 1, 31), "MID")

    def test_spread_is_ask_close_minus_bid_close_and_gaps_stay_unknown(self):
        bid = decode_candles(encode(synth([0, 1, 2])), D(2026, 11, 4), 1000).candles
        ask = decode_candles(encode(synth([0, 2], shift=500)), D(2026, 11, 4), 1000).candles
        out = with_spread(bid, ask)
        self.assertEqual([c.spread for c in out], [0.5, None, 0.5])
        self.assertEqual([c.close for c in out], [c.close for c in bid])      # prices stay BID


class TestDownloader(unittest.TestCase):
    URL = day_url("XAUUSD", D(2026, 11, 4), "BID")

    def test_retries_throttling_with_growing_backoff(self):
        rec = Recorder(script=[http_error(503), http_error(503), encode(synth([0]))])
        dl = downloader(rec)
        self.assertEqual(len(dl.day("XAUUSD", D(2026, 11, 4), with_ask=False).candles), 1)
        self.assertEqual(rec.sleeps, [3.0, 6.0])
        self.assertEqual(len(rec.calls), 3)

    def test_every_retry_is_reported_when_a_log_is_given(self):
        rec = Recorder(script=[http_error(503), ConnectionResetError("reset"), encode(synth([0]))])
        lines = []
        downloader(rec, log=lines.append).day("XAUUSD", D(2026, 11, 4), with_ask=False)
        self.assertEqual(len(lines), 2)
        self.assertIn("HTTP 503", lines[0])
        self.assertIn("2026/10/04/BID_candles_min_1.bi5", lines[0])
        self.assertIn("ConnectionResetError", lines[1])

    def test_retry_after_header_is_honoured_and_capped(self):
        rec = Recorder(script=[http_error(429, {"Retry-After": "7"}), http_error(503, {"Retry-After": "9999"}),
                               encode(synth([0]))])
        downloader(rec).day("XAUUSD", D(2026, 11, 4), with_ask=False)
        self.assertEqual(rec.sleeps, [7.0, 120.0])

    def test_html_error_page_and_dropped_connections_are_retried(self):
        rec = Recorder(script=[b"<html>503 Service Unavailable</html>", ConnectionResetError("reset"),
                               http.client.IncompleteRead(b"x"), urllib.error.URLError("dns"), encode(synth([0]))])
        res = downloader(rec, retries=5).day("XAUUSD", D(2026, 11, 4), with_ask=False)
        self.assertEqual(len(res.candles), 1)
        self.assertEqual(len(rec.sleeps), 4)

    def test_gives_up_after_the_retry_limit_and_says_why(self):
        rec = Recorder(script=[http_error(503)] * 3)
        with self.assertRaises(DataError) as cm:
            downloader(rec, retries=3).day("XAUUSD", D(2026, 11, 4), with_ask=False)
        self.assertIn("3 attempts", str(cm.exception))
        self.assertEqual(len(rec.calls), 3)
        self.assertEqual(len(rec.sleeps), 2)                  # no pointless wait after the last attempt

    def test_a_refusal_is_not_retried(self):
        rec = Recorder(script=[http_error(403)])
        with self.assertRaises(DataError):
            downloader(rec).day("XAUUSD", D(2026, 11, 4), with_ask=False)
        self.assertEqual(len(rec.calls), 1)

    def test_404_means_no_file_for_that_day(self):
        rec = Recorder()
        res = downloader(rec).day("XAUUSD", D(2026, 11, 7), with_ask=True)
        self.assertEqual((res.has_file, res.candles), (False, []))
        self.assertEqual(len(rec.calls), 1)                   # no ASK request when there is no BID file

    def test_pause_between_network_requests_only(self):
        files = {day_url("XAUUSD", D(2026, 11, 4), s): encode(synth([0, 1])) for s in ("BID", "ASK")}
        rec = Recorder(files=files)
        res = downloader(rec, pause=1.5).day("XAUUSD", D(2026, 11, 4))
        self.assertEqual(rec.sleeps, [1.5])                   # one pause between the two requests, none before the first
        self.assertEqual([c.spread for c in res.candles], [0.0, 0.0])

    def test_ask_file_missing_fails_closed(self):
        rec = Recorder(files={self.URL: encode(synth([0]))})
        with self.assertRaises(DataError):
            downloader(rec).day("XAUUSD", D(2026, 11, 4))

    def test_no_ask_skips_the_ask_file_and_leaves_spread_unknown(self):
        rec = Recorder(files={self.URL: encode(synth([0, 1]))})
        res = downloader(rec).day("XAUUSD", D(2026, 11, 4), with_ask=False)
        self.assertEqual(len(rec.calls), 1)
        self.assertTrue(all(c.spread is None for c in res.candles))

    def test_unknown_symbol_is_refused(self):
        with self.assertRaises(DataError):
            downloader(Recorder()).day("EURUSD", D(2026, 11, 4))

    def test_bar_still_forming_today_is_not_returned(self):
        day = D(2026, 12, 7)                                  # NOW is 12:00:30, so the 12:00 bar has not closed
        rec = Recorder(files={day_url("XAUUSD", day, "BID"): encode(synth([718, 719, 720]))})
        res = downloader(rec).day("XAUUSD", day, with_ask=False)
        self.assertEqual([c.ts for c in res.candles], [epoch(2026, 12, 7, 11, 58), epoch(2026, 12, 7, 11, 59)])


class TestCache(unittest.TestCase):
    def files(self, day):
        return {day_url("XAUUSD", day, s): encode(synth([0, 1])) for s in ("BID", "ASK")}

    def test_past_days_come_from_the_cache_the_second_time(self):
        with tempfile.TemporaryDirectory() as d:
            day = D(2026, 11, 4)
            first = Recorder(files=self.files(day))
            r1 = downloader(first, cache=d).day("XAUUSD", day)
            self.assertFalse(r1.from_cache)
            self.assertTrue(os.path.exists(os.path.join(d, "XAUUSD", "2026", "11", "04", "BID_candles_min_1.bi5")))
            second = Recorder()
            r2 = downloader(second, cache=d).day("XAUUSD", day)
            self.assertTrue(r2.from_cache)
            self.assertEqual((second.calls, second.sleeps), ([], []))
            self.assertEqual(r1.candles, r2.candles)

    def test_today_is_never_cached(self):
        with tempfile.TemporaryDirectory() as d:
            day = D(2026, 12, 7)
            rec = Recorder(files=self.files(day))
            downloader(rec, cache=d).day("XAUUSD", day)
            self.assertEqual(os.listdir(d), [])

    def test_missing_days_are_remembered_so_the_server_is_not_asked_again(self):
        with tempfile.TemporaryDirectory() as d:
            day = D(2026, 11, 7)
            downloader(Recorder(), cache=d).day("XAUUSD", day)
            again = Recorder()
            res = downloader(again, cache=d).day("XAUUSD", day)
            self.assertEqual((res.has_file, again.calls), (False, []))

    def test_a_corrupt_download_is_never_cached(self):
        with tempfile.TemporaryDirectory() as d:
            day = D(2026, 11, 4)
            rec = Recorder(files={day_url("XAUUSD", day, "BID"): b"\x00garbage that is not lzma"})
            with self.assertRaises(DataError):
                downloader(rec, cache=d).day("XAUUSD", day, with_ask=False)
            self.assertEqual(os.listdir(d), [])


class TestBuildTimeframes(unittest.TestCase):
    def two_days(self):
        out = []
        for day in (D(2026, 11, 4), D(2026, 11, 5)):
            out += decode_candles(encode(synth(range(1440))), day, 1000).candles
        return out

    def test_resampled_bars_follow_the_m1_data(self):
        m1 = self.two_days()
        start, end = epoch(2026, 11, 4), epoch(2026, 11, 6)
        built = build_timeframes(m1, ["M5", "H1", "H4"], start, end, as_of=end + 10)
        self.assertEqual({k: len(v) for k, v in built.items()}, {"M5": 576, "H1": 48, "H4": 12})
        m5 = built["M5"][0]
        self.assertEqual((m5.open, m5.close), (m1[0].open, m1[4].close))
        self.assertEqual((m5.high, m5.low), (max(c.high for c in m1[:5]), min(c.low for c in m1[:5])))

    def test_shifted_h4_anchor_skips_the_half_built_edge_bars(self):
        m1 = self.two_days()
        start, end = epoch(2026, 11, 4), epoch(2026, 11, 6)
        built = build_timeframes(m1, ["H4"], start, end, as_of=end + 10, anchor_offset_s=3600)
        self.assertEqual(len(built["H4"]), 11)
        self.assertEqual(built["H4"][0].ts, start + 3600)

    def test_m1_and_unknown_timeframes_are_refused(self):
        for tf in ("M1", "H2"):
            with self.assertRaises(DataError):
                build_timeframes([], [tf], 0, 1, 1)


class TestDukascopyClock(unittest.TestCase):
    """Hours observed in the real files: last Friday bar 21:59 UTC, daily break 22:00 to 23:00 UTC, Sunday open 23:00 UTC."""

    def test_feed_clock_matches_the_observed_week(self):
        c = cli.clock_for("dukascopy")
        self.assertFalse(c.is_open(epoch(2026, 12, 6, 22, 30)))      # Sunday, before the feed's open
        self.assertTrue(c.is_open(epoch(2026, 12, 6, 23, 0)))
        self.assertTrue(c.is_open(epoch(2026, 12, 4, 21, 59)))       # Friday, last bar
        self.assertFalse(c.is_open(epoch(2026, 12, 4, 22, 0)))
        self.assertFalse(c.is_open(epoch(2026, 12, 2, 22, 30)))      # Wednesday daily break
        self.assertTrue(c.is_open(epoch(2026, 12, 2, 23, 0)))

    def test_the_assumed_broker_clock_is_left_alone(self):
        self.assertTrue(cli.clock_for("broker").is_open(epoch(2026, 12, 6, 22, 30)))


class TestCliFetchDukascopy(unittest.TestCase):
    def serve(self):
        files = {}
        thu, fri = D(2026, 11, 5), D(2026, 11, 6)
        for side, shift in (("BID", 0), ("ASK", 500)):
            files[day_url("XAUUSD", thu, side)] = encode(synth(range(1440), shift))
            files[day_url("XAUUSD", fri, side)] = encode(synth(list(range(1320)) + [-m for m in range(1320, 1440)], shift))
        return files                                          # Saturday is not served: 404

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_fetch_stores_m1_and_higher_timeframes_with_spread(self):
        files, calls = self.serve(), []

        def fake_get(url, timeout=30.0):
            calls.append(url)
            if url in files:
                return files[url]
            raise http_error(404)

        fixed = types.SimpleNamespace(time=lambda: NOW, sleep=lambda s: None)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(dukascopy, "http_get", fake_get), \
                mock.patch.object(cli, "time", fixed):
            db, cache = os.path.join(d, "m.sqlite"), os.path.join(d, "raw")
            args = ("--db", db, "fetch-dukascopy", "--from", "2026-11-05", "--to", "2026-11-07",
                    "--pause", "0", "--cache", cache)
            code, out, err = self.run_cli(*args)
            self.assertEqual(code, 0, err)
            self.assertIn("120 filler dropped", out)
            self.assertIn("2026-11-07 Sat", out)
            self.assertIn("median 0.500", out)
            store = CandleStore(db)
            try:
                got = {tf: n for (_s, src, tf, n, _a, _b) in store.series() if src == "dukascopy"}
                self.assertEqual(got, {"M1": 2760, "M5": 552, "M15": 184, "H1": 46, "H4": 12})
                m1 = store.get("XAUUSD", "dukascopy", "M1")
                self.assertTrue(all(c.spread == 0.5 for c in m1))
                self.assertEqual(m1[-1].ts, epoch(2026, 11, 6, 21, 59))          # the Friday filler was not stored
            finally:
                store.close()
            first_calls = len(calls)
            code, out, err = self.run_cli(*args)                                  # resume from the cache
            self.assertEqual(code, 0, err)
            self.assertEqual(len(calls), first_calls)
            self.assertIn("cache", out)

    def test_bad_arguments_exit_with_an_error_and_store_nothing(self):
        fixed = types.SimpleNamespace(time=lambda: NOW, sleep=lambda s: None)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(cli, "time", fixed), \
                mock.patch.object(dukascopy, "http_get", side_effect=AssertionError("no network allowed")):
            base = ("--db", os.path.join(d, "m.sqlite"), "fetch-dukascopy", "--cache", os.path.join(d, "raw"))
            cases = {
                "to before from": ("--from", "2026-11-06", "--to", "2026-11-05"),
                "future end": ("--from", "2026-12-01", "--to", "2026-12-31"),
                "bad date": ("--from", "yesterday"),
                "too long": ("--from", "2026-01-01", "--to", "2026-12-01"),
                "M1 as target": ("--from", "2026-11-05", "--tfs", "M1"),
            }
            for name, extra in cases.items():
                with self.subTest(name):
                    code, out, err = self.run_cli(*base, *extra)
                    self.assertEqual(code, 2)
                    self.assertIn("error:", err)


if __name__ == "__main__":
    unittest.main()
