"""The account log (xauusd/risk/ledger.py): schemas, the hash chain, and refusing everything it cannot trust."""
import json
import os
import tempfile
import unittest

from xauusd.risk.ledger import GENESIS, Ledger, LedgerError, clean, line_hash

T0 = 1796000000                                                  # 2026-11-30 about 01:46 UTC, only used as a number
OPEN = {"mode": "practice", "phase": 1, "starting_balance": 5000, "note": None}
SNAP = {"balance": 5000, "equity": 4990.5, "positions": [{"id": "1", "idea": "A", "side": "buy", "lots": 0.03, "entry": 4055.1, "stop": 4050.9, "take_profit": None}]}
TRADE = {"id": "1", "idea": "A", "side": "buy", "lots": 0.03, "entry": 4055.1, "exit": 4050.9, "pnl": -12.6, "opened_ts": T0 - 1200, "closed_ts": T0 - 60}


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "state", "account.jsonl")
        self.ledger = Ledger(self.path)

    def lines(self):
        with open(self.path) as fh:
            return fh.read().split("\n")[:-1]

    def write(self, lines):
        with open(self.path, "w") as fh:
            fh.write("\n".join(lines) + "\n")

    def fill(self):
        self.ledger.append("account_open", OPEN, T0)
        self.ledger.append("snapshot", SNAP, T0 + 10)
        self.ledger.append("trade_closed", TRADE, T0 + 20)
        self.ledger.append("adjustment", {"amount": -0.9, "note": "commission"}, T0 + 30)


class TestRoundTrip(LedgerCase):
    def test_a_missing_file_is_an_empty_log_and_the_folder_is_made_on_the_first_entry(self):
        self.assertEqual(self.ledger.read(), [])
        self.assertFalse(os.path.exists(os.path.dirname(self.path)))
        self.ledger.append("account_open", OPEN, T0)
        self.assertTrue(os.path.exists(self.path))

    def test_entries_come_back_in_order_with_a_chain(self):
        self.fill()
        ev = self.ledger.read()
        self.assertEqual([e["seq"] for e in ev], [1, 2, 3, 4])
        self.assertEqual([e["type"] for e in ev], ["account_open", "snapshot", "trade_closed", "adjustment"])
        self.assertEqual(ev[0]["prev"], GENESIS)
        for a, b in zip(ev, ev[1:]):
            self.assertEqual(b["prev"], a["hash"])
        for e in ev:
            self.assertEqual(e["hash"], line_hash(e["prev"], e["seq"], e["ts"], e["type"], e["data"]))
        self.assertEqual(ev[1]["data"]["positions"][0]["lots"], 0.03)
        self.assertEqual(ev[2]["data"]["pnl"], -12.6)

    def test_append_returns_the_stored_entry(self):
        e = self.ledger.append("account_open", OPEN, T0)
        self.assertEqual((e["seq"], e["ts"], e["data"]["starting_balance"]), (1, T0, 5000.0))

    def test_the_file_is_one_line_per_entry_and_survives_a_second_ledger_object(self):
        self.fill()
        self.assertEqual(len(self.lines()), 4)
        self.assertEqual(len(Ledger(self.path).read()), 4)


