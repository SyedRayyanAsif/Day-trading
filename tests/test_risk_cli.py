"""The Phase 8 commands end to end, in a temporary state folder, on the Phase 7 BUY story with the clock fixed at its end."""
import argparse
import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from xauusd import cli, risk_cli, signals_cli
from xauusd.data import twelvedata
from xauusd.data.store import CandleStore
from tests.risk_helpers import BY, DAY, NOW, reference_config_dir
from tests.test_signal_engine import CLEAR

ISO = "2026-12-01T10:41:00Z"


class CliCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.state = os.path.join(self.dir, "state")
        self.db = os.path.join(self.dir, "m.sqlite")
        store = CandleStore(self.db)
        for tf, cs in BY.items():
            store.upsert("XAUUSD", twelvedata.SOURCE, tf, cs)
        store.close()
        self.clock = NOW - 2 * DAY
        self.cfg_dir = reference_config_dir(os.path.join(self.dir, "config"))      # pinned settings, not the shipped ones

    def run_cli(self, *args, now=None, clear=True):
        out, err = io.StringIO(), io.StringIO()
        t = [self.clock if now is None else now]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch("time.time", lambda: t[0]))
            stack.enter_context(mock.patch.object(risk_cli, "CFG", self.cfg_dir))
            stack.enter_context(mock.patch.object(signals_cli, "CFG", self.cfg_dir))
            if clear:
                stack.enter_context(mock.patch.object(signals_cli.blackout, "check", return_value=CLEAR))
            try:
                code = cli.main(["--db", self.db] + list(args))
            except SystemExit as exc:                                   # argparse errors
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def acct(self, *args, **kw):
        return self.run_cli("account", *args, "--state", self.state, **kw)

    def open_and_snapshot(self, balance="5000", equity=None, at=None, extra=()):
        self.assertEqual(self.acct("open", "--mode", "practice", "--balance", balance, now=NOW - 2 * DAY)[0], 0)
        code, out, err = self.acct("snapshot", "--balance", balance, "--equity", equity or balance, *extra, now=at or NOW - 300)
        self.assertEqual(code, 0, out + err)

    def check(self, *args, **kw):
        return self.run_cli("risk-check", "--state", self.state, *args, now=kw.pop("now", NOW), **kw)


class TestAccountCommands(CliCase):
    def test_open_snapshot_show_verify(self):
        self.open_and_snapshot()
        code, out, _ = self.acct("show", now=NOW)
        self.assertEqual(code, 0)
        for needle in ("State: PHASE_1 (practice mode, phase 1)", "Target 5400.00 (8%)", "Firm overall limit (static) 4600.00", "Trading days 0 of 5",
                       "5 min ago, fresh", "open risk if every stop is hit $0.00", "from 21:00 UTC"):
            self.assertIn(needle, out)
        code, out, _ = self.acct("verify", now=NOW)
        self.assertEqual(code, 0)
        self.assertIn("Log intact: 2 entries", out)
        self.assertTrue(os.path.exists(os.path.join(self.state, "account.jsonl")))

    def test_show_before_anything_is_recorded(self):
        code, out, _ = self.acct("show", now=NOW)
        self.assertEqual(code, 0)
        self.assertIn("No account is recorded yet", out)

    def test_a_second_account_while_one_is_active_is_refused(self):
        self.open_and_snapshot()
        code, _, err = self.acct("open", "--mode", "practice", "--balance", "5000", now=NOW)
        self.assertEqual(code, 2)
        self.assertIn("not recorded", err)
        self.assertIn("still active", err)

    def test_bad_numbers_are_refused_and_nothing_is_written(self):
        for args in (("open", "--mode", "practice", "--balance", "0"), ("open", "--mode", "practice", "--balance", "nan"), ("open", "--mode", "live", "--balance", "5000")):
            code, out, err = self.acct(*args, now=NOW)
            self.assertNotEqual(code, 0, args)
        self.assertFalse(os.path.exists(os.path.join(self.state, "account.jsonl")))

    def test_a_snapshot_with_positions(self):
        self.open_and_snapshot()
        pos = "id=1,idea=A,side=buy,lots=0.03,entry=4055.1,stop=4050.9,tp=4073.8"
        code, out, err = self.acct("snapshot", "--balance", "5000", "--equity", "4994", "--position", pos, now=NOW - 60)
        self.assertEqual(code, 0, err)
        self.assertIn("1 open position(s)", out)
        code, out, _ = self.acct("show", now=NOW)
        self.assertIn("open: 1 buy 0.03 lots at 4055.10, stop 4050.90, take profit 4073.80, idea A", out)
        # 0.03 x 100 x (4.20 + 0.30) = $13.50 at risk
        self.assertIn("open risk if every stop is hit $13.50", out)

    def test_position_text_is_parsed_strictly(self):
        ok = risk_cli.parse_position("id=7,side=sell,lots=0.02,entry=4000,stop=4004")
        self.assertEqual(ok, {"id": "7", "idea": None, "side": "sell", "lots": 0.02, "entry": 4000.0, "stop": 4004.0, "take_profit": None})
        for bad in ("id=1,side=buy,lots=0.03", "id=1,side=buy,lots=x,entry=1", "id=1,side=buy,lots=1,entry=1,color=red", "id=1,id=2,side=buy,lots=1,entry=1", "nonsense", ""):
            with self.assertRaises(Exception, msg=bad):
                risk_cli.parse_position(bad)

    def test_closing_a_trade_checks_the_profit_against_the_prices(self):
        self.open_and_snapshot()
        close = ["close", "--id", "1", "--idea", "A", "--side", "buy", "--lots", "0.03", "--entry", "4055.1", "--exit", "4050.9",
                 "--opened", "2026-12-01T10:02:00Z", "--closed", "2026-12-01T10:20:00Z"]
        code, _, err = self.acct(*close, "--pnl", "12.6", now=NOW)                         # the sign typed wrong
        self.assertEqual(code, 2)
        self.assertIn("does not fit the prices", err)
        code, out, _ = self.acct(*close, "--pnl", "-12.6", now=NOW)
        self.assertEqual(code, 0)
        self.assertIn("enter a fresh `account snapshot`", out)
        code, out, _ = self.acct("show", now=NOW)
        self.assertIn("Closed trades recorded in this phase: 1", out)
        self.assertIn("recorded balance 4987.40 (-12.60, -0.25%)", out)
        self.assertIn("A result or adjustment was recorded after that snapshot", out)

    def test_a_tampered_log_is_reported_and_refused(self):
        self.open_and_snapshot()
        path = os.path.join(self.state, "account.jsonl")
        with open(path) as fh:
            text = fh.read().replace('"equity":5000.0', '"equity":9000.0')
        with open(path, "w") as fh:
            fh.write(text)
        code, out, _ = self.acct("verify", now=NOW)
        self.assertEqual(code, 1)
        self.assertIn("LOG BROKEN", out)
        code, _, err = self.acct("show", now=NOW)
        self.assertEqual(code, 2)
        self.assertIn("cannot be used", err)
        code, _, err = self.acct("adjust", "--amount", "5", "--note", "x", now=NOW)
        self.assertEqual(code, 2)


