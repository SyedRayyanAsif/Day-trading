"""Offline tests for Phase 6: calendar parsers, blackout engine, interpretation, USD context, headlines."""
import contextlib
import datetime as dt
import io
import json
import math
import os
import shutil
import tempfile
import types
import unittest
from zoneinfo import ZoneInfo
from unittest import mock

from xauusd import cli, news_cli
from xauusd.data.store import CandleStore
from xauusd.data.timeframes import Candle
from xauusd.errors import ConfigError, DataError
from xauusd.news import bea, blackout, calendar, fed, headlines, interpret, manual, usd
from xauusd.news.config import load_news_config
from xauusd.news.events import Coverage, Event, day_bounds, local_to_utc, parse_clock
from xauusd.news.net import Fetcher
from xauusd.news.store import NewsStore
from tests.test_dukascopy import Recorder, http_error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")
NY = "America/New_York"
UTC = dt.timezone.utc


def epoch(y, mo, d, h=0, mi=0):
    return int(dt.datetime(y, mo, d, h, mi, tzinfo=UTC).timestamp())


NOW = epoch(2026, 12, 7, 21, 0)


def opened(test, store):
    """Close a store when the test ends so no database handle is left to the garbage collector."""
    test.addCleanup(store.close)
    return store


def fixture(name, binary=False):
    with open(os.path.join(FIX, name), "rb" if binary else "r", **({} if binary else {"encoding": "utf-8"})) as fh:
        return fh.read()


def make_cfg(**class_overrides):
    """The shipped config with chosen class settings changed, so tests do not depend on the shipped windows."""
    with open(os.path.join(ROOT, "config", "news.json")) as fh:
        raw = json.load(fh)
    for cls, change in class_overrides.items():
        raw["classes"][cls].update(change)
    d = tempfile.mkdtemp()
    p = os.path.join(d, "news.json")
    with open(p, "w") as fh:
        json.dump(raw, fh)
    return load_news_config(p)


class TestTimes(unittest.TestCase):
    def test_clock_formats(self):
        for text, want in (("2:00 p.m.", (14, 0)), ("8:30 AM", (8, 30)), ("12:00 a.m.", (0, 0)), ("12:30 p.m.", (12, 30)),
                           ("10:00 a.m.", (10, 0)), ("1:30 PM", (13, 30)), ("", None), (None, None), ("   ", None)):
            self.assertEqual(parse_clock(text), want, text)
        for bad in ("noon", "25:00 a.m.", "13:00 p.m.", "0:30 a.m.", "8:60 AM", "8:75 AM", "TBD", "14:00"):
            with self.assertRaises(DataError, msg=bad):
                parse_clock(bad)

    def test_local_to_utc_follows_daylight_saving(self):
        self.assertEqual(local_to_utc(dt.date(2026, 12, 9), (14, 0), NY), epoch(2026, 12, 9, 19))
        self.assertEqual(local_to_utc(dt.date(2027, 7, 28), (14, 0), NY), epoch(2027, 7, 28, 18))

    def test_a_time_that_happens_twice_or_never_is_refused(self):
        with self.assertRaisesRegex(DataError, "happens twice"):
            local_to_utc(dt.date(2026, 11, 1), (1, 30), NY)          # clocks go back, 01:30 occurs twice
        with self.assertRaisesRegex(DataError, "does not exist"):
            local_to_utc(dt.date(2027, 3, 14), (2, 30), NY)          # clocks go forward, 02:30 does not exist
        self.assertEqual(local_to_utc(dt.date(2027, 3, 14), (3, 0), NY), epoch(2027, 3, 14, 7))   # the first real minute after the jump
        self.assertEqual(local_to_utc(dt.date(2026, 11, 1), (2, 0), NY), epoch(2026, 11, 1, 7))   # and after the repeat
        with self.assertRaises(DataError):
            local_to_utc(dt.date(2026, 12, 9), (14, 0), "Not/AZone")

    def test_day_bounds_are_local_midnights(self):
        s, e = day_bounds(dt.date(2026, 12, 1), dt.date(2026, 12, 31), NY)
        self.assertEqual((s, e), (epoch(2026, 12, 1, 5), epoch(2027, 1, 1, 5)))


class TestFedJson(unittest.TestCase):
    def parse(self, raw=None, now=NOW):
        return fed.parse_calendar_json(raw or fixture("fed_calendar_excerpt.json", True), NY, "inferred", now, 7)

    def test_real_excerpt_gives_the_known_events(self):
        p = self.parse()
        by = {(e.cls, e.day, e.title): e for e in p.events}
        self.assertEqual(by[("FOMC", "2026-12-09", "FOMC Meeting")].ts, epoch(2026, 12, 9, 19, 0))
        self.assertEqual(by[("FOMC", "2026-12-09", "FOMC Press Conference")].ts, epoch(2026, 12, 9, 19, 30))
        self.assertEqual(by[("FOMC_MINUTES", "2026-12-30", "FOMC Minutes")].ts, epoch(2026, 12, 30, 19, 0))
        cook = [e for e in p.events if "Lisa D. Cook" in e.title][0]
        self.assertEqual((cook.cls, cook.day, cook.ts), ("FED_SPEECH", "2026-12-11", epoch(2026, 12, 11, 19, 15)))
        self.assertTrue(all(e.tz == NY and e.tz_status == "inferred" for e in p.events))
        self.assertEqual(p.rejected, [])

    def test_untracked_and_undatable_entries_are_counted_not_hidden(self):
        p = self.parse()
        self.assertGreater(p.ignored.get("Stat", 0), 0)
        self.assertGreater(p.ignored.get("Other", 0), 0)
        self.assertGreater(p.ignored.get("no month, cannot be dated", 0), 0)

    def test_a_conference_listed_for_two_days_becomes_two_events(self):
        conf = [e for e in self.parse().events if "Artificial Intelligence Symposium" in e.title]
        self.assertEqual(sorted(e.day for e in conf), ["2021-01-12", "2021-01-13"])

    def test_unrecognised_tracked_titles_and_bad_days_are_rejected_loudly(self):
        doc = {"events": [
            {"type": "FOMC", "title": "FOMC Surprise Meeting", "time": "2:00 p.m.", "month": "2026-12", "days": "9"},
            {"type": "Speeches", "title": "Speech - X", "time": "2:00 p.m.", "month": "2026-12", "days": "soon"},
            {"type": "Speeches", "title": "Speech - Y", "time": "late", "month": "2026-12", "days": "9"},
            {"type": "Speeches", "title": "Speech - Z", "time": "", "month": "2026-12", "days": "9"}]}
        p = self.parse(json.dumps(doc).encode())
        self.assertEqual(len(p.rejected), 3)
        self.assertEqual([(e.title, e.ts) for e in p.events], [("Speech - Z", None)])      # a date without a time stays untimed

    def test_coverage_spans_and_the_short_speech_horizon(self):
        p = self.parse()
        cov = {c.cls: c for c in p.coverage}
        self.assertEqual(cov["FOMC"].end_ts, epoch(2027, 1, 1, 5))                          # to the end of the last listed month
        self.assertEqual(cov["FED_SPEECH"].end_ts, NOW + 7 * 86400)                         # speeches are only listed days ahead
        self.assertEqual(set(cov), {"FOMC", "FOMC_MINUTES", "BEIGE_BOOK", "FED_SPEECH"})

    def test_garbage_fails_closed(self):
        for raw in (b"not json", b"{}", b'{"events": []}', b'{"events": [{}]}'):
            with self.assertRaises(DataError, msg=raw):
                self.parse(raw)


