"""GST Entry: an invoice without items, booked to a chosen ledger, flowing into the returns and the books."""
from decimal import Decimal as D

from django.db.models import Sum
from django.test import TestCase

from masters.models import Ledger, system_ledger
from posting.models import LedgerPosting, StockMovement
from reports import checks
from reports import gst
from reports.test_review_dashboard import admin_login
from sync.tests import MASTER, TODAY, world
from vouchers.models import Voucher
from vouchers.services import BillError, cancel_voucher, create_gst_entry, create_tcs_bill, edit_gst_entry, edit_voucher

K = dict(terminal_code="M", username="x")


@MASTER
class GstEntryTests(TestCase):
    def setUp(self):
        world(self)
        admin_login(self)
        self.rent = Ledger.objects.create(name="Shop rent", klass="EXPENSES")
        self.income = Ledger.objects.create(name="Commission received", klass="INCOME")
        self.landlord = Ledger.objects.create(name="Kumar Estates", klass="SUPPLIERS", state_code="33",
                                              gstin="33AAAPK1234A1Z5")

    def purchase(self, **kw):
        data = {"date": TODAY.isoformat(), "party_id": str(self.landlord.id), "ledger_id": str(self.rent.id),
                "taxable": "1000", "gst_pct": "18", "mode": "CREDIT", "supplier_invoice_no": "R-77",
                "supplier_invoice_date": TODAY.isoformat()}
        data.update(kw)
        return create_gst_entry(self.c, Voucher.PURCHASE, data, **K)

    def balance(self, ledger):
        a = LedgerPosting.objects.filter(ledger=ledger, company=self.c).aggregate(d=Sum("debit"), c=Sum("credit"))
        return (a["d"] or D("0")) - (a["c"] or D("0"))

    def test_purchase_posts_expense_and_input_gst_and_no_stock(self):
        v = self.purchase()
        self.assertTrue(v.gst_entry)
        self.assertEqual((v.taxable, v.cgst, v.sgst, v.igst, v.total), (D("1000"), D("90"), D("90"), D("0"), D("1180")))
        self.assertEqual(self.balance(self.rent), D("1000"))
        self.assertEqual(self.balance(system_ledger("CGST_IN")), D("90"))
        self.assertEqual(self.balance(system_ledger("SGST_IN")), D("90"))
        self.assertEqual(self.balance(self.landlord), D("-1180"))              # we owe the supplier (paid later)
        self.assertEqual(StockMovement.objects.filter(voucher=v).count(), 0)
        self.assertEqual(v.lines.get().ledger, self.rent)
        self.assertEqual(sum(p.debit - p.credit for p in v.postings.all()), D("0"))
        self.assertEqual(checks.check_company(self.c, TODAY), [])             # the books stay consistent

    def test_input_gst_reaches_gstr3b_and_registers_but_not_the_hsn_table(self):
        self.purchase()
        r = gst.gstr3b(self.c, TODAY, TODAY)
        self.assertEqual((r.itc.cgst, r.itc.sgst, r.itc.igst), (D("90"), D("90"), D("0")))
        rows, tot = gst.register(self.c, TODAY, TODAY, "PURCHASE")
        self.assertEqual((len(rows), tot.taxable, tot.cgst), (1, D("1000"), D("90")))
        self.assertEqual(rows[0]["v"].supplier_invoice_no, "R-77")

    def test_sales_entry_to_registered_customer_is_b2b_with_igst_and_optional_hsn(self):
        v = create_gst_entry(self.c, Voucher.SALE, {"date": TODAY.isoformat(), "party_id": str(self.blr.id),
                             "ledger_id": str(self.income.id), "taxable": "500", "gst_pct": "12", "mode": "CASH",
                             "hsn": "9983"}, **K)
        self.assertEqual((v.igst, v.cgst, v.sgst, v.total, v.inter_state), (D("60"), D("0"), D("0"), D("560"), True))
        r = gst.gstr1(self.c, TODAY, TODAY)
        self.assertEqual([(b["gstin"], b["rate"], b["tax"].igst) for b in r.b2b], [("29AAACB9876K1Z2", D("12"), D("60"))])
        self.assertEqual([(h["hsn"], h["rate"]) for h in r.hsn], [("9983", D("12"))])
        self.assertEqual(self.balance(self.income), D("-500"))
        self.assertEqual(self.balance(system_ledger("IGST_OUT")), D("-60"))
        self.assertEqual(self.balance(self.blr), D("0"))                       # paid in cash at once
        self.assertEqual(checks.check_company(self.c, TODAY), [])
        w = create_gst_entry(self.c, Voucher.SALE, {"date": TODAY.isoformat(), "ledger_id": str(self.income.id),
                             "taxable": "100", "gst_pct": "5"}, **K)           # no HSN, walk-in
        self.assertEqual([(h["hsn"]) for h in gst.gstr1(self.c, TODAY, TODAY).hsn], ["9983"])  # no "-" row
        self.assertEqual(w.number.count("/"), v.number.count("/"))             # same bill series, no gap
        self.assertEqual(w.seq, v.seq + 1)

    def test_round_off_and_typed_tax(self):
        v = self.purchase(taxable="100.40", gst_pct="5")
        self.assertEqual((v.total, v.round_off), (D("105"), D("-0.42")))
        t = self.purchase(taxable="1000", cgst="45.50", sgst="45.50", round_off="0")  # supplier's own tax figures
        self.assertEqual((t.cgst, t.total, t.round_off), (D("45.50"), D("1091.00"), D("0")))
        self.assertEqual(t.lines.get().gst_pct, D("9.10"))                     # the rate follows the typed amounts
        self.assertEqual(self.purchase(taxable="1000", gst_pct="0").total, D("1000"))

    def test_rejects_bad_input(self):
        bad = [({"ledger_id": str(system_ledger("CASH").id)}, "can't be used"),
               ({"ledger_id": ""}, "Choose the account"),
               ({"ledger_id": str(self.landlord.id)}, "must be different"),
               ({"taxable": "0"}, "more than zero"), ({"taxable": "abc"}, "not a number"),
               ({"cgst": "90", "sgst": "80"}, "must be equal"), ({"igst": "180", "cgst": "", "sgst": ""}, "intra-state"),
               ({"cgst": "9000", "sgst": "9000"}, "three times"), ({"gst_pct": "150"}, "between 0 and 100"),
               ({"party_id": "", "mode": "CREDIT"}, "needs a supplier")]
        for change, text in bad:
            with self.assertRaises(BillError, msg=str(change)) as cm:
                self.purchase(**change)
            self.assertIn(text, cm.exception.message)
        with self.assertRaises(BillError):                                       # inter-state party: IGST only
            create_gst_entry(self.c, Voucher.SALE, {"party_id": str(self.blr.id), "ledger_id": str(self.income.id),
                             "taxable": "100", "cgst": "6", "sgst": "6"}, **K)
        with self.assertRaises(BillError):
            create_gst_entry(self.c, Voucher.PURCHASE, {"ledger_id": str(self.rent.id), "taxable": "5",
                             "date": "2026-13-45"}, **K)
        self.assertEqual(Voucher.objects.filter(gst_entry=True).count(), 0)      # nothing half-saved

    def test_edit_keeps_number_recomputes_postings_and_cancel_removes_them(self):
        v = self.purchase()
        number = v.number
        e = edit_gst_entry(v, {"party_id": str(self.landlord.id), "ledger_id": str(self.rent.id), "taxable": "2000",
                                "gst_pct": "18", "mode": "CREDIT"}, **K)
        self.assertEqual((e.number, e.rev, e.total), (number, 2, D("2360")))
        self.assertEqual(self.balance(self.rent), D("2000"))
        self.assertEqual(self.balance(self.landlord), D("-2360"))
        self.assertEqual(e.lines.count(), 1)
        with self.assertRaises(BillError):
            edit_voucher(e, {}, **K)                                             # the billing screen can't edit it
        cancel_voucher(e, **K)
        self.assertEqual(LedgerPosting.objects.filter(voucher=e).count(), 0)
        self.assertEqual(gst.gstr3b(self.c, TODAY, TODAY).itc.cgst, D("0"))
        with self.assertRaises(BillError):
            edit_gst_entry(e, {"ledger_id": str(self.rent.id), "taxable": "1"}, **K)

    def test_screen_saves_edits_lists_and_shows_errors(self):
        r = self.client.get("/gst-entry/")
        self.assertContains(r, "GST Entry")
        post = {"side": "PURCHASE", "date": TODAY.isoformat(), "party_id": str(self.landlord.id),
                "ledger_id": str(self.rent.id), "taxable": "1000", "gst_pct": "18", "cgst": "90.00", "sgst": "90.00",
                "igst": "", "mode": "CASH", "round_off": "on", "supplier_invoice_no": "A1"}
        r = self.client.post("/gst-entry/", post, follow=True)
        self.assertContains(r, "Saved ")
        v = Voucher.objects.get(gst_entry=True)
        self.assertEqual(v.total, D("1180"))
        self.assertContains(self.client.get("/gst-entry/"), v.number)
        self.assertContains(self.client.get(f"/gst-entry/?edit={v.id}"), "Save changes")
        r = self.client.post(f"/gst-entry/?edit={v.id}", {**post, "taxable": "2000", "cgst": "180.00", "sgst": "180.00"},
                             follow=True)
        v.refresh_from_db()
        self.assertEqual((v.total, v.rev), (D("2360"), 2))
        bad = self.client.post("/gst-entry/", {**post, "taxable": "-5"}, follow=True)
        self.assertContains(bad, "more than zero")
        self.assertEqual(Voucher.objects.filter(gst_entry=True).count(), 1)
        page = self.client.get(f"/vouchers/{v.id}/")
        self.assertContains(page, "Edit this GST entry")
        self.assertNotContains(page, "/print/")                                  # no item bill to print
        for u in ("/vouchers/?type=PURCHASE", "/reports/bill-register/?kind=purchases", "/gst/?tab=gstr3b"):
            self.assertEqual(self.client.get(u).status_code, 200, u)
        self.assertEqual(self.client.get("/gst-entry/?edit=garbage").status_code, 200)