class TestTamperDetection(LedgerCase):
    def setUp(self):
        super().setUp()
        self.fill()

    def broken(self, lines, text):
        self.write(lines)
        with self.assertRaises(LedgerError) as cm:
            self.ledger.read()
        self.assertIn(text, str(cm.exception))

    def test_an_edited_number(self):
        ls = self.lines()
        ls[2] = ls[2].replace('"pnl":-12.6', '"pnl":12.6')
        self.broken(ls, "line 3")

    def test_an_edited_balance_in_a_snapshot(self):
        ls = self.lines()
        ls[1] = ls[1].replace('"balance":5000.0', '"balance":6000.0')
        self.broken(ls, "line 2")

    def test_a_deleted_line(self):
        ls = self.lines()
        del ls[1]
        self.broken(ls, "line 2 breaks the chain")

    def test_a_deleted_last_line_is_not_detectable_but_leaves_a_valid_shorter_log(self):
        self.write(self.lines()[:-1])
        self.assertEqual(len(self.ledger.read()), 3)                  # documented limit: a truncated tail still hashes correctly

    def test_swapped_lines(self):
        ls = self.lines()
        ls[1], ls[2] = ls[2], ls[1]
        self.broken(ls, "breaks the chain")

    def test_an_inserted_line(self):
        ls = self.lines()
        ls.insert(2, ls[1])
        self.broken(ls, "breaks the chain")

    def test_a_half_written_line(self):
        ls = self.lines()
        ls[-1] = ls[-1][:40]
        self.broken(ls, "line 4 is not valid JSON")

    def test_an_edited_hash(self):
        ls = self.lines()
        e = json.loads(ls[3])
        e["hash"] = "0" * 64
        ls[3] = json.dumps(e)
        self.broken(ls, "line 4 does not match its hash")

    def test_a_recomputed_hash_after_an_edit_is_caught_by_the_next_line(self):
        ls = self.lines()
        e = json.loads(ls[2])
        e["data"]["pnl"] = 99.0
        e["hash"] = line_hash(e["prev"], e["seq"], e["ts"], e["type"], e["data"])
        ls[2] = json.dumps(e)
        self.broken(ls, "line 4 breaks the chain")

    def test_an_extra_field_on_the_line_or_in_the_data(self):
        orig = self.lines()
        ls = list(orig)
        e = json.loads(ls[3])
        e["note"] = "x"
        ls[3] = json.dumps(e)
        self.broken(ls, "line 4 does not have the fields")
        e = json.loads(orig[3])
        e["data"]["secret"] = 1
        e["hash"] = line_hash(e["prev"], e["seq"], e["ts"], e["type"], e["data"])
        ls = list(orig)
        ls[3] = json.dumps(e)
        self.broken(ls, "line 4 is not a valid adjustment entry")

    def test_a_time_that_goes_backwards(self):
        ls = self.lines()
        e = json.loads(ls[3])
        e["ts"] = T0
        e["hash"] = line_hash(e["prev"], e["seq"], e["ts"], e["type"], e["data"])
        ls[3] = json.dumps(e)
        self.broken(ls, "line 4 has a time that goes backwards")

    def test_garbage(self):
        self.broken(["not json at all"], "line 1 is not valid JSON")
        self.broken(["[1, 2]"], "line 1 does not have the fields")
        self.broken(["{}"], "line 1 does not have the fields")

    def test_a_blank_line_in_the_middle(self):
        ls = self.lines()
        ls.insert(1, "")
        self.broken(ls, "not valid JSON")

    def test_an_appended_line_cannot_be_added_to_a_broken_log(self):
        ls = self.lines()
        ls[1] = ls[1].replace("4990.5", "4999.5")
        self.write(ls)
        with self.assertRaises(LedgerError):
            self.ledger.append("adjustment", {"amount": 1, "note": "x"}, T0 + 40)
        self.assertEqual(self.lines(), ls)                            # nothing was written


