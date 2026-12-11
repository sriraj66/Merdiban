"""Master (Accounts) is for admins only; admins can also bill and buy there (number …/M/…)."""
import json
from decimal import Decimal as D

from django.test import TestCase

from posting.models import LedgerPosting, StockMovement
from sync.tests import BILLER, MASTER, TODAY, sale_data, world
from vouchers.models import Voucher
from vouchers.services import create_sale


class BillerKeptOutOfMasterTests(TestCase):
    def setUp(self):
        world(self)  # ravi = a biller (not admin), allowed company C

    def test_biller_cannot_log_in_on_master(self):
        with MASTER:
            r = self.client.post("/login/", {"username": "ravi", "password": "x"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "counters only")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_existing_biller_session_is_ended(self):
        self.client.force_login(self.user)
        with MASTER:
            for url in ("/", "/day-entry/", "/reports/daybook/", "/items/", "/biller/", "/admin/"):
                self.client.force_login(self.user)
                r = self.client.get(url)
                self.assertRedirects(r, "/login/", fetch_redirect_response=False, msg_prefix=url)
            self.assertNotIn("_auth_user_id", self.client.session)

    def test_sync_api_still_open_to_counters(self):
        with MASTER:
            r = self.client.get("/api/sync/pull", {"since": 0}, HTTP_X_TERMINAL_CODE="T3", HTTP_X_TERMINAL_SECRET="s3")
        self.assertEqual(r.status_code, 200)

    def test_biller_still_logs_in_on_counter(self):
        with BILLER:
            r = self.client.post("/login/", {"username": "ravi", "password": "x"})
        self.assertRedirects(r, "/company/", fetch_redirect_response=False)

    def test_admin_logs_in_on_master(self):
        self.user.is_superuser = True
        self.user.save()
        with MASTER:
            r = self.client.post("/login/", {"username": "ravi", "password": "x"})
        self.assertRedirects(r, "/company/", fetch_redirect_response=False)


class AdminBillingOnMasterTests(TestCase):
    def setUp(self):
        world(self)
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        with MASTER:
            self.client.post("/company/", {"company": str(self.c.id)})

    def save(self, body):
        with MASTER:
            return self.client.post("/biller/api/save/", json.dumps(body), content_type="application/json")

    def test_menu_has_billing_and_purchase(self):
        with MASTER:
            page = self.client.get("/")
            self.assertContains(page, "New sales bill")   # the Dashboard button
            self.assertContains(page, ">BILL<")             # the menu uses the old program's names: BILL, PURCHASE
            self.assertContains(page, ">PURCHASE<")
            self.assertContains(self.client.get("/biller/"), 'id="bill"')
            self.assertContains(self.client.get("/biller/purchase/"), "Supplier invoice no")
            self.assertContains(self.client.get("/biller/bills/"), "Bills &amp; purchases")

    def test_sale_on_master_posts_at_once_with_master_stock(self):
        with MASTER:
            item = self.client.get("/biller/api/item/", {"code": "101"}).json()
        self.assertEqual(D(item["stock"]), D("10"))  # opening stock from the Master's own books
        r = self.save(sale_data(party_id=str(self.selvi.id), lines=[{"item_id": str(self.oil.id), "qty": "2"}],
                                payments=[{"mode": "CREDIT", "amount": "840"}]))
        self.assertEqual(r.status_code, 200, r.content)
        v = Voucher.objects.get(pk=r.json()["id"])
        self.assertEqual(v.number, f"C/M/{v.fy.label}/000001")
        self.assertTrue(LedgerPosting.objects.filter(voucher=v).exists())  # straight into the books
        self.assertEqual(StockMovement.objects.get(voucher=v).qty, D("-2"))
        with MASTER:
            self.assertEqual(D(self.client.get("/biller/api/item/", {"code": "101"}).json()["stock"]), D("8"))

    def test_purchase_on_master(self):
        r = self.save(sale_data(vtype="PURCHASE", include_tax=False, round_off=False, party_id=str(self.selvi.id),
                                lines=[{"item_id": str(self.oil.id), "qty": "5", "rate1": "360"}],
                                payments=[{"mode": "CREDIT", "amount": "1890"}]))
        self.assertEqual(r.status_code, 200, r.content)
        v = Voucher.objects.get(pk=r.json()["id"])
        self.assertEqual((v.vtype, v.terminal_code), ("PURCHASE", "M"))
        self.assertEqual(StockMovement.objects.get(voucher=v).qty, D("5"))

    def test_admin_edits_and_cancels_own_bill(self):
        r = self.save(sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]))
        vid = r.json()["id"]
        r = self.save(sale_data(edit_id=vid, lines=[{"item_id": str(self.oil.id), "qty": "3"}]))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(StockMovement.objects.get(voucher_id=vid).qty, D("-3"))
        with MASTER:
            page = self.client.get("/biller/bills/")
            self.assertContains(page, f"?edit={vid}")
            self.assertContains(self.client.get(f"/vouchers/{vid}/"), "Edit this bill")
            self.client.post(f"/biller/bills/{vid}/cancel/", {"reason": "test"})
        self.assertTrue(Voucher.objects.get(pk=vid).is_cancelled)
        self.assertFalse(LedgerPosting.objects.filter(voucher_id=vid).exists())

    def test_counter_bill_is_not_changed_on_master(self):
        with BILLER:
            v = create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]), terminal_code="T3",
                            username="x")
        r = self.save(sale_data(edit_id=str(v.id), lines=[{"item_id": str(self.oil.id), "qty": "3"}]))
        self.assertEqual(r.status_code, 403)
        self.assertIn("counter T3", r.json()["error"])
        with MASTER:
            self.client.post(f"/biller/bills/{v.id}/cancel/", {"reason": "x"})
            page = self.client.get("/biller/bills/")
        self.assertFalse(Voucher.objects.get(pk=v.pk).is_cancelled)
        self.assertNotContains(page, f"?edit={v.id}")
        self.assertContains(page, "Counter T3")

    def test_new_customer_on_master_is_not_queued_for_sync(self):
        from sync.models import Outbox

        with MASTER:
            r = self.client.post("/biller/api/party/", json.dumps({"name": "New Shop", "mobile": "9111111111"}),
                                 content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Outbox.objects.exists())
