"""Phase 2: purchase, day entry, conversion, stock tally, series rules."""
import datetime as dt
import json
from decimal import Decimal as D

from django.test import TestCase

from masters.models import FinancialYear, Item, Ledger, Recipe, RecipeLine
from posting.models import LedgerPosting, StockMovement
from posting.services import avg_cost
from reports.services import day_book, statement, stock_report
from sync.models import Outbox
from sync.tests import BILLER, MASTER, TODAY, sale_data, world
from vouchers.models import Voucher
from vouchers.services import (
    BillError, cancel_voucher, create_adjustment, create_conversion, create_day_entry, create_purchase, create_sale,
)


def bal(ledger, company=None):
    qs = LedgerPosting.objects.filter(ledger=ledger)
    if company:
        qs = qs.filter(company=company)
    return sum((p.debit - p.credit for p in qs), D("0"))


class PurchaseTests(TestCase):
    def setUp(self):
        world(self)
        with MASTER:
            self.mill = Ledger.objects.create(name="Kangeyam Oil Mill", klass="SUPPLIERS", state_code="33")
        self.headers = {"HTTP_X_TERMINAL_CODE": "T3", "HTTP_X_TERMINAL_SECRET": "s3"}

    def test_purchase_on_counter_syncs_and_posts(self):
        data = sale_data(party_id=str(self.mill.id), include_tax=False, round_off=False,
                         supplier_invoice_no="KOM/991", supplier_invoice_date=TODAY.isoformat(),
                         lines=[{"item_id": str(self.oil.id), "qty": "10", "rate1": "380"}],
                         payments=[{"mode": "CASH", "amount": "1000"}, {"mode": "CREDIT", "amount": "2990"}])
        with BILLER:
            v = create_purchase(self.c, data, terminal_code="T3", username="ravi")
            from sync.biller import local_stock

            self.assertEqual(local_stock([self.oil.id])[str(self.oil.id)], D("10"))  # no snapshot yet: 0 + 10
        self.assertEqual(v.number, f"C/PUR/T3/{self.fy.label}/000001")
        self.assertEqual((v.taxable, v.cgst + v.sgst, v.total), (D("3800.00"), D("190.00"), D("3990.00")))
        docs = [{"type": r.doc_type, "id": str(r.doc_id), "rev": r.rev, "payload": r.payload} for r in Outbox.objects.all()]
        Voucher.objects.all().delete()
        with MASTER:
            res = self.client.post("/api/sync/push", json.dumps({"docs": docs}), content_type="application/json",
                                   **self.headers).json()["results"]
        self.assertEqual(res[0]["status"], "ok", res)
        mv = Voucher.objects.get()
        self.assertEqual(mv.supplier_invoice_no, "KOM/991")
        from masters.models import system_ledger

        self.assertEqual(bal(system_ledger("PURCHASE")), D("3800.00"))
        self.assertEqual(bal(system_ledger("CGST_IN")) + bal(system_ledger("SGST_IN")), D("190.00"))
        self.assertEqual(bal(self.mill), D("-2990.00"))  # we owe the credit part
        book = day_book([self.c], TODAY)
        self.assertEqual((book.total_credit, book.closing), (D("1000.00"), D("-1000.00")))  # cash paid out
        self.assertEqual(stock_report(self.c)[0].closing, D("20"))
        # weighted average: (10 opening x 360 + 3800) / 20 = 370
        self.assertEqual(avg_cost(self.oil), D("370.0000"))

    def test_purchase_rate_defaults_to_cost(self):
        with MASTER:
            v = create_purchase(self.c, sale_data(include_tax=False, round_off=False,
                                                  lines=[{"item_id": str(self.oil.id), "qty": "1"}]),
                                terminal_code="M", username="ravi")
        line = v.lines.get()
        self.assertEqual((line.rule, line.rate1, line.direction), ("COST", D("360.0000"), "IN"))

    def test_purchase_round_off_balances(self):
        with MASTER:
            create_purchase(self.c, sale_data(include_tax=False, round_off=True, party_id=str(self.mill.id),
                                              lines=[{"item_id": str(self.oil.id), "qty": "1", "rate1": "99.62"}],
                                              payments=[{"mode": "CREDIT", "amount": "105"}]),
                            terminal_code="M", username="ravi")
        p = LedgerPosting.objects.all()
        self.assertEqual(sum(x.debit for x in p), sum(x.credit for x in p))

    def test_sale_cost_uses_average(self):
        with MASTER:
            create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "2"}]), terminal_code="M",
                        username="ravi")
        self.assertEqual(StockMovement.objects.get().value, D("-720.00"))  # 2 x 360

    def test_purchase_series_does_not_restart(self):
        next_fy = dt.date(self.fy.end.year, 4, 1)
        with MASTER:
            a = create_purchase(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]),
                                terminal_code="M", username="ravi")
            b = create_purchase(self.c, sale_data(date=next_fy.isoformat(),
                                                  lines=[{"item_id": str(self.oil.id), "qty": "1"}]),
                                terminal_code="M", username="ravi")
        self.assertTrue(a.number.endswith("/000001"))
        self.assertTrue(b.number.endswith("/000002"))