class TestChallengeCommands(CliCase):
    def test_status_and_the_lock(self):
        self.open_and_snapshot()
        code, out, _ = self.run_cli("challenge", "status", "--state", self.state, now=NOW)
        self.assertEqual(code, 0)
        self.assertIn("State: PHASE_1", out)
        self.assertIn("Challenge mode: LOCKED, 9 firm item(s) unknown", out)

    def test_a_pass_waits_for_the_firm_and_the_next_phase_needs_its_confirmation(self):
        self.assertEqual(self.acct("open", "--mode", "practice", "--balance", "5000", now=NOW - 20 * DAY)[0], 0)
        for n in range(5):                                                                  # +80 on each of five days: 5 x 80 = 400 = 8 percent
            day = "2026-11-%02dT" % (20 + n)
            code, out, err = self.acct("close", "--id", "t%d" % n, "--side", "buy", "--lots", "0.04", "--entry", "4000", "--exit", "4020",
                                       "--pnl", "80", "--opened", day + "09:00:00Z", "--closed", day + "09:30:00Z", now=NOW - 10 * DAY + n)
            self.assertEqual(code, 0, err)
        code, out, _ = self.run_cli("challenge", "status", "--state", self.state, now=NOW)
        self.assertIn("State: PHASE_1_PASSED_PENDING_CONFIRMATION", out)
        self.assertIn("PASSED on the numbers you recorded", out)
        code, out, err = self.acct("snapshot", "--balance", "5400", "--equity", "5400", now=NOW - 60)
        self.assertEqual(code, 0, err)
        code, out, _ = self.check("--spread", "0.40", clear=True)
        self.assertEqual(code, 1)
        self.assertIn("account state allows trading", out)
        self.assertIn("Wait for the firm's confirmation", out)
        code, _, err = self.run_cli("challenge", "confirm", "--to", "funded", "--balance", "5000", "--confirmation", "Funded", "--state", self.state, now=NOW)
        self.assertEqual(code, 2)                                                           # not from phase 1
        code, out, err = self.run_cli("challenge", "confirm", "--to", "2", "--balance", "5000", "--confirmation", "Phase 1 passed, phase 2 account issued",
                                      "--state", self.state, now=NOW)
        self.assertEqual(code, 0, err)
        self.assertIn("phase 2 confirmed by the firm, starting balance 5000.00", out)
        code, out, _ = self.run_cli("challenge", "status", "--state", self.state, now=NOW)
        self.assertIn("State: PHASE_2 (practice mode, phase 2)", out)
        self.assertIn("Target 5250.00 (5%)", out)
        self.assertIn("This phase started on the firm's confirmation: Phase 1 passed", out)

    def test_confirming_before_a_pass_is_refused(self):
        self.open_and_snapshot()
        code, _, err = self.run_cli("challenge", "confirm", "--to", "2", "--balance", "5000", "--confirmation", "Phase 1 passed", "--state", self.state, now=NOW)
        self.assertEqual(code, 2)
        self.assertIn("a phase can only be confirmed after it is passed", err)


