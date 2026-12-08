"""config/risk.json and the strict loader behind it (xauusd/settings.py, xauusd/risk/config.py)."""
import json
import os
import tempfile
import unittest

from xauusd.errors import ConfigError
from xauusd.risk.config import RiskConfig, SPEC
from xauusd.signals.config import SignalConfig
from xauusd.risk import engine as E
from tests.risk_helpers import CFG_DIR, DAY, NOW, PROPOSAL, SHIPPED_INS, SHIPPED_RISK as RISK, Log, check_named, inputs

PATH = os.path.join(CFG_DIR, "risk.json")


def load_with(change):
    with open(PATH) as fh:
        raw = json.load(fh)
    change(raw)
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "risk.json")
        with open(p, "w") as fh:
            json.dump(raw, fh)
        return RiskConfig.from_file(p)


def setv(name, value, status=None):
    def f(raw):
        raw[name]["value"] = value
        if status:
            raw[name]["status"] = status
    return f


class TestRiskConfig(unittest.TestCase):
    def test_the_shipped_file(self):
        self.assertEqual(set(RISK.values()), set(SPEC))
        self.assertEqual(RISK.status_counts(), {"assumed": 15, "stated": 1})                     # only the per trade risk is the user's own choice
        self.assertEqual(RISK.status("risk_per_trade_pct"), "stated")
        self.assertEqual((RISK.risk_per_trade_pct, RISK.internal_daily_stop_pct, RISK.internal_overall_stop_pct), (0.5, 2.0, 5.0))   # the user chose 0.7, then asked for 0.5, on 2026-12-08
        self.assertEqual((RISK.max_open_ideas, RISK.max_consecutive_losses, RISK.lockout_hours), (1, 3, 24))
        self.assertEqual(RISK.daily_boundaries_utc, [0, 21, 22, 23])
        self.assertRegex(RISK.fingerprint(), r"^[0-9a-f]{12}$")

    def test_every_setting_is_stricter_than_the_firms_published_limits(self):
        # the firm: daily 5 percent, overall 8 percent (config/challenge_fundedgrowx.json)
        self.assertLess(RISK.internal_daily_stop_pct, 5)
        self.assertLess(RISK.internal_overall_stop_pct, 8)
        self.assertLess(RISK.internal_daily_stop_pct + RISK.firm_margin_pct, 5 + 1e-9)

    def test_the_fingerprint_follows_every_value(self):
        base = RISK.fingerprint()
        self.assertNotEqual(load_with(setv("risk_per_trade_pct", 0.4)).fingerprint(), base)
        self.assertNotEqual(load_with(setv("daily_boundaries_utc", [0, 21])).fingerprint(), base)
        self.assertEqual(load_with(lambda raw: None).fingerprint(), base)

    def test_bad_values_are_refused(self):
        bad = {"risk_per_trade_pct": [0, -1, 0.001, 6, "0.5", None, True, float("nan")], "internal_daily_stop_pct": [0, 6, "2"],
               "internal_overall_stop_pct": [0, 9, None], "firm_margin_pct": [-1, 6], "max_open_ideas": [0, 6, 1.5, True],
               "max_consecutive_losses": [0, 11, 2.5], "lockout_hours": [0, 169], "max_spread": [0, -1, 51], "require_measured_spread": [1, "true", None],
               "slippage_allowance": [-0.1, 21], "assumed_commission_per_lot": [-1, 101], "lots_cap": [0, 101], "snapshot_max_age_minutes": [0, 1441],
               "ledger_tolerance_usd": [-1, 101], "pnl_tolerance_usd": [-1, 1001],
               "daily_boundaries_utc": [[], [24], [-1], [0, 0], [0.5], ["0"], "0", [True], list(range(25))]}
        self.assertEqual(set(bad), set(SPEC))
        for name, values in bad.items():
            for v in values:
                with self.assertRaises(ConfigError, msg=(name, v)):
                    load_with(setv(name, v))

    def test_good_edge_values_are_accepted(self):
        for name, v in (("risk_per_trade_pct", 0.5), ("slippage_allowance", 0), ("firm_margin_pct", 0), ("require_measured_spread", False),
                        ("daily_boundaries_utc", [23]), ("daily_boundaries_utc", list(range(24)))):
            load_with(setv(name, v))

    def test_a_typo_or_a_missing_setting_cannot_loosen_a_rule(self):
        def typo(raw):
            raw["risk_per_trad_pct"] = raw.pop("risk_per_trade_pct")
        with self.assertRaises(ConfigError) as cm:
            load_with(typo)
        self.assertIn("unknown setting(s) ['risk_per_trad_pct']", str(cm.exception))
        self.assertIn("missing setting(s) ['risk_per_trade_pct']", str(cm.exception))
        with self.assertRaises(ConfigError):
            load_with(lambda raw: raw.pop("lots_cap"))

    def test_status_and_shape_are_checked(self):
        for status in ("unknown", "guess", 3):
            with self.assertRaises(ConfigError, msg=status):
                load_with(setv("lots_cap", 0.5, status))
        with self.assertRaises(ConfigError):
            load_with(lambda raw: raw["lots_cap"].update(status=None))
        for change in (lambda raw: raw["lots_cap"].pop("status"), lambda raw: raw["lots_cap"].pop("value"),
                       lambda raw: raw["lots_cap"].update(extra=1), lambda raw: raw.update(lots_cap=0.5)):
            with self.assertRaises(ConfigError):
                load_with(change)
        load_with(lambda raw: raw["lots_cap"].pop("evidence"))                                 # evidence is optional text

    def test_the_trade_may_not_be_able_to_end_the_day_or_the_phase(self):
        with self.assertRaises(ConfigError) as cm:
            load_with(setv("risk_per_trade_pct", 2.5))                                          # above the 2 percent daily stop
        self.assertIn("one trade could end the day", str(cm.exception))
        with self.assertRaises(ConfigError) as cm:
            load_with(setv("internal_daily_stop_pct", 5.5))
        self.assertIn("internal_daily_stop_pct", str(cm.exception))
        load_with(setv("risk_per_trade_pct", 2.0))                                              # equal is allowed

    def test_unreadable_files_are_config_errors(self):
        with tempfile.TemporaryDirectory() as d:
            for text in ("", "{", "[]", "null"):
                p = os.path.join(d, "x.json")
                with open(p, "w") as fh:
                    fh.write(text)
                with self.assertRaises(ConfigError, msg=text):
                    RiskConfig.from_file(p)
            with self.assertRaises(ConfigError):
                RiskConfig.from_file(os.path.join(d, "absent.json"))

    def test_the_signal_settings_still_load_with_the_shared_loader(self):
        c = SignalConfig.from_file(os.path.join(CFG_DIR, "signals.json"))
        self.assertEqual(c.fingerprint(), "a6e1fc6182bb")                                       # unchanged by moving the loader
        self.assertEqual(c.status_counts(), {"assumed": 38, "stated": 4})


