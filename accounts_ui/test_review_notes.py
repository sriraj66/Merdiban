"""Regression tests for notes.txt (2026-11-20): Day Entry bill-wise balance + products, CJO shown as CREDIT,
Item rate -> Rate1 and no Cost field, Production (recipes renamed) with litre-based conversion and no GST."""
import json
from decimal import Decimal as D

from django.test import TestCase

from masters.models import Item
from posting.models import LedgerPosting
from reports.services import stock_report
from sync.tests import MASTER, TODAY, sale_data, world
from vouchers.models import BillAllocation, Voucher
from vouchers.services import BillError, cancel_voucher, create_conversion, create_day_entry, create_sale, open_bills


class Base(TestCase):
    def setUp(self):
        world(self)
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})

    def credit_bill(self, qty="1"):
        with MASTER:
            return create_sale(self.c, sale_data(party_id=str(self.selvi.id), lines=[
                {"item_id": str(self.oil.id), "qty": qty}], payments=[{"mode": "CREDIT", "amount": str(420 * int(qty))}]),
                terminal_code="M", username="x")

    def receipt(self, amount, allocations, **kw):
        with MASTER:
            return create_day_entry(self.c, {"date": TODAY.isoformat(), "entry_code": kw.get("code", "CASH"), "lines": [
                {"ledger_id": str(kw.get("ledger", self.selvi).id), "amount": amount, "dc": kw.get("dc", "C"),
                 "allocations": allocations}]}, terminal_code="M", username="x")


