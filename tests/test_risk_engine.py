"""The risk engine (xauusd/risk/engine.py) on the Phase 7 BUY story. Hand worked numbers for the reference case:

    risk at the worst edge of the entry zone   4.7104 points   (worst fill 4055.6304, stop 4050.92)
    loss per lot   (4.7104 + 0.30 slippage) / 0.01 x $1 per tick = $501.04, no commission assumed
    per trade budget 0.5 percent of $5,000 = $25.00  ->  25 / 501.04 = 0.0499 lots  ->  0.04 lots
    loss at the stop at 0.04 lots = 0.04 x 501.04 = 20.0416, shown as $20.05
    the habit sizes: 0.06 lots = 30.0624 -> $30.07 (0.60 percent), 0.08 lots = 40.0832 -> $40.09 (0.80 percent), both over
    rooms on a fresh account: daily internal 2 percent = $100, daily firm 5 percent = $250 less a $50 margin = $200,
    overall internal $250 above 4750, overall firm 5000 - 4600 - 50 = $350"""
import copy
import types
import unittest

from xauusd.config import INSTRUMENT_REQUIRED, CHALLENGE_REQUIRED, StatusConfig, challenge_blockers
from xauusd.risk import engine as E
from xauusd.risk.config import RiskConfig
from tests.risk_helpers import CHAL, DAY, DELETE, INS, NOW, PROPOSAL, RISK, Log, check_named, inputs, pos, with_

NAMES = ["account log intact", "account state allows trading", "phase rules known", "instrument specification usable", "challenge mode unlocked",
         "proposal present and valid", "proposal not expired", "news clear", "spread acceptable", "market open", "account numbers fresh",
         "account numbers agree with the log", "every open position has a stop", "open ideas below the limit", "no loss lockout",
         "daily loss room", "overall loss room", "size fits every limit"]
PER_TRADE = "per trade risk (0.5% = $25.00)"


def run(**kw):
    return E.check(inputs(**kw))


def failed(v):
    return [c.name for c in v.failed]


def risk_cfg(**over):
    fields = {k: dict(f, value=over.get(k, f["value"])) for k, f in RISK._f.items()}
    c = RiskConfig(fields)
    c._check_values()
    return c


def ins_with(**changes):
    fields = {k: dict(v) for k, v in INS.fields.items()}
    for k, (value, status) in changes.items():
        fields[k] = dict(fields[k], value=value, status=status)
    return StatusConfig(fields)


class TestReferenceCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.v = run()

    def test_it_passes_with_the_hand_worked_size(self):
        v = self.v
        self.assertTrue(v.passed, v.failed)
        self.assertEqual(v.status, "RISK CHECK PASSED (PRACTICE, not a challenge approval)")
        self.assertEqual(v.sizing.lots, 0.04)
        self.assertEqual(v.sizing.loss_at_lots, 20.05)
        self.assertAlmostEqual(v.sizing.loss_per_lot, 501.04, places=6)                 # (the risk is 4.71039999.. in binary floats)
        self.assertEqual(v.sizing.decided_by, PER_TRADE)
        self.assertEqual(v.proposal_fingerprint, PROPOSAL["fingerprint"])

    def test_every_check_is_listed_in_a_fixed_order(self):
        self.assertEqual([c.name for c in self.v.checks], NAMES)

    def test_the_limits_and_what_each_allows(self):
        rows = {r["limit"]: r for r in self.v.sizing.rows}
        self.assertEqual(rows[PER_TRADE]["lots_allowed"], 0.04)
        self.assertEqual(rows["internal daily stop (day start 00:00 UTC)"]["max_loss_usd"], 100.0)
        self.assertEqual(rows["internal daily stop (day start 00:00 UTC)"]["lots_allowed"], 0.19)          # 100 / 501.04 = 0.1996
        self.assertEqual(rows["firm daily limit less margin (day start 00:00 UTC)"]["max_loss_usd"], 200.0)
        self.assertEqual(rows["internal overall stop"]["max_loss_usd"], 250.0)
        self.assertEqual(rows["firm overall limit less margin"]["max_loss_usd"], 350.0)
        self.assertEqual(rows["lots cap in config/risk.json"]["lots_allowed"], 0.5)
        self.assertEqual(len(rows), 6)                                      # no maximum lot known, no loss before, so no more limits

    def test_the_account_numbers(self):
        n = self.v.numbers
        self.assertEqual((n["balance"], n["equity"], n["open_risk"], n["worst_now"]), (5000.0, 5000.0, 0.0, 5000.0))
        self.assertEqual((n["risk_per_trade"], n["internal_overall_floor"], n["firm_overall_floor"], n["margin"]), (25.0, 4750.0, 4600.0, 50.0))
        self.assertEqual((n["overall_internal_room"], n["overall_firm_room"]), (250.0, 350.0))
        self.assertEqual([d["boundary"] for d in n["days"]], ["00:00 UTC", "21:00 UTC", "22:00 UTC", "23:00 UTC", "rolling 24 hours"])
        for d in n["days"]:
            self.assertEqual((d["loss_so_far"], d["internal_room"], d["firm_room"]), (0.0, 100.0, 200.0))

    def test_the_usual_sizes_are_shown_and_are_over_the_budget(self):
        self.assertEqual(self.v.usual, [{"lots": 0.06, "loss_usd": 30.07, "pct_of_balance": 0.6, "within_limits": False},
                                        {"lots": 0.08, "loss_usd": 40.09, "pct_of_balance": 0.8, "within_limits": False}])

    def test_notes_say_what_was_assumed(self):
        self.assertEqual(self.v.notes[0], "commission is unknown: $0.00 per lot is ASSUMED")
        self.assertIn("maximum lot is unknown", self.v.notes[1])

    def test_deterministic_and_inputs_untouched(self):
        i = inputs()
        before = (copy.deepcopy(i.proposal), copy.deepcopy(i.tracker))
        a, b = E.check(i), E.check(i)
        self.assertEqual((a.fingerprint, a.checks, a.sizing), (b.fingerprint, b.checks, b.sizing))
        self.assertEqual((i.proposal, i.tracker), before)
        self.assertRegex(a.fingerprint, r"^[0-9a-f]{12}$")

    def test_the_fingerprint_follows_the_outcome_the_settings_and_the_log(self):
        base = self.v.fingerprint
        self.assertNotEqual(run(proposal=with_(PROPOSAL, fingerprint="000000000000")).fingerprint, base)
        self.assertNotEqual(run(cfg=risk_cfg(risk_per_trade_pct=0.4)).fingerprint, base)
        self.assertNotEqual(run(log=Log().open().snap().snap(ts=NOW - 100)).fingerprint, base)
        self.assertNotEqual(run(proposal=None).fingerprint, base)

    def test_a_proposal_that_already_carries_a_size_is_not_the_engines_to_trust(self):
        self.assertEqual(run().sizing.lots, 0.04)                           # lots in the proposal is None, and is ignored either way
        self.assertEqual(run(proposal=with_(PROPOSAL, lots=0.5)).sizing.lots, 0.04)


