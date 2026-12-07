"""End-to-end logic tests.

A counter and the Master normally have separate databases. Here one test DB plays both:
we create a bill in *biller mode*, take the outbox payload, delete the local copy (as if it
only existed on the counter), then push the payload to the Master API in *master mode*.
"""
import datetime as dt
import json
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from masters.models import (
    Company, FinancialYear, GroupItemRate, Item, Ledger, LedgerOpening, PriceGroup, Terminal, UserCompany,
    ensure_system_ledgers, system_ledger,
)
from posting.models import LedgerPosting, StockMovement
from reports.services import day_book, statement, stock_report
from sync.biller import local_stock
from sync.models import BillerState, LedgerMerge, Outbox, StockSnapshot
from vouchers.models import Voucher, VoucherRevision
from vouchers.services import BillError, cancel_sale, create_sale, edit_sale

TODAY = timezone.localdate()
BILLER = override_settings(MERDIBAN_MODE="biller")
MASTER = override_settings(MERDIBAN_MODE="master")


def world(test):
    with MASTER:
        ensure_system_ledgers()
        test.bank = Ledger.objects.create(name="SBI – C", klass="BANK")
        test.c = Company.objects.create(code="C", name="Murugan Oil Stores", state_code="33", default_bank=test.bank)
        test.a = Company.objects.create(code="A", name="Oil Mills", state_code="33")
        test.fy = FinancialYear.for_date(test.c, TODAY)
        test.oil = Item.objects.create(company=test.c, code="101", part_no="01", name="GINGELLY OIL 1L", gst_pct=D("5"),
                                       rate=D("420"), cost_rate=D("360"), opening_stock=D("10"))
        test.gnut = Item.objects.create(company=test.c, code="104", name="GROUNDNUT OIL 5L", gst_pct=D("5"),
                                        rate=D("1120"), cost_rate=D("950"), opening_stock=D("3"))
        test.grp = PriceGroup.objects.create(name="Wholesale", discount_pct=D("0"))
        GroupItemRate.objects.create(group=test.grp, item=test.gnut, rate=D("1050"))
        test.selvi = Ledger.objects.create(name="Selvi", mobile="9000000001", klass="CUSTOMERS", state_code="33",
                                           price_group=test.grp)
        test.blr = Ledger.objects.create(name="Bangalore Foods", gstin="29AAACB9876K1Z2", state_code="29",
                                         klass="CUSTOMERS")
        test.term = Terminal.objects.create(code="T3")
        test.term.set_secret("s3")
        test.term.save()
        test.term.companies.set([test.c])
        User = get_user_model()
        test.user = User.objects.create_user("ravi", password="x")
        UserCompany.objects.create(user=test.user, company=test.c)
    state = BillerState.get()
    state.terminal, state.terminal_code = test.term, "T3"
    state.save()


def sale_data(**kw):
    data = {"date": TODAY.isoformat(), "party_id": None, "include_tax": True, "round_off": True, "lines": [],
            "payments": []}
    data.update(kw)
    return data


