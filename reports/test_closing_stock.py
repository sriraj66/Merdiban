"""A closing stock typed by the accountant (the old program's company "stkval") wins over the average-cost value."""
import datetime as dt
from decimal import Decimal as D

from django.test import TestCase

from core.fy import fy_bounds
from masters.models import ClosingStockValue
from reports import books
from reports.test_review_dashboard import admin_login
from sync.tests import MASTER, TODAY, sale_data, world
from vouchers.services import create_sale

K = dict(terminal_code="M", username="x")


@MASTER
class TypedClosingStockTests(TestCase):
    def setUp(self):
        world(self)
        admin_login(self)
        create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "2"}]), **K)
        self.start, self.end = fy_bounds(TODAY)
        self.computed = books.stock_value(self.c, TODAY, typed=False)

    def keep(self, value):
        return ClosingStockValue.objects.create(company=self.c, fy_start=self.start, value=D(value))

    def test_nothing_typed_means_the_calculated_value(self):
        self.assertGreater(self.computed, 0)
        self.assertEqual(books.stock_value(self.c, TODAY), self.computed)
        self.assertEqual(books.profit_and_loss(self.c, self.start, TODAY).closing_stock, self.computed)

    def test_typed_value_is_used_by_pl_and_balance_sheet_and_the_sheet_still_balances(self):
        self.keep("12345.60")
        self.assertEqual(books.profit_and_loss(self.c, self.start, TODAY).closing_stock, D("12345.60"))
        bs = books.balance_sheet(self.c, TODAY)
        self.assertEqual(next(l.amount for l in bs.assets if l.name == "Closing stock"), D("12345.60"))
        self.assertEqual(bs.total_assets, bs.total_liabilities)
        self.assertEqual(books.stock_value(self.c, TODAY, typed=False), self.computed)   # the calculated value stays available

    def test_it_is_next_years_opening_stock_but_not_a_mid_year_periods(self):
        self.keep("5000")
        next_year = books.profit_and_loss(self.c, self.end + dt.timedelta(days=1), self.end + dt.timedelta(days=30))
        self.assertEqual(next_year.opening_stock, D("5000.00"))
        mid = books.profit_and_loss(self.c, self.start + dt.timedelta(days=100), TODAY)
        self.assertEqual(mid.opening_stock, books.stock_value(self.c, self.start + dt.timedelta(days=99), typed=False))
        whole = books.profit_and_loss(self.c, self.start, TODAY)                     # starts on 1 April: opens on last year's
        self.assertEqual(whole.opening_stock, books.stock_value(self.c, self.start - dt.timedelta(days=1)))

    def test_screen_saves_clears_and_refuses(self):
        r = self.client.get("/reports/profit-loss/")
        self.assertContains(r, "Closing stock")
        self.assertContains(r, "Calculated from the items at average cost")
        back = "/reports/balance-sheet/"
        post = {"day": TODAY.isoformat(), "value": "7,500", "next": back}
        resp = self.client.post("/reports/closing-stock/", post, follow=True)
        self.assertContains(resp, "set to")
        self.assertEqual(ClosingStockValue.objects.get().value, D("7500.00"))
        self.assertContains(self.client.get("/reports/profit-loss/"), "Typed value in use")
        self.client.post("/reports/closing-stock/", {**post, "value": "9000"})          # again = update, not a second row
        self.assertEqual(ClosingStockValue.objects.get().value, D("9000.00"))
        for bad in ("abc", "-5", "nan", "inf", ""):
            self.client.post("/reports/closing-stock/", {**post, "value": bad})
        self.assertEqual(ClosingStockValue.objects.get().value, D("9000.00"))           # bad input changed nothing
        evil = self.client.post("/reports/closing-stock/", {**post, "next": "//evil.example/x"})
        self.assertTrue(evil["Location"].startswith("/reports/profit-loss"))             # never redirects off-site
        self.client.post("/reports/closing-stock/", {**post, "clear": "1"})
        self.assertEqual(ClosingStockValue.objects.count(), 0)
        self.assertEqual(books.stock_value(self.c, TODAY), self.computed)

    def test_only_an_admin_may_change_it(self):
        self.user.is_superuser = False
        self.user.save()
        self.client.post("/reports/closing-stock/", {"day": TODAY.isoformat(), "value": "1"})
        self.assertEqual(ClosingStockValue.objects.count(), 0)