class TestFomcPage(unittest.TestCase):
    def parse(self, **kw):
        return fed.parse_fomc_page(fixture("fed_fomc_excerpt.html"), NY, "inferred", (14, 0), **kw)

    def test_2027_meetings_get_decision_day_and_inferred_time(self):
        p = self.parse()
        days = {e.day: e for e in p.events}
        for d in ("2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09", "2027-07-28", "2027-09-15", "2027-10-27", "2027-11-17"):
            self.assertIn(d, days)
        self.assertEqual(days["2027-01-27"].ts, epoch(2027, 1, 27, 19))                    # winter: 14:00 ET is 19:00 UTC
        self.assertEqual(days["2027-03-17"].ts, epoch(2027, 3, 17, 18))                    # after the clocks change
        self.assertTrue(all(e.status == "inferred" and e.cls == "FOMC" for e in p.events))

    def test_cross_month_rows_notation_votes_and_filters(self):
        p = self.parse()
        self.assertIn("2024-05-01", [e.day for e in p.events])                              # "Apr/May 30-1" ends on 1 May
        self.assertEqual(p.ignored, {"notation votes": 1})
        self.assertEqual(p.rejected, [])
        p2 = self.parse(known_days={"2027-01-27"}, since=dt.date(2027, 1, 1))
        days = [e.day for e in p2.events]
        self.assertNotIn("2027-01-27", days)                                                 # already known with a stated time
        self.assertNotIn("2026-01-28", days)                                                 # before `since`
        self.assertIn("2027-03-17", days)

    def test_coverage_runs_to_the_end_of_the_last_year_listed(self):
        c = self.parse().coverage[0]
        self.assertEqual((c.cls, c.start_ts, c.end_ts), ("FOMC", epoch(2024, 1, 1, 5), epoch(2028, 1, 1, 5)))

    def test_a_changed_layout_fails_closed(self):
        with self.assertRaises(DataError):
            fed.parse_fomc_page("<html>no panels here</html>", NY, "inferred", (14, 0))


class TestBea(unittest.TestCase):
    def parse(self, name):
        return bea.parse_schedule(fixture(name), NY, "inferred", name)

    def test_year_comes_from_the_tabs(self):
        self.assertEqual(bea.page_year(fixture("bea_full_excerpt.html")), 2026)             # between the 2025 and 2027 tabs
        self.assertEqual(bea.page_year(fixture("bea_next_excerpt.html")), 2027)

    def test_only_pce_and_gdp_are_tracked_with_real_times(self):
        p = self.parse("bea_full_excerpt.html")
        got = {(e.cls, e.day): e.ts for e in p.events}
        self.assertEqual(got[("PCE", "2026-12-23")], epoch(2026, 12, 23, 13, 30))            # 8:30 ET in December
        self.assertEqual(got[("PCE", "2026-01-22")], epoch(2026, 1, 22, 15, 0))              # that one is 10:00 ET
        self.assertIn(("GDP", "2026-02-20"), got)
        self.assertEqual(p.ignored, {"other BEA releases": 2})                                # trade, and GDP by state is not GDP
        self.assertEqual({c.cls for c in p.coverage}, {"PCE", "GDP"})
        self.assertEqual(p.coverage[0].start_ts, epoch(2026, 1, 1, 5))

    def test_next_year_page(self):
        p = self.parse("bea_next_excerpt.html")
        self.assertEqual(sorted((e.cls, e.day) for e in p.events), [("GDP", "2027-01-28"), ("PCE", "2027-01-28")])

    def test_rolling_upcoming_page_and_broken_pages_are_refused(self):
        with self.assertRaises(DataError):
            self.parse("bea_upcoming_excerpt.html")                                           # no year can be told
        page = fixture("bea_full_excerpt.html").replace("2025 Schedule", "2019 Schedule")
        with self.assertRaises(DataError):
            bea.parse_schedule(page, NY, "inferred", "x")                                      # tabs disagree about the year
        with self.assertRaises(DataError):
            bea.parse_schedule("<html>Primary tabs</html>", NY, "inferred", "x")


class TestNewsConfig(unittest.TestCase):
    def load_with(self, **change):
        with open(os.path.join(ROOT, "config", "news.json")) as fh:
            raw = json.load(fh)
        for k, v in change.items():
            if v is KeyError:
                raw.pop(k, None)
            else:
                raw[k] = v
        p = os.path.join(tempfile.mkdtemp(), "news.json")
        with open(p, "w") as fh:
            json.dump(raw, fh)
        return load_news_config(p)

    def test_the_manual_limit_is_read_and_an_absent_one_means_the_strict_default(self):
        self.assertEqual(self.load_with().manual_max_age_s, 7 * 86400)
        c = self.load_with(manual_calendar_max_age_days=KeyError)
        self.assertEqual(c.age_limit("manual"), c.max_age_s)                                        # nothing written down: as strict as fetched data

    def test_a_malformed_manual_limit_is_an_error(self):
        for bad in ({"value": 0}, {"value": -1}, {"value": "7"}, {"value": True}, {"status": "assumed"}, 7):
            with self.assertRaises(ConfigError, msg=repr(bad)):
                self.load_with(manual_calendar_max_age_days=bad)