class SyncFlowTests(TestCase):
    def setUp(self):
        world(self)
        self.headers = {"HTTP_X_TERMINAL_CODE": "T3", "HTTP_X_TERMINAL_SECRET": "s3"}

    # ---- helpers
    def bill_on_counter(self, data, keep_local=False):
        with BILLER:
            v = create_sale(self.c, data, terminal_code="T3", username="ravi")
        docs = self.take_outbox()
        if not keep_local:
            Voucher.objects.filter(pk=v.pk).delete()  # it only lived on the counter
        return v, docs

    def take_outbox(self):
        docs = [{"type": r.doc_type, "id": str(r.doc_id), "rev": r.rev, "payload": r.payload}
                for r in Outbox.objects.order_by("id")]
        Outbox.objects.all().delete()
        return docs

    def push(self, docs):
        with MASTER:
            r = self.client.post("/api/sync/push", data=json.dumps({"docs": docs}),
                                 content_type="application/json", **self.headers)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()["results"]

    # ---- tests
    def test_bad_secret_rejected(self):
        r = self.client.post("/api/sync/push", data="{}", content_type="application/json",
                             HTTP_X_TERMINAL_CODE="T3", HTTP_X_TERMINAL_SECRET="nope")
        self.assertEqual(r.status_code, 401)

    def test_cash_bill_posts_to_day_book(self):
        v, docs = self.bill_on_counter(sale_data(lines=[{"item_id": str(self.oil.id), "qty": "2"}]))
        self.assertEqual(v.number, f"C/T3/{self.fy.label}/000001")
        self.assertEqual(v.total, D("840.00"))
        res = self.push(docs)
        self.assertEqual(res[0]["status"], "ok", res)
        mv = Voucher.objects.get(pk=v.pk)
        self.assertEqual(mv.sync_status, Voucher.SYNCED)
        book = day_book([self.c], TODAY)
        self.assertEqual(book.total_debit, D("840.00"))
        self.assertEqual(book.closing, D("840.00"))
        self.assertEqual(stock_report(self.c)[0].closing, D("8"))
        posts = LedgerPosting.objects.filter(voucher=mv)
        self.assertEqual(sum(p.debit for p in posts), sum(p.credit for p in posts))

    def test_push_is_idempotent(self):
        _, docs = self.bill_on_counter(sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]))
        self.push(docs)
        res = self.push(docs)  # network retry
        self.assertTrue(res[0]["duplicate"])
        self.assertEqual(Voucher.objects.count(), 1)
        self.assertEqual(StockMovement.objects.count(), 1)

    def test_split_payment_tallies(self):
        # Selvi: group rate 1050 for groundnut 5L. 2 x 1050 = 2100; cash 1000, bank 600, credit 500
        _, docs = self.bill_on_counter(sale_data(
            party_id=str(self.selvi.id),
            lines=[{"item_id": str(self.gnut.id), "qty": "2"}],
            payments=[{"mode": "CASH", "amount": "1000"}, {"mode": "BANK", "amount": "600", "reference": "UPI123"},
                      {"mode": "CREDIT", "amount": "500"}]))
        self.assertEqual(docs[0]["payload"]["lines"][0]["rule"], "GRP")
        self.assertEqual(self.push(docs)[0]["status"], "ok")
        self.assertEqual(day_book([self.c], TODAY).total_debit, D("1000.00"))  # only cash
        st = statement(self.selvi, self.c, TODAY, TODAY)
        self.assertEqual(st.total_debit, D("2100.00"))
        self.assertEqual(st.total_credit, D("1600.00"))
        self.assertEqual(st.closing, D("500.00"))  # owes us the credit part
        bank_bal = sum(p.debit - p.credit for p in LedgerPosting.objects.filter(ledger=self.bank))
        self.assertEqual(bank_bal, D("600.00"))

    def test_credit_needs_customer_and_payments_must_match(self):
        with BILLER:
            with self.assertRaises(BillError):
                create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}],
                                              payments=[{"mode": "CREDIT", "amount": "420"}]), terminal_code="T3",
                            username="ravi")
            with self.assertRaises(BillError):
                create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}],
                                              payments=[{"mode": "CASH", "amount": "100"}]), terminal_code="T3",
                            username="ravi")
        self.assertEqual(Voucher.objects.count(), 0)
        self.assertEqual(Outbox.objects.count(), 0)

    def test_inter_state_uses_igst(self):
        v, docs = self.bill_on_counter(sale_data(party_id=str(self.blr.id), include_tax=False, round_off=False,
                                                 lines=[{"item_id": str(self.oil.id), "qty": "1"}],
                                                 payments=[{"mode": "CREDIT", "amount": "420.00"}]))
        self.assertTrue(v.inter_state)
        self.assertEqual((v.igst, v.cgst), (D("20.00"), D("0")))
        self.assertEqual(self.push(docs)[0]["status"], "ok")

    def test_edit_and_cancel_repost(self):
        v, docs = self.bill_on_counter(sale_data(lines=[{"item_id": str(self.oil.id), "qty": "2"}]), keep_local=True)
        with BILLER:
            v = edit_sale(v, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]), terminal_code="T3",
                          username="ravi", reason="qty wrong")
            docs += self.take_outbox()
            v = cancel_sale(v, terminal_code="T3", username="ravi", reason="returned")
            docs += self.take_outbox()
        Voucher.objects.filter(pk=v.pk).delete()
        res = self.push(docs)  # rev 1, 2, 3 arrive together after being offline
        self.assertEqual([r["status"] for r in res], ["ok", "ok", "ok"])
        mv = Voucher.objects.get(pk=v.pk)
        self.assertEqual((mv.rev, mv.status), (3, Voucher.CANCELLED))
        self.assertFalse(LedgerPosting.objects.filter(voucher=mv).exists())
        self.assertEqual(stock_report(self.c)[0].closing, D("10"))
        self.assertEqual(VoucherRevision.objects.filter(voucher=mv).count(), 3)

    def test_conflicting_edits_flagged(self):
        v, docs = self.bill_on_counter(sale_data(lines=[{"item_id": str(self.oil.id), "qty": "2"}]), keep_local=True)
        with BILLER:
            edit_sale(v, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "3"}]), terminal_code="T3",
                      username="ravi")
            rev2 = self.take_outbox()
        Voucher.objects.filter(pk=v.pk).delete()
        self.push(docs + rev2)
        # another edit also made from rev 1 (e.g. elsewhere) arrives later as rev 3
        stale = json.loads(json.dumps(rev2[0]))
        stale["rev"] = stale["payload"]["rev"] = 3
        stale["payload"]["revision"]["rev"], stale["payload"]["revision"]["base_rev"] = 3, 1
        res = self.push([stale])
        self.assertTrue(res[0]["conflict"])
        self.assertTrue(Voucher.objects.get(pk=v.pk).conflict)

    def test_offline_customer_duplicate_is_merged(self):
        with BILLER:
            from sync.biller import enqueue_party

            dup = Ledger.objects.create(name="Selvi Akka", mobile="9000000001", klass="CUSTOMERS")
            enqueue_party(dup)
        party_doc = self.take_outbox()
        _, docs = self.bill_on_counter(sale_data(party_id=str(dup.id),
                                                 lines=[{"item_id": str(self.oil.id), "qty": "1"}],
                                                 payments=[{"mode": "CREDIT", "amount": "420"}]))
        Ledger.objects.filter(pk=dup.pk).delete()
        res = self.push(party_doc + docs)
        self.assertEqual(res[0]["merged_into"], str(self.selvi.id))
        self.assertEqual(res[1]["status"], "ok", res)
        self.assertEqual(Voucher.objects.get().party_id, self.selvi.id)
        self.assertTrue(LedgerMerge.objects.filter(from_id=dup.id).exists())

    def test_closed_year_rejected(self):
        _, docs = self.bill_on_counter(sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]))
        FinancialYear.objects.filter(pk=self.fy.pk).update(status=FinancialYear.CLOSED)
        res = self.push(docs)
        self.assertEqual(res[0]["status"], "error")
        self.assertIn("closed", res[0]["message"])

    def test_tampered_totals_rejected(self):
        _, docs = self.bill_on_counter(sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]))
        docs[0]["payload"]["total"] = "1.00"
        self.assertEqual(self.push(docs)[0]["status"], "error")

    def test_other_company_rejected(self):
        a_item = Item.objects.create(company=self.a, code="1", name="X", rate=D("10"))
        with BILLER:
            v = create_sale(self.a, sale_data(lines=[{"item_id": str(a_item.id), "qty": "1"}]), terminal_code="T3",
                            username="ravi")
        docs = self.take_outbox()
        Voucher.objects.filter(pk=v.pk).delete()
        self.assertIn("not allowed", self.push(docs)[0]["message"])

    def test_pull_gives_only_own_companies_and_stock(self):
        Item.objects.create(company=self.a, code="999", name="OTHER CO ITEM", rate=D("1"))
        with MASTER:
            r = self.client.get("/api/sync/pull", {"since": 0}, **self.headers)
        data = r.json()
        codes = {i["code"] for i in data["changes"]["item"]}
        self.assertEqual(codes, {"101", "104"})
        self.assertEqual(D(data["stock"][str(self.oil.id)]), D("10"))
        self.assertIn("ravi", [u["username"] for u in data["users"]])
        with MASTER:
            r2 = self.client.get("/api/sync/pull", {"since": data["version"]}, **self.headers)
        self.assertEqual(r2.json()["changes"]["item"], [])

    def test_apply_pull_twice_updates_rows(self):
        """Regression: second pull must UPDATE existing rows (UUID pk default made Django INSERT)."""
        from sync.biller import apply_pull

        with MASTER:
            data = self.client.get("/api/sync/pull", {"since": 0}, **self.headers).json()
        state = BillerState.get()
        with BILLER:
            apply_pull(state, data)
            data["changes"]["item"][0]["name"] = "RENAMED"
            apply_pull(state, data)
        self.assertTrue(Item.objects.filter(name="RENAMED").exists())
        self.assertEqual(Terminal.objects.filter(code="T3").count(), 1)