class DayEntryTests(TestCase):
    def setUp(self):
        world(self)
        with MASTER:
            self.power = Ledger.objects.create(name="Electricity", klass="EXPENSES")

    def entry(self, code, lines, **kw):
        with MASTER:
            return create_day_entry(self.c, {"date": TODAY.isoformat(), "entry_code": code, "lines": lines,
                                             "header": {"name": kw.get("name", "")}}, terminal_code="M",
                                    username="ravi")

    def test_cash_receipt_and_expense(self):
        self.entry("CASH", [{"ledger_id": str(self.selvi.id), "amount": "500", "dc": "C", "narration": "part payment"},
                            {"ledger_id": str(self.power.id), "amount": "230", "dc": "D", "narration": "Nov bill"}])
        book = day_book([self.c], TODAY)
        self.assertEqual((book.total_debit, book.total_credit, book.closing), (D("500.00"), D("230.00"), D("270.00")))
        self.assertEqual(statement(self.selvi, self.c, TODAY, TODAY).closing, D("-500.00"))
        self.assertEqual(bal(self.power), D("230.00"))
        self.assertIn("Electricity – Nov bill", [r.name for r in book.rows])

    def test_cjo_goes_to_bank_not_day_book(self):
        v = self.entry("CJO", [{"ledger_id": str(self.selvi.id), "amount": "800", "dc": "C"}])
        self.assertEqual(v.cash_bank_ledger, self.bank)
        self.assertEqual(day_book([self.c], TODAY).closing, D("0"))
        self.assertEqual(bal(self.bank), D("800.00"))
        self.assertTrue(v.number.startswith("C/DE/M/"))

    def test_validation_and_cancel(self):
        with self.assertRaises(BillError):
            self.entry("CASH", [{"ledger_id": str(self.selvi.id), "amount": "10", "dc": "X"}])
        with self.assertRaises(BillError):
            self.entry("UPI", [{"ledger_id": str(self.selvi.id), "amount": "10", "dc": "C"}])
        from masters.models import system_ledger

        with self.assertRaises(BillError):  # cash against cash
            self.entry("CASH", [{"ledger_id": str(system_ledger("CASH").id), "amount": "10", "dc": "C"}])
        v = self.entry("CASH", [{"ledger_id": str(self.selvi.id), "amount": "100", "dc": "C"}])
        with MASTER:
            cancel_voucher(v, terminal_code="M", username="ravi", reason="wrong")
        self.assertEqual(day_book([self.c], TODAY).closing, D("0"))