class TestFailClosed(unittest.TestCase):
    """One change at a time: the named checks fail, everything is still listed, and the verdict is BLOCKED."""

    def blocked(self, expect, v=None, **kw):
        v = v or run(**kw)
        self.assertEqual([c.name for c in v.checks], NAMES)
        self.assertFalse(v.passed)
        self.assertEqual(v.status, "BLOCKED")
        for name in expect:
            self.assertIn(name, failed(v), (name, failed(v)))
        return v

    def test_the_log_cannot_be_read(self):
        v = self.blocked(["account log intact", "account state allows trading", "phase rules known", "challenge mode unlocked",
                          "account numbers fresh", "daily loss room", "size fits every limit"], tracker=None, log_error="line 3 breaks the chain")
        self.assertIn("line 3 breaks the chain", check_named(v, "account log intact").detail)
        self.assertTrue(check_named(v, "account state allows trading").detail.startswith("not checked"))
        self.assertIsNone(v.sizing)

    def test_a_log_error_blocks_even_with_a_state_supplied(self):
        self.blocked(["account log intact"], log_error="x")

    def test_no_account_a_pending_pass_a_breach_and_a_funded_account(self):
        from tests.test_risk_tracker import passing_log, day
        from xauusd.risk import tracker as T
        v = self.blocked(["account state allows trading"], state=T.compute([], CHAL))
        self.assertIn("run `account open` first", check_named(v, "account state allows trading").detail)
        v = self.blocked(["account state allows trading"], state=passing_log().state())
        self.assertIn("Wait for the firm's confirmation", check_named(v, "account state allows trading").detail)
        v = self.blocked(["account state allows trading"], state=Log().open(ts=day(0)).trade(day(1), -420.0).state())
        self.assertIn("BREACHED", check_named(v, "account state allows trading").detail)
        log = passing_log()
        log.add(day(10), "phase_confirmed", to_phase=2, starting_balance=5000.0, firm_confirmation="passed phase 1")
        for n in range(5):
            log.trade(day(11 + n), 50.0)
        log.add(day(20), "phase_confirmed", to_phase="funded", starting_balance=5000.0, firm_confirmation="funded account issued")
        v = self.blocked(["account state allows trading"], state=log.state())
        self.assertIn("funded account", check_named(v, "account state allows trading").detail)

    def test_challenge_mode_is_locked_while_the_firm_items_are_unknown(self):
        log = Log().open(mode="challenge").snap()
        v = self.blocked(["challenge mode unlocked"], log=log)
        detail = check_named(v, "challenge mode unlocked").detail
        self.assertIn("LOCKED", detail)
        self.assertIn("common.reset_time", detail)
        self.assertEqual(v.status, "BLOCKED")
        self.assertEqual(failed(v), ["challenge mode unlocked"])             # everything else about the trade is fine, the lock alone blocks it

    def test_challenge_mode_opens_only_when_every_item_is_known_and_the_balance_matches(self):
        chal = StatusConfig({k: dict(v) for k, v in CHAL.fields.items()})
        for n in CHALLENGE_REQUIRED:
            chal.fields[n] = dict(chal.fields[n], value=chal.fields[n]["value"] if chal.fields[n]["value"] is not None else 5000, status="stated")
        ins = StatusConfig({k: dict(v) for k, v in INS.fields.items()})
        for n in INSTRUMENT_REQUIRED:
            ins.fields[n] = dict(ins.fields[n], value=ins.fields[n]["value"] if ins.fields[n]["value"] is not None else {"max_lot": 100.0}.get(n, 0.0), status="verified")
        self.assertEqual(challenge_blockers(chal), [])
        v = run(log=Log().open(mode="challenge").snap(), challenge=chal, challenge_blockers=[], instrument=ins)
        self.assertTrue(v.passed, [(c.name, c.detail) for c in v.failed])
        self.assertEqual(v.status, "RISK CHECK PASSED (challenge mode)")
        self.assertEqual(check_named(v, "challenge mode unlocked").detail, "every firm item and instrument field needed for a challenge is known")
        v = run(log=Log().open(mode="challenge", balance=6000.0).snap(balance=6000.0), challenge=chal, challenge_blockers=[], instrument=ins)
        self.assertIn("challenge mode unlocked", failed(v))                     # the recorded start differs from the firm's stated 5000
        v = run(log=Log().open(mode="challenge").snap(), challenge=chal, challenge_blockers=[], instrument=INS)
        self.assertIn("challenge mode unlocked", failed(v))                     # the instrument itself is not verified

    def test_the_instrument_must_be_known_and_consistent(self):
        for name, change in (("contract_size", (None, "unknown")), ("tick_size", (0.01, "assumed")), ("min_lot", (0.02, "assumed")),
                             ("lot_step", (None, "unknown")), ("tick_value_per_lot", (2.0, "inferred"))):
            v = self.blocked(["instrument specification usable", "size fits every limit"], instrument=ins_with(**{name: change}))
            self.assertIsNone(v.sizing, name)
        self.assertIn("does not equal the tick value", check_named(run(instrument=ins_with(tick_value_per_lot=(2.0, "inferred"))), "instrument specification usable").detail)

    def test_no_proposal(self):
        v = self.blocked(["proposal present and valid", "proposal not expired", "news clear", "spread acceptable", "size fits every limit"], proposal=None)
        self.assertEqual(failed(v)[:1], ["proposal present and valid"])
        self.assertIsNone(v.sizing)

    def test_a_proposal_that_cannot_be_trusted(self):
        bad = {
            "a missing field": with_(PROPOSAL, risk_worst_points=DELETE),
            "a missing zone": with_(PROPOSAL, entry=DELETE),
            "direction not BUY or SELL": with_(PROPOSAL, direction="HOLD"),
            "a lower case direction": with_(PROPOSAL, direction="buy"),
            "a NaN price": with_(PROPOSAL, **{"entry.zone_low": float("nan")}),
            "an infinite stop": with_(PROPOSAL, stop=float("inf")),
            "a zero stop": with_(PROPOSAL, stop=0),
            "a text price": with_(PROPOSAL, stop="4050.92"),
            "a boolean price": with_(PROPOSAL, stop=True),
            "stop above the zone for a buy": with_(PROPOSAL, stop=4060.0),
            "stop inside the zone": with_(PROPOSAL, stop=4055.0),
            "target below the zone for a buy": with_(PROPOSAL, take_profit=4050.0),
            "an inverted zone": with_(PROPOSAL, **{"entry.zone_low": 4056.0}),
            "a risk smaller than the stop distance": with_(PROPOSAL, risk_worst_points=2.0),
            "a zero risk": with_(PROPOSAL, risk_worst_points=0),
            "a negative risk": with_(PROPOSAL, risk_worst_points=-4.7),
            "dated after now": with_(PROPOSAL, as_of=NOW + 61),
            "a non proposal": {"decision": "BUY"},
            "an empty proposal": {},
            "a list": [],
        }
        for name, p in bad.items():
            v = run(proposal=p)
            self.assertIn("proposal present and valid", failed(v), name)
            self.assertFalse(v.passed, name)
            self.assertIsNone(v.sizing, name)
            self.assertEqual([c.name for c in v.checks], NAMES, name)

    def test_a_sell_proposal_is_checked_on_the_mirror_sides(self):
        from tests.test_signal_engine import SBY, SEND, run as run_signal
        sell = run_signal(SBY, SEND).proposal
        self.assertEqual(sell["direction"], "SELL")
        v = E.check(inputs(proposal=sell, now=SEND))
        self.assertTrue(v.passed, [(c.name, c.detail) for c in v.failed])
        self.assertEqual(v.sizing.lots, 0.04)                                  # the exact mirror, so the same size
        self.assertIn("proposal present and valid", failed(E.check(inputs(proposal=with_(sell, stop=3940.0), now=SEND))))     # stop below the zone for a sell
        self.assertIn("proposal present and valid", failed(E.check(inputs(proposal=with_(sell, take_profit=3960.0), now=SEND))))

    def test_expiry_to_the_second(self):
        exp = PROPOSAL["expiry"]["ts"]
        self.assertEqual(exp, NOW + 300)
        self.assertTrue(run(now=exp).passed)                                                       # at the expiry time itself it is still valid
        v = run(now=exp + 1)
        self.assertEqual(failed(v), ["proposal not expired"])
        self.assertIn("expired at", check_named(v, "proposal not expired").detail)
        self.assertIn("proposal not expired", failed(run(proposal=with_(PROPOSAL, expiry=DELETE))))
        self.assertIn("proposal not expired", failed(run(proposal=with_(PROPOSAL, **{"expiry.ts": float("nan")}))))
        self.assertIn("proposal not expired", failed(run(proposal=with_(PROPOSAL, **{"expiry.ts": "later"}))))

    def test_news_must_be_clear(self):
        for status in ("UNKNOWN", "BLOCKED", "clear", None, ""):
            v = run(proposal=with_(PROPOSAL, **{"news.status": status}))
            self.assertIn("news clear", failed(v), status)
        self.assertIn("news clear", failed(run(proposal=with_(PROPOSAL, news=DELETE))))
        self.assertNotIn("news clear", failed(run()))

    def test_spread_rules(self):
        cases = [(1.2, True), (1.21, False), (0.0, False), (-0.5, False), (float("nan"), False), (float("inf"), False), ("0.4", False), (None, False)]
        for used, ok in cases:
            v = run(proposal=with_(PROPOSAL, **{"spread.used": used}))
            self.assertEqual("spread acceptable" not in failed(v), ok, used)
        v = run(proposal=with_(PROPOSAL, **{"spread.measured": False}))
        self.assertIn("spread acceptable", failed(v))
        self.assertIn("was not measured", check_named(v, "spread acceptable").detail)
        self.assertIn("spread acceptable", failed(run(proposal=with_(PROPOSAL, spread=DELETE))))
        loose = risk_cfg(require_measured_spread=False)
        v = run(cfg=loose, proposal=with_(PROPOSAL, **{"spread.measured": False}))
        self.assertNotIn("spread acceptable", failed(v))
        self.assertIn("ASSUMED", check_named(v, "spread acceptable").detail)
        self.assertIn("spread acceptable", failed(run(cfg=risk_cfg(max_spread=0.3))))             # the engine's own limit, independent of the proposal's

    def test_market_closed(self):
        closed = types.SimpleNamespace(is_open=lambda ts: False)
        self.blocked(["market open"], clock=closed)

    def test_account_numbers_must_be_fresh(self):
        for age, ok in ((0, True), (1800, True), (1801, False), (7200, False), (-1, False), (-600, False)):
            v = run(log=Log().open().snap(ts=NOW - age))
            self.assertEqual("account numbers fresh" not in failed(v), ok, age)
        v = run(log=Log().open().snap(ts=NOW - 1801))
        self.assertIn("over the 30 minute limit", check_named(v, "account numbers fresh").detail)
        self.assertIn("size fits every limit", failed(v))                                          # stale numbers: nothing is sized from them
        self.assertIsNone(v.sizing)
        self.assertEqual(check_named(v, "daily loss room").detail[:11], "not checked")

    def test_no_numbers_entered_yet(self):
        v = self.blocked(["account numbers fresh", "size fits every limit"], log=Log().open())
        self.assertIn("run `account snapshot`", check_named(v, "account numbers fresh").detail)

    def test_the_balance_must_agree_with_the_log(self):
        self.assertNotIn("account numbers agree with the log", failed(run(log=Log().open().snap(balance=5001.0))))        # tolerance $1.00
        self.assertNotIn("account numbers agree with the log", failed(run(log=Log().open().snap(balance=4999.0))))
        v = run(log=Log().open().snap(balance=5001.01))
        self.assertIn("account numbers agree with the log", failed(v))
        self.assertIn("record the missing trade or the fee as an adjustment", check_named(v, "account numbers agree with the log").detail)
        self.assertIn("account numbers agree with the log", failed(run(log=Log().open().snap(balance=4998.99))))
        log = Log().open(ts=NOW - 2 * DAY).trade(NOW - DAY, -30.0)                                  # a recorded loss the snapshot does not reflect
        self.assertIn("account numbers agree with the log", failed(run(log=log.snap(balance=5000.0))))
        self.assertNotIn("account numbers agree with the log", failed(run(log=Log().open(ts=NOW - 2 * DAY).trade(NOW - DAY, -30.0).snap(balance=4970.0))))
        self.assertNotIn("account numbers agree with the log", failed(run(log=Log().open().adjust(NOW - 1000, -2.5).snap(balance=4997.5))))

    def test_a_result_after_the_snapshot_needs_a_new_snapshot(self):
        log = Log().open(ts=NOW - 2 * DAY).snap(ts=NOW - 600).trade(NOW - 300, -10.0)
        v = run(log=log)
        self.assertIn("account numbers agree with the log", failed(v))
        self.assertIn("enter a new snapshot", check_named(v, "account numbers agree with the log").detail)
        self.assertNotIn("account numbers agree with the log", failed(run(log=log.snap(ts=NOW - 100, balance=4990.0))))

    def test_a_position_without_a_stop_blocks_and_makes_the_room_unknown(self):
        v = run(log=Log().open().snap(positions=[pos(stop=None)]))
        self.assertIn("every open position has a stop", failed(v))
        self.assertIn("no stop on position(s) 1", check_named(v, "every open position has a stop").detail)
        self.assertIn("not checked", check_named(v, "daily loss room").detail)
        self.assertIsNone(v.sizing)
        self.assertEqual(v.numbers["positions_without_stop"], ["1"])

    def test_one_idea_at_a_time(self):
        one = run(log=Log().open().snap(positions=[pos()]))
        self.assertEqual(failed(one), ["open ideas below the limit"])
        self.assertIn("1 idea(s) already open (limit 1)", check_named(one, "open ideas below the limit").detail)
        stacked = run(log=Log().open().snap(positions=[pos(pid="1"), pos(pid="2", lots=0.02)]))                 # two tickets, one idea
        self.assertIn("1 idea(s) already open", check_named(stacked, "open ideas below the limit").detail)
        unlabeled = run(log=Log().open().snap(positions=[pos(pid="1", idea=None), pos(pid="2", idea=None)]))
        self.assertIn("2 idea(s) already open", check_named(unlabeled, "open ideas below the limit").detail)
        self.assertNotIn("open ideas below the limit", failed(run(cfg=risk_cfg(max_open_ideas=2), log=Log().open().snap(positions=[pos()]))))

    def test_open_risk_is_counted_as_if_every_stop_is_hit(self):
        # buy 0.03 lots from 4055 with the stop at 4050: 0.03 x 100 x (5.00 + 0.30) = $15.90; a sell 0.02 lots from 4000 stop 4004: 0.02 x 100 x 4.30 = $8.60
        v = run(log=Log().open().snap(positions=[pos(), pos(pid="2", idea="B", side="sell", lots=0.02, entry=4000.0, stop=4004.0)]))
        self.assertEqual(v.numbers["open_risk"], 24.5)
        self.assertEqual(v.numbers["worst_now"], 4975.5)                                          # balance 5000 - 24.50, below the entered equity
        self.assertEqual(v.numbers["days"][0]["loss_so_far"], 24.5)
        self.assertEqual(v.numbers["overall_internal_room"], 225.5)

    def test_the_entered_equity_counts_when_it_is_lower_than_balance_minus_open_risk(self):
        v = run(log=Log().open().snap(balance=5000.0, equity=4950.0))                             # a floating loss with no position listed
        self.assertEqual(v.numbers["worst_now"], 4950.0)
        self.assertEqual(v.numbers["days"][0]["internal_room"], 50.0)
        row = {r["limit"]: r for r in v.sizing.rows}["internal daily stop (day start 00:00 UTC)"]
        self.assertEqual((row["max_loss_usd"], row["lots_allowed"]), (50.0, 0.09))                 # 50 / 501.04 = 0.0998
        self.assertEqual(v.sizing.lots, 0.04)                                                      # the per trade risk is still the tightest

    def test_a_stop_beyond_the_entry_adds_only_the_slippage_allowance(self):
        v = run(log=Log().open().snap(positions=[pos(entry=4055.0, stop=4060.0)]))                 # a buy whose stop is above the entry: profit locked
        self.assertEqual(v.numbers["open_risk"], 0.9)                                              # 0.03 lots x 100 x 0.30 slippage allowance

    def test_the_loss_lockout(self):
        def losses(*ages_h, lots=0.03, pnl=-15.0):
            log = Log().open(ts=NOW - 5 * DAY)
            for k, h in enumerate(ages_h):
                log.trade(NOW - int(h * 3600), pnl, lots=lots, tid="L%d" % k)
            return log
        three = losses(3, 2, 1)
        total = sum(t.pnl for t in three.state().trades)
        v = run(log=three.snap(balance=5000.0 + total))
        self.assertIn("no loss lockout", failed(v))
        self.assertIn("3 losing ideas in a row: no new trade until", check_named(v, "no loss lockout").detail)
        two = losses(2, 1)
        self.assertNotIn("no loss lockout", failed(run(log=two.snap(balance=4970.0))))
        # the lockout ends 24 hours after the last losing idea closed, to the second
        last = NOW - 86400
        log = Log().open(ts=NOW - 5 * DAY).trade(last - 7200, -15.0, tid="a").trade(last - 3600, -15.0, tid="b").trade(last, -15.0, tid="c")
        self.assertNotIn("no loss lockout", failed(run(log=log.snap(balance=4955.0))))
        log = Log().open(ts=NOW - 5 * DAY).trade(last - 7200 + 1, -15.0, tid="a").trade(last - 3600 + 1, -15.0, tid="b").trade(last + 1, -15.0, tid="c")
        self.assertIn("no loss lockout", failed(run(log=log.snap(balance=4955.0))))
        # a win in the middle resets the count
        log = Log().open(ts=NOW - 5 * DAY)
        for k, (h, pnl) in enumerate(((4, -15.0), (3, 10.0), (2, -15.0), (1, -15.0))):
            log.trade(NOW - h * 3600, pnl, tid="m%d" % k)
        self.assertNotIn("no loss lockout", failed(run(log=log.snap(balance=4965.0))))
        # three tickets of one idea are one loss
        log = Log().open(ts=NOW - 5 * DAY)
        for k, h in enumerate((3, 2, 1)):
            log.trade(NOW - h * 3600, -5.0, idea="A", tid="s%d" % k)
        self.assertNotIn("no loss lockout", failed(run(log=log.snap(balance=4985.0))))
        self.assertEqual(run(log=log.snap(balance=4985.0, ts=NOW - 200)).numbers["loss_streak"], 1)
        # a break even idea is not a loss, but it also does not break a streak of two into three
        self.assertNotIn("no loss lockout", failed(run(cfg=risk_cfg(max_consecutive_losses=4), log=losses(3, 2, 1).snap(balance=4955.0))))

    def test_the_daily_loss_room_is_measured_from_every_possible_day_start(self):
        yesterday_2130 = NOW - 13 * 3600 - 11 * 60                                                 # Nov 30 21:30 UTC, after the 21:00 boundary
        log = Log().open(ts=NOW - 5 * DAY).trade(yesterday_2130, -100.0, tid="y").snap(balance=4900.0)
        v = run(log=log)
        days = {d["boundary"]: d for d in v.numbers["days"]}
        self.assertEqual(days["00:00 UTC"]["loss_so_far"], 0.0)                                    # since midnight nothing was lost
        self.assertEqual(days["21:00 UTC"]["loss_so_far"], 100.0)                                  # but a day that started at 21:00 UTC holds it
        self.assertEqual(days["22:00 UTC"]["loss_so_far"], 0.0)
        self.assertEqual(days["rolling 24 hours"]["loss_so_far"], 100.0)
        self.assertEqual(v.numbers["daily_internal_worst"]["boundary"], "21:00 UTC")               # the worst case counts
        self.assertIn("daily loss room", failed(v))
        self.assertIn("no room left today", check_named(v, "daily loss room").detail)

    def test_loss_today_to_the_dollar(self):
        for lost, ok in ((99.0, True), (99.99, True), (100.0, False), (150.0, False)):
            log = Log().open(ts=NOW - 5 * DAY).trade(NOW - 2 * 3600, -lost, tid="d").snap(balance=5000.0 - lost)
            v = run(log=log)
            self.assertEqual("daily loss room" not in failed(v), ok, lost)
            self.assertFalse(v.passed, lost)                                                       # even with room left, the room is too small for the minimum lot
        v = run(log=Log().open(ts=NOW - 5 * DAY).trade(NOW - 2 * 3600, -99.0, tid="d").snap(balance=4901.0))
        self.assertEqual(v.sizing.decided_by, "internal daily stop (day start 00:00 UTC)")
        self.assertIn("would lose $10.03", v.sizing.reason)                                         # the smallest lot, 0.02 x 501.04 = 10.0208 up to the cent, against $1.00 left
        self.assertFalse(v.sizing.ok)

    def test_a_smaller_loss_today_shrinks_the_size_to_what_the_room_allows(self):
        log = Log().open(ts=NOW - 5 * DAY).trade(NOW - 2 * 3600, -85.0, tid="d").snap(balance=4915.0)    # $15 left: 15 / 501.04 = 0.0299 -> 0.02
        v = run(log=log)
        self.assertTrue(v.passed, [(c.name, c.detail) for c in v.failed])
        self.assertEqual((v.sizing.lots, v.sizing.decided_by), (0.02, "internal daily stop (day start 00:00 UTC)"))
        self.assertEqual(v.sizing.loss_at_lots, 10.03)                      # 0.02 x 501.04 = 10.0208, rounded UP to the cent

    def test_the_firms_daily_limit_less_the_margin_can_be_the_binding_one(self):
        cfg = risk_cfg(internal_daily_stop_pct=5.0, internal_overall_stop_pct=5.0)                 # loosen the internal stop so the firm's limit shows
        log = Log().open(ts=NOW - 5 * DAY).trade(NOW - 2 * 3600, -190.0, tid="d").snap(balance=4810.0)
        v = run(cfg=cfg, log=log)
        self.assertEqual(v.numbers["daily_firm_worst"]["firm_room"], 10.0)                         # 250 - 50 margin - 190
        self.assertEqual(v.sizing.decided_by, "firm daily limit less margin (day start 00:00 UTC)")
        self.assertFalse(v.sizing.ok)

    def test_the_overall_room(self):
        for bal, ok in ((4750.0, False), (4750.01, True), (4700.0, False)):
            log = Log().open(ts=NOW - 5 * DAY).trade(NOW - 4 * DAY, bal - 5000.0, tid="o").snap(balance=bal)
            self.assertEqual("overall loss room" not in failed(run(log=log)), ok, bal)
        v = run(log=Log().open(ts=NOW - 5 * DAY).trade(NOW - 4 * DAY, -230.0, tid="o").snap(balance=4770.0))     # $20 above the internal floor
        self.assertEqual((v.sizing.lots, v.sizing.decided_by), (0.03, "internal overall stop"))                  # 20 / 501.04 = 0.0399 -> 0.03
        v = run(log=Log().open(ts=NOW - 5 * DAY).trade(NOW - 4 * DAY, -240.0, tid="o").snap(balance=4760.0))
        self.assertFalse(v.sizing.ok)                                                              # $10 left: even 0.02 lots would lose $10.02
        self.assertEqual(v.sizing.decided_by, "internal overall stop")

    def test_no_size_increase_after_a_loss(self):
        log = Log().open(ts=NOW - 5 * DAY).trade(NOW - 4 * 3600, -10.0, lots=0.03, tid="l").snap(balance=4990.0)
        v = run(log=log)
        self.assertEqual((v.sizing.lots, v.sizing.decided_by), (0.03, "no size increase after a loss (last idea 0.03 lots)"))     # 0.04 would fit the budget
        log = Log().open(ts=NOW - 5 * DAY).trade(NOW - 4 * 3600, -10.0, lots=0.01, tid="l").snap(balance=4990.0)
        v = run(log=log)
        self.assertFalse(v.sizing.ok)                                                              # the last loser was below the minimum lot: nothing is allowed
        self.assertIn("no size increase after a loss", v.sizing.decided_by)
        log = Log().open(ts=NOW - 5 * DAY).trade(NOW - 4 * 3600, -10.0, lots=0.03, tid="l").trade(NOW - 2 * 3600, 20.0, lots=0.02, tid="w").snap(balance=5010.0)
        self.assertEqual(run(log=log).sizing.lots, 0.04)                                          # the last idea won, so the cap is lifted
        log = Log().open(ts=NOW - 5 * DAY).trade(NOW - 4 * 3600, -5.0, lots=0.03, idea="A", tid="a1").trade(NOW - 3 * 3600, -5.0, lots=0.02, idea="A", tid="a2").snap(balance=4990.0)
        self.assertEqual(run(log=log).sizing.lots, 0.04)                                          # one idea of 0.05 lots lost: 0.04 is not an increase

    def test_a_stop_too_wide_for_the_budget_is_rejected_not_rounded_up(self):
        wide = with_(PROPOSAL, stop=4041.13, risk_worst_points=14.3)
        v = run(proposal=wide)
        self.assertFalse(v.passed)
        self.assertEqual(failed(v), ["size fits every limit"])
        self.assertFalse(v.sizing.ok)
        self.assertEqual(v.sizing.lots, 0.0)
        self.assertIn("would lose $29.20", v.sizing.reason)                                       # 0.02 x (14.3 + 0.3) / 0.01
        self.assertIn("Not rounded up, not taken", v.sizing.reason)
        edge = with_(PROPOSAL, stop=4043.23, risk_worst_points=12.2)                              # 0.02 lots lose exactly $25.00: allowed
        self.assertEqual(run(proposal=edge).sizing.lots, 0.02)
        self.assertFalse(run(proposal=with_(PROPOSAL, stop=4043.229, risk_worst_points=12.2001)).passed)

    def test_commission_and_the_terminals_maximum_lot_when_they_are_known(self):
        v = run(instrument=ins_with(commission_per_lot_round_turn=(7.0, "stated")))
        self.assertAlmostEqual(v.sizing.loss_per_lot, 508.04, places=6)
        self.assertEqual((v.sizing.lots, v.sizing.loss_at_lots), (0.04, 20.33))                   # 0.04 x 508.04 = 20.3216
        self.assertFalse(any("commission is unknown" in n for n in v.notes))
        v = run(instrument=ins_with(max_lot=(0.03, "stated")))
        self.assertEqual((v.sizing.lots, v.sizing.decided_by), (0.03, "terminal maximum lot"))
        v = run(instrument=ins_with(max_lot=(0.03, "inferred")))                                   # an inferred maximum is not used, and the note says so
        self.assertEqual(v.sizing.lots, 0.04)

    def test_the_lots_cap_in_the_settings(self):
        v = run(cfg=risk_cfg(lots_cap=0.03))
        self.assertEqual((v.sizing.lots, v.sizing.decided_by), (0.03, "lots cap in config/risk.json"))
        self.assertFalse(run(cfg=risk_cfg(lots_cap=0.01)).passed)

    def test_passed_means_every_check_passed_and_a_size_exists(self):
        runs = [run(), run(proposal=None), run(now=NOW + 301), run(log=Log().open().snap(positions=[pos()])), run(proposal=with_(PROPOSAL, stop=4041.13, risk_worst_points=14.3))]
        for v in runs:
            self.assertEqual(v.passed, all(c.ok for c in v.checks) and v.sizing is not None and v.sizing.ok)
            self.assertEqual(v.status == "BLOCKED", not v.passed)


