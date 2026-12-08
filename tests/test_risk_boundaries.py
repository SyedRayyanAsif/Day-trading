"""Edges of the Phase 8 code, found by mutation testing: a change of one comparison or one constant in the source must
make a test fail. Every expected number here was worked out by hand (the comments show how).

  * the account log:   every size and range limit, accepted at the limit and refused one step beyond it
  * the tracker:       what a fresh account looks like, breach and pass stay put, a falling balance clears 'target reached'
  * the risk engine:   each room is refused at exactly $0.00 and allowed with $0.50 left, break even is not a loss,
                       the lockout ends to the second, proposal and instrument edges, the text of each verdict
  * the settings:      the allowed range of every number in config/risk.json"""
import dataclasses
import json
import unittest
from unittest import mock

from xauusd.config import StatusConfig, instrument_blockers
from xauusd.risk import engine as E
from xauusd.risk.ledger import GENESIS, Ledger, LedgerError, clean, line_hash
from xauusd.risk.tracker import BREACHED, NOT_STARTED, PHASE_1, PHASE_1_PENDING, Closed, Idea, Position, TrackerState, compute, describe
from tests.risk_helpers import CHAL, DAY, INS, NOW, PROPOSAL, RISK, Log, check_named, inputs, with_
from tests.test_risk_engine import NAMES, failed, ins_with, risk_cfg, run
from tests.test_risk_ledger import OPEN, SNAP, T0, TRADE, LedgerCase

P = SNAP["positions"][0]


def snap_with(**kw):
    return dict(SNAP, **kw)


def pos_with(**kw):
    return dict(SNAP, positions=[dict(P, **kw)])