class ConversionTests(TestCase):
    def setUp(self):
        world(self)
        with MASTER:
            self.tin = Item.objects.create(company=self.c, code="201", name="OIL TIN 15KG", rate=D("5900"),
                                           cost_rate=D("5100"), opening_stock=D("4"), gst_pct=D("5"))
            self.pouch = Item.objects.create(company=self.c, code="501", name="EMPTY 1L POUCH", rate=D("2"),
                                             cost_rate=D("2"), opening_stock=D("100"), gst_pct=D("18"))
            r = Recipe.objects.create(item=self.oil, output_qty=D("15"))
            RecipeLine.objects.create(recipe=r, item=self.tin, qty=D("1"))
            RecipeLine.objects.create(recipe=r, item=self.pouch, qty=D("15"))

    def test_conversion_moves_stock_and_cost(self):
        with MASTER:
            v = create_conversion(self.c, {"date": TODAY.isoformat(), "include_tax": True, "lines": [
                {"item_id": str(self.oil.id), "qty": "30", "direction": "IN"},
                {"item_id": str(self.tin.id), "qty": "2", "direction": "OUT"},
                {"item_id": str(self.pouch.id), "qty": "31", "direction": "OUT"},  # 1 pouch wasted
            ]}, terminal_code="M", username="ravi")
        stock = {r.item.code: r.closing for r in stock_report(self.c)}
        self.assertEqual((stock["101"], stock["201"], stock["501"]), (D("40"), D("2"), D("69")))
        moves = {m.item.code: m.value for m in StockMovement.objects.filter(voucher=v)}
        self.assertEqual(moves["201"] + moves["501"], -moves["101"])  # input cost moved to output
        self.assertEqual(moves["101"], D("10262.00"))  # 2 x 5100 + 31 x 2
        self.assertFalse(LedgerPosting.objects.filter(voucher=v).exists())

    def test_needs_input_and_output(self):
        with MASTER, self.assertRaises(BillError):
            create_conversion(self.c, {"lines": [{"item_id": str(self.oil.id), "qty": "1", "direction": "IN"}]},
                              terminal_code="M", username="ravi")

    def test_screens(self):
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})
        with MASTER:
            r = self.client.get("/conversion/", {"item": str(self.oil.id), "qty": "30"})
            self.assertContains(r, 'value="2"')  # 30 / 15 x 1 tin
            self.assertContains(r, 'value="30"')
            r = self.client.post(f"/conversion/?item={self.oil.id}&qty=30", {
                "out_item_id": str(self.oil.id), "out_qty": "30", "date": TODAY.isoformat(), "include_tax": "on",
                "item_id": [str(self.tin.id), str(self.pouch.id)], "qty": ["2", "30"]})
            self.assertEqual(r.status_code, 302)
            self.assertEqual(Voucher.objects.get(vtype=Voucher.CONVERSION).lines.count(), 3)
            # recipe edit
            r = self.client.post(f"/recipes/{self.oil.id}/", {"output_qty": "10", "item_id": [str(self.tin.id), ""],
                                                              "qty": ["1", ""]})
            self.assertEqual(r.status_code, 302)
            self.assertEqual(Recipe.objects.get(item=self.oil).lines.count(), 1)
            r = self.client.post(f"/recipes/{self.oil.id}/", {"output_qty": "10", "item_id": [str(self.oil.id)],
                                                              "qty": ["1"]})
            self.assertContains(r, "can&#x27;t be an input")


class TallyAndDayEntryScreenTests(TestCase):
    def setUp(self):
        world(self)
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})

    def test_stock_tally_creates_adjustment(self):
        with MASTER:
            r = self.client.post("/stock-tally/", {"date": TODAY.isoformat(), "narration": "Nov count",
                                                   f"actual_{self.oil.id}": "8", f"actual_{self.gnut.id}": "3"})
        v = Voucher.objects.get(vtype=Voucher.ADJUST)
        self.assertRedirects(r, f"/vouchers/{v.id}/")
        self.assertEqual(v.lines.count(), 1)  # groundnut matched
        self.assertEqual({x.item.code: x.closing for x in stock_report(self.c)}["101"], D("8"))
        self.assertEqual(StockMovement.objects.get(voucher=v).value, D("-720.00"))

    def test_day_entry_screen(self):
        with MASTER:
            r = self.client.post("/day-entry/", {
                "date": TODAY.isoformat(), "entry_code": "CASH", "bank_ledger_id": "", "name": "Selvi",
                "address": "", "city": "", "gstin": "", "narration": "",
                "ledger_id": [str(self.selvi.id), ""], "ledger_label": ["Selvi", ""],
                "line_narration": ["paid", ""], "amount": ["300", ""], "dc": ["C", "C"], "qty": ["", ""]})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(day_book([self.c], TODAY).closing, D("300.00"))
        with MASTER:
            r = self.client.post("/day-entry/", {"date": TODAY.isoformat(), "entry_code": "CASH",
                                                 "ledger_id": [""], "ledger_label": [""],
                                                 "line_narration": [""], "amount": ["50"], "dc": ["C"], "qty": [""]})
        self.assertContains(r, "choose an account")


