"""Phase 9: the settings file, the period runner, the report text and the command, on the Phase 7 BUY story (continued with a few
invented bars so a trade can complete). Nothing here uses real market data."""
import contextlib
import dataclasses
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from xauusd import backtest_cli, cli, signals_cli
from xauusd.backtest import run as R
from xauusd.backtest import scan as S
from xauusd.backtest.config import BacktestConfig
from xauusd.backtest.report import render
from xauusd.backtest.series import Series
from xauusd.errors import ConfigError, DataError
from xauusd.risk.config import RiskConfig
from tests.backtest_helpers import make_ctx, news_sqlite, seed
from tests.signal_story import epoch, m1_from_waypoints
from tests.test_signal_engine import END, M1

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG_DIR = os.path.join(ROOT, "config")
BCFG = BacktestConfig.from_file(os.path.join(CFG_DIR, "backtest.json"))
RISK = RiskConfig.from_file(os.path.join(CFG_DIR, "risk.json"))


def raw():
    with open(os.path.join(CFG_DIR, "backtest.json")) as fh:
        return json.load(fh)


def load(doc):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "backtest.json")
        with open(p, "w") as fh:
            json.dump(doc, fh)
        return BacktestConfig.from_file(p)


class TestBacktestConfig(unittest.TestCase):
    def test_the_shipped_file_loads_and_every_number_is_an_assumption(self):
        self.assertEqual(BCFG.status_counts(), {"assumed": 17})
        self.assertEqual((BCFG.dev_from, BCFG.dev_to, BCFG.validation_to), ("2026-08-10", "2026-10-12", "2026-11-09"))
        self.assertEqual((BCFG.spread, BCFG.entry_slip, BCFG.delay_s, BCFG.min_trades_for_verdict), (0.55, 0.0, 60, 100))
        self.assertEqual(len(BCFG.fingerprint()), 12)

    def test_the_periods_are_in_order_and_start_on_weekdays(self):
        import datetime as dt
        for d in (BCFG.dev_from, BCFG.dev_to, BCFG.validation_to):
            self.assertEqual(dt.date.fromisoformat(d).weekday(), 0, d)                  # all three are Mondays

    def test_a_missing_or_unknown_setting_is_refused(self):
        doc = raw()
        del doc["spread"]
        with self.assertRaises(ConfigError):
            load(doc)
        doc = raw()
        doc["spred"] = doc["spread"]
        with self.assertRaises(ConfigError):
            load(doc)

    def test_bad_values_are_refused(self):
        for name, bad in (("dev_from", "10/08/2026"), ("dev_from", "2026-13-01"), ("delay_s", 300), ("delay_s", -1), ("delay_s", 1.5), ("spread", 0),
                          ("sens_spreads", []), ("sens_spreads", [0.3, 0.3]), ("sens_spreads", [0.3, "x"]), ("mc_paths", 10), ("seed", True),
                          ("min_trades_for_verdict", 1)):
            doc = raw()
            doc[name] = dict(doc[name], value=bad)
            with self.assertRaises(ConfigError, msg="%s=%r" % (name, bad)):
                load(doc)

    def test_periods_out_of_order_are_refused(self):
        doc = raw()
        doc["dev_to"] = dict(doc["dev_to"], value="2026-08-03")
        with self.assertRaises(ConfigError):
            load(doc)
        doc = raw()
        doc["validation_to"] = dict(doc["validation_to"], value="2026-10-12")
        with self.assertRaises(ConfigError):
            load(doc)

    def test_with_values_copies_checks_and_keeps_the_original(self):
        r2 = RISK.with_values(risk_per_trade_pct=1.0)
        self.assertEqual((r2.risk_per_trade_pct, RISK.risk_per_trade_pct), (1.0, 0.5))
        self.assertEqual(r2.status("risk_per_trade_pct"), RISK.status("risk_per_trade_pct"))
        self.assertNotEqual(r2.fingerprint(), RISK.fingerprint())
        self.assertEqual(r2.max_open_ideas, RISK.max_open_ideas)
        with self.assertRaises(ConfigError):
            RISK.with_values(risk_per_trade_pct=0)
        with self.assertRaises(ConfigError):
            RISK.with_values(nonsense=1)
        with self.assertRaises(ConfigError):
            RISK.with_values(risk_per_trade_pct=3.0)                                    # above the internal daily stop of 2 percent