class TestProperty(unittest.TestCase):
    """A deterministic sweep: whenever the engine passes, the size really fits every limit it printed."""

    def test_a_passing_size_never_exceeds_any_limit_and_a_blocked_trade_has_no_size(self):
        seed = 12345
        checked = passed = 0
        for k in range(300):
            seed = (1103515245 * seed + 12345) % (2 ** 31)
            lost = (seed % 130)                                                                    # lost today, whole dollars 0 to 129
            seed = (1103515245 * seed + 12345) % (2 ** 31)
            risk = 3.0 + (seed % 1500) / 100.0                                                     # 3.00 to 17.99 points
            wide = with_(PROPOSAL, stop=round(4055.43 - risk, 2), risk_worst_points=risk)
            log = Log().open(ts=NOW - 5 * DAY)
            if lost:
                log.trade(NOW - 3600, -float(lost), tid="p%d" % k)
            v = run(proposal=wide, log=log.snap(balance=5000.0 - lost))
            checked += 1
            if v.passed:
                passed += 1
                self.assertTrue(v.sizing.ok)
                for r in v.sizing.rows:
                    if r["max_loss_usd"] is not None:
                        self.assertLessEqual(v.sizing.loss_at_lots, r["max_loss_usd"] + 1e-9, (lost, risk, r))
                    if r["max_lots"] is not None:
                        self.assertLessEqual(v.sizing.lots, r["max_lots"] + 1e-9)
                self.assertGreaterEqual(v.sizing.lots, 0.02)
                self.assertLessEqual(v.sizing.loss_at_lots, 25.0 + 1e-9)                           # never above the per trade budget
                self.assertLessEqual(lost + v.sizing.loss_at_lots, 100.0 + 1e-9)                   # and the day never ends below the internal stop
            else:
                self.assertTrue(v.sizing is None or not v.sizing.ok)
        self.assertGreater(passed, 50)
        self.assertLess(passed, checked)


if __name__ == "__main__":
    unittest.main()