class CounterPurchaseScreenTests(TestCase):
    def setUp(self):
        world(self)
        self.client.force_login(self.user)
        with BILLER:
            self.client.post("/company/", {"company": str(self.c.id)})

    def test_purchase_screen(self):
        with BILLER:
            self.assertContains(self.client.get("/biller/purchase/"), "Supplier invoice no")
            item = self.client.get("/biller/api/item/", {"code": "101", "vtype": "PURCHASE"}).json()
            self.assertEqual((item["rule"], item["rate1"]), ("COST", "360.0000"))
            body = {"vtype": "PURCHASE", "date": TODAY.isoformat(), "include_tax": False, "round_off": False,
                    "supplier_invoice_no": "X1", "lines": [{"item_id": item["id"], "qty": "5"}], "payments": []}
            r = self.client.post("/biller/api/save/", json.dumps(body), content_type="application/json").json()
            self.assertTrue(r["printed"])  # purchases are not printed by the page
            self.assertIn("/PUR/", r["number"])
            self.assertContains(self.client.get("/biller/bills/", {"type": "PURCHASE"}), "inv X1")


class NarrationTests(TestCase):
    """A statement must read on its own: what was bought/sold and how it was paid."""

    def setUp(self):
        world(self)

    def test_purchase_paid_in_cash_reads_clearly(self):
        with MASTER:
            v = create_purchase(self.c, sale_data(party_id=str(self.selvi.id), include_tax=False, round_off=False,
                                                  supplier_invoice_no="001",
                                                  lines=[{"item_id": str(self.oil.id), "qty": "1", "rate1": "360"}]),
                                terminal_code="M", username="x")
        st = statement(self.selvi, self.c, TODAY, TODAY)
        self.assertEqual([(r.name, r.debit, r.credit) for r in st.rows],
                         [("Purchase · their inv 001", D("0"), D("378.00")),
                          ("Selvi · paid in cash", D("378.00"), D("0"))])
        self.assertEqual(st.closing, D("0"))  # paid on the spot: nets to nothing
        self.assertEqual(day_book([self.c], TODAY).rows[0].name, "Selvi · paid in cash")
        self.assertTrue(v.number.startswith("C/PUR/"))

    def test_sale_on_split_payment_reads_clearly(self):
        with MASTER:
            create_sale(self.c, sale_data(party_id=str(self.selvi.id),
                                          lines=[{"item_id": str(self.gnut.id), "qty": "1"}],
                                          payments=[{"mode": "CASH", "amount": "50"},
                                                    {"mode": "BANK", "amount": "1000", "reference": "UPI77"},
                                                    {"mode": "CREDIT", "amount": "0"}]),
                        terminal_code="M", username="x")
        names = [r.name for r in statement(self.selvi, self.c, TODAY, TODAY).rows]
        self.assertEqual(names, ["Sales bill", "Selvi · received in cash", "Selvi · received by bank UPI77"])