class TestManual(unittest.TestCase):
    def load(self, doc, now=None):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "m.json")
        with open(p, "w") as fh:
            json.dump(doc, fh)
        return manual.load_manual(p, now)

    GOOD = {"coverage": [{"classes": ["NFP", "CPI"], "from": "2026-12-01", "to": "2027-03-31", "tz": NY,
                          "source": "copied from bls.gov/schedule by the user", "verified_on": "2026-12-05"}],
            "events": [{"class": "NFP", "at": "2027-01-08T08:30", "tz": NY, "title": "Employment Situation, December 2026"}],
            "values": [{"class": "NFP", "day": "2027-01-08", "forecast": 150, "previous": 120}]}

    def test_valid_file(self):
        m = self.load(self.GOOD)
        e = m.parsed.events[0]
        self.assertEqual((e.cls, e.ts, e.status, e.source), ("NFP", epoch(2027, 1, 8, 13, 30), "stated", "manual"))
        self.assertEqual({c.cls for c in m.parsed.coverage}, {"NFP", "CPI"})
        self.assertEqual(m.values[0]["forecast"], 150)
        c = m.parsed.coverage[0]
        self.assertEqual((c.status, c.verified_ts), ("stated", epoch(2026, 12, 5)))                 # checked that day, from midnight UTC
        self.assertIn("checked 2026-12-05", c.note)
        self.assertIn("copied from bls.gov/schedule", c.note)

    def test_a_web_sourced_date_can_be_marked_inferred_and_nothing_else_is_accepted(self):
        import copy
        doc = copy.deepcopy(self.GOOD)
        doc["coverage"][0]["status"] = "inferred"
        doc["events"][0]["status"] = "inferred"
        m = self.load(doc)
        self.assertEqual((m.parsed.events[0].status, m.parsed.coverage[0].status), ("inferred", "inferred"))
        for where in ("coverage", "events"):
            bad = copy.deepcopy(self.GOOD)
            bad[where][0]["status"] = "verified"                                                    # only a human reading the primary page could claim that
            with self.assertRaises(ConfigError, msg=where):
                self.load(bad)

    def test_a_verification_date_in_the_future_is_refused_but_today_is_fine(self):
        self.load(self.GOOD, now=epoch(2026, 12, 5, 0, 1))
        self.load(self.GOOD, now=epoch(2026, 12, 5, 23, 59))
        with self.assertRaisesRegex(ConfigError, "in the future"):
            self.load(self.GOOD, now=epoch(2026, 12, 4, 23, 59))

    def test_strict_validation(self):
        import copy
        def mutate(f):
            doc = copy.deepcopy(self.GOOD)
            f(doc)
            return doc
        cases = {
            "unknown top key": mutate(lambda d: d.update(extra=1)),
            "unknown event key": mutate(lambda d: d["events"][0].update(when="x")),
            "no tz": mutate(lambda d: d["events"][0].pop("tz")),
            "bad class": mutate(lambda d: d["events"][0].update({"class": "NFPP"})),
            "bad time format": mutate(lambda d: d["events"][0].update(at="2027-01-08 08:30")),
            "outside coverage": mutate(lambda d: d["events"][0].update(at="2027-06-04T08:30")),
            "class not covered": mutate(lambda d: d["events"][0].update({"class": "PPI"})),
            "repeated local hour": mutate(lambda d: (d["coverage"][0].update({"to": "2027-12-31"}), d["events"][0].update(at="2027-11-07T01:30"))),
            "empty source": mutate(lambda d: d["coverage"][0].update(source=" ")),
            "no verification date": mutate(lambda d: d["coverage"][0].pop("verified_on")),
            "bad verification date": mutate(lambda d: d["coverage"][0].update(verified_on="5 Dec")),
            "bad coverage status": mutate(lambda d: d["coverage"][0].update(status="verified")),
            "bad event status": mutate(lambda d: d["events"][0].update(status="guess")),
            "to before from": mutate(lambda d: d["coverage"][0].update({"to": "2026-11-01"})),
            "text figure": mutate(lambda d: d["values"][0].update(forecast="high")),
        }
        for name, doc in cases.items():
            with self.subTest(name):
                with self.assertRaises(ConfigError):
                    self.load(doc)

    def test_the_shipped_file_is_valid_and_its_dates_are_plausible(self):
        """Data integrity of the hand entered file: it loads, every release sits at 08:30 New York on a weekday,
        and NFP falls on a Friday. A typo in a date is the realistic failure, not a parser bug."""
        m = manual.load_manual(os.path.join(ROOT, "config", "calendar_manual.json"))
        self.assertTrue(m.parsed.events and m.parsed.coverage)
        for e in m.parsed.events:
            local = dt.datetime.fromtimestamp(e.ts, UTC).astimezone(ZoneInfo(NY))
            self.assertEqual((local.hour, local.minute), (8, 30), e)
            self.assertLess(local.weekday(), 5, e)
            if e.cls == "NFP":
                self.assertEqual(local.weekday(), 4, e)                                              # the jobs report is a Friday
            self.assertEqual(e.status, "inferred", e)                                                # none of these was read from bls.gov itself
        for c in m.parsed.coverage:
            self.assertIsNotNone(c.verified_ts)
            self.assertEqual(c.status, "inferred")


def ev(cls, ts, title="x", tz=NY, day=None, status="stated", source="t"):
    if day is None:
        day = dt.datetime.fromtimestamp(ts, UTC).date().isoformat()
    return Event(ts, day, cls, title, source, tz, "inferred", status)


def cov(cls, start, end, source="t"):
    return Coverage(source, cls, start, end, "stated")


class TestStore(unittest.TestCase):
    def test_replace_source_drops_what_the_source_no_longer_lists(self):
        s = opened(self, NewsStore())
        s.replace_source("t", [ev("FOMC", NOW + 100), ev("CPI", NOW + 200)], [cov("FOMC", 0, NOW * 2)], NOW)
        s.replace_source("t", [ev("FOMC", NOW + 100)], [cov("FOMC", 5, NOW * 3)], NOW)
        self.assertEqual([e.cls for e in s.events()], ["FOMC"])
        self.assertEqual([(c.start_ts, c.end_ts) for c in s.coverage("FOMC")], [(5, NOW * 3)])         # the old span is gone, not merged
        s.replace_source("other", [ev("PCE", NOW + 50, source="other")], [], NOW)
        s.replace_source("t", [], [], NOW)
        self.assertEqual([e.cls for e in s.events()], ["PCE"])                               # a different source is untouched

    def test_a_verification_time_replaces_the_fetch_time_as_freshness(self):
        s = opened(self, NewsStore())
        verified = NOW - 3 * 86400
        s.replace_source("manual", [], [Coverage("manual", "NFP", 0, NOW * 2, "inferred", "n", verified), cov("CPI", 0, NOW * 2, "manual")], NOW)
        ages = {c.cls: fetched for c, fetched in s.coverage_with_age("NFP") + s.coverage_with_age("CPI")}
        self.assertEqual(ages, {"NFP": verified, "CPI": NOW})                                      # no verification time means the fetch time

    def test_events_ranges_and_untimed(self):
        s = opened(self, NewsStore())
        s.replace_source("t", [ev("FOMC", 1000), ev("FOMC", 2000), ev("CPI", None, day="2026-12-10")], [], NOW)
        self.assertEqual([e.ts for e in s.events(1000, 2000)], [1000])                       # end is exclusive
        self.assertEqual([e.cls for e in s.untimed()], ["CPI"])
        self.assertEqual(len(s.events()), 2)

    def test_values_and_headline_dedup(self):
        s = opened(self, NewsStore())
        s.set_values("PCE", "2026-12-23", 0.2, 0.3, None, "n", NOW)
        self.assertEqual(s.values("PCE", "2026-12-23")["forecast"], 0.2)
        self.assertIsNone(s.values("PCE", "2026-12-24"))
        item = {"uid": "u1", "symbol": "GC=F", "title": "t", "link": "l", "published": 5, "tags": ["fed"]}
        self.assertEqual(len(s.add_new_headlines([item], NOW)), 1)
        self.assertEqual(s.add_new_headlines([item], NOW + 1), [])


