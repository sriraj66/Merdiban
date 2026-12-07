import json
from decimal import Decimal as D

from django.test import TestCase, override_settings

from sync.models import Outbox
from sync.tests import BILLER, MASTER, TODAY, world
from vouchers.models import Voucher


class BillerScreenTests(TestCase):
    def setUp(self):
        world(self)
        self.client.force_login(self.user)

    def choose(self, prefix=""):
        r = self.client.post(f"/company/", {"company": str(self.c.id)})
        self.assertEqual(r.status_code, 302)

    @BILLER
    def test_billing_flow(self):
        r = self.client.get("/biller/")
        self.assertRedirects(r, "/company/", fetch_redirect_response=False)
        self.choose()
        self.assertContains(self.client.get("/biller/"), "Save &amp; Print")
        item = self.client.get("/biller/api/item/", {"code": "01"}).json()  # part no lookup
        self.assertEqual((item["code"], item["stock"]), ("101", "0"))
        body = {"date": TODAY.isoformat(), "include_tax": True, "round_off": True,
                "lines": [{"item_id": item["id"], "qty": "2", "stock_override": True, "stock_seen": "0"}],
                "payments": []}
        pv = self.client.post("/biller/api/preview/", json.dumps(body), content_type="application/json").json()
        self.assertEqual(pv["totals"]["total"], "840.00")
        saved = self.client.post("/biller/api/save/", json.dumps(body), content_type="application/json").json()
        self.assertTrue(saved["number"].startswith("C/T3/"))
        self.assertEqual(Outbox.objects.count(), 1)
        v = Voucher.objects.get()
        self.assertTrue(v.lines.get().stock_override)
        self.assertContains(self.client.get("/biller/bills/"), saved["number"])
        self.assertContains(self.client.get(saved["print_url"]), "TAX INVOICE")
        # edit screen loads, cancel works
        self.assertEqual(self.client.get(f"/biller/?edit={v.id}").status_code, 200)
        self.client.post(f"/biller/bills/{v.id}/cancel/", {"reason": "test"})
        v.refresh_from_db()
        self.assertEqual((v.status, v.rev), (Voucher.CANCELLED, 2))
        self.assertEqual(self.client.get("/biller/status/").json()["pending"], 2)

    @BILLER
    def test_new_customer_offline_and_search(self):
        self.choose()
        r = self.client.post("/biller/api/party/", json.dumps({"name": "Kumar", "mobile": "9111111111"}),
                             content_type="application/json").json()
        self.assertEqual(r["party"]["name"], "Kumar")
        self.assertEqual(Outbox.objects.filter(doc_type="party").count(), 1)
        again = self.client.post("/biller/api/party/", json.dumps({"name": "K", "mobile": "9111111111"}),
                                 content_type="application/json").json()
        self.assertTrue(again["existing"])
        res = self.client.get("/biller/api/parties/", {"q": "kum"}).json()["results"]
        self.assertEqual(res[0]["label"], "Kumar")
        items = self.client.get("/biller/api/items/", {"q": "ging"}).json()["results"]
        self.assertEqual(items[0]["value"], "101")

    @BILLER
    def test_counter_only_shows_its_companies(self):
        r = self.client.get("/company/")
        self.assertContains(r, self.c.name)
        self.assertNotContains(r, self.a.name)


