"""Regression: editing a counter's / user's company list on the Master did not reach a logged-in counter,
and the counter showed only "Offline" (notes.txt, 2026-11-20)."""
from decimal import Decimal as D

from django.test import TestCase

from masters.models import Company, Item, UserCompany
from sync.biller import NOT_REACHABLE, needs_full_pull, pull, run_once
from sync.models import BillerState
from sync.tests import BILLER, MASTER, world


class Http:
    """Counter -> Master, both in this test database."""

    def __init__(self, client):
        self.client = client
        self.since = []

    def get(self, url, params=None, timeout=None):
        self.since.append(int(params["since"]))
        with MASTER:
            r = self.client.get("/api/sync/pull", params, HTTP_X_TERMINAL_CODE="T3", HTTP_X_TERMINAL_SECRET="s3")

        class R:
            def raise_for_status(self_):
                assert r.status_code == 200

            def json(self_):
                return r.json()
        return R()

    def post(self, url, json=None, timeout=None):  # nothing to push in these tests
        raise AssertionError("no push expected")


class CounterCompanyListTests(TestCase):
    def setUp(self):
        world(self)
        self.http = Http(self.client)
        st = BillerState.get()
        st.master_url, st.secret = "http://master", "s3"
        st.save()
        with BILLER:
            pull(BillerState.get(), self.http)  # first sync: only company C

    def test_company_ticked_together_with_a_change_to_it_still_downloads_its_items(self):
        """The old check looked for companies missing from the pull's "company" list. When the company
        row itself changed in the same window it was in that list, its items were not -> FK error forever."""
        with MASTER:
            mill = Company.objects.create(code="001", name="MILL", state_code="33")
            Item.objects.create(company=mill, code="1", name="MILL OIL", rate=D("100"))
        # the counter happens to have the company row already (as on a counter that had it ticked before)
        st = BillerState.get()
        with MASTER:
            self.term.companies.add(mill)
            mill.name = "MILL (renamed)"
            mill.save()
        self.assertTrue(needs_full_pull({"terminal": {"companies": [str(self.c.id), str(mill.id)]}}, st))
        self.http.since.clear()
        with BILLER:
            pull(st, self.http)
        self.assertEqual(self.http.since[-1], 0)  # downloaded everything again
        self.assertTrue(Item.objects.filter(company=mill, code="1").exists())
        self.assertEqual(set(BillerState.get().synced_companies), {str(self.c.id), str(mill.id)})

    def test_company_unticked_then_ticked_again_gets_changes_made_meanwhile(self):
        with MASTER:
            self.term.companies.remove(self.c)
        with BILLER:
            pull(BillerState.get(), self.http)
        with MASTER:
            new_item = Item.objects.create(company=self.c, code="999", name="ADDED WHILE UNTICKED", rate=D("10"))
        with BILLER:
            pull(BillerState.get(), self.http)  # still unticked: not sent
        with MASTER:
            self.term.companies.add(self.c)
        self.http.since.clear()
        with BILLER:
            pull(BillerState.get(), self.http)
        self.assertEqual(self.http.since[-1], 0)
        self.assertTrue(Item.objects.filter(pk=new_item.pk).exists())

    def test_user_company_change_reaches_counter(self):
        with MASTER:
            mill = Company.objects.create(code="001", name="MILL", state_code="33")
            self.term.companies.add(mill)
            UserCompany.objects.create(user=self.user, company=mill)
        with BILLER:
            pull(BillerState.get(), self.http)
        self.assertEqual(set(UserCompany.objects.filter(user=self.user).values_list("company__code", flat=True)),
                         {"C", "001"})
        self.client.force_login(self.user)
        with BILLER:
            r = self.client.get("/company/")
        self.assertContains(r, "MILL")

    def test_pull_that_does_not_fit_falls_back_to_full_download(self):
        """Any other missing row (never received) must not leave the counter stuck: one full download.
        (One shared test DB can't really miss a row, so the first apply is made to fail like SQLite does.)"""
        from unittest import mock

        from django.db import IntegrityError

        import sync.biller as sb

        real, calls = sb.apply_pull, []

        def flaky(state, data):
            calls.append(data["version"])
            if len(calls) == 1:
                raise IntegrityError("FOREIGN KEY constraint failed")
            return real(state, data)

        self.http.since.clear()
        with BILLER, mock.patch.object(sb, "apply_pull", flaky):
            pull(BillerState.get(), self.http)  # must not raise
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(self.http.since[0], 0)
        self.assertEqual(self.http.since[-1], 0)


class StatusPillTests(TestCase):
    def setUp(self):
        world(self)

    def test_sync_error_is_not_shown_as_offline(self):
        st = BillerState.get()
        st.last_error = "FOREIGN KEY constraint failed"
        st.save()
        self.assertEqual(st.sync_state, "error")
        self.client.force_login(self.user)
        with BILLER:
            self.client.post("/company/", {"company": str(self.c.id)})
        with BILLER:
            data = self.client.get("/biller/status/").json()
            page = self.client.get("/biller/bills/")
        self.assertEqual(data["state"], "error")
        self.assertContains(page, "Sync error")

    def test_master_unreachable_is_offline(self):
        st = BillerState.get()
        st.last_error = NOT_REACHABLE
        st.save()
        self.assertEqual(st.sync_state, "offline")

    def test_run_once_reports_master_errors(self):
        st = BillerState.get()
        st.master_url, st.secret = "http://master", "wrong"

        class Bad:
            def get(self, *a, **k):
                raise RuntimeError("FOREIGN KEY constraint failed")

            def post(self, *a, **k):
                raise RuntimeError("FOREIGN KEY constraint failed")
        st.save()
        with BILLER:
            res = run_once(Bad())
        self.assertFalse(res["ok"])
        self.assertEqual(BillerState.get().sync_state, "error")

