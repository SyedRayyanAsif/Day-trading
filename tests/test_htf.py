"""4 hour and daily bars that open when the market opens (xauusd/data/htf.py). Every expected time below was worked out
from the clock rule by hand: the open is 18:00 New York, so 23:00 UTC in winter and 22:00 UTC in US summer time."""
import datetime as dt
import os
import unittest

from xauusd.data import htf
from xauusd.data.clock import MarketClock
from xauusd.data.timeframes import Candle

UTC = dt.timezone.utc
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLOCK = MarketClock.from_file(os.path.join(ROOT, "config", "market_hours_dukascopy.json"))
UTC_GRID = MarketClock.from_file(os.path.join(ROOT, "config", "market_hours_dukascopy.json"))     # the config as shipped: 4 hour bars on the UTC grid
CLOCK.h4_anchor_utc_hours = None
CLOCK.d1_anchor_utc_hours = None                                                                     # the market open rule, which the daily bars still use
H = 3600


def at(y, mo, d, h=0, mi=0):
    return int(dt.datetime(y, mo, d, h, mi, tzinfo=UTC).timestamp())


def h1_bars(start, count, base=4000.0, skip=()):
    """H1 bars with easy numbers: bar k opens at base+k, closes at base+k+0.5, high base+k+1, low base+k-1, volume 10."""
    out = []
    for k in range(count):
        if start + k * H in skip:
            continue
        b = base + k
        out.append(Candle(start + k * H, b, b + 1.0, b - 1.0, b + 0.5, 10.0, 0.3 + k / 100.0))
    return out


class AlwaysOpen:
    tz = CLOCK.tz
    open_hour = CLOCK.open_hour

    def is_open(self, ts):
        return True


class TestSessionOpen(unittest.TestCase):
    def test_winter_open_is_2300_utc(self):
        self.assertEqual(htf.session_open(at(2026, 12, 1, 10), CLOCK), at(2026, 11, 30, 23))
        self.assertEqual(htf.session_open(at(2026, 12, 1, 22, 59), CLOCK), at(2026, 11, 30, 23))     # still the same day, inside the break
        self.assertEqual(htf.session_open(at(2026, 12, 1, 23), CLOCK), at(2026, 12, 1, 23))          # the open itself
        self.assertEqual(htf.session_open(at(2026, 12, 1, 23, 59), CLOCK), at(2026, 12, 1, 23))

    def test_summer_open_is_2200_utc(self):
        self.assertEqual(htf.session_open(at(2027, 6, 1, 10), CLOCK), at(2027, 5, 31, 22))
        self.assertEqual(htf.session_open(at(2027, 6, 1, 21, 59), CLOCK), at(2027, 5, 31, 22))
        self.assertEqual(htf.session_open(at(2027, 6, 1, 22), CLOCK), at(2027, 6, 1, 22))

    def test_the_change_of_hour_follows_the_us_clock_change(self):
        # US summer time 2027 starts Sunday 14 March at 02:00 New York. The Sunday evening open is already 22:00 UTC.
        self.assertEqual(htf.session_open(at(2027, 3, 14, 22), CLOCK), at(2027, 3, 14, 22))
        self.assertEqual(htf.session_open(at(2027, 3, 15, 10), CLOCK), at(2027, 3, 14, 22))
        self.assertEqual(htf.session_open(at(2027, 3, 12, 10), CLOCK), at(2027, 3, 11, 23))           # Friday before the change is still winter
        # winter again on Sunday 7 November 2027
        self.assertEqual(htf.session_open(at(2027, 11, 7, 23), CLOCK), at(2027, 11, 7, 23))
        self.assertEqual(htf.session_open(at(2027, 11, 5, 10), CLOCK), at(2027, 11, 4, 22))

    def test_h4_buckets_start_at_the_open_and_every_four_hours(self):
        o = at(2026, 12, 1, 23)
        starts = [htf.bucket_start(o + k * H + 1800, "H4", CLOCK) for k in range(24)]
        self.assertEqual(sorted(set(starts)), [o + i * 4 * H for i in range(6)])                   # 23, 03, 07, 11, 15, 19 UTC
        self.assertEqual(starts[0], o)
        self.assertEqual(starts[3], o)
        self.assertEqual(starts[4], o + 4 * H)
        self.assertEqual(htf.bucket_start(o + 23 * H + 3599, "H4", CLOCK), o + 20 * H)
        self.assertEqual(htf.bucket_start(o + 24 * H, "H4", CLOCK), o + 24 * H)
        self.assertEqual(htf.bucket_start(o + 23 * H + 3599, "D1", CLOCK), o)

    def test_only_h4_and_d1_are_supported(self):
        for tf in ("M15", "H1", "W1", ""):
            with self.assertRaises(ValueError):
                htf.bucket_start(at(2026, 12, 1), tf, CLOCK)


