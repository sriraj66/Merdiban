"""TCS Entry: TCS collected from a customer as a bill of its own (series ST), no items, no GST."""
from decimal import Decimal as D

from django.db.models import Sum
from django.test import TestCase

from masters.models import system_ledger
from posting.models import LedgerPosting, StockMovement
from reports import analysis as an
from reports import checks, gst
from reports.test_review_dashboard import admin_login
from sync.tests import MASTER, TODAY, world
from vouchers.models import Voucher
from vouchers.services import BillError, cancel_voucher, create_tcs_bill, edit_tcs_bill, edit_voucher

K = dict(terminal_code="M", username="x")


@MASTER
class TcsBillTests(TestCase):
    def setUp(self):
        world(self)
        admin_login(self)

    def make(self, **kw):
        data = {"date": TODAY.isoformat(), "party_id": str(self.selvi.id), "amount": "500", "mode": "CREDIT"}
        data.update(kw)
        return create_tcs_bill(self.c, data, **K)

    def bal(self, ledger):
        a = LedgerPosting.objects.filter(ledger=ledger, company=self.c).aggregate(d=Sum("debit"), c=Sum("credit"))
        return (a["d"] or D("0")) - (a["c"] or D("0"))

    def test_credit_bill_posts_to_customer_and_tcs_payable(self):
        v = self.make()
        self.assertEqual((v.vtype, v.total, v.tcs_amount, v.taxable, v.party_name), ("TCS_BILL", D("500"), D("500"), D("0"), "Selvi"))
        self.assertIn("/ST/", v.number)                                        # its own series
        self.assertEqual(self.bal(self.selvi), D("500"))                       # the customer owes it
        self.assertEqual(self.bal(system_ledger("TCS_PAYABLE")), D("-500"))
        self.assertEqual(StockMovement.objects.filter(voucher=v).count(), 0)
        self.assertEqual(checks.check_company(self.c, TODAY), [])

    def test_cash_and_bank_received_clear_the_customer(self):
        self.make(mode="CASH")
        self.make(mode="BANK", amount="200", bank_id=str(self.bank.id))
        self.assertEqual(self.bal(self.selvi), D("0"))
        self.assertEqual(self.bal(system_ledger("CASH")), D("500"))
        self.assertEqual(self.bal(self.bank), D("200"))
        self.assertEqual(checks.check_company(self.c, TODAY), [])

    def test_numbers_run_on_and_the_tcs_report_lists_them(self):
        a, b = self.make(), self.make(amount="50")
        self.assertEqual(b.seq, a.seq + 1)
        got = list(an.tcs_bills(self.c, TODAY, TODAY))
        self.assertEqual([v.number for v in got], sorted([a.number, b.number]))
        self.assertEqual(sum(v.tcs_amount for v in got), D("550"))
        self.assertEqual(self.client.get("/reports/tcs/").status_code, 200)
        self.assertContains(self.client.get("/reports/tcs/"), a.number)
        self.assertEqual(gst.gstr1(self.c, TODAY, TODAY).totals.taxable, D("0"))  # not a supply: not in GSTR-1

    def test_edit_and_cancel(self):
        v = self.make()
        e = edit_tcs_bill(v, {"party_id": str(self.selvi.id), "amount": "800", "mode": "CREDIT"}, **K)
        self.assertEqual((e.rev, e.total, self.bal(self.selvi)), (2, D("800"), D("800")))
        with self.assertRaises(BillError):
            edit_voucher(e, {}, **K)                                           # only its own screen edits it
        cancel_voucher(e, **K)
        self.assertEqual(LedgerPosting.objects.filter(voucher=e).count(), 0)
        self.assertEqual(checks.check_company(self.c, TODAY), [])

    def test_rejects_bad_input(self):
        for change, text in [({"party_id": ""}, "Choose the customer"), ({"amount": "0"}, "more than zero"),
                             ({"amount": "x"}, "not a number"), ({"amount": "-3"}, "more than zero")]:
            with self.assertRaises(BillError, msg=str(change)) as cm:
                self.make(**change)
            self.assertIn(text, cm.exception.message)
        self.assertEqual(Voucher.objects.filter(vtype="TCS_BILL").count(), 0)

    def test_screen(self):
        self.assertContains(self.client.get("/tcs-entry/"), "TCS Entry")
        post = {"date": TODAY.isoformat(), "party_id": str(self.selvi.id), "amount": "125.50", "mode": "CASH"}
        self.assertContains(self.client.post("/tcs-entry/", post, follow=True), "Saved ")
        v = Voucher.objects.get(vtype="TCS_BILL")
        self.assertContains(self.client.get(f"/tcs-entry/?edit={v.id}"), "Save changes")
        self.client.post(f"/tcs-entry/?edit={v.id}", {**post, "amount": "200"})
        v.refresh_from_db()
        self.assertEqual((v.total, v.rev), (D("200.00"), 2))
        self.assertContains(self.client.post("/tcs-entry/", {**post, "party_id": ""}, follow=True), "Choose the customer")
        self.assertContains(self.client.get(f"/vouchers/{v.id}/"), "Edit this TCS bill")
        self.assertEqual(self.client.get("/vouchers/?type=TCS_BILL").status_code, 200)
        self.assertEqual(self.client.get("/tcs-entry/?edit=junk").status_code, 200)
