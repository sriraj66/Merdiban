"""Global search (Ctrl+K spotlight + "see all" page): every kind of record, never another company's."""
from decimal import Decimal as D

from django.test import TestCase

from masters.models import Item, Ledger
from sync.tests import BILLER, MASTER, TODAY, sale_data, world
from vouchers.services import create_day_entry, create_sale


class GlobalSearchTests(TestCase):
    def setUp(self):
        world(self)
        self.user.is_superuser = True
        self.user.first_name = "Ravi Kumar"
        self.user.save()
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})
        with MASTER:
            self.tmb = Ledger.objects.create(name="TMB", klass="BANK", code="10", alias_code="TMB01", group="Banks")
            self.bill = create_sale(self.c, sale_data(party_id=str(self.selvi.id), lines=[
                {"item_id": str(self.oil.id), "qty": "2"}], payments=[{"mode": "CREDIT", "amount": "840"}]),
                terminal_code="M", username="x")
            self.de = create_day_entry(self.c, {"date": TODAY.isoformat(), "entry_code": "CASH", "narration": "tea shop",
                                                "lines": [{"ledger_id": str(self.selvi.id), "amount": "75", "dc": "C"}]},
                                       terminal_code="M", username="x")
            self.other_item = Item.objects.create(company=self.a, code="101", name="OTHER CO OIL", rate=D("1"))
            self.other_bill = create_sale(self.a, sale_data(lines=[{"item_id": str(self.other_item.id), "qty": "1"}]),
                                          terminal_code="M", username="x")

    def box(self, q):
        with MASTER:
            return self.client.get("/search/", {"q": q}).json()["results"]

    def labels(self, q, group=None):
        return [r["label"] for r in self.box(q) if group is None or r.get("group") == group]

    def test_menus_by_name_and_by_word(self):
        self.assertTrue({"Day Book", "Day Entry"} <= set(self.labels("day", "Menus")[:3]))
        self.assertIn("Add conversion", self.labels("pouch", "Menus"))  # a word, not in the label
        self.assertIn("GSTR-3B", self.labels("3b", "Menus"))
        self.assertTrue(len(self.labels("", "Menus")) > 15)  # empty box = every menu

    def test_ledgers_by_code_alias_mobile_gstin_group(self):
        for q in ("10", "TMB01", "Banks", "9000000001", "29AAACB"):
            self.assertTrue(self.labels(q, "Ledgers"), q)
        r = next(x for x in self.box("tmb") if x.get("group") == "Ledgers")
        self.assertIn("statement", r["value"])

    def test_items_vouchers_by_amount_and_narration(self):
        self.assertIn("101 GINGELLY OIL 1L", self.labels("gingelly", "Items"))
        self.assertIn(self.bill.number, self.labels("840", "Bills & vouchers"))
        self.assertIn(self.de.number, self.labels("tea shop", "Bills & vouchers"))
        self.assertIn(self.bill.number, self.labels("selvi", "Bills & vouchers"))

    def test_other_company_never_shown(self):
        self.assertNotIn(self.other_bill.number, self.labels(self.other_bill.number))
        self.assertNotIn("101 OTHER CO OIL", self.labels("other co"))
        with MASTER:
            page = self.client.get("/search/all/", {"q": "oil"})
        self.assertNotContains(page, "OTHER CO OIL")

    def test_setup_records_only_for_admin(self):
        self.assertIn("User ravi", self.labels("ravi", "Setup"))
        self.assertIn("Counter T3", self.labels("t3", "Setup"))
        self.user.is_superuser = False  # a non-admin can't use the Master (Accounts) at all now
        self.user.save()
        with MASTER:
            self.assertRedirects(self.client.get("/search/", {"q": "ravi"}), "/login/", fetch_redirect_response=False)

    def test_see_all_page(self):
        self.assertTrue(self.box("oil")[-1]["value"].startswith("/search/all/?q=oil"))
        with MASTER:
            r = self.client.get("/search/all/", {"q": "selvi"})
            self.assertContains(r, self.bill.number)
            self.assertContains(r, "Ledgers")
            self.assertContains(self.client.get("/search/all/"), "Ctrl")
            self.assertEqual(self.client.get("/search/all/", {"q": "<script>&"}).status_code, 200)
        self.assertIn("q=%3Cscript%3E%26", self.box("<script>&")[-1]["value"])

    def test_search_button_on_every_page(self):
        with MASTER:
            self.assertContains(self.client.get("/"), "data-open-search")

    def test_counter_search_finds_bills_by_customer_and_amount(self):
        with BILLER:
            r = self.client.get("/biller/search/", {"q": "selvi"}).json()["results"]
            self.assertIn(self.bill.number, [x["label"] for x in r])
            r = self.client.get("/biller/search/", {"q": "840"}).json()["results"]
            self.assertIn(self.bill.number, [x["label"] for x in r])
            r = self.client.get("/biller/search/", {"q": "purch"}).json()["results"]
            self.assertEqual(r[0]["label"], "New purchase")