class DayEntryBillWiseTests(Base):
    def test_open_bills_show_due_and_items(self):
        b1, b2 = self.credit_bill(), self.credit_bill("2")
        bills = open_bills(self.c, self.selvi, Voucher.SALE)
        self.assertEqual([b["number"] for b in bills], [b1.number, b2.number])  # oldest first
        self.assertEqual(bills[1]["due"], D("840.00"))
        self.assertEqual(bills[1]["items"][0]["name"], "GINGELLY OIL 1L")
        self.assertEqual(bills[1]["items"][0]["qty"], D("2"))

    def test_receipt_settles_bills_and_balance_per_bill(self):
        b1, b2 = self.credit_bill(), self.credit_bill("2")
        self.receipt("600", [{"bill_id": str(b1.id), "amount": "420"}, {"bill_id": str(b2.id), "amount": "180"}])
        bills = {b["number"]: b for b in open_bills(self.c, self.selvi, Voucher.SALE)}
        self.assertNotIn(b1.number, bills)  # fully received
        self.assertEqual(bills[b2.number]["due"], D("660.00"))
        self.assertEqual(bills[b2.number]["settled"], D("180.00"))

    def test_cannot_receive_more_than_due_on_a_bill(self):
        b1 = self.credit_bill()
        with self.assertRaises(BillError):
            self.receipt("500", [{"bill_id": str(b1.id), "amount": "500"}])
        self.receipt("300", [{"bill_id": str(b1.id), "amount": "300"}])
        with self.assertRaises(BillError):  # only 120 left
            self.receipt("200", [{"bill_id": str(b1.id), "amount": "200"}])

    def test_allocated_more_than_the_line_is_refused(self):
        b1 = self.credit_bill()
        with self.assertRaises(BillError):
            self.receipt("100", [{"bill_id": str(b1.id), "amount": "200"}])

    def test_part_on_account_is_fine_and_posting_unchanged(self):
        b1 = self.credit_bill()
        v = self.receipt("1000", [{"bill_id": str(b1.id), "amount": "420"}])
        self.assertEqual(BillAllocation.objects.get().amount, D("420.00"))
        cr = sum(p.credit for p in LedgerPosting.objects.filter(voucher=v, ledger=self.selvi))
        self.assertEqual(cr, D("1000.00"))  # the whole receipt still reaches the customer's account

    def test_cancelled_receipt_frees_the_bill(self):
        b1 = self.credit_bill()
        v = self.receipt("420", [{"bill_id": str(b1.id), "amount": "420"}])
        self.assertEqual(open_bills(self.c, self.selvi, Voucher.SALE), [])
        with MASTER:
            cancel_voucher(v, terminal_code="M", username="x")
        self.assertEqual(open_bills(self.c, self.selvi, Voucher.SALE)[0]["due"], D("420.00"))

    def test_cash_bills_and_payments_out_are_not_bill_wise(self):
        with MASTER:
            create_sale(self.c, sale_data(party_id=str(self.selvi.id), lines=[{"item_id": str(self.oil.id), "qty": "1"}]),
                        terminal_code="M", username="x")
        self.assertEqual(open_bills(self.c, self.selvi, Voucher.SALE), [])  # fully paid in cash: nothing due
        b1 = self.credit_bill()
        with self.assertRaises(BillError):  # D to a customer = we paid them; no bill to settle
            self.receipt("100", [{"bill_id": str(b1.id), "amount": "100"}], dc="D")

    def test_bill_of_another_customer_refused(self):
        with MASTER:
            other = create_sale(self.c, sale_data(party_id=str(self.blr.id), lines=[{"item_id": str(self.oil.id), "qty": "1"}],
                                                  payments=[{"mode": "CREDIT", "amount": "420"}]),
                                terminal_code="M", username="x")
        with self.assertRaises(BillError):
            self.receipt("100", [{"bill_id": str(other.id), "amount": "100"}])

    def test_bills_endpoint_and_screen_save(self):
        b1 = self.credit_bill("2")
        with MASTER:
            data = self.client.get("/day-entry/bills/", {"ledger": str(self.selvi.id), "dc": "C"}).json()
            self.assertEqual(data["bills"][0]["number"], b1.number)
            self.assertEqual(data["bills"][0]["due"], "840.00")
            self.assertEqual(data["bills"][0]["items"][0]["qty"], "2")
            self.assertEqual(self.client.get("/day-entry/bills/", {"ledger": str(self.selvi.id), "dc": "D"}).json()["bills"], [])
            self.assertEqual(self.client.get("/day-entry/bills/", {"ledger": "junk"}).status_code, 200)
            r = self.client.post("/day-entry/", {
                "date": TODAY.isoformat(), "entry_code": "CJO", "bank_ledger_id": str(self.bank.id), "name": "Selvi",
                "address": "", "city": "", "gstin": "", "narration": "",
                "ledger_id": [str(self.selvi.id)], "ledger_label": ["Selvi"], "line_narration": [""],
                "amount": ["500"], "dc": ["C"], "qty": [""],
                "alloc": [json.dumps([{"bill_id": str(b1.id), "amount": "500"}])]})
        self.assertEqual(r.status_code, 302)
        de = Voucher.objects.get(vtype=Voucher.DAY_ENTRY)
        self.assertEqual(de.lines.get().allocations.get().amount, D("500.00"))
        with MASTER:
            page = self.client.get(f"/vouchers/{b1.id}/")
            self.assertContains(page, "Received later")
            self.assertContains(page, de.number)
            self.assertContains(self.client.get(f"/vouchers/{de.id}/"), "Against bills")

    def test_screen_keeps_old_posts_without_alloc(self):
        with MASTER:
            r = self.client.post("/day-entry/", {
                "date": TODAY.isoformat(), "entry_code": "CASH", "ledger_id": [str(self.selvi.id)], "ledger_label": ["Selvi"],
                "line_narration": [""], "amount": ["50"], "dc": ["C"], "qty": [""]})
        self.assertEqual(r.status_code, 302)


class CreditLabelTests(Base):
    def test_cjo_is_called_credit(self):
        with MASTER:
            page = self.client.get("/day-entry/")
            self.assertContains(page, "CREDIT – bank")
            self.assertNotContains(page, "CJO – bank")
        v = self.receipt("100", [], code="CJO")
        self.assertEqual(v.entry_code, "CJO")  # stored code unchanged
        with MASTER:
            self.assertContains(self.client.get(f"/vouchers/{v.id}/"), "CREDIT")


