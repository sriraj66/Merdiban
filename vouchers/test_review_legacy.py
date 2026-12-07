"""Features found in the shop's old software (plans/legacy-gap-list.md): bill discount / other charges,
vehicle and e-way bill no, sales and purchase returns (credit / debit notes), GST of returns, final accounts,
outstanding, analysis reports, cash count, bill print, amount in words, Master sync of the new fields."""
import datetime as dt
import json
from decimal import Decimal as D

from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from core.calc import LineInput, calc_bill
from core.words import rupees_in_words
from masters.models import Ledger, system_ledger
from posting.models import LedgerPosting, StockMovement
from reports import analysis as an
from reports import books, gst
from reports.checks import check_vouchers
from sync.models import Outbox
from sync.tests import BILLER, MASTER, TODAY, sale_data, world
from vouchers.models import CashCount, Voucher
from vouchers.services import BillError, cancel_voucher, create_purchase, create_voucher, edit_voucher


def bal(ledger, company=None):
    qs = LedgerPosting.objects.filter(ledger=ledger)
    if company:
        qs = qs.filter(company=company)
    return sum((p.debit - p.credit for p in qs), D("0"))


def stock_of(item):
    return item.opening_stock + sum((m.qty for m in StockMovement.objects.filter(item=item)), D("0"))


class CalcTests(TestCase):
    def test_discount_and_other_after_tax_then_round_off(self):
        lines = [LineInput(D("2"), D("420"), D("400"), D("5"))]
        r = calc_bill(lines, True, False, True, D("10.40"), D("25"))
        self.assertEqual((r.gross, r.discount, r.other), (D("840.00"), D("10.40"), D("25.00")))
        self.assertEqual((r.round_off, r.total), (D("0.40"), D("855.00")))  # 854.60 rounded
        self.assertEqual(calc_bill(lines, True, False, True).total, D("840.00"))  # unchanged without them

    def test_words(self):
        self.assertEqual(rupees_in_words(D("125050.50")),
                         "One Lakh Twenty Five Thousand Fifty Rupees and Fifty Paise Only")
        self.assertEqual(rupees_in_words(D("10000000")), "One Crore Rupees Only")
        self.assertEqual(rupees_in_words(D("0")), "Zero Rupees Only")


@MASTER
class Base(TestCase):
    def setUp(self):
        world(self)
        self.user.is_superuser = self.user.is_staff = True
        self.user.save()
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})
        self.mill = Ledger.objects.create(name="Kangeyam Oil Mill", klass="SUPPLIERS", state_code="33",
                                          gstin="33AAACK1234K1Z5")

    def make(self, vtype, **kw):
        return create_voucher(self.c, vtype, sale_data(**kw), terminal_code="M", username="x")

    def sale(self, **kw):
        return self.make(Voucher.SALE, **kw)


class DiscountChargesTests(Base):
    def test_sale_with_discount_and_freight_posts_to_own_ledgers(self):
        v = self.sale(party_id=str(self.selvi.id), lines=[{"item_id": str(self.oil.id), "qty": "2"}],
                      discount="40", other_charges="15", vehicle_no="tn 45 ab 1234", eway_bill_no="E1",
                      payments=[{"mode": "CREDIT", "amount": "815"}])
        self.assertEqual((v.total, v.discount, v.other_charges, v.vehicle_no), (D("815.00"), D("40.00"), D("15.00"),
                                                                                 "TN 45 AB 1234"))
        self.assertEqual(bal(self.selvi), D("815.00"))
        self.assertEqual(bal(system_ledger("DISC_ALLOWED")), D("40.00"))
        self.assertEqual(bal(system_ledger("CHARGES_COLLECTED")), D("-15.00"))
        self.assertEqual(check_vouchers(self.c), [])

    def test_purchase_discount_received_and_freight_paid(self):
        v = self.make(Voucher.PURCHASE, party_id=str(self.mill.id), include_tax=False, round_off=False,
                      lines=[{"item_id": str(self.oil.id), "qty": "10", "rate1": "380"}], discount="90",
                      other_charges="100", payments=[{"mode": "CREDIT", "amount": "4000"}])
        self.assertEqual(v.total, D("4000.00"))  # 3990 - 90 + 100
        self.assertEqual(bal(system_ledger("DISC_RECEIVED")), D("-90.00"))
        self.assertEqual(bal(system_ledger("CHARGES_PAID")), D("100.00"))
        self.assertEqual(bal(self.mill), D("-4000.00"))
        self.assertEqual(check_vouchers(self.c), [])

    def test_bad_discount_refused(self):
        line = [{"item_id": str(self.oil.id), "qty": "1"}]
        for bad, msg in (("-5", "negative"), ("abc", "not a number"), ("500", "more than the bill")):
            with self.assertRaisesMessage(BillError, msg):
                self.sale(lines=line, discount=bad)


