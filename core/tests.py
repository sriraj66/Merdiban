import datetime as dt
from decimal import Decimal as D
from unittest import TestCase

from core.calc import LineInput, calc_bill, calc_line, is_inter_state, rate1_from_rate, state_from_gstin
from core.fy import bill_number, fy_bounds, fy_label
from core.pricing import resolve_rate


class CalcTests(TestCase):
    def test_include_tax_backs_out_gst(self):
        r = calc_line(LineInput(D("2"), D("105"), rate1_from_rate(105, 5), D("5")), include_tax=True, inter_state=False)
        self.assertEqual(r.amount, D("210.00"))
        self.assertEqual(r.taxable, D("200.00"))
        self.assertEqual(r.cgst + r.sgst, D("10.00"))
        self.assertEqual(r.igst, D("0"))

    def test_exclude_tax_adds_gst(self):
        r = calc_line(LineInput(D("3"), D("0"), D("100"), D("18")), include_tax=False, inter_state=True)
        self.assertEqual(r.taxable, D("300.00"))
        self.assertEqual(r.igst, D("54.00"))
        self.assertEqual(r.amount, D("354.00"))

    def test_odd_paisa_goes_to_sgst(self):
        r = calc_line(LineInput(D("1"), D("0"), D("10.10"), D("5")), include_tax=False, inter_state=False)
        # tax = 0.505 -> 0.51 ; cgst 0.26 (half-up of 0.255), sgst 0.25
        self.assertEqual(r.cgst + r.sgst, D("0.51"))
        self.assertEqual(r.taxable + r.cgst + r.sgst, r.amount)

    def test_round_off(self):
        lines = [LineInput(D("1"), D("99.60"), D("0"), D("0"))]
        bill = calc_bill(lines, include_tax=True, inter_state=False, round_off=True)
        self.assertEqual(bill.gross, D("99.60"))
        self.assertEqual(bill.round_off, D("0.40"))
        self.assertEqual(bill.total, D("100.00"))
        no = calc_bill(lines, include_tax=True, inter_state=False, round_off=False)
        self.assertEqual(no.total, D("99.60"))

    def test_states(self):
        self.assertEqual(state_from_gstin("33ABCDE1234F1Z5"), "33")
        self.assertFalse(is_inter_state("33", ""))
        self.assertTrue(is_inter_state("33", "29"))


class PricingTests(TestCase):
    def test_priority(self):
        base = dict(item_rate=D("100"), gst_pct=D("5"))
        self.assertEqual(resolve_rate(**base).rule, "STD")
        self.assertEqual(resolve_rate(**base, group_discount_pct=D("10")).rate, D("90.0000"))
        self.assertEqual(resolve_rate(**base, group_discount_pct=10, customer_discount_pct=5).rule, "CUST%")
        self.assertEqual(resolve_rate(**base, customer_discount_pct=5, group_item_rate=D("80")).rule, "GRP")
        r = resolve_rate(**base, group_item_rate=D("80"), customer_item_rate=D("70"))
        self.assertEqual((r.rule, r.rate), ("CUST", D("70.0000")))
        self.assertEqual(r.rate1, D("66.6667"))


class FYTests(TestCase):
    def test_labels(self):
        self.assertEqual(fy_label(dt.date(2027, 3, 31)), "26-27")
        self.assertEqual(fy_label(dt.date(2027, 4, 1)), "27-28")
        self.assertEqual(fy_bounds(dt.date(2026, 11, 15)), (dt.date(2026, 4, 1), dt.date(2027, 3, 31)))
        self.assertEqual(bill_number("A", "T1", "26-27", 123), "A/T1/26-27/000123")


class LegacyBankersRoundOffTests(TestCase):
    """The old program rounds a bill with .NET Math.Round(Decimal) — banker's rounding (read from Billing.exe, bill1 / Cashbill)."""

    def total(self, amount):
        r = calc_bill([LineInput(D("1"), D(amount), D(amount), D("0"))], include_tax=False, inter_state=False, round_off=True)
        return r.total, r.round_off

    def test_an_exact_half_goes_to_the_even_rupee(self):
        self.assertEqual(self.total("100.50"), (D("100"), D("-0.50")))
        self.assertEqual(self.total("101.50"), (D("102"), D("0.50")))
        self.assertEqual(self.total("102.50"), (D("102"), D("-0.50")))

    def test_everything_else_rounds_as_before(self):
        self.assertEqual(self.total("100.51")[0], D("101"))
        self.assertEqual(self.total("100.49")[0], D("100"))
        self.assertEqual(self.total("99.99")[0], D("100"))
        self.assertEqual(self.total("250.00"), (D("250"), D("0")))