class TestBuild(unittest.TestCase):
    O = at(2026, 12, 1, 23)                                                                    # a winter Tuesday open, the day runs to Wed 23:00 UTC

    def test_one_h4_bar_from_four_h1_bars_by_hand(self):
        h1 = h1_bars(self.O, 4)
        got = htf.build_htf(h1, ["H4"], self.O + 4 * H, CLOCK)["H4"]
        self.assertEqual(len(got), 1)
        b = got[0]
        self.assertEqual(b.ts, self.O)
        self.assertEqual(b.open, 4000.0)                                                       # first open
        self.assertEqual(b.high, 4004.0)                                                       # max of 4001, 4002, 4003, 4004
        self.assertEqual(b.low, 3999.0)                                                        # min of 3999 ... 4002
        self.assertEqual(b.close, 4003.5)                                                      # last close
        self.assertEqual(b.volume, 40.0)
        self.assertAlmostEqual(b.spread, 0.33, places=9)                                       # the last bar's spread (0.3 + 3/100)

    def test_a_forming_bar_is_never_returned(self):
        h1 = h1_bars(self.O, 8)
        self.assertEqual(len(htf.build_htf(h1, ["H4"], self.O + 4 * H - 1, CLOCK)["H4"]), 0)
        self.assertEqual(len(htf.build_htf(h1, ["H4"], self.O + 4 * H, CLOCK)["H4"]), 1)
        self.assertEqual(len(htf.build_htf(h1, ["H4"], self.O + 8 * H - 1, CLOCK)["H4"]), 1)
        self.assertEqual(len(htf.build_htf(h1, ["H4"], self.O + 8 * H, CLOCK)["H4"]), 2)

    def test_h1_bars_that_had_not_finished_are_ignored(self):
        h1 = h1_bars(self.O, 8)
        got = htf.build_htf(h1, ["H4"], self.O + 7 * H + 3599, CLOCK)["H4"]                    # the last H1 bar is still forming
        self.assertEqual([b.ts for b in got], [self.O])

    def test_a_missing_open_hour_skips_the_bar_and_nothing_is_built_from_what_is_left(self):
        h1 = h1_bars(self.O, 8, skip={self.O + 2 * H})
        got = htf.build_htf(h1, ["H4"], self.O + 8 * H, CLOCK)["H4"]
        self.assertEqual([b.ts for b in got], [self.O + 4 * H])

    def test_d1_needs_every_open_hour_and_runs_from_open_to_open(self):
        h1 = h1_bars(self.O, 24)
        d1 = htf.build_htf(h1, ["D1"], self.O + 24 * H, CLOCK)["D1"]
        self.assertEqual([b.ts for b in d1], [self.O])
        b = d1[0]
        self.assertEqual((b.open, b.high, b.low, b.close), (4000.0, 4024.0, 3999.0, 4023.5))
        self.assertEqual(b.volume, 240.0)
        gone = h1_bars(self.O, 24, skip={self.O + 5 * H})
        self.assertEqual(htf.build_htf(gone, ["D1"], self.O + 24 * H, CLOCK)["D1"], [])
        self.assertEqual(htf.build_htf(h1, ["D1"], self.O + 24 * H - 1, CLOCK)["D1"], [])

    def test_the_break_hour_is_part_of_the_bar_when_the_feed_has_it_and_not_required_when_it_does_not(self):
        brk = at(2026, 12, 2, 22)                                                              # 17:00 New York, the closed hour
        self.assertFalse(CLOCK.is_open(brk))
        with_it = h1_bars(self.O, 24)
        without = h1_bars(self.O, 24, skip={brk})
        a = htf.build_htf(with_it, ["D1"], self.O + 24 * H, CLOCK)["D1"][0]
        b = htf.build_htf(without, ["D1"], self.O + 24 * H, CLOCK)["D1"][0]
        self.assertEqual(a.high, 4024.0)                                                       # the break bar (k=23) is in the daily bar
        self.assertEqual(b.high, 4023.0)
        self.assertEqual(a.volume, 240.0)
        self.assertEqual(b.volume, 230.0)

    def test_the_weekend_makes_no_bars(self):
        sat = at(2026, 12, 5)                                                                  # Saturday 00:00 UTC, the week is over since Friday 22:00
        h1 = h1_bars(sat, 40)                                                                  # the feed quotes through it, Sat 00:00 to Sun 15:00
        out = htf.build_htf(h1, ["H4", "D1"], sat + 41 * H, CLOCK)
        self.assertEqual(out, {"H4": [], "D1": []})

    def test_friday_and_the_sunday_open(self):
        fri_open = at(2026, 12, 3, 23)                                                         # Thursday's open, the day ends with the Friday close at 22:00 UTC
        h1 = h1_bars(fri_open, 23)                                                             # Thu 23:00 to Fri 21:00 inclusive: every open hour
        d1 = htf.build_htf(h1, ["D1"], at(2026, 12, 4, 23), CLOCK)["D1"]
        self.assertEqual([b.ts for b in d1], [fri_open])
        sun = at(2026, 12, 6, 23)
        wk = h1_bars(sun, 4)
        self.assertEqual([b.ts for b in htf.build_htf(wk, ["H4"], sun + 4 * H, CLOCK)["H4"]], [sun])   # the first bar of the week opens at the Sunday open

    def test_the_week_open_before_the_open_hour_is_not_in_any_bar(self):
        sun_pre = at(2026, 12, 6, 22)                                                          # 17:00 New York on Sunday, the market is still closed
        h1 = h1_bars(sun_pre, 5)                                                               # 22:00 (closed), then 23:00, 00:00, 01:00, 02:00 (open)
        self.assertEqual(htf.build_htf(h1, ["H4"], sun_pre + 5 * H - 1, CLOCK)["H4"], [])      # the 02:00 bar has not finished, so 23:00 to 03:00 is not complete
        out = htf.build_htf(h1, ["H4"], sun_pre + 5 * H, CLOCK)["H4"]
        self.assertEqual([b.ts for b in out], [at(2026, 12, 6, 23)])
        self.assertEqual(out[0].open, 4001.0)                                                  # the closed 22:00 bar (open 4000) is NOT part of it

    def test_summer_buckets_follow_2200_utc(self):
        o = at(2027, 6, 1, 22)
        h1 = h1_bars(o, 8)
        got = htf.build_htf(h1, ["H4"], o + 8 * H, CLOCK)["H4"]
        self.assertEqual([b.ts for b in got], [o, o + 4 * H])

    def test_a_day_of_odd_length_builds_no_daily_bar(self):
        # US clocks go back on Sunday 1 November 2026, so a day from Saturday's open to Sunday's open is 25 hours.
        # The real market is closed over it, so force a clock that is always open to prove the guard.
        o = at(2026, 10, 31, 22)                                                               # Saturday 18:00 EDT
        h1 = h1_bars(o, 26)
        out = htf.build_htf(h1, ["D1", "H4"], o + 26 * H, AlwaysOpen())
        self.assertNotIn(o, [b.ts for b in out["D1"]])
        self.assertNotIn(o + 24 * H, [b.ts for b in out["H4"]])                                # no one hour "H4" bar for the 25th hour
        self.assertEqual([b.ts for b in out["H4"]][:6], [o + i * 4 * H for i in range(6)])

    def test_output_is_oldest_first_and_inputs_are_untouched(self):
        h1 = h1_bars(self.O, 48)
        before = list(h1)
        out = htf.build_htf(list(reversed(h1)), ["H4"], self.O + 48 * H, CLOCK)["H4"]
        self.assertEqual([b.ts for b in out], sorted(b.ts for b in out))
        self.assertEqual(len(out), 12)
        self.assertEqual(h1, before)