class TestLedgerLimits(unittest.TestCase):
    """Each limit is accepted exactly at the limit and refused one step beyond it."""

    def ok(self, typ, data):
        clean(typ, data)

    def no(self, typ, data):
        with self.assertRaises(LedgerError, msg=repr(data)):
            clean(typ, data)

    def test_money_in_a_snapshot(self):
        for k in ("balance", "equity"):
            self.ok("snapshot", snap_with(**{k: 0}))                              # a wiped out account must be recordable
            self.ok("snapshot", snap_with(**{k: 0.5}))
            self.ok("snapshot", snap_with(**{k: 1e7}))
            self.no("snapshot", snap_with(**{k: 1e7 + 1}))
            self.no("snapshot", snap_with(**{k: -0.01}))

    def test_a_starting_balance(self):
        for typ, base in (("account_open", OPEN), ("phase_confirmed", {"to_phase": 2, "starting_balance": 5000, "firm_confirmation": "Passed"})):
            self.ok(typ, dict(base, starting_balance=0.5))
            self.ok(typ, dict(base, starting_balance=1e7))
            self.no(typ, dict(base, starting_balance=1e7 + 1))
            self.no(typ, dict(base, starting_balance=0))

    def test_a_position_in_a_snapshot(self):
        self.ok("snapshot", pos_with(id="x" * 40, idea="y" * 40))
        self.no("snapshot", pos_with(id="x" * 41))
        self.no("snapshot", pos_with(idea="y" * 41))
        self.no("snapshot", pos_with(id=None))                                    # a missing id is refused, not stored as nothing
        for k, hi in (("lots", 100), ("entry", 1e6), ("stop", 1e6), ("take_profit", 1e6)):
            self.ok("snapshot", pos_with(**{k: 0.5}))
            self.ok("snapshot", pos_with(**{k: 0.01}))
            self.ok("snapshot", pos_with(**{k: hi}))
            self.no("snapshot", pos_with(**{k: hi + 1}))
            self.no("snapshot", pos_with(**{k: 0}))

    def test_a_closed_trade(self):
        self.ok("trade_closed", dict(TRADE, id="x" * 40, idea="y" * 40))
        self.no("trade_closed", dict(TRADE, id="x" * 41))
        self.no("trade_closed", dict(TRADE, idea="y" * 41))
        self.no("trade_closed", dict(TRADE, id=None))
        for k, hi in (("lots", 100), ("entry", 1e6), ("exit", 1e6)):
            self.ok("trade_closed", dict(TRADE, **{k: 0.5}))
            self.ok("trade_closed", dict(TRADE, **{k: hi}))
            self.no("trade_closed", dict(TRADE, **{k: hi + 1}))
            self.no("trade_closed", dict(TRADE, **{k: 0}))
        self.ok("trade_closed", dict(TRADE, lots=0.01))
        for pnl in (1e7, -1e7, 0.0):
            self.ok("trade_closed", dict(TRADE, pnl=pnl))
        for pnl in (1e7 + 1, -1e7 - 1):
            self.no("trade_closed", dict(TRADE, pnl=pnl))

    def test_the_times_of_a_trade(self):
        lo, hi = 946684800, 4102444800                                            # 2000-01-01 and 2100-01-01 UTC
        self.ok("trade_closed", dict(TRADE, opened_ts=lo, closed_ts=lo))          # an instant trade is not a time travelling one
        self.no("trade_closed", dict(TRADE, opened_ts=lo - 1, closed_ts=lo))
        self.ok("trade_closed", dict(TRADE, opened_ts=hi, closed_ts=hi))
        self.no("trade_closed", dict(TRADE, opened_ts=hi, closed_ts=hi + 1))
        self.no("trade_closed", dict(TRADE, opened_ts=hi + 1, closed_ts=hi + 1))
        self.no("trade_closed", dict(TRADE, opened_ts=lo + 1, closed_ts=lo))

    def test_notes_and_confirmation_text(self):
        self.ok("account_open", dict(OPEN, note="x"))
        self.ok("account_open", dict(OPEN, note="x" * 200))
        self.no("account_open", dict(OPEN, note="x" * 201))
        self.ok("adjustment", {"amount": 1, "note": "x"})
        self.ok("adjustment", {"amount": 1, "note": "x" * 200})
        self.no("adjustment", {"amount": 1, "note": "x" * 201})
        for amount in (1e7, -1e7):
            self.ok("adjustment", {"amount": amount, "note": "x"})
        for amount in (1e7 + 1, -1e7 - 1):
            self.no("adjustment", {"amount": amount, "note": "x"})
        base = {"to_phase": 2, "starting_balance": 5000, "firm_confirmation": "abc"}
        self.ok("phase_confirmed", base)
        self.no("phase_confirmed", dict(base, firm_confirmation="ab"))
        self.ok("phase_confirmed", dict(base, firm_confirmation="x" * 500))
        self.no("phase_confirmed", dict(base, firm_confirmation="x" * 501))

    def test_the_wording_of_a_refused_entry_names_what_is_wrong(self):
        with self.assertRaises(LedgerError) as cm:
            clean("adjustment", {"amount": 1, "note": "x", "bonus": 2})
        self.assertEqual(str(cm.exception), "fields not accepted: ['bonus']; fields missing: none")
        with self.assertRaises(LedgerError) as cm:
            clean("adjustment", {"amount": 1})
        self.assertEqual(str(cm.exception), "fields not accepted: none; fields missing: ['note']")

    def test_the_profit_check_tolerance(self):
        # 1 lot from 4000 to 4001 is worth 100.00, so the tolerance is the larger of $3 and 30 percent = $30.00
        one = dict(TRADE, lots=1.0, entry=4000.0, exit=4001.0)
        clean("trade_closed", dict(one, pnl=120.0), 100.0, 3.0)
        clean("trade_closed", dict(one, pnl=130.0), 100.0, 3.0)                   # exactly $30.00 away is still accepted
        clean("trade_closed", dict(one, pnl=70.0), 100.0, 3.0)
        for pnl in (130.01, 69.99):
            with self.assertRaises(LedgerError):
                clean("trade_closed", dict(one, pnl=pnl), 100.0, 3.0)
        # 12.60 implied: the tolerance is the larger of 3.00 and 3.78
        with self.assertRaises(LedgerError) as cm:
            clean("trade_closed", dict(TRADE, pnl=12.6), 100.0, 3.0)
        self.assertIn("(tolerance 3.78)", str(cm.exception))

    def test_the_profit_check_needs_both_the_contract_and_the_tolerance(self):
        wrong = dict(TRADE, pnl=12.6)                                              # the sign is wrong, but nothing says what to compare it with
        clean("trade_closed", wrong, 100.0, None)
        clean("trade_closed", wrong, None, 3.0)
        clean("trade_closed", wrong)