class TestBlackout(unittest.TestCase):
    FOMC_AT = epoch(2026, 12, 9, 19, 0)

    def cfg(self):
        change = {c: {"required": False} for c in ("NFP", "CPI", "PCE")}
        change["FOMC"] = {"before_min": 60, "after_min": 90, "required": True}
        return make_cfg(**change)

    def store(self, events=(), classes=("FOMC", "NFP", "CPI", "PCE"), fetched=NOW, start=NOW - 30 * 86400, end=NOW + 60 * 86400):
        s = opened(self, NewsStore())
        s.replace_source("t", list(events), [cov(c, start, end) for c in classes], fetched)
        return s

    def test_clear_blocked_boundaries_and_horizon(self):
        cfg, s = self.cfg(), self.store([ev("FOMC", self.FOMC_AT)])
        at = lambda minutes: self.FOMC_AT + minutes * 60
        check = lambda a, h=0: blackout.check(s, cfg, a, NOW, h).status
        self.assertEqual(check(at(-61)), "CLEAR")
        self.assertEqual(check(at(-60)), "BLOCKED")                                           # window opens exactly 60 min ahead
        self.assertEqual(check(at(0)), "BLOCKED")
        self.assertEqual(check(at(90)), "BLOCKED")                                            # and closes exactly 90 min after
        self.assertEqual(check(at(91)), "CLEAR")
        self.assertEqual(check(at(-200), 0), "CLEAR")
        self.assertEqual(check(at(-200), 139), "CLEAR")
        self.assertEqual(check(at(-200), 140), "BLOCKED")                                     # a trade that would still be open at the window

    def test_blocked_names_the_release(self):
        st = blackout.check(self.store([ev("FOMC", self.FOMC_AT, "FOMC Meeting")]), self.cfg(), self.FOMC_AT, NOW)
        self.assertIn("FOMC at 2026-12-09 19:00 UTC", st.reasons[0])
        self.assertEqual([e.title for e in st.active], ["FOMC Meeting"])
        self.assertFalse(st.tradable)

    def test_required_class_without_coverage_is_unknown_and_optional_only_warns(self):
        cfg = self.cfg()
        st = blackout.check(self.store(classes=("NFP", "CPI", "PCE")), cfg, NOW, NOW)       # FOMC (required) has no coverage
        self.assertEqual(st.status, "UNKNOWN")
        self.assertIn("no calendar coverage for FOMC", st.reasons[0])
        st = blackout.check(self.store(classes=("FOMC",)), cfg, NOW, NOW)                   # others are optional here
        self.assertEqual(st.status, "CLEAR")
        self.assertTrue(any("NFP" in w for w in st.warnings))

    def test_stale_and_short_coverage_are_unknown(self):
        cfg = self.cfg()
        st = blackout.check(self.store(fetched=NOW - 25 * 3600), cfg, NOW, NOW)
        self.assertEqual(st.status, "UNKNOWN")
        self.assertIn("stale", st.reasons[0])
        st = blackout.check(self.store(end=NOW + 3600), cfg, NOW, NOW, horizon_min=120)     # coverage ends before the trade could
        self.assertEqual(st.status, "UNKNOWN")
        self.assertIn("does not cover", st.reasons[0])
        st = blackout.check(self.store(start=NOW - 10), cfg, NOW, NOW)                      # starts after the 'after' window began
        self.assertEqual(st.status, "UNKNOWN")

    def test_hand_entered_coverage_goes_stale_on_the_day_it_was_checked_not_the_day_it_was_loaded(self):
        cfg = self.cfg()                                                                            # manual limit is 7 days in the shipped config
        self.assertEqual(cfg.age_limit("manual"), 7 * 86400)
        self.assertEqual(cfg.age_limit("fed"), 24 * 3600)

        def status(checked_ago_s, loaded_ago_s=0, source="manual"):
            s = opened(self, NewsStore())
            span = Coverage(source, "FOMC", NOW - 30 * 86400, NOW + 60 * 86400, "inferred", "n", NOW - checked_ago_s)
            s.replace_source(source, [], [span], NOW - loaded_ago_s)
            return blackout.check(s, cfg, NOW, NOW)
        self.assertEqual(status(3 * 86400).status, "CLEAR")                                         # checked 3 days ago, fine for a hand entered span
        self.assertEqual(status(7 * 86400).status, "CLEAR")                                         # exactly at the limit still counts
        st = status(7 * 86400 + 1)
        self.assertEqual(st.status, "UNKNOWN")
        self.assertRegex(st.reasons[0], r"stale \(checked \d+ h ago, limit 168 h\)")
        self.assertEqual(status(8 * 86400, loaded_ago_s=0).status, "UNKNOWN")                       # reloading the file today does not renew an old check
        self.assertEqual(status(3 * 86400, loaded_ago_s=40 * 86400).status, "CLEAR")                # an old load of a recent check is fine

    def test_a_hand_entered_span_that_is_recent_but_too_short_says_so_instead_of_stale(self):
        cfg = self.cfg()
        s = opened(self, NewsStore())
        s.replace_source("manual", [], [Coverage("manual", "FOMC", NOW - 30 * 86400, NOW + 3600, "inferred", "n", NOW - 3 * 86400)], NOW)
        st = blackout.check(s, cfg, NOW, NOW, horizon_min=120)                                   # 3 days old is fresh for a hand entered span
        self.assertEqual(st.status, "UNKNOWN")
        self.assertIn("does not cover", st.reasons[0])
        self.assertNotIn("stale", st.reasons[0])

    def test_the_stale_message_reports_the_most_recent_check(self):
        cfg = self.cfg()
        s = opened(self, NewsStore())
        old = Coverage("manual", "FOMC", NOW - 30 * 86400, NOW + 60 * 86400, "inferred", "n", NOW - 10 * 86400)
        older = Coverage("manual", "FOMC", NOW - 31 * 86400, NOW + 61 * 86400, "inferred", "n", NOW - 20 * 86400)      # a different span, or the store keeps one row
        s.replace_source("manual", [], [old, older], NOW)
        st = blackout.check(s, cfg, NOW, NOW)
        self.assertEqual(st.status, "UNKNOWN")
        self.assertIn("stale (checked 240 h ago, limit 168 h)", st.reasons[0])                   # 10 days, not 20

    def test_a_check_dated_in_the_future_is_refused_when_the_file_is_loaded(self):
        doc = {"coverage": [{"classes": ["NFP"], "from": "2026-12-01", "to": "2027-03-31", "tz": NY, "source": "s",
                             "verified_on": "2026-12-30", "status": "inferred"}], "events": [], "values": []}
        path = os.path.join(tempfile.mkdtemp(), "m.json")
        with open(path, "w") as fh:
            json.dump(doc, fh)
        s = opened(self, NewsStore())
        with self.assertRaises(ConfigError) as cm:
            calendar.refresh_manual(s, path, epoch(2026, 12, 20))
        self.assertIn("in the future", str(cm.exception))
        calendar.refresh_manual(s, path, epoch(2026, 12, 30, 0, 1))                              # the same day is fine

    def test_fetched_sources_keep_the_short_limit_even_when_the_manual_one_is_long(self):
        cfg = self.cfg()
        s = opened(self, NewsStore())
        s.replace_source("fed", [], [Coverage("fed", "FOMC", NOW - 86400, NOW + 86400, "stated")], NOW - 25 * 3600)
        st = blackout.check(s, cfg, NOW, NOW)
        self.assertEqual(st.status, "UNKNOWN")
        self.assertRegex(st.reasons[0], r"stale \(fetched 25 h ago, limit 24 h\)")

    def test_coverage_edges_are_exact_to_the_second(self):
        cfg = self.cfg()                                     # FOMC window: 60 min before, 90 min after
        lo, hi = NOW - 90 * 60, NOW + 60 * 60                # what must be covered for a trade opened now with no hold time
        status = lambda start, end: blackout.check(self.store(classes=("FOMC",), start=start, end=end), cfg, NOW, NOW).status
        self.assertEqual(status(lo, hi), "CLEAR")
        self.assertEqual(status(lo + 1, hi), "UNKNOWN")       # one second short at the start
        self.assertEqual(status(lo, hi - 1), "UNKNOWN")       # one second short at the end

    def test_coverage_from_two_sources_is_joined(self):
        cfg = self.cfg()
        s = opened(self, NewsStore())
        s.replace_source("a", [], [cov("FOMC", NOW - 86400, NOW + 3600, "a")], NOW)
        s.replace_source("b", [], [cov("FOMC", NOW + 3000, NOW + 86400, "b")], NOW)
        self.assertEqual(blackout.check(s, cfg, NOW, NOW, 30).status, "CLEAR")
        self.assertEqual(blackout.check(s, cfg, NOW, NOW, 24 * 60 + 600).status, "UNKNOWN")  # runs past both

    def test_a_required_release_with_no_time_cannot_be_placed(self):
        cfg = self.cfg()
        s = self.store([ev("FOMC", None, day="2026-12-07")])
        st = blackout.check(s, cfg, NOW, NOW)
        self.assertEqual(st.status, "UNKNOWN")
        self.assertIn("no published time", st.reasons[0])
        self.assertEqual(blackout.check(s, cfg, NOW + 3 * 86400, NOW).status, "CLEAR")       # another day is unaffected
        s2 = self.store([ev("FED_SPEECH", None, day="2026-12-07")], classes=("FOMC", "FED_SPEECH"))
        st2 = blackout.check(s2, cfg, NOW, NOW)
        self.assertEqual(st2.status, "CLEAR")                                                 # optional class only warns
        self.assertTrue(any("no published time" in w for w in st2.warnings))

    def test_blocked_beats_unknown_but_keeps_both_reasons(self):
        s = self.store([ev("FOMC", self.FOMC_AT)], classes=("FOMC",))
        cfg = make_cfg(CPI={"required": True})
        st = blackout.check(s, cfg, self.FOMC_AT, NOW)
        self.assertEqual(st.status, "BLOCKED")
        self.assertTrue(any("no calendar coverage for CPI" in r for r in st.reasons))

    def test_next_events_are_listed(self):
        s = self.store([ev("FOMC", self.FOMC_AT, "A"), ev("CPI", self.FOMC_AT + 7200, "B")])
        self.assertEqual([e.title for e in blackout.check(s, self.cfg(), NOW, NOW).next_events], ["A", "B"])