class TestRunHelpers(unittest.TestCase):
    def test_bounds_follow_the_settings_and_the_end_of_the_data(self):
        b = R.bounds(BCFG, epoch(2026, 12, 8, 4, 16, ) + 17)
        self.assertEqual(b["dev"], (epoch(2026, 8, 10), epoch(2026, 10, 12)))
        self.assertEqual(b["validation"], (epoch(2026, 10, 12), epoch(2026, 11, 9)))
        self.assertEqual(b["final"], (epoch(2026, 11, 9), epoch(2026, 12, 8, 4, 16)))        # rounded down to a whole minute
        self.assertEqual(b["dev"][1], b["validation"][0])
        self.assertEqual(b["validation"][1], b["final"][0])

    def test_weekdays_skip_weekends_and_include_the_last_partial_day(self):
        self.assertEqual(R.weekdays(epoch(2026, 12, 4), epoch(2026, 12, 8, 3)), ["2026-12-04", "2026-12-07", "2026-12-08"])
        self.assertEqual(R.weekdays(epoch(2026, 12, 5), epoch(2026, 12, 7)), [])

    def test_costs_come_from_the_settings_and_the_risk_engines_slippage_allowance(self):
        c = R.costs_from(BCFG, RISK)
        self.assertEqual((c.spread, c.entry_slip, c.stop_slip, c.delay_s), (0.55, 0.0, 0.3, 60))
        self.assertEqual(R.costs_from(BCFG, RISK, spread=0.8).spread, 0.8)

    def test_an_empty_period_names_itself(self):
        with tempfile.TemporaryDirectory() as d:
            ctx = make_ctx(d)
            with self.assertRaises(DataError) as e:
                R.run_period(ctx, "final", 100, 100, BCFG, RISK)
            self.assertIn("period final is empty", str(e.exception))


def story_with_continuation(ctx):
    extra = m1_from_waypoints(END, M1[-1].close, [(5, 4054.9), (30, 4082.0), (60, 4082.0)], jitter=0.0, wick=0.0)
    bars = dict(ctx.series.bars)
    bars["M1"] = list(bars["M1"]) + extra
    return dataclasses.replace(ctx, series=Series(bars))