class TestLedgerFile(LedgerCase):
    def test_entries_may_share_a_time(self):
        self.ledger.append("account_open", OPEN, T0)
        self.ledger.append("snapshot", SNAP, T0)                                   # same second as the entry before
        self.assertEqual([e["ts"] for e in self.ledger.read()], [T0, T0])

    def test_the_refusal_of_an_older_entry_names_the_time_it_is_older_than(self):
        self.ledger.append("account_open", OPEN, T0)
        self.ledger.append("snapshot", SNAP, T0 + 50)
        with self.assertRaises(LedgerError) as cm:
            self.ledger.append("snapshot", SNAP, T0 + 100, ts=T0 + 49)
        self.assertIn("older than the one before it (%d)" % (T0 + 50), str(cm.exception))

    def test_the_first_line_chains_to_the_genesis_hash_and_lines_are_canonical(self):
        self.assertEqual(GENESIS, "0" * 64)
        self.ledger.append("account_open", OPEN, T0)
        raw = self.lines()[0]
        ev = json.loads(raw)
        self.assertEqual(ev["prev"], "0" * 64)
        self.assertEqual(ev["hash"], line_hash("0" * 64, 1, T0, "account_open", ev["data"]))
        self.assertEqual(raw, json.dumps(ev, sort_keys=True, separators=(",", ":")))

    def test_a_hash_is_never_made_of_a_number_that_is_not_a_number(self):
        with self.assertRaises(ValueError):
            line_hash(GENESIS, 1, T0, "adjustment", {"amount": float("nan"), "note": "x"})


class TestFrozenRecords(unittest.TestCase):
    def test_records_cannot_be_changed_after_they_are_made(self):
        pos = Position("1", "A", "buy", 0.03, 4000.0, 3990.0, None)
        closed = Closed(1, "t", None, "buy", 0.03, 4000.0, 4001.0, 3.0, 10, 20)
        idea = Idea("A", 0.03, 3.0, 10, 20, 1)
        check = E.Check("x", True, "y")
        for obj, attr in ((pos, "lots"), (closed, "pnl"), (idea, "pnl"), (check, "ok")):
            with self.assertRaises(dataclasses.FrozenInstanceError):
                setattr(obj, attr, 99)


def day_log(base, pnls, balance=5000.0):
    """One trade per UTC date from `base` (12:00 UTC), each opened ten minutes before it closed."""
    log = Log().open(ts=base - DAY)
    for k, pnl in enumerate(pnls):
        log.trade(base + k * DAY, pnl, tid="d%d" % k)
    return log


class TestTracker(unittest.TestCase):
    BASE = (NOW - NOW % DAY) - 12 * DAY + 12 * 3600

    def test_a_fresh_account_has_nothing_flagged(self):
        st = Log().open().state()
        self.assertEqual((st.state, st.events, st.adjustments), (PHASE_1, 1, 0.0))
        self.assertFalse(st.changes_after_snapshot)
        self.assertFalse(st.target_reached)
        self.assertFalse(st.days_short)
        self.assertEqual(TrackerState().events, 0)
        self.assertEqual(compute([], CHAL).state, NOT_STARTED)
        self.assertEqual(compute([], CHAL).events, 0)

    def test_profit_is_unknown_when_either_number_is_unknown(self):
        self.assertIsNone(TrackerState(balance=None, starting_balance=5000.0).profit)
        self.assertIsNone(TrackerState(balance=5000.0, starting_balance=None).profit)
        self.assertIsNone(TrackerState(balance=None, starting_balance=5000.0).profit_pct)
        self.assertEqual(TrackerState(balance=5100.0, starting_balance=5000.0).profit, 100.0)
        self.assertEqual(TrackerState(balance=5100.0, starting_balance=5000.0).profit_pct, 2.0)

    def test_a_breach_stays_a_breach_and_keeps_its_first_reason(self):
        log = Log().open().snap(ts=NOW - 300, balance=4650.0, equity=4600.0)
        st = log.state()
        self.assertEqual(st.state, BREACHED)
        reason = st.breach_reason
        self.assertIn("equity 4600.00", reason)
        log.snap(ts=NOW - 200, balance=4650.0, equity=4000.0)
        log.trade(NOW - 100, 500.0, tid="w")                                       # even a later win does not undo it
        st = log.state()
        self.assertEqual(st.state, BREACHED)
        self.assertEqual(st.breach_reason, reason)

    def test_the_target_flag_clears_when_the_balance_falls_back_below_it(self):
        base = self.BASE
        log = Log().open(ts=base - DAY).trade(base, 400.0, tid="a")                # 5400 is the 8 percent target, one trading day of five
        st = log.state()
        self.assertEqual((st.state, st.target_reached, st.days_short), (PHASE_1, True, True))
        log.trade(base + 3600, -10.0, tid="b")                                     # 5390
        st = log.state()
        self.assertEqual((st.state, st.target_reached, st.days_short), (PHASE_1, False, False))
        log.trade(base + 7200, 10.0, tid="c")                                      # 5400 again
        st = log.state()
        self.assertEqual((st.state, st.target_reached, st.days_short), (PHASE_1, True, True))

    def test_a_pass_is_not_undone_by_a_later_loss(self):
        base = self.BASE
        log = day_log(base, [100.0, 100.0, 100.0, 100.0, 1.0])                     # 5401 on the fifth trading day
        st = log.state()
        self.assertEqual((st.state, st.trading_days, st.target_reached), (PHASE_1_PENDING, 5, True))
        self.assertFalse(st.days_short)                                            # it was short of days on day four, and is not any more
        self.assertNotIn("NOT a pass", " ".join(describe(st)))
        passed_ts = st.passed_ts
        log.trade(base + 5 * DAY, -500.0, tid="late")                              # 4901
        st = log.state()
        self.assertEqual(st.state, PHASE_1_PENDING)
        self.assertTrue(st.target_reached)
        self.assertEqual(st.passed_ts, passed_ts)
        self.assertEqual(st.balance, 4901.0)