class TestConfig(unittest.TestCase):
    def test_shipped_config_loads_and_requires_the_big_four(self):
        cfg = load_news_config(os.path.join(ROOT, "config", "news.json"))
        self.assertEqual({c for c, r in cfg.classes.items() if r.required}, {"FOMC", "NFP", "CPI", "PCE"})
        self.assertEqual(cfg.max_age_s, 24 * 3600)

    def test_malformed_config_raises(self):
        with open(os.path.join(ROOT, "config", "news.json")) as fh:
            raw = json.load(fh)
        cases = {"negative window": lambda r: r["classes"]["CPI"].update(before_min=-1),
                 "fractional window": lambda r: r["classes"]["CPI"].update(after_min=1.5),
                 "required not bool": lambda r: r["classes"]["CPI"].update(required="yes"),
                 "unknown class": lambda r: r["classes"].update(NEW={"title": "x", "before_min": 1, "after_min": 1, "required": False, "status": "assumed"}),
                 "class missing": lambda r: r["classes"].pop("GDP"),
                 "zero max age": lambda r: r["calendar_max_age_hours"].update(value=0)}
        for name, f in cases.items():
            with self.subTest(name):
                r = json.loads(json.dumps(raw))
                f(r)
                p = os.path.join(tempfile.mkdtemp(), "n.json")
                with open(p, "w") as fh:
                    json.dump(r, fh)
                with self.assertRaises(ConfigError):
                    load_news_config(p)


class TestInterpret(unittest.TestCase):
    cfg = load_news_config(os.path.join(ROOT, "config", "news.json"))

    def test_above_below_and_in_line(self):
        r = interpret.interpret(self.cfg, "PCE", 0.2, 0.3, 0.4)
        self.assertEqual((r["size"], r["gold_reading"], r["surprise"], r["versus_previous"]), ("above forecast", "bearish pressure", 0.2, 0.1))
        self.assertEqual(interpret.interpret(self.cfg, "PCE", 0.3, 0.3, 0.2)["gold_reading"], "bullish pressure")
        r = interpret.interpret(self.cfg, "NFP", 150, 140, 160)
        self.assertEqual((r["size"], r["gold_reading"]), ("in line", "neutral"))                # inside the 25k band
        self.assertEqual(interpret.interpret(self.cfg, "CLAIMS", 220, 215, 240)["gold_reading"], "bullish pressure")   # more claims is dovish

    def test_the_in_line_band_edge_is_in_line_and_one_step_past_it_is_not(self):
        self.assertEqual(interpret.interpret(self.cfg, "NFP", 150, 140, 175)["size"], "in line")        # exactly 25k above
        self.assertEqual(interpret.interpret(self.cfg, "NFP", 150, 140, 125)["size"], "in line")        # exactly 25k below
        self.assertEqual(interpret.interpret(self.cfg, "NFP", 150, 140, 176)["size"], "above forecast")
        self.assertEqual(interpret.interpret(self.cfg, "NFP", 150, 140, 124)["size"], "below forecast")

    def test_it_never_invents_a_forecast(self):
        r = interpret.interpret(self.cfg, "CPI", None, 0.3, 0.4)
        self.assertIsNone(r["surprise"])
        self.assertEqual(r["gold_reading"], "unknown")
        self.assertIn("no forecast", r["why"][0])
        r = interpret.interpret(self.cfg, "CPI", 0.3, 0.3, None)
        self.assertEqual(r["gold_reading"], "unknown")
        self.assertEqual(interpret.interpret(self.cfg, "FOMC", 1, 1, 2)["gold_reading"], "unknown")
        self.assertTrue(all(interpret.interpret(self.cfg, c, 1, 1, 2)["label"] == "interpretation, not data" for c in ("CPI", "FOMC")))


def hbars(symbol_values, start_ts):
    return [Candle(start_ts + i * 3600, v, v, v, v) for i, v in enumerate(symbol_values)]


def from_returns(returns, start_ts, base=100.0):
    """Hourly bars whose bar to bar returns are exactly the ones given."""
    closes, p = [base], base
    for r in returns:
        p *= 1.0 + r
        closes.append(p)
    return hbars(closes, start_ts)


