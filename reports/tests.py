"""Whole-app consistency: realistic dummy business, then every check and every screen.

If a screen counts the wrong thing, or a page crashes on odd input, these fail.
"""
import datetime as dt
import uuid
from decimal import Decimal as D
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db.models import Sum
from django.test import TestCase, override_settings
from django.utils import timezone

from masters.models import Company, Item, Ledger, system_ledger
from reports import services as rep
from reports.checks import check_all
from vouchers.models import Voucher

MASTER = override_settings(MERDIBAN_MODE="master")
TODAY = timezone.localdate()


@MASTER
class WholeBooksTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=StringIO())
        call_command("seed_dummy", "--days", "12", stdout=StringIO())

    def setUp(self):
        self.admin = get_user_model().objects.get(username="admin")
        self.client.force_login(self.admin)
        self.c = Company.objects.get(code="C")
        self.client.post("/company/", {"company": str(self.c.id)})

    def test_every_check_passes(self):
        self.assertEqual(check_all(days=13), [])

    def test_dashboard_matches_books(self):
        ctx = self.client.get("/").context
        bills = Voucher.objects.filter(company=self.c, date=TODAY, vtype="SALE", status="ACTIVE")
        self.assertEqual(ctx["bill_count"], bills.count())
        self.assertEqual(ctx["sales_total"] or 0, bills.aggregate(s=Sum("total"))["s"] or 0)
        book = rep.day_book([self.c], TODAY)
        self.assertEqual((ctx["book"].opening, ctx["book"].closing), (book.opening, book.closing))
        paid = sum((v for v in ctx["by_mode"].values()), D("0"))
        self.assertEqual(paid, ctx["sales_total"] or 0)  # cash + bank + credit = sales

    def test_screens_show_the_same_numbers(self):
        book = rep.day_book([self.c], TODAY)
        self.assertContains(self.client.get("/reports/daybook/"), str(book.closing))
        cash = system_ledger("CASH")
        r = self.client.get("/reports/statement/", {"ledger": str(cash.id)})
        self.assertEqual(r.context["st"].closing, book.closing)  # Day Book = Cash in hand statement
        stock = rep.stock_report(self.c)
        r = self.client.get("/reports/stock/")
        self.assertEqual(r.context["value_ex"], sum(x.value_ex for x in stock))
        month = TODAY.strftime("%Y-%m")
        g = self.client.get("/gst/", {"tab": "gstr1", "month": month}).context["r"]
        reg = self.client.get("/gst/", {"tab": "sales", "month": month}).context["total"]
        self.assertEqual(g.totals.taxable, reg.taxable)
        lst = self.client.get("/vouchers/", {"type": "SALE", "from": TODAY.replace(day=1), "to": TODAY}).context
        self.assertEqual(lst["total"], Voucher.objects.filter(company=self.c, vtype="SALE", status="ACTIVE",
                                                               date__gte=TODAY.replace(day=1)).aggregate(
            s=Sum("total"))["s"])

    def test_every_page_opens_for_every_voucher_type(self):
        urls = ["/", "/items/", "/items/new/", "/ledgers/", "/ledgers/new/", "/vouchers/", "/day-entry/", "/recipes/",
                "/conversion/", "/stock-tally/", "/reports/daybook/", "/reports/daybook/?scope=all",
                "/reports/statement/", "/reports/stock/", "/reports/overrides/", "/setup/companies/",
                "/setup/counters/", "/setup/users/", "/setup/companies/new/", "/setup/counters/new/",
                "/setup/users/new/", "/company/", "/search/?q=oil", "/reports/statement/ledgers/?q="]
        urls += [f"/gst/?tab={t}" for t in ("gstr1", "gstr3b", "hsn", "sales", "purchase")]
        for vtype, _ in Voucher.TYPES:
            v = Voucher.objects.filter(company=self.c, vtype=vtype).first()
            if v:
                urls.append(f"/vouchers/{v.id}/")
                urls.append(f"/vouchers/?type={vtype}")
        cancelled = Voucher.objects.filter(company=self.c, status="CANCELLED").first()
        if cancelled:
            urls.append(f"/vouchers/{cancelled.id}/")
        for led in Ledger.objects.all()[:15]:
            urls.append(f"/reports/statement/?ledger={led.id}")
        for item in Item.objects.filter(company=self.c)[:5]:
            urls += [f"/items/{item.id}/", f"/recipes/{item.id}/", f"/conversion/?item={item.id}&qty=16"]
        for u in urls:
            self.assertEqual(self.client.get(u).status_code, 200, u)

    def test_odd_input_never_crashes(self):
        junk = ["garbage", "2026-13-45", "-1", "", "'; drop table x;--", "9" * 30, str(uuid.uuid4())]
        for j in junk:
            for u, params in [("/reports/daybook/", {"date": j, "scope": j}),
                              ("/reports/statement/", {"ledger": j, "from": j, "to": j}),
                              ("/reports/stock/", {"upto": j}), ("/reports/overrides/", {"from": j, "to": j}),
                              ("/vouchers/", {"type": j, "from": j, "to": j, "terminal": j}),
                              ("/gst/", {"tab": j, "month": j}), ("/gst/", {"from": j, "to": j}),
                              ("/conversion/", {"item": j, "qty": j}), ("/day-entry/", {"date": j}),
                              ("/items/", {"q": j}), ("/ledgers/", {"q": j, "klass": j}), ("/search/", {"q": j}),
                              ("/reports/statement/ledgers/", {"q": j})]:
                r = self.client.get(u, params)
                self.assertLess(r.status_code, 500, f"{u} {params} -> {r.status_code}")
        for u in ["/vouchers/not-a-uuid/", f"/vouchers/{uuid.uuid4()}/", f"/items/{uuid.uuid4()}/"]:
            self.assertEqual(self.client.get(u).status_code, 404, u)

    def test_other_company_data_does_not_leak(self):
        a = Company.objects.get(code="A")
        other_bill = Voucher.objects.filter(company=a, vtype="SALE").first()
        other_item = Item.objects.filter(company=a).first()
        self.assertEqual(self.client.get(f"/vouchers/{other_bill.id}/").status_code, 404)
        self.assertEqual(self.client.get(f"/items/{other_item.id}/").status_code, 404)
        found = self.client.get("/search/", {"q": other_bill.number}).json()["results"]
        # (the "See all results for …" row repeats the query itself — that is not a record)
        self.assertFalse(any(other_bill.number in r["label"] for r in found if not r.get("all")))

    def test_repost_changes_nothing(self):
        before = {r["ledger_id"]: (r["d"], r["c"]) for r in
                  rep.LedgerPosting.objects.values("ledger_id").annotate(d=Sum("debit"), c=Sum("credit"))}
        call_command("repost_all", stdout=StringIO())
        after = {r["ledger_id"]: (r["d"], r["c"]) for r in
                 rep.LedgerPosting.objects.values("ledger_id").annotate(d=Sum("debit"), c=Sum("credit"))}
        self.assertEqual(before, after)
        self.assertEqual(check_all(), [])

    def test_check_books_command(self):
        out = StringIO()
        call_command("check_books", stdout=out)
        self.assertIn("every check passed", out.getvalue())
