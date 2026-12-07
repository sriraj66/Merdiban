import json
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase

from masters.models import Company, FinancialYear, Ledger, Terminal, UserCompany
from reports.gst import gstr1, gstr3b, register
from sync.tests import MASTER, TODAY, sale_data, world
from vouchers.models import Voucher
from vouchers.services import cancel_voucher, create_purchase, create_sale


class SetupScreenTests(TestCase):
    def setUp(self):
        world(self)
        self.user.is_superuser = self.user.is_staff = True
        self.user.save()
        self.client.force_login(self.user)

    @MASTER
    def test_create_company_counter_user(self):
        r = self.client.post("/setup/companies/new/", {"code": "e", "name": "Erode Traders", "state_code": "33",
                                                       "gstin": "33ABCDE1234F1Z5", "color": "#112233",
                                                       "default_bank": str(self.bank.id), "include_tax_default": "on",
                                                       "round_off_default": "on", "is_active": "on"})
        self.assertRedirects(r, "/setup/companies/")
        e = Company.objects.get(code="E")  # upper-cased
        self.assertTrue(FinancialYear.objects.filter(company=e).exists())
        r = self.client.post("/setup/counters/new/", {"code": "t9", "name": "Godown", "companies": [str(e.id), str(self.c.id)],
                                                      "new_secret": "s9s9"})
        self.assertRedirects(r, "/setup/counters/")
        t = Terminal.objects.get(code="T9")
        self.assertTrue(t.check_secret("s9s9"))
        self.assertEqual(t.companies.count(), 2)
        r = self.client.post("/setup/users/new/", {"username": "kavi", "first_name": "Kavi", "password": "pw12345",
                                                   "is_active": "on", "companies": [str(e.id)]})
        self.assertRedirects(r, "/setup/users/")
        u = get_user_model().objects.get(username="kavi")
        self.assertTrue(u.check_password("pw12345"))
        self.assertEqual(list(UserCompany.objects.filter(user=u).values_list("company__code", flat=True)), ["E"])
        # the new counter can sync with that secret and only sees its companies
        pull = self.client.get("/api/sync/pull", {"since": 0}, HTTP_X_TERMINAL_CODE="T9", HTTP_X_TERMINAL_SECRET="s9s9").json()
        self.assertEqual({c["code"] for c in pull["changes"]["company"]}, {"C", "E"})
        for url in ["/setup/companies/", "/setup/counters/", "/setup/users/", f"/setup/companies/{e.id}/",
                    f"/setup/counters/{t.id}/", f"/setup/users/{u.id}/"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    @MASTER
    def test_new_counter_form_suggests_secret(self):
        r = self.client.get("/setup/counters/new/")
        self.assertNotContains(r, "Leave empty to keep")
        self.assertRegex(r.content.decode(), r'name="new_secret"[^>]*value="[A-Za-z0-9_-]{8,}"')

    @MASTER
    def test_validation(self):
        r = self.client.post("/setup/companies/new/", {"code": "X", "name": "X", "state_code": "33",
                                                       "gstin": "29ABCDE1234F1Z5", "color": "#000000"})
        self.assertContains(r, "must match the state code")
        r = self.client.post("/setup/counters/new/", {"code": "M", "name": "", "new_secret": "x"})
        self.assertContains(r, "reserved")
        create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]), terminal_code="T3", username="x")
        r = self.client.post(f"/setup/companies/{self.c.id}/", {"code": "ZZ", "name": "x", "state_code": "33", "color": "#000000"})
        self.assertContains(r, "can&#x27;t change")
        r = self.client.post(f"/setup/users/{self.user.id}/", {"username": self.user.username, "is_active": "on"})
        self.assertContains(r, "own admin right")

    @MASTER
    def test_non_admin_blocked(self):
        self.user.is_superuser = False
        self.user.save()
        r = self.client.get("/setup/companies/")  # a non-admin is logged out of the Master altogether
        self.assertRedirects(r, "/login/", fetch_redirect_response=False)