class TestSchemas(LedgerCase):
    def bad(self, typ, data, text=""):
        with self.assertRaises(LedgerError) as cm:
            clean(typ, data)
        self.assertIn(text, str(cm.exception))

    def test_unknown_type_and_non_object(self):
        self.bad("order_placed", {}, "unknown event type")
        self.bad("snapshot", [], "must be an object")

    def test_account_open(self):
        for k, v in (("mode", "live"), ("phase", 2), ("phase", True), ("starting_balance", 0), ("starting_balance", -5), ("starting_balance", float("nan")),
                     ("starting_balance", float("inf")), ("starting_balance", "5000"), ("starting_balance", True), ("starting_balance", 1e9)):
            self.bad("account_open", dict(OPEN, **{k: v}))
        self.bad("account_open", {"mode": "practice", "phase": 1}, "missing")
        self.bad("account_open", dict(OPEN, extra=1), "not accepted")
        self.assertEqual(clean("account_open", {"mode": "challenge", "phase": 1, "starting_balance": 5000})["note"], None)

    def test_snapshot(self):
        for k, v in (("balance", -1), ("balance", float("nan")), ("balance", None), ("equity", "x"), ("equity", float("-inf")), ("positions", None), ("positions", "[]")):
            self.bad("snapshot", dict(SNAP, **{k: v}))
        too_many = [dict(SNAP["positions"][0], id=str(i)) for i in range(21)]
        self.bad("snapshot", dict(SNAP, positions=too_many), "at most 20")
        p = SNAP["positions"][0]
        self.bad("snapshot", dict(SNAP, positions=[p, dict(p)]), "share an id")
        for k, v in (("side", "long"), ("lots", 0), ("lots", -0.01), ("lots", float("nan")), ("entry", 0), ("entry", None), ("id", ""), ("id", "x" * 41), ("stop", -1), ("stop", float("nan"))):
            self.bad("snapshot", dict(SNAP, positions=[dict(p, **{k: v})]))
        self.bad("snapshot", dict(SNAP, positions=[dict(p, hedge=True)]), "not accepted")
        ok = clean("snapshot", dict(SNAP, positions=[{"id": "9", "side": "sell", "lots": 0.02, "entry": 4000}]))
        self.assertEqual(ok["positions"][0], {"id": "9", "idea": None, "side": "sell", "lots": 0.02, "entry": 4000.0, "stop": None, "take_profit": None})

    def test_trade_closed(self):
        for k, v in (("side", "x"), ("lots", 0), ("entry", -1), ("exit", float("nan")), ("pnl", float("inf")), ("pnl", "1"), ("opened_ts", 5), ("closed_ts", 1.5),
                     ("closed_ts", True), ("id", " "), ("closed_ts", T0 - 1300)):
            self.bad("trade_closed", dict(TRADE, **{k: v}))
        self.bad("trade_closed", dict(TRADE, closed_ts=T0 - 1300), "closed before it opened")
        d = dict(TRADE)
        del d["idea"]
        self.bad("trade_closed", d, "missing")

    def test_a_profit_that_does_not_fit_the_prices_is_refused_when_the_contract_is_known(self):
        # a buy of 0.03 lots from 4055.1 to 4050.9 loses 4.2 x 0.03 x 100 = 12.60
        clean("trade_closed", dict(TRADE, pnl=-12.6), 100.0, 3.0)
        clean("trade_closed", dict(TRADE, pnl=-14.5), 100.0, 3.0)                 # a commission or a rounding: within 3.00
        clean("trade_closed", dict(TRADE, pnl=-9.7), 100.0, 3.0)                  # 12.6 - 2.9
        with self.assertRaises(LedgerError) as cm:
            clean("trade_closed", dict(TRADE, pnl=12.6), 100.0, 3.0)              # the sign typed wrong
        self.assertIn("does not fit the prices", str(cm.exception))
        self.assertIn("implies about -12.60", str(cm.exception))
        with self.assertRaises(LedgerError):
            clean("trade_closed", dict(TRADE, pnl=-1.26), 100.0, 3.0)             # a digit lost
        with self.assertRaises(LedgerError):
            clean("trade_closed", dict(TRADE, pnl=-16.5), 100.0, 3.0)             # 3.90 over, tolerance is the larger of 3.00 and 30% (3.78)
        # a sell mirrors it: sold 0.03 at 4050.9, bought back at 4055.1 loses 12.60
        clean("trade_closed", dict(TRADE, side="sell", entry=4050.9, exit=4055.1, pnl=-12.6), 100.0, 3.0)
        with self.assertRaises(LedgerError):
            clean("trade_closed", dict(TRADE, side="sell", pnl=-12.6), 100.0, 3.0)  # a sell from 4055.1 down to 4050.9 WINS 12.60

    def test_adjustment(self):
        self.bad("adjustment", {"amount": 0, "note": "x"}, "zero")
        self.bad("adjustment", {"amount": 1, "note": ""})
        self.bad("adjustment", {"amount": 1, "note": "a\nb"})
        self.bad("adjustment", {"amount": float("nan"), "note": "x"})
        self.bad("adjustment", {"amount": 1})

    def test_phase_confirmed(self):
        base = {"to_phase": 2, "starting_balance": 5000, "firm_confirmation": "Passed, phase 2 account issued"}
        self.assertEqual(clean("phase_confirmed", base)["to_phase"], 2)
        self.assertEqual(clean("phase_confirmed", dict(base, to_phase="funded"))["to_phase"], "funded")
        for k, v in (("to_phase", 3), ("to_phase", "1"), ("to_phase", True), ("starting_balance", 0), ("firm_confirmation", ""), ("firm_confirmation", "ok")):
            self.bad("phase_confirmed", dict(base, **{k: v}))
        self.bad("phase_confirmed", {"to_phase": 2, "starting_balance": 5000}, "missing")


class TestAppend(LedgerCase):
    def test_an_entry_cannot_be_dated_in_the_future_or_before_the_one_before(self):
        self.ledger.append("account_open", OPEN, T0)
        with self.assertRaises(LedgerError) as cm:
            self.ledger.append("snapshot", SNAP, T0, ts=T0 + 121)
        self.assertIn("future", str(cm.exception))
        self.ledger.append("snapshot", SNAP, T0, ts=T0 + 120)                    # two minutes of grace
        with self.assertRaises(LedgerError) as cm:
            self.ledger.append("snapshot", SNAP, T0 + 200, ts=T0 + 119)
        self.assertIn("older than the one before", str(cm.exception))
        self.assertEqual(len(self.ledger.read()), 2)

    def test_a_refusing_validator_writes_nothing(self):
        self.ledger.append("account_open", OPEN, T0)
        before = self.lines()

        def no(events):
            raise LedgerError("nope")
        with self.assertRaises(LedgerError):
            self.ledger.append("snapshot", SNAP, T0 + 1, validate=no)
        self.assertEqual(self.lines(), before)

    def test_the_validator_sees_the_new_entry_last(self):
        self.ledger.append("account_open", OPEN, T0)
        seen = []
        self.ledger.append("snapshot", SNAP, T0 + 1, validate=lambda ev: seen.append([e["type"] for e in ev]))
        self.assertEqual(seen, [["account_open", "snapshot"]])

    def test_a_bad_entry_writes_nothing(self):
        with self.assertRaises(LedgerError):
            self.ledger.append("snapshot", dict(SNAP, balance=-1), T0)
        self.assertFalse(os.path.exists(self.path))


if __name__ == "__main__":
    unittest.main()
