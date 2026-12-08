"""The challenge tracker (xauusd/risk/tracker.py): states, passing, breaching, and the rule that passing a phase never
starts the next one. Phase 1 here is the stated $5,000 2-step: target 8 percent ($5,400), static overall limit 8 percent
($4,600), five trading days."""
import unittest

from xauusd.risk import tracker as T
from xauusd.risk.ledger import LedgerError
from tests.risk_helpers import CHAL, DAY, Log, pos
from tests.signal_story import epoch

D1 = epoch(2026, 11, 16, 10)                                     # a Monday, then one trading day after another
FIRM = "Congratulations, you passed Phase 1"


def day(n, hour=0):
    return D1 + n * DAY + hour * 3600


def passing_log(days=5, extra=400.0, mode="practice"):
    """A phase 1 log whose results add up to +extra over `days` distinct days, one winning trade per day."""
    log = Log().open(ts=day(0, -2), mode=mode)
    each = round(extra / days, 2)
    total = 0.0
    for n in range(days):
        win = each if n < days - 1 else round(extra - total, 2)
        total += win
        log.trade(day(n), win)
    return log


class TestStart(unittest.TestCase):
    def test_nothing_recorded(self):
        st = T.compute([], CHAL)
        self.assertEqual(st.state, T.NOT_STARTED)
        self.assertIn("account open", T.describe(st)[0])

    def test_a_new_account_by_hand(self):
        st = Log().open(ts=day(0)).state()
        self.assertEqual((st.state, st.mode, st.phase), (T.PHASE_1, "practice", "1"))
        self.assertEqual((st.starting_balance, st.balance), (5000.0, 5000.0))
        self.assertEqual(st.target_balance, 5400.0)                # 5000 x 1.08
        self.assertEqual(st.firm_floor, 4600.0)                    # 5000 x 0.92
        self.assertEqual((st.daily_pct, st.overall_pct, st.min_days), (5, 8, 5))
        self.assertEqual((st.profit, st.profit_pct, st.trading_days), (0.0, 0.0, 0))

    def test_an_account_of_another_size_scales_the_numbers(self):
        st = Log().open(ts=day(0), balance=10000.0).state()
        self.assertEqual((st.target_balance, st.firm_floor), (10800.0, 9200.0))

    def test_events_before_the_account_opens_are_refused(self):
        for build in (lambda l: l.snap(ts=day(0)), lambda l: l.trade(day(0), 5.0), lambda l: l.adjust(day(0), 1.0)):
            with self.assertRaises(LedgerError) as cm:
                build(Log()).state()
            self.assertIn("before any account_open", str(cm.exception))


