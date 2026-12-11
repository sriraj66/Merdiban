"""Office tools: GST filing tracker, work schedule, GSTR-2A / 2B reconciliation, CSV import of GST invoices."""
import datetime as dt
import json
from decimal import Decimal as D

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from masters.models import FilingRecord, Ledger, WorkItem
from reports import reconcile as rc
from reports.test_review_dashboard import admin_login
from sync.tests import MASTER, TODAY, world
from vouchers import gst_csv
from vouchers.models import Voucher
from vouchers.services import BillError, create_gst_entry

K = dict(terminal_code="M", username="x")


@MASTER
class FilingAndWorkTests(TestCase):
    def setUp(self):
        world(self)
        admin_login(self)

    def test_filing_grid_save_late_and_clear(self):
        r = self.client.get("/gst-filing/")
        self.assertEqual(r.status_code, 200)
        period = TODAY.replace(day=1) - dt.timedelta(days=40)
        period = period.replace(day=1)
        post = {"period": period.strftime("%Y-%m"), "ftype": "GSTR1", "filed_on": TODAY.isoformat(), "ack_no": "AA123",
                "amount": "1500.50", "note": "ok"}
        self.client.post("/gst-filing/", post, follow=True)
        rec = FilingRecord.objects.get(company=self.c, period=period, ftype="GSTR1")
        self.assertEqual((rec.ack_no, rec.amount), ("AA123", D("1500.50")))
        self.assertEqual(rec.due_date.day, 11)
        self.assertTrue(rec.late)                                                     # filed long after the 11th
        self.client.post("/gst-filing/", {**post, "ack_no": "BB9"})                     # again = update, not a second row
        self.assertEqual(FilingRecord.objects.filter(company=self.c).count(), 1)
        self.assertEqual(FilingRecord.objects.get().ack_no, "BB9")
        self.assertContains(self.client.get(f"/gst-filing/?year={period.isoformat()}"), "BB9")
        self.client.post("/gst-filing/", {**post, "clear": "1"})
        self.assertEqual(FilingRecord.objects.count(), 0)
        for bad in ({"period": "garbage", "ftype": "GSTR1"}, {**post, "filed_on": "x"}, {**post, "amount": "-5"},
                    {**post, "amount": "abc"}, {**post, "ftype": "ZZZ"}):
            self.assertEqual(self.client.post("/gst-filing/", bad, follow=True).status_code, 200)
        self.assertEqual(FilingRecord.objects.count(), 0)

    def test_overdue_is_flagged_for_an_unfiled_old_month(self):
        page = self.client.get(f"/gst-filing/?year={(TODAY - dt.timedelta(days=100)).isoformat()}")
        self.assertContains(page, "Not filed")

    def test_work_schedule_add_done_reopen_delete_and_filters(self):
        self.client.post("/work-schedule/", {"action": "add", "work": "File GSTR-3B", "date": TODAY.isoformat(),
                                             "assigned_to": "ravi"})
        w = WorkItem.objects.get()
        self.assertEqual((w.status, w.assigned_to, w.company), ("PENDING", "ravi", self.c))
        self.assertContains(self.client.get("/work-schedule/"), "File GSTR-3B")
        self.client.post("/work-schedule/", {"action": "done", "id": str(w.id)})
        w.refresh_from_db()
        self.assertEqual((w.status, w.completed_on), ("DONE", TODAY))
        self.assertNotContains(self.client.get("/work-schedule/"), "File GSTR-3B")      # pending only by default
        self.assertContains(self.client.get("/work-schedule/?status=DONE&user=ravi"), "File GSTR-3B")
        self.assertNotContains(self.client.get("/work-schedule/?status=ALL&user=other"), "File GSTR-3B")
        self.client.post("/work-schedule/", {"action": "reopen", "id": str(w.id)})
        w.refresh_from_db()
        self.assertEqual(w.status, "PENDING")
        self.client.post("/work-schedule/", {"action": "add", "work": "  "})
        self.assertEqual(WorkItem.objects.count(), 1)                                   # empty work refused
        self.client.post("/work-schedule/", {"action": "delete", "id": str(w.id)})
        self.assertEqual(WorkItem.objects.count(), 0)
        self.assertEqual(self.client.post("/work-schedule/", {"action": "done", "id": "not-a-uuid"}).status_code, 404)


