"""Pagination on every long table: pages are right, filters survive, totals still cover everything."""
from decimal import Decimal as D

from django.test import TestCase

from masters.models import Item, Ledger
from reports import services as rep
from sync.tests import BILLER, MASTER, TODAY, sale_data, world
from vouchers.models import Voucher
from vouchers.services import create_sale


class PagingTests(TestCase):
    def setUp(self):
        world(self)
        self.user.is_superuser = self.user.is_staff = True
        self.user.save()
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})
        for n in range(60):
            Item.objects.create(company=self.c, code=f"9{n:03d}", name=f"TEST ITEM {n}", rate=D("10"))

    @MASTER
    def test_items_pages_and_keeps_search(self):
        r = self.client.get("/items/")
        page = r.context["page"]
        self.assertEqual((page.paginator.count, len(page.object_list), page.paginator.num_pages), (62, 50, 2))
        self.assertContains(r, "1–50 of 62")
        r = self.client.get("/items/", {"page": 2})
        self.assertEqual(len(r.context["page"].object_list), 12)
        r = self.client.get("/items/", {"q": "TEST", "size": 25, "page": 3})
        self.assertEqual((r.context["page"].number, len(r.context["page"].object_list)), (3, 10))
        self.assertContains(r, "q=TEST")  # page links keep the search
        for bad in ("abc", "-1", "9999"):  # odd page numbers give a valid page, never an error
            self.assertEqual(self.client.get("/items/", {"page": bad}).status_code, 200)
        self.assertEqual(self.client.get("/items/", {"size": "7"}).context["page"].paginator.per_page, 50)

    @MASTER
    def test_voucher_total_covers_all_pages(self):
        for _ in range(55):
            create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]), terminal_code="M",
                        username="x")
        r = self.client.get("/vouchers/", {"type": "SALE", "from": TODAY.isoformat(), "to": TODAY.isoformat()})
        self.assertEqual(len(r.context["page"].object_list), 50)
        self.assertEqual(r.context["total"], D("420.00") * 55)  # the total is for every bill, not just this page

    @MASTER
    def test_statement_page_two_brings_balance_forward(self):
        for _ in range(55):
            create_sale(self.c, sale_data(party_id=str(self.selvi.id), lines=[{"item_id": str(self.oil.id), "qty": "1"}],
                                          payments=[{"mode": "CREDIT", "amount": "420"}]), terminal_code="M", username="x")
        url = f"/reports/statement/?ledger={self.selvi.id}"
        p2 = self.client.get(url + "&page=2").context
        self.assertEqual(p2["brought_forward"], D("420.00") * 50)  # balance after page 1
        self.assertEqual(p2["st"].closing, D("420.00") * 55)
        self.assertContains(self.client.get(url + "&page=2"), "Brought forward from page 1")

    @MASTER
    def test_ledger_list_search_covers_every_page(self):
        for n in range(70):
            Ledger.objects.create(name=f"Customer {n:02d}", klass="CUSTOMERS")
        r = self.client.get("/reports/statement/", {"q": "Customer 69"})
        names = [l.name for l, _, _ in r.context["all_ledgers"].object_list]
        self.assertEqual(names, ["Customer 69"])  # found although it would be on a later page

    @MASTER
    def test_gst_tables_page_separately_and_csv_has_every_row(self):
        for n in range(30):
            led = Ledger.objects.create(name=f"B2B {n}", gstin=f"33AAAAA{n:04d}A1Z5", state_code="33", klass="CUSTOMERS")
            create_sale(self.c, sale_data(party_id=str(led.id), lines=[{"item_id": str(self.oil.id), "qty": "1"}],
                                          payments=[{"mode": "CREDIT", "amount": "420"}]), terminal_code="M", username="x")
        month = TODAY.strftime("%Y-%m")
        r = self.client.get("/gst/", {"tab": "gstr1", "month": month, "size": 25, "b2b_page": 2})
        self.assertEqual((r.context["b2b"].number, len(r.context["b2b"].object_list)), (2, 5))
        self.assertEqual(r.context["docs"].number, 1)  # the other tables stay on their first page
        self.assertContains(r, 'class="btn-sm dl"')
        csv = self.client.get("/gst/", {"tab": "gstr1", "month": month, "b2b_page": 2, "export": "b2b"})
        self.assertEqual(csv.content.decode("utf-8-sig").strip().count("\n"), 30)  # header + 30 rows, not 5

    @MASTER
    def test_stock_report_pages_but_totals_all_items(self):
        r = self.client.get("/reports/stock/", {"size": 25})
        self.assertEqual(len(r.context["rows"].object_list), 25)
        self.assertEqual(r.context["value_ex"], sum(x.value_ex for x in rep.stock_report(self.c)))

    @BILLER
    def test_counter_bills_list_pages(self):
        for _ in range(30):
            create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]), terminal_code="T3",
                        username="x")
        r = self.client.get("/biller/bills/", {"size": 25})
        self.assertEqual(len(r.context["page"].object_list), 25)
        self.assertContains(r, "1–25 of 30")
        self.assertEqual(Voucher.objects.count(), 30)