if __name__ == "__main__":
    unittest.main()


class TestUtcGridH4(unittest.TestCase):
    def test_the_shipped_config_puts_4h_bars_on_the_utc_grid(self):
        self.assertEqual(UTC_GRID.h4_anchor_utc_hours, 0)
        d = at(2026, 12, 8)
        starts = sorted({htf.bucket_start(d + k * H + 1800, "H4", UTC_GRID) for k in range(24)})
        self.assertEqual(starts, [d + i * 4 * H for i in range(6)])                                  # 00, 04, 08, 12, 16, 20 UTC = 03, 07, 11, 15, 19, 23 terminal
        self.assertEqual(htf.bucket_start(at(2026, 12, 8, 15, 59), "H4", UTC_GRID), at(2026, 12, 8, 12))
        self.assertEqual(htf.bucket_start(at(2026, 12, 8, 16, 0), "H4", UTC_GRID), at(2026, 12, 8, 16))

    def test_the_daily_bar_opens_at_0000_utc_which_is_0300_on_the_terminal(self):
        self.assertEqual(UTC_GRID.d1_anchor_utc_hours, 0)
        self.assertEqual(htf.bucket_start(at(2026, 12, 8, 10), "D1", UTC_GRID), at(2026, 12, 8, 0))
        self.assertEqual(htf.bucket_start(at(2026, 12, 8, 23, 59), "D1", UTC_GRID), at(2026, 12, 8, 0))
        self.assertEqual(htf.bucket_start(at(2026, 12, 8, 23, 59), "D1", CLOCK), at(2026, 12, 8, 23))   # the market open rule, no anchor

    def test_a_full_bar_is_built_from_four_h1_bars_and_the_break_hour_is_not_needed(self):
        got = htf.build_htf(h1_bars(at(2026, 12, 8, 8), 4), ["H4"], at(2026, 12, 8, 13), UTC_GRID)["H4"]
        self.assertEqual([c.ts for c in got], [at(2026, 12, 8, 8)])
        night = [c for c in h1_bars(at(2026, 12, 8, 20), 4) if c.ts != at(2026, 12, 8, 22)]               # 22:00 UTC is the daily break in winter
        got = htf.build_htf(night, ["H4"], at(2026, 12, 9, 1), UTC_GRID)["H4"]
        self.assertEqual([c.ts for c in got], [at(2026, 12, 8, 20)])