PORTAL_2A = {"b2b": [{"ctin": "33AAAPK1234A1Z5", "trdnm": "Kumar Estates", "inv": [
    {"inum": "R-114", "idt": TODAY.strftime("%d-%m-%Y"), "val": 29500.0,
     "itms": [{"num": 1, "itm_det": {"rt": 18, "txval": 25000, "camt": 2250, "samt": 2250, "iamt": 0, "csamt": 0}}]},
    {"inum": "R-115", "idt": TODAY.strftime("%d-%m-%Y"), "val": 1180.0,
     "itms": [{"itm_det": {"rt": 18, "txval": 1000, "camt": 90, "samt": 90, "iamt": 0}}]},
    {"inum": "R-0116", "idt": TODAY.strftime("%d-%m-%Y"), "val": 590.0,
     "itms": [{"itm_det": {"rt": 18, "txval": 500, "camt": 45, "samt": 45, "iamt": 0}}]}]}],
    "cdnr": [{"ctin": "33AAAPK1234A1Z5", "nt": [{"ntnum": "CN1"}]}]}


@MASTER
class ReconcileTests(TestCase):
    def setUp(self):
        world(self)
        admin_login(self)
        self.rent = Ledger.objects.create(name="Shop rent", klass="EXPENSES")
        self.sup = Ledger.objects.create(name="Kumar Estates", klass="SUPPLIERS", state_code="33", gstin="33AAAPK1234A1Z5")

    def buy(self, inv, taxable, **kw):
        d = {"date": TODAY.isoformat(), "party_id": str(self.sup.id), "ledger_id": str(self.rent.id), "taxable": taxable,
             "gst_pct": "18", "mode": "CREDIT", "supplier_invoice_no": inv}
        d.update(kw)
        return create_gst_entry(self.c, Voucher.PURCHASE, d, **K)

    def test_parse_2a_and_2b_layouts_and_number_normalisation(self):
        inv, notes = rc.parse_portal(json.dumps(PORTAL_2A))
        self.assertEqual((len(inv), notes), (3, 1))
        self.assertEqual((inv[0].taxable, inv[0].cgst, inv[0].tax), (D("25000.00"), D("2250.00"), D("4500.00")))
        b = {"data": {"docdata": {"b2b": [{"ctin": "33AAAPK1234A1Z5", "inv": [{"inum": "X1", "dt": "05-12-2026", "val": 118,
             "items": [{"txval": 100, "igst": 18, "cgst": 0, "sgst": 0, "rt": 18}]}]}]}}}
        got, _ = rc.parse_portal(json.dumps(b))
        self.assertEqual((got[0].igst, got[0].value, got[0].date), (D("18.00"), D("118.00"), dt.date(2026, 12, 5)))
        self.assertEqual(rc.norm_invoice("INV-0012"), rc.norm_invoice("inv 12"))
        self.assertEqual(rc.norm_invoice("R-0116"), rc.norm_invoice("r116"))
        for bad in ("not json", "[]", '{"x": 1}'):
            with self.assertRaises(rc.ReconcileError):
                rc.parse_portal(bad)

    def test_matched_differs_only_portal_only_books(self):
        self.buy("R-114", "25000")            # matches exactly
        self.buy("R-115", "1200")             # value differs (portal says 1000)
        self.buy("R-999", "300")              # in books only
        # R-0116 is in the portal only
        inv, _ = rc.parse_portal(json.dumps(PORTAL_2A))
        res = rc.reconcile(self.c, inv)
        self.assertEqual([m.portal.number for m in res.matched], ["R-114"])
        self.assertEqual([m.portal.number for m in res.differs], ["R-115"])
        self.assertEqual(res.differs[0].diff_value, D("236.00"))
        self.assertEqual([m.portal.number for m in res.only_portal], ["R-0116"])
        self.assertEqual([m.book.supplier_invoice_no for m in res.only_books], ["R-999"])
        self.assertEqual(res.itc_portal_only, D("90.00"))
        self.assertEqual(res.itc_books_only, D("54.00"))

    def test_leading_zero_and_rounding_still_match(self):
        self.buy("R-116", "500", round_off="0")                        # their R-0116, value 590.00
        inv, _ = rc.parse_portal(json.dumps(PORTAL_2A))
        self.assertIn("R-0116", [m.portal.number for m in rc.reconcile(self.c, inv).matched])

    def test_unregistered_and_cancelled_and_other_company_are_ignored(self):
        v = self.buy("R-114", "25000")
        from vouchers.services import cancel_voucher
        cancel_voucher(v, **K)
        inv, _ = rc.parse_portal(json.dumps(PORTAL_2A))
        res = rc.reconcile(self.c, inv)
        self.assertEqual((len(res.matched), len(res.only_books)), (0, 0))          # the cancelled purchase isn't "in the books"
        self.assertEqual(len(res.only_portal), 3)

    def test_screen_upload_then_result_and_export(self):
        self.buy("R-114", "25000")
        r = self.client.post("/reports/gstr2-reconcile/", {"file": SimpleUploadedFile("2a.json", json.dumps(PORTAL_2A).encode())})
        self.assertEqual(r.status_code, 302)
        page = self.client.get(r["Location"])
        self.assertContains(page, "GSTR-2A / 2B reconciliation")
        self.assertContains(page, "R-0116")
        self.assertEqual(self.client.get(r["Location"] + "&export=csv")["Content-Type"].split(";")[0], "text/csv")
        self.assertEqual(self.client.get(r["Location"] + "&print=1").status_code, 200)
        bad = self.client.post("/reports/gstr2-reconcile/", {"file": SimpleUploadedFile("x.json", b"nope")}, follow=True)
        self.assertContains(bad, "not a JSON file")
        self.assertEqual(self.client.get("/reports/gstr2-reconcile/?token=../../etc/passwd").status_code, 200)
        self.assertEqual(self.client.get("/reports/gstr2-reconcile/").status_code, 200)