class TestRoomsToTheCent(unittest.TestCase):
    """Each room is refused at exactly $0.00 and allowed with $0.50 left. The firm's rooms are isolated by loosening the
    internal stops to the firm's own percentages (daily 5, overall 8), so only the firm's room can be the one that ends."""
    WIDE = dict(internal_daily_stop_pct=5.0, internal_overall_stop_pct=8.0)

    def lose_today(self, amount, cfg=None):
        log = Log().open(ts=NOW - 5 * DAY).trade(NOW - 2 * 3600, -amount, tid="d").snap(balance=5000.0 - amount)
        return run(log=log, cfg=cfg or RISK)

    def lose_earlier(self, balance, cfg=None):
        log = Log().open(ts=NOW - 5 * DAY).trade(NOW - 4 * DAY, balance - 5000.0, tid="o").snap(balance=balance)
        return run(log=log, cfg=cfg or RISK)

    def edge(self, make, name, at_zero, with_room, wide=False):
        cfg = risk_cfg(**self.WIDE) if wide else None
        v = make(at_zero, cfg)
        self.assertIn(name, failed(v), at_zero)
        self.assertIn("no room left", check_named(v, name).detail)
        v = make(with_room, cfg)
        self.assertNotIn(name, failed(v), with_room)
        self.assertNotIn("no room left", check_named(v, name).detail)
        self.assertFalse(v.passed)                                                 # $0.50 cannot carry the smallest lot, the size check says so
        self.assertFalse(v.sizing.ok)
        return v

    def test_the_internal_daily_room(self):
        self.edge(self.lose_today, "daily loss room", 100.0, 99.5)

    def test_the_firms_daily_room_less_the_margin(self):
        v = self.edge(self.lose_today, "daily loss room", 200.0, 199.5, wide=True)           # 250 - 50 margin = 200
        self.assertEqual(v.numbers["daily_firm_worst"]["firm_room"], 0.5)
        self.assertEqual(v.numbers["daily_internal_worst"]["internal_room"], 50.5)             # the internal stop (5%) still has room, only the firm's is spent

    def test_the_internal_overall_room(self):
        self.edge(lambda bal, cfg: self.lose_earlier(5000.0 - bal, cfg), "overall loss room", 250.0, 249.5)    # 4750 is the internal floor (5%)

    def test_the_firms_overall_room_less_the_margin(self):
        v = self.edge(lambda bal, cfg: self.lose_earlier(5000.0 - bal, cfg), "overall loss room", 350.0, 349.5, wide=True)    # 4600 - 50 margin
        self.assertEqual(v.numbers["overall_firm_room"], 0.5)
        self.assertEqual(v.numbers["overall_internal_room"], 50.5)

    def test_no_loss_in_these_two_cases_but_the_rooms_are_still_paid_in_cents(self):
        # start 5000.77: internal daily 2% = 100.0154, firm daily 5% = 250.0385, margin 1% = 50.0077, firm floor 92% = 4600.7084
        st = Log().open(balance=5000.77).snap(balance=5000.77).state()
        prm = E.instrument_params(INS, RISK)[0]
        n = E.room(st, RISK, prm, NOW)
        self.assertEqual(n["internal_daily_limit"], 100.02)
        self.assertEqual(n["firm_daily_limit"], 250.04)
        self.assertEqual(n["margin"], 50.01)
        worst = n["daily_internal_worst"]
        self.assertEqual(worst["internal_room"], 100.02)                           # 100.0154 - 0
        self.assertEqual(n["daily_firm_worst"]["firm_room"], 200.03)               # 250.0385 - 50.0077 - 0 = 200.0308
        self.assertEqual(n["overall_firm_room"], 350.05)                           # 5000.77 - 4600.7084 - 50.0077 = 350.0539
        self.assertEqual(n["overall_internal_room"], 250.04)                       # 5000.77 - 4750.73
        self.assertEqual(n["risk_per_trade"], 25.0)

    def test_without_the_firms_numbers_there_are_no_firm_rooms(self):
        st = Log().open().snap().state()
        st.daily_pct, st.firm_floor = None, None
        n = E.room(st, RISK, E.instrument_params(INS, RISK)[0], NOW)
        self.assertIsNone(n["firm_daily_limit"])
        self.assertIsNone(n["daily_firm_worst"])
        self.assertIsNone(n["overall_firm_room"])
        self.assertTrue(all(d["firm_room"] is None for d in n["days"]))