class TestUsdContext(unittest.TestCase):
    cfg = load_news_config(os.path.join(ROOT, "config", "news.json"))
    NOW = epoch(2026, 12, 9, 12, 0)                 # a Wednesday

    def build(self, dxy_slope=0.01, yld=(4.0, 4.0, 4.0, 4.0, 4.0, 4.10), gold_sign=-1.0, yld_end_day=dt.date(2026, 12, 8), dxy_vals=None):
        cs = opened(self, CandleStore())
        t0 = self.NOW - 60 * 3600
        if dxy_vals is None:
            dxy_vals = [100 + dxy_slope * i + 0.2 * math.sin(i * 0.9) for i in range(60)]
        cs.upsert("DX-Y.NYB", "yahoo", "H1", hbars(dxy_vals, t0))
        cs.upsert("GC=F", "yahoo", "H1", hbars([2000 + gold_sign * 10 * (v - 100) for v in dxy_vals], t0))
        if yld:
            start = yld_end_day - dt.timedelta(days=len(yld) - 1)
            cs.upsert("^TNX", "yahoo", "D1", [Candle(int(dt.datetime(start.year, start.month, start.day, tzinfo=UTC).timestamp()) + 86400 * i, v, v, v, v)
                                             for i, v in enumerate(yld)])
        return cs

    def test_rising_dollar_and_yields_conflict_with_a_buy(self):
        c = usd.usd_context(self.build(), self.cfg, "buy", self.NOW)
        self.assertEqual((c["dxy_state"], c["yield_state"], c["conflict"]), ("rising", "rising", "strong"))
        self.assertEqual(usd.usd_context(self.build(), self.cfg, "sell", self.NOW)["conflict"], "none")
        self.assertEqual(usd.usd_context(self.build(), self.cfg, None, self.NOW)["conflict"], "unknown")      # no side, no verdict

    def test_state_thresholds_are_inclusive_and_symmetric(self):
        self.assertEqual([usd._state(x, 0.15) for x in (0.15, 0.1499, 0.0, -0.1499, -0.15, None)],
                         ["rising", "flat", "flat", "flat", "falling", "unknown"])

    def test_nothing_moving_is_no_conflict_not_a_partial_one(self):
        flat = [100.0] * 60
        for side in ("buy", "sell"):
            c = usd.usd_context(self.build(dxy_vals=flat, yld=(4.0,) * 6), self.cfg, side, self.NOW)
            self.assertEqual((c["dxy_state"], c["yield_state"], c["conflict"]), ("flat", "flat", "none"))
        c = usd.usd_context(self.build(dxy_vals=flat, yld=(4.2, 4.2, 4.2, 4.2, 4.2, 4.1)), self.cfg, "buy", self.NOW)   # yield falling helps a buy
        self.assertEqual(c["conflict"], "none")

    def test_yield_changes_use_the_right_bars(self):
        c = usd.usd_context(self.build(yld=(4.0, 4.1, 4.3, 4.2, 4.5, 4.4, 4.8)), self.cfg, "buy", self.NOW)
        self.assertEqual((c["yield"]["change_pp_1d"], c["yield"]["change_pp_5d"], c["yield"]["as_of"]), (0.4, 0.7, "2026-12-08"))

    def test_dxy_goes_stale_only_after_the_limit(self):
        limit = 30 * 3600
        at_limit = usd.usd_context(self.build(), self.cfg, "buy", self.NOW + limit)
        self.assertFalse(at_limit["dxy"]["stale"])
        self.assertNotEqual(at_limit["dxy_state"], "unknown")
        past = usd.usd_context(self.build(), self.cfg, "buy", self.NOW + limit + 1)
        self.assertTrue(past["dxy"]["stale"])
        self.assertEqual(past["dxy_state"], "unknown")

    def test_zero_correlation_still_triggers_the_warning(self):
        n = 60
        dxy = from_returns([0.001 * (1 if i % 2 == 0 else -1) for i in range(n)], 0)             # +,-,+,-
        gold = from_returns([0.001 * (1 if i % 4 < 2 else -1) for i in range(n)], 0)             # +,+,-,-  (orthogonal to the above)
        self.assertAlmostEqual(usd.hourly_correlation(gold, dxy, n, 10), 0.0, places=9)
        cs = opened(self, CandleStore())
        t0 = self.NOW - (n + 1) * 3600
        cs.upsert("DX-Y.NYB", "yahoo", "H1", from_returns([0.001 * (1 if i % 2 == 0 else -1) for i in range(n)], t0))
        cs.upsert("GC=F", "yahoo", "H1", from_returns([0.001 * (1 if i % 4 < 2 else -1) for i in range(n)], t0))
        c = usd.usd_context(cs, self.cfg, "buy", self.NOW)
        self.assertTrue(any("NOT showing" in x for x in c["notes"]))

    def test_partial_mixed_and_flat(self):
        c = usd.usd_context(self.build(yld=(4.0, 4.0, 4.0, 4.0, 4.0, 4.0)), self.cfg, "buy", self.NOW)      # yield flat
        self.assertEqual((c["yield_state"], c["conflict"]), ("flat", "partial"))
        c = usd.usd_context(self.build(yld=(4.2, 4.2, 4.2, 4.2, 4.2, 4.1)), self.cfg, "buy", self.NOW)      # yield falling
        self.assertEqual((c["yield_state"], c["conflict"]), ("falling", "mixed"))

    def test_correlation_sign_and_the_warning_when_the_link_is_missing(self):
        inverse = usd.usd_context(self.build(gold_sign=-1.0), self.cfg, "buy", self.NOW)
        self.assertLess(inverse["gold_dxy_correlation"], -0.9)
        self.assertFalse(any("NOT showing" in n for n in inverse["notes"]))
        same = usd.usd_context(self.build(gold_sign=1.0), self.cfg, "buy", self.NOW)
        self.assertGreater(same["gold_dxy_correlation"], 0.9)
        self.assertTrue(any("NOT showing" in n for n in same["notes"]))

    def test_missing_and_stale_data_are_unknown_not_guessed(self):
        c = usd.usd_context(opened(self, CandleStore()), self.cfg, "buy", self.NOW)
        self.assertEqual((c["dxy_state"], c["yield_state"], c["conflict"]), ("unknown", "unknown", "unknown"))
        self.assertEqual(len(c["notes"]) >= 2, True)
        old = usd.usd_context(self.build(), self.cfg, "buy", self.NOW + 5 * 86400)                            # dollar data 5 days old
        self.assertEqual(old["dxy_state"], "unknown")
        stale_yield = usd.usd_context(self.build(yld_end_day=dt.date(2026, 12, 3)), self.cfg, "buy", self.NOW)
        self.assertEqual(stale_yield["yield_state"], "unknown")

    def test_monday_uses_friday_close_as_current(self):
        monday = epoch(2026, 12, 7, 12, 0)
        self.assertEqual(usd.last_completed_weekday(monday), dt.date(2026, 12, 4))
        self.assertEqual(usd.last_completed_weekday(epoch(2026, 12, 6, 12, 0)), dt.date(2026, 12, 4))
        self.assertEqual(usd.last_completed_weekday(self.NOW), dt.date(2026, 12, 8))

    def test_correlation_uses_the_latest_hours_and_skips_gaps(self):
        early = [0.001 * (1 if i % 2 == 0 else -1) for i in range(30)]
        late = [0.001 * (1 if i % 2 == 0 else -1) for i in range(30)]
        a = from_returns(early + late, 0)
        b = from_returns([-r for r in early] + late, 0)              # first 30 hours opposite, last 30 hours identical
        self.assertLess(usd.hourly_correlation(a, b, 60, 10), 0.1)
        self.assertGreater(usd.hourly_correlation(a, b, 30, 10), 0.99)                            # only the last 30 count
        gap = [c for c in b if c.ts != 20 * 3600]                    # one bar missing from one series
        self.assertIsNotNone(usd.hourly_correlation(a, gap, 100, 57))                             # 61 bars: 61 - 1 first - 1 missing - 1 after = 58 pairs
        self.assertIsNotNone(usd.hourly_correlation(a, gap, 100, 58))
        self.assertIsNone(usd.hourly_correlation(a, gap, 100, 59))

    def test_few_pairs_give_no_correlation(self):
        a = hbars([1, 2, 3], 0)
        self.assertIsNone(usd.hourly_correlation(a, a, 10, 40))
        flat = hbars([1.0] * 60, 0)
        self.assertIsNone(usd.hourly_correlation(flat, hbars(list(range(1, 61)), 0), 60, 10))               # zero variance