class TestRunPeriod(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.ctx = story_with_continuation(make_ctx(cls.tmp.name))
        cls.res = R.run_period(cls.ctx, "dev", END - 3600, END + 600, BCFG, RISK, spread=0.40, do_sensitivity=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_the_story_proposal_becomes_a_winning_trade(self):
        t = self.res["trades"]
        self.assertGreaterEqual(len(t), 1)
        self.assertEqual((t[0]["side"], t[0]["reason"]), ("buy", "target"))
        self.assertGreater(t[0]["pnl"], 0)
        self.assertEqual(t[0]["exit"], 4073.81)
        self.assertEqual(self.res["summary"]["trades"], len(t))

    def test_the_result_is_plain_data(self):
        s = json.dumps(self.res, sort_keys=True)
        self.assertEqual(json.loads(s)["period"], "dev")

    def test_a_handful_of_trades_gets_no_verdict(self):
        self.assertEqual(self.res["verdict"][0], "NOT ENOUGH TRADES")

    def test_the_funnel_and_settings_are_recorded(self):
        f = self.res["funnel"]
        self.assertEqual(f["minutes"], (3600 + 600) // 60)
        self.assertGreater(f["proposals"], 0)
        for k in ("backtest", "signals", "risk"):
            self.assertEqual(len(self.res["settings"][k]), 12)
        self.assertEqual(self.res["costs"]["spread"], 0.40)

    def test_challenge_estimates_and_the_shuffle_test_are_present(self):
        self.assertEqual(set(self.res["montecarlo"]), {"1", "2"})
        self.assertEqual(self.res["montecarlo"]["1"]["paths"], BCFG.mc_paths)
        self.assertEqual(self.res["shuffle"]["trades"], len(self.res["trades"]))
        self.assertIn("cheat_p_value", self.res["shuffle"])

    def test_every_sensitivity_row_is_there_and_the_base_row_matches_the_base_run(self):
        rows = self.res["sensitivity"]
        n = len(BCFG.sens_spreads) + len(BCFG.sens_delays_s) + len(BCFG.sens_stop_slips) + len(BCFG.sens_holds_min) + len(BCFG.sens_risk_pcts)
        self.assertEqual(len(rows), n)
        base = [r for r in rows if r["knob"] == "stop slippage" and r["value"] == 0.3][0]
        self.assertEqual(base["trades"], self.res["summary"]["trades"])
        self.assertEqual(base["net_pnl"], self.res["summary"]["net_pnl"])
        wide = [r for r in rows if r["knob"] == "execution spread" and r["value"] == 1.2][0]
        self.assertEqual(wide["trades"], 0)                                                 # the proposal allows only 0.41, so the user would not place it

    def test_a_larger_risk_setting_never_shrinks_the_position(self):
        rows = {r["value"]: r for r in self.res["sensitivity"] if r["knob"] == "risk per trade (%)"}
        self.assertGreaterEqual(abs(rows[1.0]["net_pnl"]), abs(rows[0.35]["net_pnl"]))

    def test_the_report_text(self):
        text = render(self.res)
        for needle in ("BACKTEST DEV", "STAGE 1", "STAGE 2", "RESULT: NOT ENOUGH TRADES", "MONTE CARLO", "SHUFFLE TEST", "SENSITIVITY", "LIMITS:",
                       "MID prices", "terminal's real spread is unknown", "challenge attempts"):
            self.assertIn(needle, text)
        self.assertNotIn("—", text)
        self.assertNotIn(" - ", text)                                                       # no dashes as punctuation

    def test_the_report_copes_with_no_trades(self):
        res = R.run_period(self.ctx, "dev", END + 600, END + 1200, BCFG, RISK, spread=0.40)
        self.assertEqual(res["summary"], {"trades": 0})
        text = render(res)
        self.assertIn("0 trades taken", text)
        self.assertIn("not run: no trades", text)
        self.assertIn("RESULT: NOT ENOUGH TRADES", text)


class TestBacktestCli(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.d = cls.tmp.name
        cls.db = seed(os.path.join(cls.d))
        cls.cfg = os.path.join(cls.d, "config")
        shutil.copytree(CFG_DIR, cls.cfg)
        doc = raw()
        doc["dev_from"] = dict(doc["dev_from"], value="2026-11-29")
        doc["dev_to"] = dict(doc["dev_to"], value="2026-11-30")
        doc["validation_to"] = dict(doc["validation_to"], value="2026-12-01")
        for k, v in (("mc_paths", 200), ("shuffle_runs", 60), ("bootstrap_resamples", 200)):
            doc[k] = dict(doc[k], value=v)
        with open(os.path.join(cls.cfg, "backtest.json"), "w") as fh:
            json.dump(doc, fh)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_cli(self, reports, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(backtest_cli, "CFG", self.cfg), \
                mock.patch.object(signals_cli, "CFG", self.cfg):
            code = cli.main(["--db", self.db, "backtest", "--workers", "1", "--reports", reports] + list(args))
        return code, out.getvalue(), err.getvalue()

    def test_dev_and_validation_run_save_reports_and_never_touch_the_final_record(self):
        with tempfile.TemporaryDirectory() as rep:
            code, out, err = self.run_cli(rep, "--period", "all", "--selftest", "3")
            self.assertEqual(code, 0, err)
            self.assertIn("BACKTEST DEV: 2026-11-29 00:00 to 2026-11-30 00:00 UTC", out)
            self.assertIn("BACKTEST VALIDATION: 2026-11-30 00:00 to 2026-12-01 00:00 UTC", out)
            self.assertEqual(out.count("LOOK AHEAD CHECK: 3 of 3 sampled minutes gave an identical decision"), 2)
            self.assertEqual(sorted(os.listdir(rep)), ["backtest_dev.json", "backtest_validation.json"])
            with open(os.path.join(rep, "backtest_dev.json")) as fh:
                doc = json.load(fh)
            self.assertEqual(doc["period"], "dev")
            self.assertEqual(doc["lookahead_check"]["identical"], 3)
            self.assertIn("elapsed_s", doc)

    def test_no_save_writes_nothing(self):
        with tempfile.TemporaryDirectory() as rep:
            code, out, err = self.run_cli(rep, "--period", "dev", "--selftest", "0", "--no-save")
            self.assertEqual(code, 0, err)
            self.assertEqual(os.listdir(rep), [])
            self.assertNotIn("LOOK AHEAD", out)

    def test_the_final_period_runs_once_and_a_second_run_is_refused_unless_asked_for_and_then_recorded(self):
        with tempfile.TemporaryDirectory() as rep:
            code, out, err = self.run_cli(rep, "--period", "final", "--selftest", "0", "--rescan-spreads", "0.3")
            self.assertEqual(code, 0, err)
            self.assertIn("BACKTEST FINAL: 2026-12-01 00:00 to 2026-12-01 10:41 UTC", out)
            self.assertIn("RESCAN with the signal engine told the spread is 0.30", out)
            rec_path = os.path.join(rep, "final_test_record.json")
            with open(rec_path) as fh:
                rec = json.load(fh)
            self.assertEqual(len(rec["runs"]), 1)
            run = rec["runs"][0]
            self.assertEqual(run["repeat"], 0)
            self.assertEqual(run["period"], ["2026-12-01 00:00", "2026-12-01 10:41"])
            self.assertEqual(run["data"]["m1_bars"], 641)
            self.assertEqual(len(run["data"]["hash"]), 16)
            self.assertEqual(set(run["settings"]), {"backtest", "signals", "risk"})
            before = open(rec_path).read()
            code, out, err = self.run_cli(rep, "--period", "final", "--selftest", "0")
            self.assertEqual(code, 2)
            self.assertIn("REFUSED", err)
            self.assertIn("--repeat-final", err)
            self.assertEqual(out, "")
            self.assertEqual(open(rec_path).read(), before)
            code, out, err = self.run_cli(rep, "--period", "final", "--selftest", "0", "--repeat-final")
            self.assertEqual(code, 0, err)
            with open(rec_path) as fh:
                rec = json.load(fh)
            self.assertEqual([r["repeat"] for r in rec["runs"]], [0, 1])
            self.assertEqual(rec["runs"][0]["data"]["hash"], rec["runs"][1]["data"]["hash"])

    def test_dev_and_validation_ignore_an_existing_final_record(self):
        with tempfile.TemporaryDirectory() as rep:
            with open(os.path.join(rep, "final_test_record.json"), "w") as fh:
                fh.write('{"runs": []}')
            code, out, err = self.run_cli(rep, "--period", "dev", "--selftest", "0", "--no-save")
            self.assertEqual(code, 0, err)

    def test_the_command_is_registered_in_the_main_cli(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            cli.main(["backtest", "--help"])
        self.assertIn("--period {dev,validation,final,all}", out.getvalue())
        self.assertIn("--rescan-spreads", out.getvalue())


if __name__ == "__main__":
    unittest.main()