class TestSizeCommand(CliCase):
    def test_the_table_by_hand(self):
        code, out, _ = self.run_cli("size", "--stop", "8")
        self.assertEqual(code, 0)
        self.assertIn("Per trade risk 0.5% of 5000 = $25.00.  Largest size within it: 0.03 lots (loses $24.90)", out)
        self.assertIn("0.06   $49.80", out)                                                  # 0.06 x (8 + 0.3) / 0.01
        self.assertIn("0.08   $66.40", out)
        self.assertIn("0.03 lots: 8.03 points", out)                                          # 25 / (0.03 x 100) - 0.30
        self.assertIn("0.08 lots: 2.83 points", out)

    def test_a_stop_too_wide_for_the_minimum_lot(self):
        code, out, _ = self.run_cli("size", "--stop", "14.3")
        self.assertIn("NONE", out)
        self.assertIn("would lose $29.20", out)

    def test_a_balance_scales_the_budget(self):
        code, out, _ = self.run_cli("size", "--stop", "8", "--balance", "10000")
        self.assertIn("= $50.00", out)
        self.assertIn("0.06 lots (loses $49.80)", out)


class TestRiskCheckCommand(CliCase):
    def test_a_full_pass(self):
        self.open_and_snapshot()
        code, out, err = self.check("--spread", "0.40")
        self.assertEqual(code, 0, out + err)
        for needle in ("DECISION: BUY", "PROPOSAL BUY", "RESULT: RISK CHECK PASSED (PRACTICE, not a challenge approval)", "MAXIMUM SIZE: 0.04 lots in total",
                       "loses $20.05 at the stop", "set by the per trade risk (0.5% = $25.00)", "0.06 lots would lose $30.07 at the stop (0.60% of the starting balance): OVER the limits",
                       "0.08 lots would lose $40.09", "This is a risk check, not an approval"):
            self.assertIn(needle, out)

    def test_json(self):
        self.open_and_snapshot()
        code, out, _ = self.check("--spread", "0.40", "--json")
        self.assertEqual(code, 0)
        j = json.loads(out)
        self.assertEqual(j["signal"]["decision"], "BUY")
        self.assertTrue(j["risk"]["passed"])
        self.assertEqual(j["risk"]["sizing"]["lots"], 0.04)
        self.assertEqual(j["risk"]["sizing"]["loss_at_stop_usd"], 20.05)
        self.assertEqual(j["risk"]["sizing"]["decided_by"], "per trade risk (0.5% = $25.00)")
        self.assertEqual(len(j["risk"]["checks"]), 18)
        self.assertEqual(j["risk"]["proposal_fingerprint"], j["signal"]["proposal"]["fingerprint"])

    def test_without_a_measured_spread_it_is_blocked(self):
        self.open_and_snapshot()
        code, out, _ = self.check()
        self.assertEqual(code, 1)                                                           # the signal itself says NO TRADE at the assumed 0.55, so there is no proposal
        self.assertIn("RESULT: BLOCKED", out)

    def test_without_an_account_it_is_blocked(self):
        code, out, _ = self.check("--spread", "0.40")
        self.assertEqual(code, 1)
        self.assertIn("no account is recorded: run `account open` first", out)
        self.assertIn("RESULT: BLOCKED", out)

    def test_stale_numbers_block(self):
        self.open_and_snapshot(at=NOW - 3600)
        code, out, _ = self.check("--spread", "0.40")
        self.assertEqual(code, 1)
        self.assertIn("over the 30 minute limit", out)

    def test_a_broken_log_blocks_instead_of_crashing(self):
        self.open_and_snapshot()
        path = os.path.join(self.state, "account.jsonl")
        with open(path) as fh:
            text = fh.read()
        with open(path, "w") as fh:
            fh.write(text.replace("5000.0", "7000.0", 1))
        code, out, err = self.check("--spread", "0.40")
        self.assertEqual(code, 1)
        self.assertIn("the log cannot be trusted", out)
        self.assertIn("RESULT: BLOCKED", out)

    def test_an_open_position_blocks_a_second_idea(self):
        self.open_and_snapshot(extra=["--position", "id=1,idea=A,side=buy,lots=0.03,entry=4050,stop=4045"])
        code, out, _ = self.check("--spread", "0.40")
        self.assertEqual(code, 1)
        self.assertIn("1 idea(s) already open (limit 1)", out)

    def test_there_is_no_option_that_skips_or_loosens_a_check(self):
        p = argparse.ArgumentParser()
        sub = p.add_subparsers()
        risk_cli.register(sub)
        opts = {o for a in sub.choices["risk-check"]._actions for o in a.option_strings}
        self.assertEqual(opts, {"-h", "--help", "--symbol", "--source", "--spread", "--json", "--state"},
                         "a new option on risk-check needs a deliberate decision: it must not skip or loosen a check")
        for name in ("account", "challenge", "size"):
            top = {o for a in sub.choices[name]._actions for o in a.option_strings}
            self.assertLessEqual(top, {"-h", "--help", "--state", "--stop", "--balance"}, name)


if __name__ == "__main__":
    unittest.main()