@MASTER
class GstEntryIsNotAnItemBillTests(TestCase):
    """A GST entry has no items: the billing screens (Edit, Print, Return) must never pick it up."""

    def setUp(self):
        world(self)
        admin_login(self)
        rent = Ledger.objects.create(name="Shop rent", klass="EXPENSES")
        self.g = create_gst_entry(self.c, Voucher.SALE, {"date": TODAY.isoformat(), "ledger_id": str(rent.id),
                                                          "taxable": "1000", "gst_pct": "18"}, **K)
        self.t = create_tcs_bill(self.c, {"date": TODAY.isoformat(), "party_id": str(self.selvi.id), "amount": "50"}, **K)

    def test_todays_bills_list_leaves_them_out(self):
        page = self.client.get("/biller/bills/").content.decode()
        self.assertNotIn(str(self.g.id), page)
        self.assertNotIn(str(self.t.id), page)
        self.assertNotIn(self.g.number, page)

    def test_billing_screen_refuses_to_edit_one(self):
        r = self.client.get(f"/biller/?edit={self.g.id}")
        self.assertEqual(r.status_code, 302)                                   # back to the list, no broken screen
        self.assertEqual(self.client.get(f"/biller/?edit={self.t.id}").status_code, 302)
        self.assertEqual(self.client.get(f"/biller/purchase/?edit={self.g.id}").status_code, 302)

    def test_saving_over_one_from_the_billing_screen_is_refused(self):
        import json
        body = {"edit_id": str(self.g.id), "date": TODAY.isoformat(), "lines": [{"item_id": str(self.oil.id), "qty": "1"}]}
        r = self.client.post("/biller/api/save/", json.dumps(body), content_type="application/json")
        self.assertGreaterEqual(r.status_code, 400)
        self.g.refresh_from_db()
        self.assertEqual((self.g.rev, self.g.total), (1, D("1180")))

    def test_return_lookup_and_print_refuse_it(self):
        r = self.client.get("/biller/api/bill/", {"vtype": "SALE_RETURN", "number": self.g.number})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.client.get(f"/biller/bills/{self.g.id}/print/").status_code, 404)