class TestPassing(unittest.TestCase):
    def test_target_with_enough_days_is_passed_pending_and_stays_there(self):
        st = passing_log().state()
        self.assertEqual(st.state, T.PHASE_1_PENDING)
        self.assertEqual(st.balance, 5400.0)
        self.assertEqual(st.trading_days, 5)
        self.assertEqual(st.passed_ts, day(4))
        text = "\n".join(T.describe(st))
        self.assertIn("PASSED on the numbers you recorded", text)
        self.assertIn("challenge confirm --to 2", text)

    def test_more_trades_after_the_pass_do_not_move_it_on_or_back(self):
        log = passing_log()
        log.trade(day(5), 50.0)
        self.assertEqual(log.state().state, T.PHASE_1_PENDING)
        log.trade(day(6), -300.0)                                  # a loss after passing does not un-pass it
        self.assertEqual(log.state().state, T.PHASE_1_PENDING)

    def test_target_one_cent_short_is_not_reached_and_exactly_on_it_is(self):
        self.assertEqual(passing_log(extra=399.99).state().state, T.PHASE_1)
        self.assertFalse(passing_log(extra=399.99).state().target_reached)
        self.assertEqual(passing_log(extra=400.0).state().state, T.PHASE_1_PENDING)

    def test_target_reached_without_enough_days_is_not_a_pass(self):
        st = passing_log(days=4).state()
        self.assertEqual(st.state, T.PHASE_1)
        self.assertTrue(st.target_reached)
        self.assertTrue(st.days_short)
        self.assertIn("NOT a pass yet", "\n".join(T.describe(st)))
        log = passing_log(days=4)
        log.trade(day(4), 0.0)                                     # a fifth day with a flat trade
        self.assertEqual(log.state().state, T.PHASE_1_PENDING)

    def test_floating_profit_does_not_count_towards_a_pass(self):
        log = passing_log(days=5, extra=100.0)
        log.snap(ts=day(5), balance=5100.0, equity=5600.0)
        st = log.state()
        self.assertEqual(st.state, T.PHASE_1)
        self.assertFalse(st.target_reached)

    def test_a_trading_day_is_the_smaller_of_open_dates_and_close_dates(self):
        log = Log().open(ts=day(0, -2))
        for n in range(5):                                         # five trades opened on day 0, closed on five different days
            log.trade(day(n, 2), 80.0, opened=day(0, 1))
        st = log.state()
        self.assertEqual(st.trading_days, 1)
        self.assertEqual(st.state, T.PHASE_1)
        log = Log().open(ts=day(0, -2))
        for n in range(5):                                         # opened on five days, all closed on the last one
            log.trade(day(4, 5) + n, 80.0, opened=day(n))
        self.assertEqual(log.state().trading_days, 1)

    def test_two_trades_on_one_day_are_one_day(self):
        log = Log().open(ts=day(0, -2))
        log.trade(day(0), 10.0).trade(day(0, 3), 10.0)
        self.assertEqual(log.state().trading_days, 1)

    def test_adjustments_move_the_balance(self):
        log = passing_log(extra=401.0)
        log.adjust(day(5), -2.0, "commission")
        st = log.state()
        self.assertEqual(st.balance, 5399.0)
        self.assertEqual(st.state, T.PHASE_1_PENDING)              # it had passed already

    def test_changes_after_a_snapshot_are_flagged_until_a_new_one(self):
        log = Log().open(ts=day(0)).snap(ts=day(0, 1))
        self.assertFalse(log.state().changes_after_snapshot)
        log.trade(day(0, 2), 10.0)
        self.assertTrue(log.state().changes_after_snapshot)
        log.snap(ts=day(0, 3), balance=5010.0)
        self.assertFalse(log.state().changes_after_snapshot)
        log.adjust(day(0, 4), -1.0)
        self.assertTrue(log.state().changes_after_snapshot)


class TestBreach(unittest.TestCase):
    def test_balance_at_or_below_the_static_floor(self):
        for pnl, state in ((-399.99, T.PHASE_1), (-400.0, T.BREACHED), (-450.0, T.BREACHED)):
            st = Log().open(ts=day(0)).trade(day(0, 1), pnl).state()
            self.assertEqual(st.state, state, pnl)
        self.assertIn("overall limit 4600.00", Log().open(ts=day(0)).trade(day(0, 1), -400.0).state().breach_reason)

    def test_equity_at_or_below_the_floor_in_a_snapshot(self):
        self.assertEqual(Log().open(ts=day(0)).snap(ts=day(0, 1), equity=4600.01).state().state, T.PHASE_1)
        self.assertEqual(Log().open(ts=day(0)).snap(ts=day(0, 1), equity=4600.0).state().state, T.BREACHED)

    def test_a_breach_is_final_and_a_new_account_can_follow(self):
        log = Log().open(ts=day(0)).trade(day(0, 1), -420.0)
        self.assertEqual(log.state().state, T.BREACHED)
        log.trade(day(1), 1000.0)                                  # later results do not revive it
        self.assertEqual(log.state().state, T.BREACHED)
        log.open(ts=day(2), mode="challenge", balance=5000.0)
        st = log.state()
        self.assertEqual((st.state, st.mode, st.balance, len(st.trades)), (T.PHASE_1, "challenge", 5000.0, 0))

    def test_a_breach_overrides_a_pending_pass(self):
        log = passing_log()
        log.snap(ts=day(5), balance=5400.0, equity=4590.0)
        self.assertEqual(log.state().state, T.BREACHED)

    def test_an_account_cannot_be_opened_while_one_is_active(self):
        for log in (Log().open(ts=day(0)), passing_log()):
            with self.assertRaises(LedgerError) as cm:
                log.open(ts=day(9))
                log.state()
            self.assertIn("still active", str(cm.exception))


