"""Reports carried over from the legacy menus: bill-wise register, receipts / payments, party x month,
rate x month, month-wise ledger grid, Trial Balance year comparison, production report."""
import datetime as dt
from decimal import Decimal as D

from django.db.models import Sum
from django.test import TestCase

from core.fy import fy_bounds
from reports import books
from reports import legacy_reports as lr
from reports.test_review_dashboard import admin_login
from sync.tests import MASTER, TODAY, sale_data, world
from vouchers.models import Voucher
from vouchers.services import (cancel_voucher, create_conversion, create_day_entry, create_purchase, create_sale)

CREDIT = [{"mode": "CREDIT", "amount": "840"}]


@MASTER
class LegacyReportTests(TestCase):
    def setUp(self):
        world(self)
        admin_login(self)
        k = dict(terminal_code="M", username="x")
        oil = lambda q: [{"item_id": str(self.oil.id), "qty": str(q)}]  # noqa: E731
        self.cash = create_sale(self.c, sale_data(lines=oil(1)), **k)                                   # 420 cash
        self.credit = create_sale(self.c, sale_data(party_id=str(self.selvi.id), lines=oil(2), payments=CREDIT), **k)
        self.est = create_sale(self.c, sale_data(is_estimate=True, lines=oil(1)), **k)                  # estimate cash
        gone = create_sale(self.c, sale_data(lines=oil(1)), **k)
        cancel_voucher(gone, **k)                                                                       # never counted
        self.purchase = create_purchase(self.c, sale_data(include_tax=False, round_off=False, party_id=str(self.selvi.id),
                                                          lines=[{"item_id": str(self.oil.id), "qty": "1", "rate1": "360"}],
                                                          payments=[{"mode": "CREDIT", "amount": "378"}]), **k)
        create_day_entry(self.c, {"date": TODAY.isoformat(), "entry_code": "CASH", "lines": [
            {"ledger_id": str(self.selvi.id), "amount": "100", "dc": "C"}]}, **k)                       # receipt
        create_day_entry(self.c, {"date": TODAY.isoformat(), "entry_code": "CASH", "lines": [
            {"ledger_id": str(self.selvi.id), "amount": "30", "dc": "D"}]}, **k)                        # payment

    def test_bill_register_rows_totals_and_kinds(self):
        reg = lr.bill_register(self.c, TODAY, TODAY)
        self.assertEqual(len(reg.rows), 3)                                  # cancelled bill left out
        self.assertEqual(reg.total, D("420.00") + D("840.00") + D("420.00"))
        self.assertEqual({k: v[0] for k, v in reg.by_kind.items()},
                         {"Cash": 1, "Credit": 1, "Estimate cash": 1, "Estimate credit": 0, "Return": 0})
        self.assertEqual(sum(r.taxable + r.tax + r.round_off for r in reg.rows), reg.total)
        self.assertEqual(len(lr.bill_register(self.c, TODAY, TODAY, estimates="no").rows), 2)
        self.assertEqual(len(lr.bill_register(self.c, TODAY, TODAY, estimates="only").rows), 1)
        self.assertEqual(len(lr.bill_register(self.c, TODAY, TODAY, q="selvi").rows), 1)
        self.assertEqual(lr.bill_register(self.c, TODAY, TODAY, kind="purchases").total, D("378.00"))
        self.assertEqual([r.kind for r in lr.bill_register(self.c, TODAY, TODAY, bill_kind="Credit").rows], ["Credit"])
        self.assertEqual(len(lr.bill_register(self.c, TODAY, TODAY, bill_kind="Estimate cash").rows), 1)
        self.assertEqual(lr.bill_register(self.c, TODAY, TODAY, bill_kind="Return").rows, [])
        self.assertEqual(self.client.get("/reports/bill-register/?bk=Credit").status_code, 200)
        self.assertEqual(self.client.get("/reports/bill-register/?bk=junk").status_code, 200)

    def test_receipts_and_payments(self):
        rec = lr.day_entry_lines(self.c, TODAY, TODAY, "C")
        pay = lr.day_entry_lines(self.c, TODAY, TODAY, "D")
        self.assertEqual([(l.amount, l.mode) for l in rec], [(D("100.00"), "Cash")])
        self.assertEqual([l.amount for l in pay], [D("30.00")])
        self.assertEqual(len(lr.day_entry_lines(self.c, TODAY, TODAY, "")), 2)
        self.assertEqual(len(lr.day_entry_lines(self.c, TODAY, TODAY, "", self.blr)), 0)

    def test_party_month_matrix_adds_up_to_the_vouchers(self):
        start = fy_bounds(TODAY)[0]
        months, rows = lr.party_month_matrix(self.c, start, "sales")
        want = Voucher.objects.filter(company=self.c, vtype="SALE", status="ACTIVE").aggregate(s=Sum("total"))["s"]
        self.assertEqual(sum((r[2] for r in rows), D("0")), want)
        i = months.index(TODAY.replace(day=1))
        self.assertEqual(sum((r[1][i] for r in rows), D("0")), want)       # all of it in this month
        self.assertEqual({r[0]: r[2] for r in rows}, {"Selvi": D("840.00"), "Cash bills": D("840.00")})
        self.assertEqual([r[2] for r in rows], sorted((r[2] for r in rows), reverse=True))   # biggest first

    def test_rate_month_matrix_adds_up_to_the_gst_return(self):
        start = fy_bounds(TODAY)[0]
        rates, months, cells = lr.rate_month_matrix(self.c, start, "sales")
        self.assertEqual(rates, [D("5")])
        x = cells[(TODAY.replace(day=1), D("5"))]
        v = Voucher.objects.filter(company=self.c, vtype="SALE", status="ACTIVE").aggregate(
            t=Sum("taxable"), c=Sum("cgst"), s=Sum("sgst"))
        self.assertEqual((x["taxable"], x["cgst"], x["sgst"]), (v["t"], v["c"], v["s"]))

    def test_month_grid_opening_plus_moves_is_closing(self):
        start = fy_bounds(TODAY)[0]
        months, rows = lr.monthly_ledger_summary(self.c, start)
        self.assertTrue(rows)
        for r in rows:
            self.assertEqual(r.opening + sum(r.debit) - sum(r.credit), r.closing, r.name)
        only = lr.monthly_ledger_summary(self.c, start, klass="CUSTOMERS")[1]
        self.assertTrue(only and all(r.klass == "CUSTOMERS" for r in only))
        self.assertEqual([r.name for r in lr.monthly_ledger_summary(self.c, start, ledger_ids={self.selvi.id})[1]], ["Selvi"])

    def test_tb_compare_matches_trial_balance(self):
        start = fy_bounds(TODAY)[0]
        tb = books.trial_balance(self.c, start, fy_bounds(TODAY)[1])
        got = {r.ledger.id: r for r in lr.tb_compare(self.c, start)}
        for r in tb.rows:
            self.assertEqual(got[r.ledger.id].this_year, r.closing, r.name)
            self.assertEqual(got[r.ledger.id].last_year, D("0"))

    def test_production_summary(self):
        create_conversion(self.c, {"date": TODAY.isoformat(), "lines": [
            {"item_id": str(self.gnut.id), "qty": "1", "direction": "OUT"},
            {"item_id": str(self.oil.id), "qty": "5", "direction": "IN"}]}, terminal_code="M", username="x")
        rows = {r.item.code: r for r in lr.production_summary(self.c, TODAY, TODAY)}
        self.assertEqual((rows["101"].produced, rows["101"].consumed), (D("5"), D("0")))
        self.assertEqual((rows["104"].produced, rows["104"].consumed), (D("0"), D("1")))
        self.assertEqual(rows["101"].produced_value, rows["104"].consumed_value)    # cost moves from input to output
        self.assertEqual(lr.production_summary(self.c, TODAY - dt.timedelta(days=5), TODAY - dt.timedelta(days=1)), [])

    def test_ledger_print_lists_each_active_ledger_with_its_statement(self):
        r = self.client.get("/reports/ledger-print/", {"from": TODAY.isoformat(), "to": TODAY.isoformat()})
        self.assertEqual(r.status_code, 200)
        titles = [t["title"] for t in r.context["tables"]]
        self.assertIn("Selvi", titles)
        self.assertNotIn("Bangalore Foods", titles)                         # no opening balance, no entries
        t = next(t for t in r.context["tables"] if t["title"] == "Selvi")
        self.assertEqual(t["rows"][0].get("cells")[2], "Opening balance")
        closing = t["foot"][0][5]
        self.assertEqual(closing, books.trial_balance(self.c, TODAY, TODAY).rows[[x.name for x in
                         books.trial_balance(self.c, TODAY, TODAY).rows].index("Selvi")].closing)
        only = self.client.get("/reports/ledger-print/", {"from": TODAY.isoformat(), "to": TODAY.isoformat(), "klass": "SUPPLIERS"})
        self.assertNotIn("Selvi", [t["title"] for t in only.context["tables"]])

    def test_stock_report_also_values_stock_at_the_selling_rate_like_the_old_statements(self):
        from reports import services as rep
        rows = {r.item.code: r for r in rep.stock_report(self.c, TODAY)}
        oil = rows["101"]
        self.assertEqual(oil.value_sell, oil.closing * self.oil.rate)              # closing x selling rate (with GST)
        page = self.client.get("/reports/stock/")
        self.assertContains(page, "At selling rate")
        self.assertEqual(page.context["value_sell"], sum(r.value_sell for r in rows.values()))

    def test_every_page_renders_prints_and_exports(self):
        urls = ["/reports/bill-register/", "/reports/bill-register/?kind=purchases&est=only&counter=M&q=x",
                "/reports/receipts/", "/reports/receipts/?dir=D", "/reports/receipts/?dir=",
                "/reports/party-month/", "/reports/party-month/?kind=purchases",
                "/reports/rate-month/", "/reports/rate-month/?kind=purchases",
                "/reports/ledger-months/", "/reports/ledger-months/?klass=CUSTOMERS&view=debit&q=sel",
                "/reports/tb-compare/", "/reports/production/", "/reports/ledger-print/", "/reports/ledger-print/?klass=CUSTOMERS&order=code"]
        for u in urls:
            r = self.client.get(u)
            self.assertEqual(r.status_code, 200, u)
            sep = "&" if "?" in u else "?"
            self.assertEqual(self.client.get(u + sep + "print=1").status_code, 200, u)
            csv = self.client.get(u + sep + "export=csv")
            self.assertEqual(csv.status_code, 200, u)
            self.assertIn("text/csv", csv["Content-Type"])
        for junk in ["?to=garbage", "?from=x&to=y", "?kind=zzz", "?klass=ZZZ", "?view=zz", "?dir=zz", "?party=nope"]:
            for base in ("bill-register", "receipts", "party-month", "rate-month", "ledger-months", "tb-compare", "production", "ledger-print"):
                self.assertEqual(self.client.get(f"/reports/{base}/{junk}").status_code, 200, (base, junk))
        self.assertContains(self.client.get("/reports/bill-register/"), "Sales register")