class CounterCannotMakeGstEntryTests(TestCase):
    """A counter's bill is always an item bill: a tampered payload can't switch the item-less posting path on."""

    def test_flag_in_a_counter_payload_is_ignored(self):
        import json

        from sync.models import Outbox
        from sync.tests import BILLER, sale_data
        from vouchers.services import create_sale

        world(self)
        with BILLER:
            v = create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "2"}]),
                            terminal_code="T3", username="ravi")
        docs = [{"type": r.doc_type, "id": str(r.doc_id), "rev": r.rev, "payload": r.payload} for r in Outbox.objects.all()]
        Outbox.objects.all().delete()
        Voucher.objects.filter(pk=v.pk).delete()                                # it only lived on the counter
        self.assertFalse(docs[0]["payload"]["gst_entry"])
        docs[0]["payload"]["gst_entry"] = True                                  # tampered
        with MASTER:
            r = self.client.post("/api/sync/push", data=json.dumps({"docs": docs}), content_type="application/json",
                                 HTTP_X_TERMINAL_CODE="T3", HTTP_X_TERMINAL_SECRET="s3")
        self.assertEqual(r.json()["results"][0]["status"], "ok", r.content)
        stored = Voucher.objects.get(pk=v.pk)
        self.assertFalse(stored.gst_entry)
        self.assertEqual(StockMovement.objects.filter(voucher=stored).count(), 1)  # posted as the item bill it is
