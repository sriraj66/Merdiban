"""Admin decides per counter whether billers may edit / cancel saved bills (Setup > Counters)."""
import json

from django.test import TestCase

from masters.models import Terminal
from sync.biller import apply_pull
from sync.models import BillerState
from sync.tests import BILLER, MASTER, sale_data, world
from vouchers.models import Voucher
from vouchers.services import create_sale


class CounterBillRightsTests(TestCase):
    def setUp(self):
        world(self)
        with BILLER:
            self.bill = create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]),
                                    terminal_code="T3", username="ravi")
        self.client.force_login(self.user)
        with BILLER:
            self.client.post("/company/", {"company": str(self.c.id)})

    def turn_off(self, edit=False, cancel=False):
        Terminal.objects.filter(pk=self.term.pk).update(can_edit_bills=edit, can_cancel_bills=cancel)

    def test_allowed_by_default(self):
        with BILLER:
            page = self.client.get("/biller/bills/")
        self.assertContains(page, f"?edit={self.bill.id}")
        self.assertContains(page, ">Cancel</button>")

    def test_edit_turned_off(self):
        self.turn_off(cancel=True)
        with BILLER:
            page = self.client.get("/biller/bills/")
            self.assertNotContains(page, f"?edit={self.bill.id}")
            self.assertContains(page, ">Cancel</button>")
            self.assertRedirects(self.client.get(f"/biller/?edit={self.bill.id}"), "/biller/bills/",
                                 fetch_redirect_response=False)
            body = sale_data(edit_id=str(self.bill.id), lines=[{"item_id": str(self.oil.id), "qty": "3"}])
            r = self.client.post("/biller/api/save/", json.dumps(body), content_type="application/json")
        self.assertEqual(r.status_code, 403)
        self.assertIn("ask the admin", r.json()["error"])
        self.assertEqual(Voucher.objects.get(pk=self.bill.pk).rev, 1)

    def test_cancel_turned_off(self):
        self.turn_off(edit=True)
        with BILLER:
            self.assertNotContains(self.client.get("/biller/bills/"), ">Cancel</button>")
            self.client.post(f"/biller/bills/{self.bill.id}/cancel/", {"reason": "x"})
        self.assertFalse(Voucher.objects.get(pk=self.bill.pk).is_cancelled)

    def test_admin_login_may_always(self):
        self.turn_off()
        self.user.is_superuser = True
        self.user.save()
        with BILLER:
            self.client.post(f"/biller/bills/{self.bill.id}/cancel/", {"reason": "x"})
        self.assertTrue(Voucher.objects.get(pk=self.bill.pk).is_cancelled)

    def test_setting_on_master_reaches_counter(self):
        admin = self.user
        admin.is_superuser = True
        admin.save()
        with MASTER:
            r = self.client.post(f"/setup/counters/{self.term.id}/", {"code": "T3", "name": "", "companies": [str(self.c.id)],
                                                                    "can_cancel_bills": "on", "new_secret": ""})
            self.assertEqual(r.status_code, 302)
            data = self.client.get("/api/sync/pull", {"since": 0}, HTTP_X_TERMINAL_CODE="T3",
                                   HTTP_X_TERMINAL_SECRET="s3").json()
        self.assertFalse(data["terminal"]["can_edit_bills"])
        self.assertTrue(data["terminal"]["can_cancel_bills"])
        with BILLER:
            apply_pull(BillerState.get(), data)
        t = BillerState.get().terminal
        self.assertEqual((t.can_edit_bills, t.can_cancel_bills), (False, True))
        with MASTER:
            self.assertContains(self.client.get("/setup/counters/"), "no edit")