class LocalStockTests(TestCase):
    def setUp(self):
        world(self)
        StockSnapshot.objects.create(item=self.oil, qty=D("10"))
        st = BillerState.get()
        st.snapshot_version = 100
        st.save()

    def test_pending_bills_reduce_stock_and_snapshot_takes_over(self):
        with BILLER:
            v = create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "3"}]), terminal_code="T3",
                            username="ravi")
            self.assertEqual(local_stock([self.oil.id])[str(self.oil.id)], D("7"))
            # Master acked it at version 101, snapshot (v100) doesn't include it yet -> still 7
            Voucher.objects.filter(pk=v.pk).update(sync_status=Voucher.SYNCED, acked_version=101,
                                                   acked_stock={str(self.oil.id): -3.0})
            self.assertEqual(local_stock([self.oil.id])[str(self.oil.id)], D("7"))
            # next pull: snapshot v101 already contains the sale -> 7 from the Master
            StockSnapshot.objects.filter(item=self.oil).update(qty=D("7"))
            BillerState.objects.update(snapshot_version=101)
            self.assertEqual(local_stock([self.oil.id])[str(self.oil.id)], D("7"))
            # edited after sync (qty 3 -> 5): only the difference is applied
            v.refresh_from_db()
            edit_sale(v, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "5"}]), terminal_code="T3",
                      username="ravi")
            self.assertEqual(local_stock([self.oil.id])[str(self.oil.id)], D("5"))

    def test_bill_numbers_restart_each_fy(self):
        next_fy_day = dt.date(FinancialYear.for_date(self.c, TODAY).end.year, 4, 1)
        with BILLER:
            v1 = create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]), terminal_code="T3",
                             username="ravi")
            v2 = create_sale(self.c, sale_data(date=next_fy_day.isoformat(),
                                               lines=[{"item_id": str(self.oil.id), "qty": "1"}]),
                             terminal_code="T3", username="ravi")
        self.assertTrue(v1.number.endswith("/000001"))
        self.assertTrue(v2.number.endswith("/000001"))
        self.assertNotEqual(v1.fy_id, v2.fy_id)


class OpeningBalanceTests(TestCase):
    def setUp(self):
        world(self)

    def test_statement_starts_from_opening(self):
        LedgerOpening.objects.create(ledger=self.selvi, company=self.c, fy=self.fy, amount=D("1500"))
        st = statement(self.selvi, self.c, TODAY, TODAY)
        self.assertEqual((st.opening, st.closing), (D("1500"), D("1500")))

    def test_day_book_combined(self):
        with MASTER:  # bills made directly on the Master post immediately
            create_sale(self.c, sale_data(lines=[{"item_id": str(self.oil.id), "qty": "1"}]), terminal_code="M",
                        username="ravi")
            a_item = Item.objects.create(company=self.a, code="1", name="X", rate=D("100"), gst_pct=D("0"))
            create_sale(self.a, sale_data(lines=[{"item_id": str(a_item.id), "qty": "1"}]), terminal_code="M",
                        username="ravi")
        self.assertEqual(day_book([self.c], TODAY).closing, D("420.00"))
        self.assertEqual(day_book([self.c, self.a], TODAY).closing, D("520.00"))
        self.assertEqual(system_ledger("CASH").system_code, "CASH")