class FormulaLitresTests(TestCase):
    """Formula = litres in one unit (client: 15 kg tin = 16.5 L; 500 ml x 20 pkt = 10 L)."""

    def setUp(self):
        world(self)
        with MASTER:
            self.oil.formula, self.oil.grr_name = D("1"), "Gingelly Oil 1L"
            self.oil.save()
            self.tin = Item.objects.create(company=self.c, code="201", name="GINGELLY OIL TIN 15KG", rate=D("5900"),
                                           cost_rate=D("5100"), opening_stock=D("4"), formula=D("16.5"),
                                           grr_name="Gingelly Oil Tin")
            self.box = Item.objects.create(company=self.c, code="114", name="GINGELLY OIL 500ML (20PKT)", uom="BOX",
                                           rate=D("4150"), cost_rate=D("3600"), opening_stock=D("2"), formula=D("10"),
                                           grr_name="Gingelly Oil 500ML")
            self.tin2 = Item.objects.create(company=self.c, code="202", name="GINGELLY OIL TIN (OLD STOCK)",
                                            rate=D("5900"), cost_rate=D("5000"), opening_stock=D("1"),
                                            formula=D("16.5"), grr_name="Gingelly Oil Tin")

    def test_stock_report_litres_and_grr_summary(self):
        from reports.services import grr_summary

        rows = {r.item.code: r for r in stock_report(self.c)}
        self.assertEqual(rows["201"].litres, D("66.000"))   # 4 tins x 16.5
        self.assertEqual(rows["114"].litres, D("20.000"))   # 2 boxes x 10
        self.assertEqual(rows["101"].litres, D("10.000"))   # 10 x 1L
        self.assertEqual(rows["104"].litres, D("0.000"))    # no formula -> not in litres
        tins = next(g for g in grr_summary(list(rows.values())) if g["grr"] == "Gingelly Oil Tin")
        self.assertEqual((tins["items"], tins["qty"], tins["litres"]), (2, D("5"), D("82.500")))

    def test_conversion_litres_check(self):
        from accounts_ui.views import litres_balance

        with MASTER:
            v = create_conversion(self.c, {"date": TODAY.isoformat(), "lines": [
                {"item_id": str(self.oil.id), "qty": "32", "direction": "IN"},
                {"item_id": str(self.tin.id), "qty": "2", "direction": "OUT"},
            ]}, terminal_code="M", username="x")
        b = litres_balance(list(v.lines.select_related("item")))
        self.assertEqual((b["used"], b["made"], b["loss"], b["pct"]), (D("33.000"), D("32.000"), D("1.000"), D("3.0")))

    def test_item_form_takes_formula_number(self):
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})
        base = {"code": "115", "name": "GINGELLY OIL 1L (12PKT)", "uom": "BOX", "gst_pct": "5", "decimals": 0,
                "rate": "4800", "rate1": "0", "cost_rate": "0", "opening_stock": "0", "opening_rate": "0",
                "is_active": "on", "grr_name": "Gingelly Oil 1L"}
        with MASTER:
            r = self.client.post("/items/new/", dict(base, formula="12"))
            self.assertEqual(r.status_code, 302)
            self.assertEqual(Item.objects.get(code="115").formula, D("12"))
            r = self.client.post("/items/new/", dict(base, code="116", formula="ten"))
            self.assertContains(r, "Enter a number")
            self.assertContains(self.client.get("/items/new/"), "litres per unit")


class BankDepositTests(TestCase):
    def setUp(self):
        world(self)

    def test_cash_deposit_and_withdrawal_via_day_entry(self):
        with MASTER:
            create_day_entry(self.c, {"date": TODAY.isoformat(), "entry_code": "CASH", "lines": [
                {"ledger_id": str(self.bank.id), "amount": "5000", "dc": "D", "narration": "Cash deposited to bank"}]},
                terminal_code="M", username="x")
            create_day_entry(self.c, {"date": TODAY.isoformat(), "entry_code": "CASH", "lines": [
                {"ledger_id": str(self.bank.id), "amount": "1200", "dc": "C", "narration": "Cash withdrawn"}]},
                terminal_code="M", username="x")
        self.assertEqual(day_book([self.c], TODAY).closing, D("-3800.00"))  # cash went out 5000, came back 1200
        self.assertEqual(bal(self.bank), D("3800.00"))
        with MASTER, self.assertRaises(BillError):  # CJO through the same bank on both sides is refused
            create_day_entry(self.c, {"date": TODAY.isoformat(), "entry_code": "CJO", "bank_ledger_id": str(self.bank.id),
                                      "lines": [{"ledger_id": str(self.bank.id), "amount": "10", "dc": "D"}]},
                             terminal_code="M", username="x")

    def test_day_entry_screen_lists_banks(self):
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})
        with MASTER:
            self.assertContains(self.client.get("/day-entry/"), "SBI – C")


class BalanceWordsTests(TestCase):
    def setUp(self):
        world(self)

    def test_closing_words_fit_the_account(self):
        from masters.models import system_ledger

        with MASTER:
            create_sale(self.c, sale_data(party_id=str(self.selvi.id), lines=[{"item_id": str(self.oil.id), "qty": "1"}],
                                          payments=[{"mode": "CREDIT", "amount": "420"}]), terminal_code="M", username="x")
            create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]), terminal_code="M",
                        username="x")
        self.assertEqual(statement(system_ledger("CASH"), self.c, TODAY, TODAY).meaning, "Dr — cash in hand")
        self.assertEqual(statement(self.selvi, self.c, TODAY, TODAY).meaning, "Dr — they owe us")
        self.assertEqual(statement(system_ledger("SALES"), self.c, TODAY, TODAY).meaning, "Cr — sold")
        self.assertEqual(statement(system_ledger("CGST_OUT"), self.c, TODAY, TODAY).meaning, "Cr — GST to pay")
        self.assertEqual(statement(self.bank, self.c, TODAY, TODAY).meaning, "nothing due")