@MASTER
class HsnSummaryLikeTheOldProgramTests(TestCase):
    """HSN summary: split into registered (B2B) and unregistered (B2C) customers, quantity in the base unit (litres)."""

    def setUp(self):
        world(self)
        admin_login(self)
        self.oil.formula, self.oil.hsn = D("16.5"), "1515"
        self.oil.save()
        k = dict(terminal_code="M", username="x")
        create_sale(self.c, sale_data(party_id=str(self.blr.id), lines=[{"item_id": str(self.oil.id), "qty": "2"}]), **k)
        create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]), **k)

    def test_rows_are_split_by_customer_type_and_counted_in_litres(self):
        from reports import gst
        r = gst.gstr1(self.c, TODAY, TODAY)
        rows = {x["kind"]: x for x in r.hsn}
        self.assertEqual(set(rows), {"B2B", "B2C"})
        self.assertEqual((rows["B2B"]["hsn"], rows["B2B"]["uqc"], rows["B2B"]["qty"]), ("1515", "LTR", D("33.0")))
        self.assertEqual(rows["B2C"]["qty"], D("16.5"))
        self.assertEqual(rows["B2B"]["desc"], "GINGELLY OIL 1L")

    def test_json_has_hsn_b2b_and_hsn_b2c_with_the_item_description(self):
        from reports import gst
        doc = gst.gstr1_json(self.c, gst.gstr1(self.c, TODAY, TODAY), TODAY)
        self.assertEqual(set(doc["hsn"]), {"hsn_b2b", "hsn_b2c"})
        b2b = doc["hsn"]["hsn_b2b"][0]
        self.assertEqual((b2b["num"], b2b["hsn_sc"], b2b["uqc"], b2b["qty"], b2b["user_desc"]), (1, "1515", "LTR", 33.0, "GINGELLY OIL 1L"))
        self.assertEqual(doc["hsn"]["hsn_b2c"][0]["num"], 1)

    def test_an_item_without_a_formula_keeps_its_own_unit_and_the_tab_and_csv_show_the_customer_type(self):
        self.oil.formula = D("0")
        self.oil.save()
        from reports import gst
        self.assertEqual({(x["kind"], x["uqc"]) for x in gst.gstr1(self.c, TODAY, TODAY).hsn}, {("B2B", "NOS"), ("B2C", "NOS")})
        page = self.client.get("/gst/", {"tab": "hsn", "month": TODAY.strftime("%Y-%m")})
        self.assertContains(page, "Registered (B2B)")
        self.assertContains(page, "Unregistered (B2C)")
        csv = self.client.get("/gst/", {"tab": "hsn", "month": TODAY.strftime("%Y-%m"), "export": "hsn"})
        self.assertIn("Customers,HSN,UQC", csv.content.decode())