class TestHeadlines(unittest.TestCase):
    cfg = load_news_config(os.path.join(ROOT, "config", "news.json"))
    tags = headlines.compile_tags(cfg)

    def test_parse_tag_and_skip_empty_titles(self):
        items = headlines.parse_rss(fixture("yahoo_rss_synthetic.xml", True), "GC=F", self.tags)
        self.assertEqual(len(items), 5)                                                       # the empty title is dropped
        by = {i["title"].split(": ", 1)[1][:12]: i for i in items}
        self.assertEqual(sorted(by["Fed official"]["tags"]), ["fed", "jobs"])
        self.assertEqual(by["Mining compa"]["tags"], [])
        self.assertEqual(sorted(by["Dollar slips"]["tags"]), ["usd_yields"])
        self.assertEqual(by["Warrant issu"]["tags"], [])                                      # "war" must not match "warrant"
        self.assertEqual(sorted(by["Tariffs and "]["tags"]), ["geopolitics", "gold_demand"])
        self.assertIsNone(by["Tariffs and "]["published"])
        self.assertEqual(by["Fed official"]["published"], epoch(2026, 12, 7, 20, 24))

    def test_untrusted_xml_is_refused(self):
        for raw in (b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><rss><channel/></rss>', b"<rss><channel", b"<rss/>"):
            with self.assertRaises(DataError, msg=raw):
                headlines.parse_rss(raw, "GC=F", self.tags)

    def test_only_new_headlines_come_back_and_symbols_do_not_double_count(self):
        raw = fixture("yahoo_rss_synthetic.xml", True)
        rec = Recorder(files={headlines.RSS % "GC%3DF": raw, headlines.RSS % "DX-Y.NYB": raw})
        store = opened(self, NewsStore())
        f = Fetcher(opener=rec.open, sleep=rec.sleep, pause=0)
        first = headlines.fetch_new(store, f, self.cfg, ["GC=F", "DX-Y.NYB"], NOW)
        self.assertEqual(len(first), 5)                                                       # same items under two symbols count once
        self.assertEqual(first[0]["published"], epoch(2026, 12, 7, 20, 24))                   # newest first
        second = headlines.fetch_new(store, Fetcher(opener=rec.open, sleep=rec.sleep, pause=0), self.cfg, ["GC=F"], NOW + 60)
        self.assertEqual(second, [])


    def test_identity_follows_the_feed_guid_not_the_wording(self):
        def rss(*items):
            body = "".join("<item><title>%s</title><link>l</link><guid>%s</guid></item>" % i for i in items)
            return ("<rss><channel>%s</channel></rss>" % body).encode()
        a, b = headlines.parse_rss(rss(("Gold rises", "g1"), ("Gold rises", "g2")), "GC=F", self.tags)
        self.assertNotEqual(a["uid"], b["uid"])                                                   # same words, different story
        c, d = headlines.parse_rss(rss(("Gold rises", "g1"), ("Gold rises sharply", "g1")), "GC=F", self.tags)
        self.assertEqual(c["uid"], d["uid"])                                                      # edited headline, same story

    def test_a_failure_on_a_later_symbol_stores_nothing(self):
        raw = fixture("yahoo_rss_synthetic.xml", True)
        store = opened(self, NewsStore())
        rec = Recorder(files={headlines.RSS % "GC%3DF": raw, headlines.RSS % "DX-Y.NYB": http_error(404)})
        with self.assertRaises(DataError):
            headlines.fetch_new(store, Fetcher(opener=rec.open, sleep=rec.sleep, pause=0), self.cfg, ["GC=F", "DX-Y.NYB"], NOW)
        rec = Recorder(files={headlines.RSS % "GC%3DF": raw})
        again = headlines.fetch_new(store, Fetcher(opener=rec.open, sleep=rec.sleep, pause=0), self.cfg, ["GC=F"], NOW + 60)
        self.assertEqual(len(again), 5)                                                          # still new, because the failed run kept none

    def test_a_tag_word_that_only_the_summary_has_still_tags(self):
        items = headlines.parse_rss(fixture("yahoo_rss_synthetic.xml", True), "GC=F", self.tags)
        mining = [i for i in items if i["title"].split(": ", 1)[1].startswith("Mining compa")][0]
        self.assertEqual(mining["tags"], [])
        raw = b"<rss><channel><item><title>Quiet day</title><link>l</link><description>Powell speaks</description></item></channel></rss>"
        self.assertEqual(headlines.parse_rss(raw, "GC=F", self.tags)[0]["tags"], ["fed"])


class TestFetcher(unittest.TestCase):
    def test_retries_then_succeeds(self):
        rec = Recorder(script=[http_error(503), ConnectionResetError("x"), b"ok"])
        lines = []
        self.assertEqual(Fetcher(opener=rec.open, sleep=rec.sleep, log=lines.append).get("u"), b"ok")
        self.assertEqual(rec.sleeps, [4.0, 8.0])
        self.assertEqual(len(lines), 2)

    def test_refusals_are_reported_and_never_worked_around(self):
        for code in (403, 401):
            rec = Recorder(script=[http_error(code)])
            with self.assertRaises(DataError) as cm:
                Fetcher(opener=rec.open, sleep=rec.sleep).get("https://www.bls.gov/x")
            self.assertIn("Not retrying and not working around it", str(cm.exception))
            self.assertEqual(len(rec.calls), 1)

    def test_404_and_other_codes_are_not_retried(self):
        for code, words in ((404, "not found"), (418, "HTTP 418")):
            rec = Recorder(script=[http_error(code)] * 3)
            with self.assertRaisesRegex(DataError, words):
                Fetcher(opener=rec.open, sleep=rec.sleep).get("u")
            self.assertEqual(len(rec.calls), 1, code)
            self.assertEqual(rec.sleeps, [])

    def test_429_is_retried_and_exhaustion_stops_without_a_pointless_wait(self):
        rec = Recorder(script=[http_error(429), b"ok"])
        self.assertEqual(Fetcher(opener=rec.open, sleep=rec.sleep).get("u"), b"ok")
        rec = Recorder(script=[http_error(503)] * 3)
        with self.assertRaises(DataError) as cm:
            Fetcher(opener=rec.open, sleep=rec.sleep, retries=3).get("u")
        self.assertIn("3 attempts", str(cm.exception))
        self.assertEqual(rec.sleeps, [4.0, 8.0])                      # waits between attempts only, none after the last

    def test_pause_between_requests_only(self):
        rec = Recorder(files={"a": b"1", "b": b"2"})
        f = Fetcher(opener=rec.open, sleep=rec.sleep, pause=2.0)
        f.get("a")
        f.get("b")
        self.assertEqual(rec.sleeps, [2.0])


def served():
    return {fed.CAL_URL: fixture("fed_calendar_excerpt.json", True), fed.FOMC_URL: fixture("fed_fomc_excerpt.html").encode(),
            bea.FULL_URL: fixture("bea_full_excerpt.html").encode(), bea.NEXT_URL: fixture("bea_next_excerpt.html").encode()}


class TestRefresh(unittest.TestCase):
    cfg = load_news_config(os.path.join(ROOT, "config", "news.json"))
    MANUAL = os.path.join(tempfile.mkdtemp(), "calendar_manual.json")          # empty, so these tests do not depend on the shipped data
    with open(MANUAL, "w") as _fh:
        json.dump({"coverage": [], "events": [], "values": []}, _fh)

    def run_refresh(self, files, store, sources=("fed", "bea", "manual")):
        rec = Recorder(files=files)
        return calendar.refresh(store, Fetcher(opener=rec.open, sleep=rec.sleep, pause=0), self.cfg, sources, self.MANUAL, NOW)

    def test_all_sources_fill_the_store(self):
        s = opened(self, NewsStore())
        reports = self.run_refresh(served(), s)
        self.assertEqual([(r.source, r.ok) for r in reports], [("fed", True), ("bea", True), ("manual", True)])
        classes = {e.cls for e in s.events()}
        self.assertTrue({"FOMC", "FED_SPEECH", "PCE", "GDP", "FOMC_MINUTES"} <= classes)
        self.assertIn(epoch(2027, 1, 27, 19), [e.ts for e in s.events() if e.cls == "FOMC"])         # a 2027 meeting from the FOMC page
        self.assertEqual(sum(1 for e in s.events() if e.cls == "FOMC" and e.day == "2026-12-09"), 2)  # JSON meeting + press, page not repeated
        self.assertEqual(s.coverage("NFP"), [])                                                       # nothing supplies NFP yet

    def test_reloading_the_hand_entered_file_later_does_not_renew_the_check(self):
        doc = {"coverage": [{"classes": ["NFP"], "from": "2026-12-01", "to": "2027-03-31", "tz": NY, "source": "s",
                             "verified_on": "2026-12-01", "status": "inferred"}],
               "events": [{"class": "NFP", "at": "2027-01-08T08:30", "tz": NY, "title": "t"}], "values": []}
        path = os.path.join(tempfile.mkdtemp(), "m.json")
        with open(path, "w") as fh:
            json.dump(doc, fh)
        s = opened(self, NewsStore())
        later = epoch(2026, 12, 20)
        calendar.refresh_manual(s, path, later)
        (c, fetched), = s.coverage_with_age("NFP")
        self.assertEqual(fetched, epoch(2026, 12, 1))                                              # not the day of the reload
        self.assertEqual(blackout.check(s, self.cfg, later, later).status, "UNKNOWN")             # 19 days after the check: stale, and required classes are missing too
        self.assertTrue(any("NFP" in r and "stale" in r for r in blackout.check(s, self.cfg, later, later).reasons))

    def test_a_failing_source_keeps_its_old_data_and_the_others_still_load(self):
        s = opened(self, NewsStore())
        self.run_refresh(served(), s)
        before = len([e for e in s.events() if e.source == "bea"])
        files = served()
        files[bea.FULL_URL] = http_error(503)
        files[bea.NEXT_URL] = http_error(503)
        reports = self.run_refresh(files, s)
        by = {r.source: r for r in reports}
        self.assertFalse(by["bea"].ok)
        self.assertIn("previous data kept", by["bea"].lines[0])
        self.assertTrue(by["fed"].ok)
        self.assertEqual(len([e for e in s.events() if e.source == "bea"]), before)

    def test_one_bea_page_failing_is_partial_not_fatal(self):
        files = served()
        files[bea.NEXT_URL] = http_error(404)
        s = opened(self, NewsStore())
        reports = self.run_refresh(files, s, ("bea",))
        self.assertFalse(reports[0].ok)
        self.assertTrue(any(l.startswith("PARTIAL") for l in reports[0].lines))
        self.assertTrue(s.events())
        self.assertEqual(max(c.end_ts for c in s.coverage("PCE")), epoch(2027, 1, 1, 5))             # only 2026 is claimed

    def test_bls_refusing_is_reported_plainly(self):
        rec = Recorder(files={"https://www.bls.gov/schedule/news_release/bls.ics": http_error(403)})
        with self.assertRaises(DataError) as cm:
            Fetcher(opener=rec.open, sleep=rec.sleep).get("https://www.bls.gov/schedule/news_release/bls.ics")
        self.assertIn("get this data by hand", str(cm.exception))

    def test_unknown_source_is_reported(self):
        r = self.run_refresh(served(), opened(self, NewsStore()), ("nope",))
        self.assertFalse(r[0].ok)


class TestCli(unittest.TestCase):
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        fixed = types.SimpleNamespace(time=lambda: NOW, sleep=lambda s: None)
        files = served()

        def fake_get(url, timeout=30.0):
            if url in files:
                return files[url]
            raise http_error(404)

        cfg_dir = tempfile.mkdtemp()                                           # the shipped config with an empty hand entered calendar
        for name in os.listdir(os.path.join(ROOT, "config")):
            shutil.copy(os.path.join(ROOT, "config", name), cfg_dir)
        with open(os.path.join(cfg_dir, "calendar_manual.json"), "w") as fh:
            json.dump({"coverage": [], "events": [], "values": []}, fh)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(news_cli, "time", fixed), \
                mock.patch.object(news_cli, "CFG", cfg_dir), mock.patch("xauusd.news.net.http_get", fake_get):
            code = cli.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_empty_database_is_unknown_and_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as d:
            code, out, _ = self.run_cli("--db", os.path.join(d, "m.sqlite"), "blackout")
            self.assertEqual(code, 1)
            self.assertTrue(out.startswith("UNKNOWN"))
            self.assertIn("treated as NO TRADE", out)

    def test_refresh_then_calendar_blackout_and_values(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "m.sqlite")
            code, out, _ = self.run_cli("--db", db, "fetch-calendar", "--pause", "0")
            self.assertEqual(code, 0, out)
            self.assertIn("NFP           required  NO COVERAGE", out)
            self.assertIn("FOMC          required  2021-01-01 to 2028-01-01", out)
            code, out, _ = self.run_cli("--db", db, "calendar", "--days", "25")
            self.assertIn("FOMC Meeting", out)
            self.assertIn("22:00 terminal", out)                                                  # 19:00 UTC shown in Turkey time too
            code, out, _ = self.run_cli("--db", db, "blackout", "--at", "2026-12-09T18:30:00Z", "--horizon-min", "60")
            self.assertEqual(code, 1)
            self.assertTrue(out.startswith("BLOCKED"))
            code, out, _ = self.run_cli("--db", db, "set-values", "PCE", "2026-12-23", "--forecast", "0.2", "--previous", "0.3", "--actual", "0.4")
            self.assertIn("bearish pressure", out)
            self.assertIn("interpretation, not data", out)
            code, out, _ = self.run_cli("--db", db, "calendar", "--days", "25")
            self.assertIn("figures: forecast 0.2, previous 0.3, actual 0.4 -> bearish pressure", out)

    def test_a_bad_class_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            code, _, err = self.run_cli("--db", os.path.join(d, "m.sqlite"), "set-values", "NOPE", "2026-12-23")
            self.assertEqual(code, 2)
            self.assertIn("unknown class", err)


if __name__ == "__main__":
    unittest.main()