class TestDayStartsAndBalances(unittest.TestCase):
    def test_day_starts_to_the_second(self):
        midnight = NOW - NOW % DAY                                                 # NOW is 10:41 UTC
        got = dict(E.day_starts(NOW, [0, 21, 22, 23]))
        self.assertEqual(got["00:00 UTC"], midnight)
        self.assertEqual(got["21:00 UTC"], midnight + 21 * 3600 - DAY)             # the 21:00 of the day before, not the one still to come
        self.assertEqual(got["22:00 UTC"], midnight + 22 * 3600 - DAY)
        self.assertEqual(got["23:00 UTC"], midnight + 23 * 3600 - DAY)
        self.assertEqual(got["rolling 24 hours"], NOW - DAY)
        self.assertEqual(len(got), 5)
        # exactly at a boundary the day has just started
        at = midnight + 21 * 3600
        got = dict(E.day_starts(at, [0, 21, 22]))
        self.assertEqual(got["21:00 UTC"], at)
        self.assertEqual(got["22:00 UTC"], at + 3600 - DAY)
        self.assertEqual(dict(E.day_starts(midnight, [0]))["00:00 UTC"], midnight)

    def test_the_balance_just_before_a_time(self):
        a, b, c = NOW - 4 * DAY, NOW - 3 * DAY, NOW - 2 * DAY
        st = Log().open(ts=NOW - 5 * DAY).trade(a, -15.0, tid="a").trade(b, 10.0, tid="b").adjust(c, -0.9).state()
        want = ((a, 5000.0), (a + 1, 4985.0), (b, 4985.0), (b + 1, 4995.0), (c, 4995.0), (c + 1, 4994.1), (NOW, 4994.1))
        for ts, balance in want:
            self.assertEqual(E.balance_at(st, ts), balance, ts)

    def test_open_risk_in_dollars(self):
        p = {"contract": 100.0, "commission": 0.5}
        buy = Position("1", "A", "buy", 0.03, 4055.123, 4050.0, None)              # 5.123 + 0.30 slippage, x 100 + 0.50 commission, x 0.03 = 16.284
        sell = Position("2", "B", "sell", 0.02, 4000.0, 3999.0, None)              # the stop is already beyond the entry: slippage only, 0.02 x (30 + 0.5) = 0.61
        bare = Position("3", "C", "buy", 0.01, 4000.0, None, None)
        self.assertEqual(E.open_risk([buy, sell, bare], p, 0.3), (16.89, ["3"]))   # 16.894 to the cent
        self.assertEqual(E.open_risk([], p, 0.3), (0.0, []))