class GSTTests(TestCase):
    def setUp(self):
        world(self)
        with MASTER:
            self.oil.hsn = "1515"
            self.oil.save()
            self.lak = Ledger.objects.create(name="Lakshmi", gstin="33AAACL1234F1Z5", state_code="33", klass="CUSTOMERS")
            # B2B intra-state, 2 x 420 incl 5%
            create_sale(self.c, sale_data(party_id=str(self.lak.id), lines=[{"item_id": str(self.oil.id), "qty": "2"}],
                                          payments=[{"mode": "CREDIT", "amount": "840"}]), terminal_code="T3", username="x")
            # B2B inter-state (Karnataka), without tax
            create_sale(self.c, sale_data(party_id=str(self.blr.id), include_tax=False, round_off=False,
                                          lines=[{"item_id": str(self.oil.id), "qty": "1"}],
                                          payments=[{"mode": "CREDIT", "amount": "420.00"}]), terminal_code="T3", username="x")
            # B2C cash bill, then one cancelled
            create_sale(self.c, sale_data(lines=[{"item_id": str(self.gnut.id), "qty": "1"}]), terminal_code="T3", username="x")
            v = create_sale(self.c, sale_data(lines=[{"item_id": str(self.gnut.id), "qty": "1"}]), terminal_code="T3",
                            username="x")
            cancel_voucher(v, terminal_code="T3", username="x")
            create_purchase(self.c, sale_data(include_tax=False, round_off=False,
                                              lines=[{"item_id": str(self.oil.id), "qty": "10", "rate1": "300"}]),
                            terminal_code="M", username="x")

    def test_gstr1(self):
        r = gstr1(self.c, TODAY.replace(day=1), TODAY)
        self.assertEqual(len(r.b2b), 2)
        intra = [x for x in r.b2b if x["gstin"].startswith("33")][0]
        self.assertEqual((intra["tax"].taxable, intra["tax"].cgst + intra["tax"].sgst), (D("800.00"), D("40.00")))
        inter = [x for x in r.b2b if x["gstin"].startswith("29")][0]
        self.assertEqual((inter["tax"].igst, inter["pos"]), (D("20.00"), "29-Karnataka"))
        self.assertEqual(len(r.b2cs), 1)  # the cancelled bill is not counted
        self.assertEqual(r.b2cs[0]["tax"].taxable, D("1066.67"))
        self.assertEqual(r.docs[0]["count"], 4)
        self.assertEqual((r.docs[0]["cancelled"], r.docs[0]["net"]), (1, 3))
        self.assertEqual(sum(h["qty"] for h in r.hsn), D("4"))
        self.assertEqual(r.totals.taxable, D("800.00") + D("400.00") + D("1066.67"))

    def test_gstr3b_and_registers(self):
        r = gstr3b(self.c, TODAY.replace(day=1), TODAY)
        self.assertEqual(r.itc.cgst + r.itc.sgst, D("150.00"))  # 5% of 3000
        self.assertEqual(r.payable["igst"], D("20.00"))
        rows, total = register(self.c, TODAY.replace(day=1), TODAY, Voucher.SALE)
        self.assertEqual(len(rows), 4)
        self.assertEqual(total.taxable, D("2266.67"))

    def test_screens_and_csv(self):
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})
        month = TODAY.strftime("%Y-%m")
        with MASTER:
            for tab in ["gstr1", "gstr3b", "hsn", "sales", "purchase"]:
                self.assertEqual(self.client.get("/gst/", {"tab": tab, "month": month}).status_code, 200, tab)
            r = self.client.get("/gst/", {"tab": "gstr1", "month": month, "export": "b2b"})
            self.assertEqual(r["Content-Type"], "text/csv; charset=utf-8")
            self.assertIn("33AAACL1234F1Z5", r.content.decode("utf-8-sig"))
            r = self.client.get("/gst/", {"tab": "sales", "month": month, "export": "register"})
            self.assertEqual(r.content.decode("utf-8-sig").count("\n"), 5)  # header + 4 bills
