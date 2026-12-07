"""Regression tests for the Accounts / reports review (each test = one reported bug)."""
import datetime as dt
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase

from masters.models import Company, FinancialYear, Item, Ledger, Terminal, UserCompany, system_ledger
from reports import gst
from reports import services as rep
from sync.tests import MASTER, TODAY, sale_data, world
from vouchers.models import Voucher
from vouchers.services import cancel_voucher, create_day_entry, create_purchase, create_sale

FY_START = FinancialYear.__module__ and dt.date(TODAY.year if TODAY.month >= 4 else TODAY.year - 1, 4, 1)
LAST_FY_DAY = FY_START - dt.timedelta(days=10)  # a day in the previous financial year


class Base(TestCase):
    def setUp(self):
        world(self)
        self.user.is_superuser = self.user.is_staff = True
        self.user.save()
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})

    def sale(self, **kw):
        with MASTER:
            return create_sale(self.c, sale_data(**kw), terminal_code=kw.pop("terminal", "M"), username="x")


@MASTER
class CarryForwardTests(Base):
    """#1 balances reset to zero on 1 April."""

    def test_cash_and_customer_carry_into_new_year(self):
        self.sale(date=LAST_FY_DAY.isoformat(), lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        self.sale(date=LAST_FY_DAY.isoformat(), party_id=str(self.selvi.id),
                  lines=[{"item_id": str(self.oil.id), "qty": "1"}], payments=[{"mode": "CREDIT", "amount": "420"}])
        self.sale(date=FY_START.isoformat(), party_id=str(self.selvi.id),
                  lines=[{"item_id": str(self.oil.id), "qty": "1"}], payments=[{"mode": "CREDIT", "amount": "420"}])
        last_day = FY_START - dt.timedelta(days=1)
        self.assertEqual(rep.day_book([self.c], last_day).closing, D("420.00"))
        self.assertEqual(rep.day_book([self.c], FY_START).opening, D("420.00"))  # was 0
        span = rep.statement(self.selvi, self.c, LAST_FY_DAY, FY_START)
        this_year = rep.statement(self.selvi, self.c, FY_START, FY_START)
        self.assertEqual((span.closing, this_year.closing), (D("840.00"), D("840.00")))
        self.assertEqual(rep.ledger_balances(self.c, FY_START)[self.selvi.id], D("840.00"))

    def test_income_accounts_start_each_year_at_zero(self):
        self.sale(date=LAST_FY_DAY.isoformat(), lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        sales = system_ledger("SALES")
        self.assertEqual(rep.statement(sales, self.c, FY_START, FY_START).opening, D("0"))
        self.assertNotIn(sales.id, {k for k, v in rep.ledger_balances(self.c, FY_START).items() if v})


@MASTER
class GstSnapshotTests(Base):
    """#2 / #3 later edits to customer or company state rewrote filed GST months."""

    def test_editing_customer_state_does_not_change_old_bills(self):
        self.sale(party_id=str(self.selvi.id), lines=[{"item_id": str(self.oil.id), "qty": "1"}],
                  payments=[{"mode": "CREDIT", "amount": "420"}])
        before = [(x["type"], x["pos"]) for x in gst.gstr1(self.c, TODAY.replace(day=1), TODAY).b2cs]
        Ledger.objects.filter(pk=self.selvi.pk).update(state_code="29", gstin="29AAACB9876K1Z2")
        r = gst.gstr1(self.c, TODAY.replace(day=1), TODAY)
        self.assertEqual([(x["type"], x["pos"]) for x in r.b2cs], before)
        self.assertEqual(before, [("Intra-state", "33-Tamil Nadu")])
        self.assertEqual(r.b2b, [])  # GSTIN added later does not move an old bill to B2B
        self.assertEqual(gst.gstr3b(self.c, TODAY.replace(day=1), TODAY).inter_unreg, [])

    def test_company_state_locked_after_bills(self):
        self.sale(lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        r = self.client.post(f"/setup/companies/{self.c.id}/", {"code": "C", "name": self.c.name, "state_code": "29",
                                                                "color": "#000000", "is_active": "on"})
        self.assertContains(r, "GST state can&#x27;t change")
        self.assertEqual(Company.objects.get(pk=self.c.pk).state_code, "33")

    def test_customer_gstin_must_match_state(self):
        r = self.client.post(f"/ledgers/{self.selvi.id}/", {"name": "Selvi", "klass": "CUSTOMERS", "gst_type": "REGULAR",
                                                           "gstin": "29AAACB9876K1Z2", "state_code": "33",
                                                           "discount_pct": "0", "is_active": "on"})
        self.assertContains(r, "must match the GSTIN")


@MASTER
class SetupSafetyTests(Base):
    def test_admin_cannot_disable_self_or_remove_last_admin(self):
        r = self.client.post(f"/setup/users/{self.user.id}/", {"username": self.user.username, "is_admin": "on"})
        self.assertContains(r, "disable your own login")  # #4
        other = get_user_model().objects.create_user("boss", password="x", is_superuser=True, is_active=True)
        get_user_model().objects.filter(pk=self.user.pk).update(is_superuser=False)  # boss is now the only admin
        self.client.force_login(other)
        self.client.post("/company/", {"company": str(self.c.id)})
        self.assertEqual(get_user_model().objects.get(pk=other.pk).is_superuser, True)

    def test_inactive_company_links_are_kept(self):  # #12
        a = Company.objects.create(code="Z", name="Old Co", is_active=False)
        term = Terminal.objects.get(code="T3")
        term.companies.add(a)
        self.client.post(f"/setup/counters/{term.id}/", {"code": "T3", "name": "", "companies": [str(self.c.id), str(a.id)]})
        self.assertEqual(set(term.companies.values_list("code", flat=True)), {"C", "Z"})
        UserCompany.objects.create(user=self.user, company=a)
        boss = get_user_model().objects.create_user("kavi", password="x")
        UserCompany.objects.create(user=boss, company=a)
        self.client.post(f"/setup/users/{boss.id}/", {"username": "kavi", "is_active": "on",
                                                       "companies": [str(self.c.id), str(a.id)]})
        self.assertTrue(UserCompany.objects.filter(user=boss, company=a).exists())

    def test_no_open_redirect(self):  # #5
        r = self.client.post("/company/?next=https://evil.example/", {"company": str(self.c.id)})
        self.assertNotIn("evil.example", r["Location"])
        r = self.client.post("/company/?next=/reports/stock/", {"company": str(self.c.id)})
        self.assertEqual(r["Location"], "/reports/stock/")


@MASTER
class ScreenNumberTests(Base):
    def test_dashboard_counter_counts_only_this_company_active_sales(self):  # #6
        a_item = Item.objects.create(company=Company.objects.create(code="AA", name="A"), code="1", name="X", rate=D(10))
        Terminal.objects.get(code="T3").companies.add(a_item.company)
        create_sale(a_item.company, sale_data(lines=[{"item_id": str(a_item.id), "qty": "1"}]), terminal_code="T3",
                    username="x")
        self.sale(terminal="T3", lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        v = self.sale(terminal="T3", lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        cancel_voucher(v, terminal_code="T3", username="x")
        ctx = self.client.get("/").context
        self.assertEqual(ctx["bill_count"], 1)
        self.assertEqual(dict((t.code, n) for t, n in ctx["terminals"])["T3"], 1)

    def test_overrides_skip_cancelled(self):  # #7
        v = self.sale(lines=[{"item_id": str(self.oil.id), "qty": "1", "stock_override": True}])
        cancel_voucher(v, terminal_code="M", username="x")
        self.assertEqual(list(self.client.get("/reports/overrides/").context["lines"]), [])

    def test_stock_value_as_of_a_past_date(self):  # #8
        yesterday = TODAY - dt.timedelta(days=1)
        before = next(r for r in rep.stock_report(self.c, yesterday) if r.item.code == "101").value_ex
        create_purchase(self.c, sale_data(include_tax=False, round_off=False,
                                          lines=[{"item_id": str(self.oil.id), "qty": "10", "rate1": "1000"}]),
                        terminal_code="M", username="x")
        after = next(r for r in rep.stock_report(self.c, yesterday) if r.item.code == "101").value_ex
        self.assertEqual(before, after)

    def test_tally_on_a_past_date_compares_with_that_day(self):  # #9
        past = TODAY - dt.timedelta(days=3)
        self.sale(lines=[{"item_id": str(self.oil.id), "qty": "4"}])
        self.client.post("/stock-tally/", {"date": past.isoformat(), f"actual_{self.oil.id}": "10"})
        self.assertFalse(Voucher.objects.filter(vtype="ADJUST").exists())  # 10 on that day = no difference
        self.assertEqual(next(r for r in rep.stock_report(self.c) if r.item.code == "101").closing, D("6"))

    def test_tally_rejects_nan_and_infinity(self):  # #11
        for bad in ("NaN", "Infinity", "-5"):
            r = self.client.post("/stock-tally/", {"date": TODAY.isoformat(), f"actual_{self.oil.id}": bad})
            self.assertEqual(r.status_code, 200, bad)
        self.assertFalse(Voucher.objects.filter(vtype="ADJUST").exists())

    def test_all_vouchers_list_totals_by_type(self):  # #13
        self.sale(lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        power = Ledger.objects.create(name="Power", klass="EXPENSES")
        create_day_entry(self.c, {"date": TODAY.isoformat(), "entry_code": "CASH", "lines": [
            {"ledger_id": str(self.selvi.id), "amount": "1000", "dc": "C"},
            {"ledger_id": str(power.id), "amount": "300", "dc": "D"}]}, terminal_code="M", username="x")
        ctx = self.client.get("/vouchers/", {"type": ""}).context
        rows = {t["type"]: t for t in ctx["by_type"]}
        self.assertEqual(rows["Sales bill"]["total"], D("420.00"))
        self.assertEqual((rows["Day entry"]["received"], rows["Day entry"]["paid"]), (D("1000.00"), D("300.00")))
        self.assertNotContains(self.client.get("/vouchers/", {"type": ""}), "Total (active)")

    def test_bad_parameters_do_not_crash(self):  # #10
        for u, p in [("/reports/statement/", {"ledger": "not-a-uuid"}), ("/conversion/", {"item": "garbage"}),
                     ("/gst/", {"month": "9999-12"}), ("/reports/daybook/", {"date": "0001-01-01"}),
                     ("/reports/daybook/", {"date": "9999-12-31"}), ("/conversion/", {"qty": "1e400"})]:
            self.assertLess(self.client.get(u, p).status_code, 500, f"{u} {p}")
        r = self.client.post(f"/recipes/{self.oil.id}/", {"output_qty": "1", "item_id": ["garbage"], "qty": ["1"]})
        self.assertEqual(r.status_code, 200)