class ItemRateTests(Base):
    base = {"code": "300", "name": "TIN OIL", "uom": "LTR", "gst_pct": "5", "decimals": 0, "formula": "10",
            "opening_stock": "0", "opening_rate": "0", "is_active": "on"}

    def test_rate1_follows_rate_and_cost_field_is_gone(self):
        with MASTER:
            page = self.client.get("/items/new/")
            self.assertNotContains(page, 'name="cost_rate"')
            self.assertContains(page, "id_rate1")
            # the screen's live fill gives 95.2381 for 100 @ 5 %; a 1-paisa-of-4-decimals difference is not "typed"
            r = self.client.post("/items/new/", dict(self.base, rate="100", rate1="95.238"))
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Item.objects.get(code="300").rate1, D("95.2381"))

    def test_rate1_typed_by_hand_is_kept(self):
        with MASTER:
            self.client.post("/items/new/", dict(self.base, rate="100", rate1="90"))
        self.assertEqual(Item.objects.get(code="300").rate1, D("90"))

    def test_decimals_more_than_3_refused(self):  # an item was saved with Decimals = 10
        with MASTER:
            r = self.client.post("/items/new/", dict(self.base, rate="100", rate1="", decimals=10))
        self.assertContains(r, "0 to 3 only")
        self.assertFalse(Item.objects.filter(code="300").exists())

    def test_items_list_has_no_cost_column(self):
        with MASTER:
            self.assertNotContains(self.client.get("/items/"), "<th class=\"num\">Cost</th>", html=False)


class ProductionTests(Base):
    """notes.txt example: TIN OIL (formula 10) -> OIL 1LTR pouches (formula 1)... the note writes formula 10 for
    the pouch too, but 1 litre per pouch is what 'to make 1 liter pouch we need 1 liter from the tin' means."""

    def setUp(self):
        super().setUp()
        with MASTER:
            self.tin = Item.objects.create(company=self.c, code="300", name="TIN OIL", uom="LTR", gst_pct=D("5"),
                                           formula=D("10"), rate=D("1000"), opening_stock=D("3"))
            self.pouch = Item.objects.create(company=self.c, code="301", name="OIL 1LTR", uom="LTR", gst_pct=D("5"),
                                             formula=D("1"), rate=D("110"), opening_stock=D("0"))

    def test_menu_is_called_production_with_add_conversion(self):
        with MASTER:
            page = self.client.get("/recipes/")
        self.assertContains(page, "Production")
        self.assertContains(page, "+ Add conversion")
        self.assertNotContains(page, ">Recipes<")

    def test_conversion_screen_without_recipe_or_qty(self):
        with MASTER:
            r = self.client.get("/conversion/")
            self.assertContains(r, "Product made")
            self.assertNotContains(r, "Include tax")
            r = self.client.get("/conversion/", {"item": str(self.pouch.id), "qty": "5"})
            self.assertContains(r, "no recipe")
            self.assertContains(r, 'name="item_id"')  # inputs can be picked

    def test_five_pouches_from_tin_moves_stock_without_gst(self):
        with MASTER:
            r = self.client.post("/conversion/", {
                "out_item_id": str(self.pouch.id), "out_qty": "5", "date": TODAY.isoformat(), "narration": "",
                "item_id": [str(self.tin.id), ""], "item_label": ["300 TIN OIL", ""], "qty": ["0.5", ""]})
        self.assertEqual(r.status_code, 302)
        v = Voucher.objects.get(vtype=Voucher.CONVERSION)
        self.assertFalse(v.include_tax)
        out = v.lines.get(direction="IN")
        self.assertEqual(out.amount, D(str((5 * Item.objects.get(pk=self.pouch.pk).rate1).quantize(D("0.01")))))
        stock = {x.item.code: x.closing for x in stock_report(self.c)}
        self.assertEqual((stock["300"], stock["301"]), (D("2.5"), D("5")))
        self.assertFalse(LedgerPosting.objects.filter(voucher=v).exists())

    def test_same_item_in_and_out_refused(self):
        with MASTER, self.assertRaises(BillError):
            create_conversion(self.c, {"date": TODAY.isoformat(), "lines": [
                {"item_id": str(self.tin.id), "qty": "1", "direction": "IN"},
                {"item_id": str(self.tin.id), "qty": "1", "direction": "OUT"}]}, terminal_code="M", username="x")

    def test_failed_save_keeps_what_was_typed(self):
        with MASTER:
            r = self.client.post("/conversion/", {
                "out_item_id": str(self.pouch.id), "out_qty": "5", "date": TODAY.isoformat(),
                "item_id": [str(self.pouch.id)], "qty": ["1"]})
        self.assertContains(r, "both made and used")
        self.assertContains(r, 'value="5"')
