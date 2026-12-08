"""Position sizing (xauusd/risk/sizing.py). Every expected number was worked out by hand, in whole dollars and cents:
the loss per lot is (stop distance + slippage allowance) / tick size x tick value + commission, and the size is the
largest lot on the grid whose loss fits every limit, rounded down."""
import dataclasses
import unittest
from decimal import Decimal
from unittest import mock

from xauusd.risk import sizing
from xauusd.risk.sizing import Limit, SizeResult, loss_per_lot, loss_table, size_trade

KW = dict(tick_size=0.01, tick_value_per_lot=1.0, min_lot=0.02, lot_step=0.01, slippage_points=0.3, commission_per_lot=0.0)


def size(risk, cap=25.0, **kw):
    a = dict(KW)
    a.update(kw)
    return size_trade(risk, limits=[Limit("risk", max_loss=cap)], **a)


class TestLossPerLot(unittest.TestCase):
    def test_by_hand(self):
        self.assertEqual(float(loss_per_lot(8.0, 0.01, 1.0, 0.3, 0.0)), 830.0)            # (8.0 + 0.3) / 0.01 x 1.0
        self.assertEqual(float(loss_per_lot(4.7104, 0.01, 1.0, 0.3, 0.0)), 501.04)        # (4.7104 + 0.3) / 0.01
        self.assertEqual(float(loss_per_lot(8.0, 0.01, 1.0, 0.3, 7.0)), 837.0)            # plus $7 commission
        self.assertEqual(float(loss_per_lot(2.0, 0.001, 0.1, 0.0, 0.0)), 200.0)           # a finer tick with its own tick value: 2.0 / 0.001 x 0.1

    def test_no_float_noise(self):
        # 4.7 + 0.3 = 5.0 exactly in decimals (it is 5.000000000000001 in binary floats)
        self.assertEqual(float(loss_per_lot(4.7, 0.01, 1.0, 0.3, 0.0)), 500.0)