class TestInstrumentEdges(unittest.TestCase):
    def problem(self, **change):
        prm, problem, _ = E.instrument_params(ins_with(**change), RISK)
        return prm, problem

    def test_a_zero_size_is_not_usable_even_when_the_numbers_agree(self):
        for change in ({"contract_size": (0.0, "inferred"), "tick_value_per_lot": (0.0, "inferred")},
                       {"tick_size": (0.0, "inferred"), "tick_value_per_lot": (0.0, "inferred")},
                       {"tick_value_per_lot": (0.0, "inferred"), "contract_size": (float("inf"), "inferred")}):
            prm, problem = self.problem(**change)
            self.assertIsNone(prm, change)
            self.assertIn("does not equal", problem)

    def test_infinite_sizes_are_not_usable(self):
        inf = float("inf")
        prm, problem = self.problem(contract_size=(inf, "inferred"), tick_value_per_lot=(inf, "inferred"))      # inf x 0.01 - inf is not a number, so no difference shows
        self.assertIsNone(prm)
        self.assertIn("does not equal", problem)

    def test_the_lot_grid_and_commission_must_be_usable(self):
        for change in ({"min_lot": (0.0, "inferred")}, {"lot_step": (0.0, "inferred")}, {"lot_step": (float("inf"), "inferred")},
                       {"min_lot": (float("nan"), "inferred")}, {"commission_per_lot_round_turn": (-1.0, "stated")}):
            prm, problem = self.problem(**change)
            self.assertIsNone(prm, change)
            self.assertIn("not a usable number", problem)
        prm, problem = self.problem(commission_per_lot_round_turn=(0.0, "stated"))                                # zero commission is a real value
        self.assertIsNone(problem)
        self.assertEqual(prm["commission"], 0.0)


class TestProposalEdges(unittest.TestCase):
    ZONE = PROPOSAL["entry"]                                                       # 4054.2 to 4055.43, stop 4050.92, target 4073.81

    def problem(self, p, now=NOW):
        return E._proposal_problem(p, now)

    def test_the_reference_proposal_has_no_problem(self):
        self.assertIsNone(self.problem(PROPOSAL))

    def test_dated_at_most_a_minute_after_now(self):
        self.assertIsNone(self.problem(with_(PROPOSAL, as_of=NOW + 60)))
        self.assertIn("dated after now", self.problem(with_(PROPOSAL, as_of=NOW + 61)))

    def test_the_reference_price_must_be_a_positive_number_but_may_be_small(self):
        self.assertIn("not positive", self.problem(with_(PROPOSAL, **{"entry.reference": 0})))
        self.assertIsNone(self.problem(with_(PROPOSAL, **{"entry.reference": 0.5})))

    def test_a_zero_width_zone_is_a_zone(self):
        self.assertIsNone(self.problem(with_(PROPOSAL, **{"entry.zone_high": self.ZONE["zone_low"]})))

    def test_a_buy_stop_and_target_must_be_strictly_outside_the_zone(self):
        lo, hi = self.ZONE["zone_low"], self.ZONE["zone_high"]
        self.assertIn("right sides", self.problem(with_(PROPOSAL, stop=lo)))
        self.assertIn("right sides", self.problem(with_(PROPOSAL, take_profit=hi)))
        self.assertIsNone(self.problem(with_(PROPOSAL, stop=lo - 0.01)))
        self.assertIsNone(self.problem(with_(PROPOSAL, take_profit=hi + 0.01)))

    def test_a_sell_stop_and_target_must_be_strictly_outside_the_zone(self):
        from tests.test_signal_engine import SBY, SEND, run as run_signal
        sell = run_signal(SBY, SEND).proposal
        lo, hi = sell["entry"]["zone_low"], sell["entry"]["zone_high"]
        self.assertIsNone(self.problem(sell, SEND))
        self.assertIn("right sides", self.problem(with_(sell, stop=hi), SEND))
        self.assertIn("right sides", self.problem(with_(sell, take_profit=lo), SEND))
        self.assertIsNone(self.problem(with_(sell, stop=hi + 0.01), SEND))
        self.assertIsNone(self.problem(with_(sell, take_profit=lo - 0.01), SEND))


