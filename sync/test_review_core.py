"""Regression tests for the core / sync review (each test = one reported bug)."""
import json
import uuid
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase

from masters.models import CustomerItemRate, FinancialYear, Item, UserCompany
from sync.biller import apply_pull, push, retry_failed
from sync.models import BillerState, Outbox
from sync.tests import BILLER, MASTER, TODAY, sale_data, world
from vouchers.models import Voucher
from vouchers.services import BillError, create_sale, edit_voucher


class FakeHttp:
    """Sends the counter's push straight to the Master view in the same test database."""

    def __init__(self, client):
        self.client = client

    def post(self, url, json=None, timeout=None):
        with MASTER:
            r = self.client.post("/api/sync/push", data=__import__("json").dumps(json), content_type="application/json",
                                 HTTP_X_TERMINAL_CODE="T3", HTTP_X_TERMINAL_SECRET="s3")

        class R:
            def raise_for_status(self_inner):
                assert r.status_code == 200, r.content

            def json(self_inner):
                return r.json()
        return R()


class Base(TestCase):
    def setUp(self):
        world(self)
        st = BillerState.get()
        st.master_url = "http://master"
        st.secret = "s3"
        st.save()
        self.http = FakeHttp(self.client)

    def counter_bill(self, **kw):
        with BILLER:
            v = create_sale(self.c, sale_data(**kw), terminal_code="T3", username="ravi")
        # on a real counter the bill lives only there: hide it from the "Master" side of this shared DB
        return v


class OutboxTests(Base):
    def test_refused_bill_is_visible_and_can_be_resent(self):  # core #1
        self.counter_bill(lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        Voucher.objects.all().delete()  # it only exists on the counter
        FinancialYear.objects.filter(pk=self.fy.pk).update(status=FinancialYear.CLOSED)
        with BILLER:
            push(BillerState.get(), self.http)
        st = BillerState.get()
        self.assertEqual(st.failed_count, 1)  # shown in red, not hidden
        self.assertIn("closed", Outbox.objects.get().last_error)
        FinancialYear.objects.filter(pk=self.fy.pk).update(status=FinancialYear.OPEN)
        self.assertEqual(retry_failed(), 1)
        with BILLER:
            self.assertEqual(push(BillerState.get(), self.http), 1)
        self.assertEqual(Outbox.objects.get().status, Outbox.SENT)

    def test_counter_shows_refused_bills(self):
        self.counter_bill(lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        Outbox.objects.update(status=Outbox.FAILED, last_error="financial year 26-27 is closed")
        self.client.force_login(self.user)
        with BILLER:
            self.client.post("/company/", {"company": str(self.c.id)})
        with BILLER:
            self.assertEqual(self.client.get("/biller/status/").json()["failed"], 1)
            r = self.client.get("/biller/bills/")
        self.assertContains(r, "Not accepted")
        self.assertContains(r, "is closed")

    def test_stuck_rows_do_not_block_later_bills(self):  # core #5
        ghost = __import__("masters.models", fromlist=["Ledger"]).Ledger.objects.create(name="Ghost", klass="CUSTOMERS")
        for _ in range(55):
            self.counter_bill(party_id=str(ghost.id), lines=[{"item_id": str(self.oil.id), "qty": "1"}],
                              payments=[{"mode": "CREDIT", "amount": "420"}])
        good = self.counter_bill(lines=[{"item_id": str(self.gnut.id), "qty": "1"}])
        good_id = good.id
        Voucher.objects.all().delete()
        ghost.delete()  # the Master never received this customer
        with BILLER:
            for _ in range(3):
                push(BillerState.get(), self.http)
        self.assertTrue(Voucher.objects.filter(pk=good_id).exists())  # the cash bill got through
        self.assertEqual(Outbox.objects.get(doc_id=good_id).status, Outbox.SENT)

    def test_revisions_go_in_order(self):  # core #8
        v = self.counter_bill(lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        with BILLER:
            edit_voucher(v, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "2"}]), terminal_code="T3",
                         username="ravi")
        from sync.biller import _due_rows

        due = _due_rows(50)
        self.assertEqual([r.rev for r in due], [1])  # rev 2 waits until rev 1 is accepted