class ReturnTests(Base):
    def credit_sale(self, qty="5"):
        return self.sale(party_id=str(self.selvi.id), lines=[{"item_id": str(self.oil.id), "qty": qty}],
                         payments=[{"mode": "CREDIT", "amount": str(D(qty) * 420)}])

    def test_sales_return_brings_stock_back_and_credits_customer(self):
        bill = self.credit_sale()
        self.assertEqual(stock_of(self.oil), D("5"))
        r = self.make(Voucher.SALE_RETURN, party_id=str(self.selvi.id), against_id=str(bill.id),
                      lines=[{"item_id": str(self.oil.id), "qty": "2", "rate": "420", "frozen": True}],
                      payments=[{"mode": "CREDIT", "amount": "840"}])
        self.assertTrue(r.number.startswith("C/SR/M/"))
        self.assertEqual((r.against_id, r.against_number), (bill.id, bill.number))
        self.assertEqual(stock_of(self.oil), D("7"))
        self.assertEqual(bal(self.selvi), D("1260.00"))  # 2100 - 840
        self.assertEqual(bal(system_ledger("SALES_RETURN")), D("800.00"))
        self.assertEqual(bal(system_ledger("CGST_OUT")) + bal(system_ledger("SGST_OUT")), D("-60.00"))  # 100 - 40
        self.assertEqual(check_vouchers(self.c), [])

    def test_cash_refund_leaves_cash(self):
        self.sale(lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        self.make(Voucher.SALE_RETURN, lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        self.assertEqual(bal(system_ledger("CASH")), D("0.00"))

    def test_cannot_return_more_than_sold_or_for_another_customer(self):
        bill = self.credit_sale("3")
        self.make(Voucher.SALE_RETURN, party_id=str(self.selvi.id), against_id=str(bill.id),
                  lines=[{"item_id": str(self.oil.id), "qty": "2"}], payments=[{"mode": "CREDIT", "amount": "840"}])
        with self.assertRaisesMessage(BillError, "only 1 left to return"):
            self.make(Voucher.SALE_RETURN, party_id=str(self.selvi.id), against_id=str(bill.id),
                      lines=[{"item_id": str(self.oil.id), "qty": "2"}], payments=[{"mode": "CREDIT", "amount": "840"}])
        with self.assertRaisesMessage(BillError, "choose the same customer"):
            self.make(Voucher.SALE_RETURN, party_id=str(self.blr.id), against_id=str(bill.id),
                      lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        with self.assertRaisesMessage(BillError, "is not on bill"):
            self.make(Voucher.SALE_RETURN, party_id=str(self.selvi.id), against_id=str(bill.id),
                      lines=[{"item_id": str(self.gnut.id), "qty": "1"}], payments=[{"mode": "CREDIT", "amount": "1"}])

    def test_editing_a_return_does_not_count_itself(self):
        bill = self.credit_sale("3")
        r = self.make(Voucher.SALE_RETURN, party_id=str(self.selvi.id), against_id=str(bill.id),
                      lines=[{"item_id": str(self.oil.id), "qty": "3"}], payments=[{"mode": "CREDIT", "amount": "1260"}])
        edit_voucher(r, sale_data(party_id=str(self.selvi.id), against_id=str(bill.id),
                                  lines=[{"item_id": str(self.oil.id), "qty": "3"}],
                                  payments=[{"mode": "CREDIT", "amount": "1260"}]), terminal_code="M", username="x")

    def test_purchase_return_sends_stock_back_and_reverses_itc(self):
        p = self.make(Voucher.PURCHASE, party_id=str(self.mill.id), include_tax=False, round_off=False,
                      lines=[{"item_id": str(self.oil.id), "qty": "10", "rate1": "380"}],
                      payments=[{"mode": "CREDIT", "amount": "3990"}])
        r = self.make(Voucher.PURCHASE_RETURN, party_id=str(self.mill.id), against_id=str(p.id), include_tax=False,
                      round_off=False, lines=[{"item_id": str(self.oil.id), "qty": "4", "rate1": "380"}],
                      payments=[{"mode": "CREDIT", "amount": "1596"}])
        self.assertTrue(r.number.startswith("C/PR/M/"))
        self.assertEqual(stock_of(self.oil), D("16"))
        self.assertEqual(bal(self.mill), D("-2394.00"))
        out = gst.gstr3b(self.c, TODAY.replace(day=1), TODAY)
        self.assertEqual(out.itc.taxable, D("2280.00"))  # 3800 - 1520
        self.assertEqual(check_vouchers(self.c), [])

    def test_gstr1_credit_notes(self):
        reg = Ledger.objects.create(name="Chennai Traders", gstin="33AAACC1111C1Z1", state_code="33", klass="CUSTOMERS")
        b1 = self.sale(party_id=str(reg.id), lines=[{"item_id": str(self.oil.id), "qty": "2"}],
                       payments=[{"mode": "CREDIT", "amount": "840"}])
        self.make(Voucher.SALE_RETURN, party_id=str(reg.id), against_id=str(b1.id),
                  lines=[{"item_id": str(self.oil.id), "qty": "1"}], payments=[{"mode": "CREDIT", "amount": "420"}])
        self.sale(lines=[{"item_id": str(self.oil.id), "qty": "3"}])
        self.make(Voucher.SALE_RETURN, lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        r = gst.gstr1(self.c, TODAY.replace(day=1), TODAY)
        self.assertEqual([x["tax"].taxable for x in r.cdnr], [D("400.00")])
        self.assertEqual(sum((x["tax"].taxable for x in r.b2cs), D("0")), D("800.00"))  # 1200 - 400 netted
        self.assertEqual(sum((x["qty"] for x in r.hsn), D("0")), D("3"))  # 5 sold - 2 returned
        self.assertEqual({x["kind"] for x in r.docs}, {"Credit notes", "Invoices for outward supply"})
        j = gst.gstr1_json(self.c, r, TODAY.replace(day=1))
        self.assertEqual(j["cdnr"][0]["nt"][0]["ntty"], "C")
        self.assertEqual(j["b2cs"][0]["txval"], 800.0)
        self.assertEqual(gst.gstr3b(self.c, TODAY.replace(day=1), TODAY).outward.taxable, D("1200.00"))  # 2000 sold - 800 returned

    def test_returns_reach_master_from_counter(self):
        bill_data = sale_data(party_id=str(self.selvi.id), lines=[{"item_id": str(self.oil.id), "qty": "2"}],
                              discount="20", other_charges="0", payments=[{"mode": "CREDIT", "amount": "820"}])
        with BILLER:
            bill = create_voucher(self.c, Voucher.SALE, bill_data, terminal_code="T3", username="ravi")
            create_voucher(self.c, Voucher.SALE_RETURN, sale_data(
                party_id=str(self.selvi.id), against_id=str(bill.id), lines=[{"item_id": str(self.oil.id), "qty": "1"}],
                payments=[{"mode": "CREDIT", "amount": "420"}]), terminal_code="T3", username="ravi")
        docs = [{"type": r.doc_type, "id": str(r.doc_id), "rev": r.rev, "payload": r.payload}
                for r in Outbox.objects.order_by("id")]
        Voucher.objects.all().delete()
        res = self.client.post("/api/sync/push", json.dumps({"docs": docs}), content_type="application/json",
                               HTTP_X_TERMINAL_CODE="T3", HTTP_X_TERMINAL_SECRET="s3").json()["results"]
        self.assertEqual([x["status"] for x in res], ["ok", "ok"], res)
        mb = Voucher.objects.get(vtype=Voucher.SALE)
        mr = Voucher.objects.get(vtype=Voucher.SALE_RETURN)
        self.assertEqual((mb.discount, mb.total, mr.against_id), (D("20.00"), D("820.00"), mb.id))
        self.assertEqual(bal(self.selvi), D("400.00"))
        self.assertEqual(check_vouchers(self.c), [])


class BooksTests(Base):
    def setUp(self):
        super().setUp()
        self.make(Voucher.PURCHASE, party_id=str(self.mill.id), include_tax=False, round_off=False,
                  lines=[{"item_id": str(self.oil.id), "qty": "10", "rate1": "300"}],
                  payments=[{"mode": "CREDIT", "amount": "3150"}])
        self.sale(party_id=str(self.selvi.id), lines=[{"item_id": str(self.oil.id), "qty": "5"}], discount="10",
                  payments=[{"mode": "CREDIT", "amount": "2090"}])
        self.sale(lines=[{"item_id": str(self.gnut.id), "qty": "1"}])
        from masters.models import LedgerOpening

        LedgerOpening.objects.create(ledger=self.selvi, company=self.c, fy=self.fy, amount=D("500"))  # one-sided

    def test_trial_balance_and_balance_sheet_always_balance(self):
        start = books.fy_bounds(TODAY)[0]
        tb = books.trial_balance(self.c, start, TODAY)
        t = tb.totals()
        self.assertEqual(t["closing_dr"], t["closing_cr"])
        self.assertEqual(t["debit"], t["credit"])
        self.assertIn("Difference in opening balances", [r.name for r in tb.extra])  # the one-sided 500 shows
        for r in tb.rows:
            self.assertEqual(r.opening + r.debit - r.credit, r.closing, r.name)
        bs = books.balance_sheet(self.c, TODAY)
        self.assertEqual(bs.total_assets, bs.total_liabilities)

    def test_profit_and_loss(self):
        pl = books.profit_and_loss(self.c, books.fy_bounds(TODAY)[0], TODAY)
        sales = D("2000.00") + D("1066.67")  # taxable of the two bills
        self.assertEqual(pl.total_sales, sales)
        self.assertEqual(pl.total_purchases, D("3000.00"))
        self.assertEqual(pl.total_expenses, books.money(D("10") + pl.expenses[0][1] - D("10")) if pl.expenses else D("0"))
        self.assertEqual(pl.net_profit, pl.gross_profit + pl.total_incomes - pl.total_expenses)
        bs = books.balance_sheet(self.c, TODAY)
        self.assertEqual(bs.net_profit, pl.net_profit)

    def test_outstanding_ageing(self):
        rows = an.outstanding(self.c, TODAY, "receivable")
        selvi = next(p for p in rows if p.ledger == self.selvi)
        self.assertEqual((selvi.bills_due, selvi.balance, selvi.on_account), (D("2090.00"), D("2590.00"), D("500.00")))
        self.assertEqual(selvi.ages[0], D("2090.00"))
        pay = an.outstanding(self.c, TODAY, "payable")
        self.assertEqual(next(p for p in pay if p.ledger == self.mill).balance, D("3150.00"))

    def test_sales_analysis_and_stock_period(self):
        rows = an.analysis(self.c, TODAY, TODAY, "item")
        oil = next(r for r in rows if r.key == "101")
        self.assertEqual((oil.qty, oil.taxable), (D("5"), D("2000.00")))
        self.assertTrue(oil.cost > 0)
        sp = {r.key: r for r in an.stock_period(self.c, TODAY, TODAY)}
        self.assertEqual((sp["101"].open_qty, sp["101"].in_qty, sp["101"].out_qty, sp["101"].close_qty),
                         (D("10"), D("10"), D("5"), D("15")))
        card = an.bin_card(self.c, self.oil, TODAY, TODAY)
        self.assertEqual((card["opening"], card["closing"], len(card["rows"])), (D("10"), D("15"), 2))

    def test_every_report_screen_prints_and_exports(self):
        urls = ["/reports/trial-balance/", "/reports/trial-balance/?by=class", "/reports/profit-loss/",
                "/reports/balance-sheet/", "/reports/outstanding/", "/reports/outstanding/?view=bills&kind=payable",
                "/reports/sales-analysis/", "/reports/sales-analysis/?by=pay", "/reports/sales-analysis/?kind=purchases",
                "/reports/cash-book/", "/reports/cash-book/?view=detail", "/reports/stock-period/",
                f"/reports/stock-period/?item={self.oil.id}", "/reports/tax/", "/reports/tax/?tab=month",
                "/reports/find/?q=selvi&min=1&max=x", "/reports/find/?from=garbage", "/cash-count/",
                "/gst/?tab=credit", "/gst/?export=json"]
        for u in urls:
            for extra in ("", "print=1", "export=csv"):
                if extra and "export" in u:
                    continue
                full = u + (("&" if "?" in u else "?") + extra if extra else "")
                self.assertEqual(self.client.get(full).status_code, 200, full)
        for name in ("billing", "purchase", "sales_return", "purchase_return"):
            self.assertEqual(self.client.get(reverse(f"biller:{name}")).status_code, 200, name)
        bill = Voucher.objects.filter(vtype=Voucher.SALE, party=self.selvi).first()
        r = self.client.get(reverse("biller:api_bill") + f"?vtype=SALE_RETURN&number={bill.seq}").json()
        self.assertEqual((r["number"], r["lines"][0]["qty"]), (bill.number, "5.000"))
        csv = self.client.get("/reports/trial-balance/?export=csv").content.decode("utf-8-sig")
        self.assertIn("Trial Balance", csv)
        self.assertIn("Selvi", csv)

    def test_cash_count(self):
        self.client.post("/cash-count/", {"date": TODAY.isoformat(), "n500": "2", "n100": "1", "coins": "7.50"})
        cc = CashCount.objects.get(company=self.c, date=TODAY)
        self.assertEqual(cc.counted, D("1107.50"))
        self.assertEqual(cc.book_cash, D("1120.00"))  # the cash sale
        self.assertEqual(cc.difference, D("-12.50"))

    def test_bill_print_formats(self):
        v = Voucher.objects.filter(vtype=Voucher.SALE).first()
        self.c.print_copies, self.c.fssai_no = 2, "12345678901234"
        self.c.save()
        for fmt in ("80MM", "A5", "A4"):
            html = self.client.get(reverse("biller:print", args=[v.id]) + f"?format={fmt}").content.decode()
            self.assertIn("Rupees", html)
            self.assertIn("12345678901234", html)
        html = self.client.get(reverse("biller:print", args=[v.id]) + "?format=A4").content.decode()
        self.assertEqual(html.count("DUPLICATE"), 1)


class ToolsTests(Base):
    def test_item_class_ledger_splits_sales(self):
        from masters.models import ItemClassLedger

        oil_sales = Ledger.objects.create(name="Oil sales", klass="SALES")
        self.oil.klass = "OIL"
        self.oil.save()
        ItemClassLedger.objects.create(company=self.c, klass="oil", sales_ledger=oil_sales)
        self.sale(lines=[{"item_id": str(self.oil.id), "qty": "1"}, {"item_id": str(self.gnut.id), "qty": "1"}])
        self.assertEqual(bal(oil_sales), D("-400.00"))
        self.assertEqual(bal(system_ledger("SALES")), D("-1066.67"))
        self.assertEqual(check_vouchers(self.c), [])
        pl = books.profit_and_loss(self.c, TODAY, TODAY)
        self.assertEqual({l.name for l, _ in pl.sales}, {"Oil sales", "Sales"})

    def test_merge_ledgers_moves_bills_and_balance(self):
        from accounts_ui.tools_views import merge_ledgers
        from sync.models import LedgerMerge

        dup = Ledger.objects.create(name="Selvi (2)", mobile="", klass="CUSTOMERS", city="Erode")
        self.sale(party_id=str(dup.id), lines=[{"item_id": str(self.oil.id), "qty": "1"}],
                  payments=[{"mode": "CREDIT", "amount": "420"}])
        merge_ledgers(dup, self.selvi)
        dup.refresh_from_db()
        self.assertFalse(dup.is_active)
        self.assertEqual(bal(self.selvi), D("420.00"))
        self.assertEqual(bal(dup), D("0"))
        self.assertEqual(LedgerMerge.objects.get(from_id=dup.id).into, self.selvi)
        with self.assertRaisesMessage(BillError, "System ledgers"):
            merge_ledgers(self.selvi, system_ledger("SALES"))
        with self.assertRaisesMessage(BillError, "Bank and cash"):
            merge_ledgers(self.bank, self.selvi)

    def test_bank_statement_upload(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from accounts_ui.tools_views import parse_statement

        text = ("HDFC BANK statement\nDate,Narration,Chq./Ref.No.,Withdrawal Amt.,Deposit Amt.,Closing Balance\n"
                "01/12/26,UPI-SELVI-OKAXIS,1,,\"1,000.00\",5000\n02/12/26,EB BILL,2,250.00,,4750\nbad,row,,,,\n")
        rows = parse_statement(text)
        self.assertEqual([(r["out"], r["in"]) for r in rows], [(D("0"), D("1000.00")), (D("250.00"), D("0"))])
        r = self.client.post(reverse("accounts:bank_upload"), {"bank": str(self.bank.id),
                                                                "file": SimpleUploadedFile("s.csv", text.encode())})
        self.assertContains(r, "UPI-SELVI")
        eb = Ledger.objects.create(name="Electricity", klass="EXPENSES")
        self.client.post(reverse("accounts:bank_upload"), {
            "step": "save", "bank": str(self.bank.id), "count": "2",
            "d0": rows[0]["date"].isoformat(), "a0": "1000.00", "dc0": "C", "l0": str(self.selvi.id), "n0": "UPI",
            "d1": rows[1]["date"].isoformat(), "a1": "250.00", "dc1": "D", "l1": str(eb.id), "n1": "EB"})
        self.assertEqual(bal(self.bank), D("750.00"))
        self.assertEqual(bal(self.selvi), D("-1000.00"))
        self.assertEqual(bal(eb), D("250.00"))

    def test_receipt_print_backup_and_password(self):
        from vouchers.services import create_day_entry

        v = create_day_entry(self.c, {"date": TODAY.isoformat(), "entry_code": "CASH", "lines": [
            {"ledger_id": str(self.selvi.id), "amount": "1500", "dc": "C"}]}, terminal_code="M", username="x")
        html = self.client.get(reverse("accounts:entry_print", args=[v.id])).content.decode()
        self.assertIn("RECEIPT", html)
        self.assertIn("One Thousand Five Hundred Rupees Only", html)
        from unittest import mock

        with mock.patch("accounts_ui.tools_views.make_backup", return_value=mock.MagicMock()) as mb:
            r = self.client.post(reverse("accounts:backup"))
        self.assertEqual((r.status_code, mb.call_count), (302, 1))
        r = self.client.post("/password/", {"old_password": "x", "new_password1": "Merdiban#2026",
                                            "new_password2": "Merdiban#2026"})
        self.assertEqual(r.status_code, 302)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Merdiban#2026"))


class BackupFileTests(TransactionTestCase):
    """The copy itself (outside a test transaction, as on the real Master)."""

    def test_sqlite_backup_is_a_real_database(self):
        import tempfile

        from accounts_ui.tools_views import make_backup

        with tempfile.TemporaryDirectory() as tmp, self.settings(VAR_DIR=tmp):
            path = make_backup()
            self.assertTrue(path.read_bytes().startswith(b"SQLite format 3"))