class TestVerdictWording(unittest.TestCase):
    def test_the_log_check_says_why(self):
        self.assertEqual(check_named(run(), "account log intact").detail, "the log reads and its chain is unbroken")
        self.assertIn("the log cannot be trusted: line 3 breaks the chain.", check_named(run(log_error="line 3 breaks the chain"), "account log intact").detail)
        self.assertIn("cannot be trusted: no state", check_named(run(tracker=None), "account log intact").detail)

    def test_the_expiry_detail_at_the_last_second_and_one_after(self):
        exp = PROPOSAL["expiry"]["ts"]
        self.assertTrue(check_named(run(now=exp), "proposal not expired").detail.startswith("valid until"))
        self.assertTrue(check_named(run(now=exp + 1), "proposal not expired").detail.startswith("expired at"))

    def test_the_news_detail(self):
        self.assertEqual(check_named(run(), "news clear").detail, "the proposal's news state is CLEAR")
        self.assertIn("'BLOCKED', not CLEAR", check_named(run(proposal=with_(PROPOSAL, **{"news.status": "BLOCKED"})), "news clear").detail)

    def test_the_spread_detail_at_its_edges(self):
        top = RISK.max_spread
        d = lambda used, measured=True: check_named(run(proposal=with_(PROPOSAL, **{"spread.used": used, "spread.measured": measured})), "spread acceptable").detail
        self.assertEqual(d(top), "spread 1.20 (measured), limit 1.20")
        self.assertIn("was not measured", d(top, False))                           # inside the limit, only the missing measurement is wrong
        self.assertIn("missing or outside", d(0.0, False))                         # zero is outside, and that is said before the measurement
        self.assertIn("missing or outside", d(0.0))
        self.assertIn("missing or outside", d(top + 0.01))

    def test_the_account_numbers_detail_for_a_snapshot_dated_in_the_future(self):
        log = Log().open().snap(ts=NOW + 60)
        self.assertIn("dated in the future", check_named(run(log=log), "account numbers fresh").detail)
        log = Log().open().snap(ts=NOW - 1801)
        self.assertIn("over the 30 minute limit", check_named(run(log=log), "account numbers fresh").detail)

    def test_the_size_detail_gives_the_percentage_of_the_starting_balance(self):
        d = check_named(run(), "size fits every limit").detail
        self.assertEqual(d, "0.04 lots, loses $20.05 at the stop (0.40% of the starting balance), set by the per trade risk (0.5% = $25.00)")

    def test_a_size_that_cannot_be_computed_blocks(self):
        with mock.patch.object(E, "size_trade", side_effect=ValueError("boom")):
            v = run()
        c = check_named(v, "size fits every limit")
        self.assertFalse(c.ok)
        self.assertEqual(c.detail, "cannot size: boom")
        self.assertFalse(v.passed)
        self.assertIsNone(v.sizing)
        self.assertEqual(v.status, "BLOCKED")

    def test_the_habit_sizes_are_within_the_limits_up_to_the_cent(self):
        # a stop 4.7 points from the worst fill: (4.7 + 0.30) / 0.01 = $500.00 a lot, so $25.00 buys exactly 0.05 lots
        v = run(proposal=with_(PROPOSAL, risk_worst_points=4.7), usual_lots=(0.05, 0.06))
        self.assertTrue(v.passed, [(c.name, c.detail) for c in v.failed])
        self.assertEqual((v.sizing.lots, v.sizing.loss_at_lots), (0.05, 25.0))
        self.assertEqual([(u["lots"], u["loss_usd"], u["within_limits"]) for u in v.usual], [(0.05, 25.0, True), (0.06, 30.0, False)])


class TestBreakEvenAndLockout(unittest.TestCase):
    def losses_then(self, last):
        log = Log().open(ts=NOW - 5 * DAY).trade(NOW - 3 * 3600, -15.0, tid="a").trade(NOW - 2 * 3600, -15.0, tid="b").trade(NOW - 3600, last, tid="c")
        return run(log=log.snap(balance=5000.0 - 30.0 + last))

    def test_break_even_and_a_small_win_end_a_losing_streak_and_lift_the_size_ceiling(self):
        for last in (0.0, 0.5):
            v = self.losses_then(last)
            self.assertEqual(v.numbers["loss_streak"], 0, last)
            self.assertNotIn("no loss lockout", failed(v), last)
            self.assertEqual([r["limit"] for r in v.sizing.rows if r["limit"].startswith("no size increase")], [], last)
        v = self.losses_then(-0.01)                                                # the smallest loss does count, on both
        self.assertEqual(v.numbers["loss_streak"], 3)
        self.assertIn("no loss lockout", failed(v))

    def test_the_lockout_text_at_the_second_it_ends(self):
        last = NOW - 86400
        log = Log().open(ts=NOW - 5 * DAY).trade(last - 7200, -15.0, tid="a").trade(last - 3600, -15.0, tid="b").trade(last, -15.0, tid="c")
        c = check_named(run(log=log.snap(balance=4955.0)), "no loss lockout")
        self.assertTrue(c.ok)
        self.assertEqual(c.detail, "3 losing idea(s) in a row (lockout at 3)")


