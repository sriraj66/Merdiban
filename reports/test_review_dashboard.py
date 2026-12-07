"""Dashboard charts must agree with the books; new paging keeps whole-list totals."""
import datetime as dt
from decimal import Decimal as D

from django.db.models import Sum
from django.test import TestCase

from reports import dashboard as dash
from reports import services as rep
from sync.tests import MASTER, TODAY, sale_data, world
from vouchers.models import Voucher
from vouchers.services import cancel_voucher, create_day_entry, create_purchase, create_sale


def admin_login(test):
    test.user.is_superuser = True
    test.user.save()
    test.client.force_login(test.user)
    test.client.post("/company/", {"company": str(test.c.id)})


@MASTER
class DashboardChartTests(TestCase):
    def setUp(self):
        world(self)
        admin_login(self)
        y = (TODAY - dt.timedelta(days=1)).isoformat()
        create_sale(self.c, sale_data(date=y, lines=[{"item_id": str(self.oil.id), "qty": "1"}]), terminal_code="M",
                    username="x")
        create_sale(self.c, sale_data(party_id=str(self.selvi.id), lines=[{"item_id": str(self.oil.id), "qty": "2"}],
                                      payments=[{"mode": "CREDIT", "amount": "840"}]), terminal_code="M", username="x")
        v = create_sale(self.c, sale_data(lines=[{"item_id": str(self.gnut.id), "qty": "1"}]), terminal_code="M",
                        username="x")
        cancel_voucher(v, terminal_code="M", username="x")  # never counted
        create_purchase(self.c, sale_data(include_tax=False, round_off=False, party_id=str(self.selvi.id),
                                          lines=[{"item_id": str(self.oil.id), "qty": "1", "rate1": "360"}],
                                          payments=[{"mode": "CREDIT", "amount": "378"}]), terminal_code="M", username="x")
        create_day_entry(self.c, {"date": TODAY.isoformat(), "entry_code": "CASH", "lines": [
            {"ledger_id": str(self.selvi.id), "amount": "100", "dc": "C"}]}, terminal_code="M", username="x")

    def test_trend_matches_vouchers_and_day_book(self):
        tr = dash.trend(self.c, TODAY, 7)
        sales = Voucher.objects.filter(company=self.c, vtype="SALE", status="ACTIVE").aggregate(s=Sum("total"))["s"]
        self.assertEqual(tr["sales_total"], sales)
        self.assertEqual((tr["sales"][-2], tr["sales"][-1]), (D("420.00"), D("840.00")))
        self.assertEqual(tr["purchase_total"], D("378.00"))
        for i in range(7):
            day = TODAY - dt.timedelta(days=6 - i)
            self.assertEqual(tr["cash"][i], rep.day_book([self.c], day).closing, day)  # chart line = Day Book

    def test_payment_split_top_items_outstanding(self):
        start = TODAY - dt.timedelta(days=6)
        split = dash.payment_split(self.c, start, TODAY)
        self.assertEqual((split["CASH"], split["BANK"], split["CREDIT"]), (D("420.00"), D("0"), D("840.00")))
        top = dash.top_items(self.c, start, TODAY)
        self.assertEqual([(t["item_code"], t["qty"], t["pct"]) for t in top], [("101", D("3"), 100)])  # no cancelled bill
        owe_us, _ = dash.receivable(self.c, TODAY)  # straight from the ledger, like the statements
        self.assertEqual(owe_us, max(rep.ledger_balances(self.c, TODAY).get(self.selvi.id), D("0")))

    def test_top_customers_dues_and_month_to_date(self):
        start = TODAY - dt.timedelta(days=6)
        top = dash.top_customers(self.c, start, TODAY)  # walk-in and cancelled bills are left out
        self.assertEqual([(t["party_id"], t["amount"], t["bills"], t["pct"]) for t in top],
                         [(self.selvi.id, D("840.00"), 1, 100)])
        dues, debtors, _ = dash.top_dues(self.c, TODAY)
        owe_us, _ = dash.receivable(self.c, TODAY)
        self.assertEqual(sum((d["amount"] for d in dues), D("0")), owe_us)  # same figure as the Receivables tile
        self.assertEqual(debtors, len(dues))
        mtd, _ = dash.month_to_date(self.c, TODAY)
        expect = Voucher.objects.filter(company=self.c, vtype="SALE", status="ACTIVE", date__gte=TODAY.replace(day=1),
                                        date__lte=TODAY).aggregate(s=Sum("total"))["s"]
        self.assertEqual(mtd, expect)

    def test_tile_money_format(self):
        from masters.templatetags.merdiban import absval, rs
        self.assertEqual(rs(D("4669130.60")), "₹46,69,131")
        self.assertEqual(rs(D("-148554")), "−₹1,48,554")
        self.assertEqual(rs(None), "₹0")
        self.assertEqual(absval(-100), 100)

    def test_page_renders_with_every_range(self):
        for rng in ("7", "30", "90", "bad"):
            r = self.client.get("/", {"range": rng})
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, 'id="c-trend"')
        self.assertEqual(r.context["range"], "30")  # bad value -> default
        self.assertContains(r, "Latest entries")
        self.assertContains(r, 'id="theme-toggle"')


@MASTER
class NewPagingTests(TestCase):
    def setUp(self):
        world(self)
        admin_login(self)

    def test_day_book_pages_rows_but_totals_whole_day(self):
        for _ in range(30):
            create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]), terminal_code="M",
                        username="x")
        r = self.client.get("/reports/daybook/", {"size": 25})
        self.assertEqual(len(r.context["rows"].object_list), 25)
        self.assertEqual(r.context["book"].total_debit, D("12600.00"))  # all 30 bills, not just this page
        self.assertContains(r, "(whole day)")
        r2 = self.client.get("/reports/daybook/", {"size": 25, "page": 2})
        self.assertNotContains(r2, "Opening cash")  # only on the first page
        self.assertEqual(len(r2.context["rows"].object_list), 5)

    def test_lists_that_now_page_open(self):
        for url in ("/setup/companies/", "/setup/counters/", "/setup/users/", "/recipes/", "/day-entry/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)