class TestConfirmation(unittest.TestCase):
    def confirm(self, log, to, balance=5000.0, ts=None, words=FIRM):
        return log.add(ts or day(10), "phase_confirmed", to_phase=to, starting_balance=balance, firm_confirmation=words)

    def test_phase_two_starts_only_on_the_firms_confirmation_with_its_own_balance(self):
        log = passing_log()
        self.assertEqual(log.state().state, T.PHASE_1_PENDING)
        self.confirm(log, 2, balance=5000.0)
        st = log.state()
        self.assertEqual((st.state, st.phase, st.starting_balance, st.balance), (T.PHASE_2, "2", 5000.0, 5000.0))
        self.assertEqual((st.trades, st.trading_days, st.snapshot), ([], 0, None))      # a clean slate: nothing carries over
        self.assertEqual(st.target_balance, 5250.0)                                     # 5 percent of the phase 2 start
        self.assertEqual(st.confirmation, FIRM)
        self.assertEqual(st.mode, "practice")

    def test_the_phase_one_balance_is_never_reused(self):
        log = passing_log()                                        # phase 1 ended on 5400
        self.confirm(log, 2, balance=5000.0)
        self.assertEqual(log.state().balance, 5000.0)
        log = passing_log()
        self.confirm(log, 2, balance=5400.0)                       # unless the firm itself says so
        st = log.state()
        self.assertEqual((st.starting_balance, st.target_balance, st.firm_floor), (5400.0, 5670.0, 4968.0))

    def test_phase_two_passes_the_same_way_and_funded_needs_a_confirmation_too(self):
        log = passing_log()
        self.confirm(log, 2)
        for n in range(5):
            log.trade(day(11 + n), 50.0)                           # +250 = exactly 5 percent over five days
        self.assertEqual(log.state().state, T.PHASE_2_PENDING)
        self.confirm(log, "funded", balance=5000.0, ts=day(20), words="Funded account issued")
        st = log.state()
        self.assertEqual((st.state, st.phase), (T.FUNDED, "funded"))
        self.assertIsNone(st.target_balance)
        self.assertIsNone(st.firm_floor)
        self.assertIn("not known to this system", "\n".join(T.describe(st)))

    def test_every_other_confirmation_is_refused(self):
        cases = {
            "phase 2 from phase 1 not yet passed": lambda: self.confirm(Log().open(ts=day(0)), 2),
            "phase 2 with too few days": lambda: self.confirm(passing_log(days=4), 2),
            "funded from phase 1 pending": lambda: self.confirm(passing_log(), "funded"),
            "funded from phase 2 not passed": lambda: self.confirm(self.confirm(passing_log(), 2), "funded", ts=day(11)),
            "phase 2 twice": lambda: self.confirm(self.confirm(passing_log(), 2), 2, ts=day(11)),
            "phase 2 before any account": lambda: self.confirm(Log(), 2),
            "phase 2 from a breached account": lambda: self.confirm(Log().open(ts=day(0)).trade(day(1), -420.0), 2),
        }
        for name, build in cases.items():
            with self.assertRaises(LedgerError, msg=name) as cm:
                build().state()
            self.assertIn("confirm", str(cm.exception), name)

    def test_nothing_is_confirmed_by_the_tracker_alone(self):
        log = passing_log()
        for n in range(30):
            log.trade(day(6 + n), 10.0)
        self.assertEqual(log.state().state, T.PHASE_1_PENDING)     # a month of wins later it is still waiting for the firm


class TestIdeas(unittest.TestCase):
    def test_stacked_tickets_are_one_idea(self):
        log = Log().open(ts=day(0))
        log.trade(day(0, 1), -10.0, lots=0.03, idea="A", tid="a1").trade(day(0, 2), -5.0, lots=0.02, idea="A", tid="a2").trade(day(0, 3), 8.0, lots=0.02, tid="b")
        ideas = T.group_ideas(log.state().trades)
        self.assertEqual([(i.key, i.lots, i.pnl, i.tickets) for i in ideas], [("A", 0.05, -15.0, 2), ("trade:b", 0.02, 8.0, 1)])
        self.assertEqual(ideas[0].closed_ts, day(0, 2))

    def test_positions_without_an_idea_are_their_own_idea(self):
        a, b = T.Position(**pos(idea=None, pid="1")), T.Position(**pos(idea=None, pid="2"))
        self.assertEqual((a.idea_key, b.idea_key), ("position:1", "position:2"))
        self.assertEqual(T.Position(**pos(idea="A")).idea_key, "A")


if __name__ == "__main__":
    unittest.main()