class TestChallengeLockedWording(unittest.TestCase):
    def test_at_most_twelve_items_are_named_then_dots(self):
        extra = len(instrument_blockers(INS))
        self.assertLessEqual(extra, 11)
        for total in (11, 12, 13, 20):
            mine = [("firm.item%02d" % i, "unknown") for i in range(total - extra)]
            d = check_named(run(log=Log().open(mode="challenge").snap(), challenge_blockers=mine), "challenge mode unlocked").detail
            self.assertTrue(d.startswith("LOCKED: %d item(s) unknown or unverified (" % total), d)
            inner = d[d.index("(") + 1:d.rindex(")")]
            self.assertEqual(inner.endswith(" ..."), total > 12, total)
            self.assertEqual(len(inner.replace(" ...", "").split(", ")), min(total, 12), total)


class TestPhaseRulesUnknown(unittest.TestCase):
    def test_a_missing_phase_limit_is_one_failed_check_not_a_second_row(self):
        fields = {k: dict(v) for k, v in CHAL.fields.items()}
        fields["phase1.min_trading_days"] = dict(fields["phase1.min_trading_days"], value=None, status="unknown")
        chal = StatusConfig(fields)
        v = E.check(inputs(state=compute(Log().open().snap().events, chal), challenge=chal))
        self.assertEqual([c.name for c in v.checks], NAMES)
        self.assertIn("phase rules known", failed(v))
        self.assertIn("a limit of this phase is missing", check_named(v, "phase rules known").detail)
        self.assertEqual(sum(1 for c in v.checks if c.name == "phase rules known"), 1)
        self.assertFalse(v.passed)


class TestRiskSettingsRanges(unittest.TestCase):
    """The allowed range of every number in config/risk.json: the ends are allowed, one step beyond is not."""
    RANGES = {"risk_per_trade_pct": (0.01, 5, False), "internal_daily_stop_pct": (0.1, 5, False), "internal_overall_stop_pct": (0.1, 8, False),
              "firm_margin_pct": (0, 5, False), "max_open_ideas": (1, 5, True), "max_consecutive_losses": (1, 10, True),
              "lockout_hours": (1, 168, False), "max_spread": (0.01, 50, False), "slippage_allowance": (0, 20, False),
              "assumed_commission_per_lot": (0, 100, False), "lots_cap": (0.01, 100, False), "snapshot_max_age_minutes": (1, 1440, False),
              "ledger_tolerance_usd": (0, 100, False), "pnl_tolerance_usd": (0, 1000, False)}

    def test_every_number_has_its_range_pinned(self):
        from xauusd.risk.config import SPEC
        self.assertEqual(set(SPEC), set(self.RANGES) | {"require_measured_spread", "daily_boundaries_utc"})
        for name, (lo, hi, integer) in self.RANGES.items():
            step = 1 if integer else 0.001
            ok = SPEC[name]
            self.assertTrue(ok(lo), name)
            self.assertTrue(ok(hi), name)
            self.assertFalse(ok(lo - step), name)
            self.assertFalse(ok(hi + step), name)
            self.assertFalse(ok(True), name)
            self.assertFalse(ok(float("nan")), name)
            if integer:
                self.assertFalse(ok(lo + 0.5), name)

    def test_the_day_boundary_hours(self):
        from xauusd.risk.config import SPEC
        ok = SPEC["daily_boundaries_utc"]
        for good in ([0], [23], [0, 21, 22, 23], list(range(24))):
            self.assertTrue(ok(good), good)
        for bad in ([], [24], [-1], [1, 1], [True], [1.0], "0", None, list(range(24)) + [0]):
            self.assertFalse(ok(bad), bad)


if __name__ == "__main__":
    unittest.main()