CSV = """type,date,invoice_no,party_gstin,party_name,account,taxable,gst_pct,hsn,mode,narration
PURCHASE,05-12-2026,R-114,33AAAPK1234A1Z5,Kumar Estates,Shop rent,25000,18,997212,CREDIT,December rent
SALE,{d},C-21,,Walk-in,Commission received,8000,12,9983,CASH,
"""


@MASTER
class GstCsvImportTests(TestCase):
    def setUp(self):
        world(self)
        admin_login(self)
        Ledger.objects.create(name="Shop rent", klass="EXPENSES")
        Ledger.objects.create(name="Commission received", klass="INCOME")
        self.sup = Ledger.objects.create(name="Kumar Estates", klass="SUPPLIERS", state_code="33", gstin="33AAAPK1234A1Z5")
        self.csv = CSV.format(d=TODAY.strftime("%d-%m-%Y"))

    def test_check_then_apply_enters_both_and_links_the_party(self):
        rows = gst_csv.check(self.c, self.csv)
        self.assertEqual([r.error for r in rows], ["", ""])
        self.assertEqual([r.total for r in rows], [D("29500"), D("8960")])
        made = gst_csv.apply(self.c, self.csv, "x")
        self.assertEqual(len(made), 2)
        p = Voucher.objects.get(vtype="PURCHASE", gst_entry=True)
        self.assertEqual((p.party, p.supplier_invoice_no, p.cgst, p.total), (self.sup, "R-114", D("2250.00"), D("29500.00")))
        s = Voucher.objects.get(vtype="SALE", gst_entry=True)
        self.assertEqual((s.party_name, s.narration, s.igst + s.cgst, s.total), ("Walk-in", "Inv C-21", D("480.00"), D("8960.00")))

    def test_importing_the_same_file_again_makes_no_duplicates(self):
        gst_csv.apply(self.c, self.csv, "x")
        again = gst_csv.check(self.c, self.csv)
        self.assertTrue(all("Already entered" in r.error for r in again), [r.error for r in again])
        with self.assertRaises(BillError):
            gst_csv.apply(self.c, self.csv, "x")
        self.assertEqual(Voucher.objects.filter(gst_entry=True).count(), 2)

    def test_one_bad_row_means_nothing_is_entered(self):
        bad = self.csv + "PURCHASE,06-12-2026,R-9,,Someone,No such ledger,100,5,,,\n"
        rows = gst_csv.check(self.c, bad)
        self.assertEqual([bool(r.error) for r in rows], [False, False, True])
        self.assertIn("No ledger named", rows[2].error)
        with self.assertRaises(BillError) as cm:
            gst_csv.apply(self.c, bad, "x")
        self.assertIn("Row 4", cm.exception.message)
        self.assertEqual(Voucher.objects.filter(gst_entry=True).count(), 0)

    def test_row_problems_are_reported_not_crashed(self):
        text = ("type,date,invoice_no,taxable,gst_pct\nSALE,31-02-2026,A,100,5\nFOO,01-12-2026,B,100,5\n"
                "SALE,01-12-2026,C,abc,5\nSALE,01-12-2026,D,100,999\nSALE,01-12-2026,E,100,5\nSALE,01-12-2026,E,100,5\n")
        errs = [r.error for r in gst_csv.check(self.c, text)]
        self.assertIn("DD-MM-YYYY", errs[0]); self.assertIn("SALE or PURCHASE", errs[1])
        self.assertIn("not a number", errs[2]); self.assertIn("between 0 and 100", errs[3])
        self.assertEqual(errs[4], ""); self.assertIn("twice", errs[5])
        for raw, msg in (("", "empty"), ("a,b\n1,2\n", "Missing column")):
            with self.assertRaises(BillError) as cm:
                gst_csv.check(self.c, raw)
            self.assertIn(msg, cm.exception.message.lower() if msg == "empty" else cm.exception.message)

    def test_semicolon_files_from_excel_work_too(self):
        text = "type;date;taxable;gst_pct\nSALE;01-12-2026;100;5\n"
        self.assertEqual([r.error for r in gst_csv.check(self.c, text)], [""])

    def test_screen_template_preview_and_confirm(self):
        self.assertIn("type,date,invoice_no", self.client.get("/gst-import/?template=1").content.decode())
        r = self.client.post("/gst-import/", {"file": SimpleUploadedFile("inv.csv", self.csv.encode())})
        self.assertContains(r, "Enter these 2 invoices")
        token = r.context["token"]
        done = self.client.post("/gst-import/", {"token": token, "confirm": "1"}, follow=True)
        self.assertContains(done, "Entered 2 GST invoice")
        self.assertEqual(Voucher.objects.filter(gst_entry=True).count(), 2)
        again = self.client.post("/gst-import/", {"file": SimpleUploadedFile("inv.csv", self.csv.encode())})
        self.assertContains(again, "Already entered")
        self.assertNotContains(again, "Enter these")
        self.assertContains(self.client.post("/gst-import/", {"file": SimpleUploadedFile("x.csv", b"a,b\n1,2\n")}, follow=True),
                            "Missing column")
        self.assertEqual(self.client.post("/gst-import/", {"token": "../x", "confirm": "1"}).status_code, 200)