class AccountsScreenTests(TestCase):
    def setUp(self):
        world(self)
        self.user.is_superuser = self.user.is_staff = True
        self.user.save()
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})

    @MASTER
    def test_pages_render(self):
        from vouchers.services import create_sale

        v = create_sale(self.c, {"date": TODAY.isoformat(), "party_id": str(self.selvi.id), "include_tax": True,
                                 "round_off": True, "lines": [{"item_id": str(self.oil.id), "qty": "1"}],
                                 "payments": [{"mode": "CREDIT", "amount": "420"}]},
                        terminal_code="M", username="ravi")
        for url in ["/", "/items/", "/items/new/", f"/items/{self.oil.id}/", "/ledgers/", "/ledgers/new/",
                    "/vouchers/", "/vouchers/?type=PURCHASE", f"/vouchers/{v.id}/", "/day-entry/", "/recipes/",
                    f"/recipes/{self.oil.id}/", "/conversion/", f"/conversion/?item={self.oil.id}&qty=5", "/stock-tally/", "/reports/daybook/", "/reports/daybook/?scope=all",
                    f"/reports/statement/?ledger={self.selvi.id}", "/reports/stock/", "/reports/overrides/",
                    "/admin/"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.assertContains(self.client.get(f"/reports/statement/?ledger={self.selvi.id}"), "420.00")
        res = self.client.get("/search/", {"q": "day"}).json()["results"]
        self.assertEqual(res[0]["label"], "Day Book")

    @MASTER
    def test_item_form_validates_code_and_part_no(self):
        r = self.client.post("/items/new/", {"code": "101", "name": "Dup", "uom": "NOS", "gst_pct": "5", "decimals": 0,
                                             "rate": "1", "rate1": "0", "cost_rate": "0", "opening_stock": "0",
                                             "opening_rate": "0"})
        self.assertContains(r, "already used")
        r = self.client.post("/items/new/", {"code": "900", "part_no": "01", "name": "X", "uom": "NOS", "gst_pct": "5",
                                             "decimals": 0, "rate": "105", "rate1": "0", "cost_rate": "0",
                                             "opening_stock": "0", "opening_rate": "0"})
        self.assertContains(r, "Part No already used")
        r = self.client.post("/items/new/", {"code": "900", "name": "NEW", "uom": "NOS", "gst_pct": "5", "decimals": 0,
                                             "rate": "105", "rate1": "0", "cost_rate": "0", "opening_stock": "0",
                                             "opening_rate": "0", "is_active": "on"})
        self.assertEqual(r.status_code, 302)
        from masters.models import Item

        self.assertEqual(Item.objects.get(code="900").rate1, D("100.0000"))


class EditStockTests(TestCase):
    """Regression: while editing a bill its own saved qty must not count as already sold."""

    def setUp(self):
        world(self)
        self.client.force_login(self.user)
        with BILLER:  # a biller chooses the company on the counter (the Master is for admins only)
            self.client.post("/company/", {"company": str(self.c.id)})

    @BILLER
    def test_edit_gives_back_own_qty(self):
        from sync.models import StockSnapshot

        StockSnapshot.objects.create(item=self.oil, qty=D("10"))
        body = {"date": TODAY.isoformat(), "include_tax": True, "round_off": True,
                "lines": [{"item_id": str(self.oil.id), "qty": "4"}], "payments": []}
        saved = self.client.post("/biller/api/save/", json.dumps(body), content_type="application/json").json()
        plain = self.client.get("/biller/api/item/", {"code": "101"}).json()
        editing = self.client.get("/biller/api/item/", {"code": "101", "edit": saved["id"]}).json()
        self.assertEqual((D(plain["stock"]), D(editing["stock"])), (D("6"), D("10")))
        pv = self.client.post("/biller/api/preview/", json.dumps(dict(body, edit_id=saved["id"])),
                              content_type="application/json").json()
        self.assertEqual(D(pv["lines"][0]["stock"]), D("10"))


class LiveStockSearchTests(TestCase):
    def setUp(self):
        world(self)
        self.user.is_superuser = True  # also opens Accounts screens below
        self.user.save()
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})

    @BILLER
    def test_search_returns_available_stock_and_exact_match(self):
        from sync.models import StockSnapshot

        StockSnapshot.objects.create(item=self.oil, qty=D("37"))
        res = self.client.get("/biller/api/items/", {"q": "01"}).json()["results"]  # part no of 101
        self.assertEqual((res[0]["code"], res[0]["exact"], D(res[0]["stock"])), ("101", True, D("37")))
        self.assertIn("available 37", res[0]["sub"])
        res = self.client.get("/biller/api/items/", {"q": "oil"}).json()["results"]
        self.assertFalse(any(r["exact"] for r in res))
        self.assertEqual(len(res), 2)


class LedgerPickerTests(TestCase):
    def setUp(self):
        world(self)
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})

    @MASTER
    def test_empty_search_lists_all_ledgers_with_balance(self):
        from masters.models import LedgerOpening

        LedgerOpening.objects.create(ledger=self.selvi, company=self.c, fy=self.fy, amount=D("1500.50"))
        LedgerOpening.objects.create(ledger=self.blr, company=self.c, fy=self.fy, amount=D("-200.25"))
        res = self.client.get("/reports/statement/ledgers/", {"q": ""}).json()["results"]
        from masters.models import Ledger

        self.assertEqual(len(res), Ledger.objects.filter(is_active=True).count())  # all, incl. system & bank
        selvi = next(r for r in res if r["label"] == "Selvi")
        self.assertIn("₹1,500.50 Dr", selvi["sub"])
        self.assertEqual(len(self.client.get("/reports/statement/ledgers/", {"q": "sel"}).json()["results"]), 1)
        page = self.client.get("/reports/statement/")
        self.assertContains(page, "1500.50 Dr")
        self.assertContains(page, "200.25 Cr")
        self.assertContains(page, 'id="all-ledgers"')


class LoginRedirectTests(TestCase):
    def test_plain_login_goes_to_company_chooser(self):
        world(self)
        self.user.is_superuser = True
        self.user.save()
        r = self.client.post("/login/", {"username": "ravi", "password": "x"})
        self.assertRedirects(r, "/company/", fetch_redirect_response=False)

    def test_biller_login_works_on_counter(self):
        world(self)
        with BILLER:
            r = self.client.post("/login/", {"username": "ravi", "password": "x"})
        self.assertRedirects(r, "/company/", fetch_redirect_response=False)


class DashboardTests(TestCase):
    """Regression: day entries and stock adjustments were counted as 'bills' and 'sales'."""

    def setUp(self):
        world(self)
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})

    @MASTER
    def test_only_sales_bills_count_and_cash_matches_day_book(self):
        from vouchers.services import create_adjustment, create_day_entry, create_sale

        create_sale(self.c, {"date": TODAY.isoformat(), "party_id": str(self.selvi.id), "include_tax": True,
                             "round_off": True, "lines": [{"item_id": str(self.oil.id), "qty": "1"}], "payments": []},
                    terminal_code="M", username="x")  # 420 cash
        create_day_entry(self.c, {"date": TODAY.isoformat(), "entry_code": "CASH", "lines": [
            {"ledger_id": str(self.selvi.id), "amount": "1000", "dc": "C"}]}, terminal_code="M", username="x")
        create_adjustment(self.c, {"date": TODAY.isoformat(), "lines": [
            {"item_id": str(self.oil.id), "qty": "1", "direction": "OUT"}]}, terminal_code="M", username="x")
        ctx = self.client.get("/").context
        self.assertEqual((ctx["bill_count"], ctx["sales_total"]), (1, D("420.00")))
        self.assertEqual(ctx["day_entry_count"], 1)
        self.assertEqual((ctx["book"].total_debit, ctx["book"].closing), (D("1420.00"), D("1420.00")))
        self.assertContains(self.client.get("/reports/daybook/"), "cash in · received")