class TestSize(unittest.TestCase):
    def test_a_typical_stop(self):
        r = size(8.0)                                                                     # 25 / 830 = 0.0301 -> 0.03 lots
        self.assertTrue(r.ok)
        self.assertEqual(r.lots, 0.03)
        self.assertEqual(r.loss_at_lots, 24.90)                                           # 0.03 x 830
        self.assertEqual(r.decided_by, "risk")

    def test_the_story_stop(self):
        r = size(4.7104)                                                                  # 25 / 501.04 = 0.0499 -> 0.04 lots, 0.05 would lose 25.052
        self.assertEqual(r.lots, 0.04)
        self.assertEqual(r.loss_at_lots, 20.05)                                           # 0.04 x 501.04 = 20.0416, rounded UP to the cent

    def test_exactly_on_the_limit_is_allowed_and_one_cent_over_is_not(self):
        self.assertEqual(size(4.7).lots, 0.05)                                            # 0.05 x 500 = 25.00, equal to the cap
        self.assertEqual(size(4.7).loss_at_lots, 25.0)
        self.assertEqual(size(4.71).lots, 0.04)                                           # 0.05 x 501 = 25.05 > 25
        self.assertEqual(size(4.7, cap=24.99).lots, 0.04)                                 # the cap one cent lower

    def test_a_cap_with_fractions_of_a_cent_is_cut_down_to_the_cent(self):
        self.assertEqual(size(4.7, cap=25.009).lots, 0.05)
        self.assertEqual(size(4.7, cap=24.999).lots, 0.04)                                # 24.999 -> 24.99, so 0.05 (25.00) does not fit

    def test_too_wide_a_stop_is_rejected_never_rounded_up(self):
        r = size(14.3)                                                                    # 25 / 1460 = 0.0171, under the 0.02 minimum
        self.assertFalse(r.ok)
        self.assertEqual(r.lots, 0.0)
        self.assertEqual(r.loss_at_lots, 29.2)                                            # what the minimum lot WOULD lose: 0.02 x 1460
        self.assertIn("the smallest lot (0.02) would lose $29.20", r.reason)
        self.assertIn("Not rounded up", r.reason)

    def test_the_minimum_lot_exactly_fitting_passes_and_a_hair_over_fails(self):
        self.assertEqual(size(12.2).lots, 0.02)                                           # 0.02 x 1250 = 25.00
        r = size(12.2001)                                                                 # 0.02 x 1250.01 = 25.0002
        self.assertFalse(r.ok)

    def test_commission_counts(self):
        self.assertEqual(size(8.0, commission_per_lot=7.0).lots, 0.02)                    # 25 / 837 = 0.0299 -> 0.02
        self.assertEqual(size(8.0, commission_per_lot=7.0).loss_at_lots, 16.74)           # 0.02 x 837

    def test_slippage_counts(self):
        self.assertEqual(size(4.7, slippage_points=0.0).lots, 0.05)                       # 25 / 470 = 0.0531
        self.assertEqual(size(4.7, slippage_points=0.4).lots, 0.04)                       # 25 / 510 = 0.049

    def test_the_tightest_limit_decides_and_is_named(self):
        r = size_trade(8.0, limits=[Limit("per trade", max_loss=25.0), Limit("daily room", max_loss=17.0), Limit("overall room", max_loss=90.0)], **KW)
        self.assertEqual((r.lots, r.decided_by), (0.02, "daily room"))                    # 17 / 830 = 0.0204
        self.assertEqual([x["lots_allowed"] for x in r.rows], [0.03, 0.02, 0.1])          # 90 / 830 = 0.108 -> 0.10

    def test_a_tie_goes_to_the_first_limit_listed(self):
        r = size_trade(8.0, limits=[Limit("first", max_loss=25.0), Limit("second", max_loss=26.0)], **KW)
        self.assertEqual(r.decided_by, "first")

    def test_a_lot_cap_limits_the_size(self):
        r = size_trade(8.0, limits=[Limit("risk", max_loss=500.0), Limit("cap", max_lots=0.25)], **KW)
        self.assertEqual((r.lots, r.decided_by), (0.25, "cap"))
        self.assertEqual(r.loss_at_lots, 207.5)

    def test_a_lot_cap_below_the_minimum_rejects(self):
        r = size_trade(8.0, limits=[Limit("risk", max_loss=500.0), Limit("after a loss", max_lots=0.01)], **KW)
        self.assertFalse(r.ok)
        self.assertEqual(r.decided_by, "after a loss")

    def test_no_room_left_rejects_even_with_a_negative_room(self):
        for cap in (0.0, -50.0):
            r = size(8.0, cap=cap)
            self.assertFalse(r.ok, cap)
            self.assertEqual(r.lots, 0.0)

    def test_the_lot_grid_starts_at_the_minimum(self):
        r = size(8.0, cap=100.0, min_lot=0.05, lot_step=0.03)                             # 100 / 830 = 0.1204: grid 0.05, 0.08, 0.11 -> 0.11
        self.assertEqual(r.lots, 0.11)
        self.assertEqual(size(8.0, cap=100.0, min_lot=0.05, lot_step=0.07).lots, 0.12)    # 0.05, 0.12 (0.19 is too big)

    def test_the_result_never_exceeds_a_limit_and_is_the_largest_that_fits(self):
        for hundredths in range(150, 1400, 7):
            risk = hundredths / 100.0
            for cap in (10.0, 25.0, 25.5, 40.0, 100.0):
                r = size(risk, cap=cap)
                lpl = (risk + 0.3) / 0.01
                if r.ok:
                    self.assertLessEqual(round(r.lots * lpl, 6), cap + 1e-9, (risk, cap))
                    self.assertGreater(round((r.lots + 0.01) * lpl, 6), cap - 1e-9, (risk, cap))   # one more step would not fit
                    self.assertGreaterEqual(r.lots, 0.02)
                else:
                    self.assertGreater(round(0.02 * lpl, 6), cap - 1e-9, (risk, cap))              # the minimum lot really does not fit

    def test_smaller_stops_never_give_fewer_lots(self):
        prev = None
        for hundredths in range(1500, 100, -50):                                          # 15.00 down to 1.01 points
            r = size(hundredths / 100.0)
            lots = r.lots if r.ok else 0.0
            if prev is not None:
                self.assertGreaterEqual(lots, prev)
            prev = lots

    def test_the_inputs_that_cannot_be_used_are_errors(self):
        for bad in (0, -1.0, float("nan"), float("inf"), True, None, "8"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                size(bad)
        for k in ("tick_size", "tick_value_per_lot", "min_lot", "lot_step"):
            for bad in (0, -0.01, float("nan")):
                with self.assertRaises(ValueError, msg=(k, bad)):
                    size(8.0, **{k: bad})
        for k in ("slippage_points", "commission_per_lot"):
            with self.assertRaises(ValueError):
                size(8.0, **{k: -0.1})
        with self.assertRaises(ValueError):
            size_trade(8.0, limits=[], **KW)
        with self.assertRaises(ValueError):
            size_trade(8.0, limits=[Limit("cap only", max_lots=0.5)], **KW)               # without a loss limit nothing bounds the loss

    def test_loss_table(self):
        rows = loss_table(8.0, [0.06, 0.08], balance=5000.0, tick_size=0.01, tick_value_per_lot=1.0, slippage_points=0.3, commission_per_lot=0.0)
        self.assertEqual(rows, [{"lots": 0.06, "loss_usd": 49.8, "pct_of_balance": 1.0}, {"lots": 0.08, "loss_usd": 66.4, "pct_of_balance": 1.33}])

    def test_the_rows_report_each_limit_exactly(self):
        r = size_trade(8.0, limits=[Limit("risk", max_loss=25.0), Limit("cap", max_lots=0.25), Limit("both", max_loss=100.0, max_lots=0.05)], **KW)
        self.assertEqual(r.rows, [{"limit": "risk", "max_loss_usd": 25.0, "max_lots": None, "lots_allowed": 0.03},
                                  {"limit": "cap", "max_loss_usd": None, "max_lots": 0.25, "lots_allowed": 0.25},
                                  {"limit": "both", "max_loss_usd": 100.0, "max_lots": 0.05, "lots_allowed": 0.05}])   # 100 / 830 = 0.12 but the lots cap says 0.05
        self.assertEqual(size(8.0, cap=-50.0).rows[0]["max_loss_usd"], 0.0)                 # a negative room is reported as nothing, not as a debt

    def test_the_rejection_names_the_limit_and_its_amount(self):
        r = size(14.3)
        self.assertIn("more than the risk allows ($25.00)", r.reason)
        r = size_trade(14.3, limits=[Limit("risk", max_loss=500.0), Limit("room", max_loss=7.5)], **KW)
        self.assertEqual(r.decided_by, "room")
        self.assertIn("more than the room allows ($7.50)", r.reason)

    def test_results_cannot_be_changed_after_the_fact(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            Limit("x", max_loss=1.0).max_loss = 99.0
        with self.assertRaises(dataclasses.FrozenInstanceError):
            size(8.0).lots = 9.0

    def test_the_guard_trims_a_size_that_somehow_exceeds_a_limit(self):
        # _grid_floor is the only thing that sets the size, so make it generous and see the final guard cut it back to what fits
        with mock.patch.object(sizing, "_grid_floor", return_value=Decimal("0.5")):
            r = size(8.0, cap=25.0)
        self.assertTrue(r.ok)
        self.assertEqual((r.lots, r.loss_at_lots), (0.03, 24.9))
        with mock.patch.object(sizing, "_grid_floor", return_value=Decimal("0.5")):
            r = size(8.0, cap=10.0)                                                         # not even the minimum lot fits
        self.assertEqual((r.ok, r.lots, r.loss_at_lots, r.decided_by), (False, 0.0, 16.6, "risk"))
        self.assertEqual(r.reason, "no size fits every limit")


if __name__ == "__main__":
    unittest.main()