if __name__ == "__main__":
    unittest.main()


class TestShippedSettings(unittest.TestCase):
    """The shipped config/risk.json and config/instrument.json on the Phase 7 BUY story (the other tests pin their own reference
    settings). Worked by hand: a lot loses (4.7104 + 0.30) / 0.01 = $501.04 with no commission. The budget is 0.5 percent of
    $5,000 = $25.00, and 25 / 501.04 = 0.0499 lots, so the grid (0.02 plus steps of 0.01) gives 0.04 lots, which loses
    0.04 x 501.04 = 20.0416, shown as $20.05. The user's usual 0.06 and 0.08 lots would lose $30.07 and $40.09, both over."""

    @classmethod
    def setUpClass(cls):
        cls.v = E.check(inputs(cfg=RISK, instrument=SHIPPED_INS))

    def test_the_story_is_sized_at_the_users_choice(self):
        v = self.v
        self.assertTrue(v.passed, [(c.name, c.detail) for c in v.failed])
        self.assertEqual((v.sizing.lots, v.sizing.loss_at_lots), (0.04, 20.05))
        self.assertEqual(v.sizing.decided_by, "per trade risk (0.5% = $25.00)")
        self.assertEqual([(u["lots"], u["loss_usd"], u["within_limits"]) for u in v.usual], [(0.06, 30.07, False), (0.08, 40.09, False)])

    def test_the_commission_is_the_terminals_zero_and_not_an_assumption(self):
        self.assertEqual(SHIPPED_INS.status("commission_per_lot_round_turn"), "stated")
        self.assertEqual(SHIPPED_INS.fields["commission_per_lot_round_turn"]["value"], 0.0)
        self.assertEqual(E.instrument_params(SHIPPED_INS, RISK)[0]["commission"], 0.0)
        self.assertFalse([n for n in self.v.notes if "commission" in n])
        self.assertTrue([n for n in self.v.notes if "maximum lot is unknown" in n])               # still not known