class BillMathsTests(Base):
    def test_four_decimal_qty_is_accepted_by_master(self):  # core #2
        Item.objects.filter(pk=self.oil.pk).update(decimals=3)  # sold loose, by weight
        v = self.counter_bill(lines=[{"item_id": str(self.oil.id), "qty": "1.2345"}])
        self.assertEqual(v.lines.get().qty, D("1.235"))
        self.assertEqual(v.lines.get().amount, D("518.70"))  # priced on the stored qty
        Voucher.objects.all().delete()
        with BILLER:
            self.assertEqual(push(BillerState.get(), self.http), 1)

    def test_inactive_item_refused_on_new_bill_but_kept_on_edit(self):  # core #6
        v = self.counter_bill(lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        Item.objects.filter(pk=self.oil.pk).update(is_active=False)
        with BILLER, self.assertRaises(BillError):
            create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]), terminal_code="T3",
                        username="ravi")
        with BILLER:
            edit_voucher(v, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "3"}]), terminal_code="T3",
                         username="ravi")

    def test_edit_cannot_silently_change_date(self):
        v = self.counter_bill(lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        other = TODAY.replace(day=1) if TODAY.day != 1 else TODAY.replace(day=2)
        with BILLER, self.assertRaises(BillError):
            edit_voucher(v, sale_data(date=other.isoformat(), lines=[{"item_id": str(self.oil.id), "qty": "1"}]),
                         terminal_code="T3", username="ravi")

    def test_changing_item_rate_updates_rate1(self):
        self.oil.rate = D("441")
        self.oil.save()
        self.oil.refresh_from_db()
        self.assertEqual(self.oil.rate1, D("420.0000"))


class PullTests(Base):
    def pull(self):
        with MASTER:
            data = self.client.get("/api/sync/pull", {"since": 0}, HTTP_X_TERMINAL_CODE="T3",
                                   HTTP_X_TERMINAL_SECRET="s3").json()
        with BILLER:
            apply_pull(BillerState.get(), data)
        return data

    def test_removed_user_loses_access_on_counter(self):  # core #3
        data = self.pull()
        self.assertTrue(next(u for u in data["users"] if u["username"] == "ravi")["is_active"])
        UserCompany.objects.filter(user=self.user).delete()
        data = self.pull()
        self.assertFalse(next(u for u in data["users"] if u["username"] == "ravi")["is_active"])
        # (shared test DB: the counter-side copy is the same row — check what the pull says)

    def test_deleted_special_rate_reaches_counter(self):  # core #4
        with MASTER:
            rate = CustomerItemRate.objects.create(ledger=self.selvi, item=self.oil, rate=D("300"))
        rid = str(rate.id)
        with MASTER:
            rate.delete()
            data = self.client.get("/api/sync/pull", {"since": 0}, HTTP_X_TERMINAL_CODE="T3",
                                   HTTP_X_TERMINAL_SECRET="s3").json()
        self.assertIn({"model": "customeritemrate", "id": rid}, data["deleted"])


class AddCompanyToCounterTests(TestCase):
    """Regression: ticking an existing company for a counter that already synced gave
    'FOREIGN KEY constraint failed' on every sync — the counter never received that company."""

    def test_company_added_later_is_downloaded_in_full(self):
        from masters.models import Company, Terminal

        world(self)
        with MASTER:
            mill = Company.objects.create(code="001", name="MILL", state_code="33")
            Item.objects.create(company=mill, code="1", name="MILL OIL", rate=D("100"))
        term = Terminal.objects.get(code="T3")
        # first sync: counter T3 only bills company C
        with MASTER:
            first = self.client.get("/api/sync/pull", {"since": 0}, HTTP_X_TERMINAL_CODE="T3",
                                    HTTP_X_TERMINAL_SECRET="s3").json()
        # later the admin ticks MILL for T3 (nothing about MILL itself changes)
        with MASTER:
            term.companies.add(mill)
            later = self.client.get("/api/sync/pull", {"since": first["version"]}, HTTP_X_TERMINAL_CODE="T3",
                                    HTTP_X_TERMINAL_SECRET="s3").json()
        self.assertIn(str(mill.id), later["terminal"]["companies"])
        self.assertEqual(later["changes"]["company"], [])  # the incremental pull alone would miss it

        class Http:  # counter -> Master, both in this test database
            def __init__(s, client):
                s.client = client

            def get(s, url, params=None, timeout=None):
                with MASTER:
                    r = s.client.get("/api/sync/pull", params, HTTP_X_TERMINAL_CODE="T3", HTTP_X_TERMINAL_SECRET="s3")

                class R:
                    def raise_for_status(self_):
                        assert r.status_code == 200

                    def json(self_):
                        return r.json()
                return R()

        from sync.biller import needs_full_pull, pull

        # pretend the counter has never seen MILL
        self.assertTrue(needs_full_pull({"changes": {"company": []},
                                         "terminal": {"companies": [str(mill.id), str(uuid.uuid4())]}}))
        st = BillerState.get()
        st.master_url, st.secret, st.last_pull_version = "http://master", "s3", first["version"]
        st.save()
        with BILLER:
            pull(st, Http(self.client))  # must not raise
        self.assertEqual(set(term.companies.values_list("code", flat=True)), {"C", "001"})


class WholeUnitsTests(Base):
    def test_whole_unit_items_refuse_fractions(self):  # biller #5
        with BILLER, self.assertRaises(BillError):
            create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1.5"}]), terminal_code="T3",
                        username="ravi")
        with BILLER, self.assertRaises(BillError):  # 0.0000001 rounds to 0
            create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1e-7"}]), terminal_code="T3",
                        username="ravi")
