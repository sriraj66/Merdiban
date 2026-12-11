"""The accountant's office tools of the old program that are safe and useful: GST filing tracker, work schedule,
GSTR-2A / 2B reconciliation, import of GST invoices from a CSV. Master only."""
from __future__ import annotations

import csv
import datetime as dt
import uuid
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from core.calc import ZERO
from core.fy import fy_bounds
from core.safe import safe_date, safe_get
from masters.models import FilingRecord, WorkItem
from masters.views import company_required
from reports import reconcile as rc
from vouchers import gst_csv
from vouchers.services import BillError

from .report_views import C, R, _fy_start, _range_filters, show, table
from .tools_views import import_dir


def _month_start(day: dt.date) -> dt.date:
    return day.replace(day=1)


# --------------------------------------------------------------------------- GST filing tracker
@company_required
def gst_filing(request):
    """Which returns are filed for which month (GSTR-1, GSTR-3B, TDS) — the old Filing Entry, Filing Report and
    Month Report in one screen. Due dates are the normal monthly ones (11th, 20th, 7th of the next month)."""
    c = request.company
    today = timezone.localdate()
    start = _fy_start(safe_date(request.GET.get("year"), today))
    if request.method == "POST":
        try:
            period = dt.date.fromisoformat(request.POST.get("period", "") + "-01")
            ftype = request.POST.get("ftype", "")
            if ftype not in dict(FilingRecord.TYPES):
                raise ValueError
        except ValueError:
            messages.error(request, "Choose the month and the return")
            return redirect(request.get_full_path())
        existing = FilingRecord.objects.filter(company=c, period=period, ftype=ftype).first()
        if request.POST.get("clear") == "1":
            if existing:
                existing.delete()
                messages.success(request, f"{dict(FilingRecord.TYPES)[ftype]} for {period:%b %Y} marked as not filed")
            return redirect(request.get_full_path())
        filed = safe_date(request.POST.get("filed_on"), None)
        if filed is None:
            messages.error(request, "Enter the date it was filed (DD-MM-YYYY)")
            return redirect(request.get_full_path())
        try:
            amount = Decimal(request.POST.get("amount") or "0")
            if amount < 0 or not amount.is_finite():
                raise InvalidOperation
        except InvalidOperation:
            messages.error(request, "Tax paid is not a valid amount")
            return redirect(request.get_full_path())
        rec = existing or FilingRecord(company=c, period=period, ftype=ftype, created_by=request.user.username)
        rec.filed_on, rec.ack_no = filed, request.POST.get("ack_no", "").strip()[:40]
        rec.amount, rec.note = amount, request.POST.get("note", "").strip()[:200]
        rec.save()
        messages.success(request, f"Saved: {rec.get_ftype_display()} for {period:%b %Y}, filed {filed:%d-%m-%Y}")
        return redirect(request.get_full_path())

    recs = {(r.period, r.ftype): r for r in FilingRecord.objects.filter(company=c, period__gte=start,
                                                                         period__lte=fy_bounds(start)[1])}
    months = [dt.date(start.year + (start.month - 1 + m) // 12, (start.month - 1 + m) % 12 + 1, 1) for m in range(12)]
    types = [FilingRecord.GSTR1, FilingRecord.GSTR3B, FilingRecord.TDS]
    grid = []
    for m in months:
        cells = []
        for t in types:
            r = recs.get((m, t))
            probe = r or FilingRecord(period=m, ftype=t)
            due = probe.due_date
            if r:
                state = "late" if r.late else "ok"
                text = f"{r.filed_on:%d-%m-%Y}" + (f" · {r.ack_no}" if r.ack_no else "")
            elif m > _month_start(today):
                state, text = "future", ""
            elif due and today > due:
                state, text = "overdue", f"overdue since {due:%d-%m}"
            else:
                state, text = "due", f"due {due:%d-%m}" if due else ""
            cells.append({"type": t, "rec": r, "state": state, "text": text})
        grid.append({"month": m, "cells": cells})
    pending = sum(1 for row in grid for x in row["cells"] if x["state"] == "overdue")
    pick = safe_date((request.GET.get("pick") or "") + "-01", None) or _month_start(today)
    return render(request, "accounts/gst_filing.html", {
        "grid": grid, "types": [(t, dict(FilingRecord.TYPES)[t]) for t in types], "start": start, "pending": pending,
        "pick": pick.strftime("%Y-%m"), "prev": (start - dt.timedelta(days=1)).isoformat(),
        "next": (fy_bounds(start)[1] + dt.timedelta(days=1)).isoformat(),
        "all_types": FilingRecord.TYPES, "today": today})


# --------------------------------------------------------------------------- work schedule
@company_required
def work_schedule(request):
    """Jobs to do for this company and who has them (the old Work Schedule / Work Status)."""
    c = request.company
    today = timezone.localdate()
    User = get_user_model()
    if request.method == "POST":
        action = request.POST.get("action", "add")
        if action == "add":
            work = request.POST.get("work", "").strip()[:200]
            if not work:
                messages.error(request, "Write what the work is")
            else:
                WorkItem.objects.create(company=c, work=work, date=safe_date(request.POST.get("date"), today),
                                        assigned_to=request.POST.get("assigned_to", "").strip()[:150],
                                        note=request.POST.get("note", "").strip()[:200], created_by=request.user.username)
                messages.success(request, "Work added")
        else:
            item = safe_get(WorkItem, request.POST.get("id"), company=c)
            if item is None:
                raise Http404("No such work")
            if action == "done":
                item.status, item.completed_on = WorkItem.DONE, today
                item.save(update_fields=["status", "completed_on"])
            elif action == "reopen":
                item.status, item.completed_on = WorkItem.PENDING, None
                item.save(update_fields=["status", "completed_on"])
            elif action == "delete":
                item.delete()
                messages.success(request, "Work removed")
        return redirect(request.get_full_path())
    status = request.GET.get("status", "PENDING")
    who = request.GET.get("user", "")
    qs = WorkItem.objects.filter(company=c)
    if status in ("PENDING", "DONE"):
        qs = qs.filter(status=status)
    if who:
        qs = qs.filter(assigned_to=who)
    return render(request, "accounts/work_schedule.html", {
        "items": qs.order_by("status", "date", "created_at"), "status": status, "who": who, "today": today,
        "users": User.objects.filter(is_active=True).order_by("username").values_list("username", flat=True),
        "pending": WorkItem.objects.filter(company=c, status=WorkItem.PENDING).count()})


# --------------------------------------------------------------------------- GSTR-2A / 2B reconciliation
@company_required
def gstr2_reconcile(request):
    """Upload the GSTR-2A or GSTR-2B JSON from the portal; see which supplier invoices match the purchases."""
    c = request.company
    if request.method == "POST":
        f = request.FILES.get("file")
        if not f:
            messages.error(request, "Choose the JSON file downloaded from the GST portal")
            return redirect("accounts:gstr2_reconcile")
        if f.size > 20 * 1024 * 1024:
            messages.error(request, "This file is too large (over 20 MB)")
            return redirect("accounts:gstr2_reconcile")
        raw = f.read()
        try:
            rc.parse_portal(raw)
        except rc.ReconcileError as e:
            messages.error(request, str(e))
            return redirect("accounts:gstr2_reconcile")
        token = uuid.uuid4().hex
        (import_dir() / f"{token}.json").write_bytes(raw)
        return redirect(f"{reverse('accounts:gstr2_reconcile')}?token={token}")
    token = request.GET.get("token", "")
    path = import_dir() / f"{token}.json" if token.isalnum() else None
    if not path or not path.exists():
        return show(request, "GSTR-2A / 2B reconciliation", [], [], name="GSTR2_RECON", template="accounts/reconcile.html",
                    note="Download the GSTR-2A or GSTR-2B JSON from the GST portal and upload it here.", token="")
    try:
        invoices, notes = rc.parse_portal(path.read_bytes())
    except rc.ReconcileError as e:
        messages.error(request, str(e))
        return redirect("accounts:gstr2_reconcile")
    d_from = safe_date(request.GET.get("from"), None)
    d_to = safe_date(request.GET.get("to"), None)
    res = rc.reconcile(c, invoices, d_from, d_to)
    cols = [C("Supplier GSTIN"), C("Supplier"), C("Invoice no"), C("Date", "date"), C("Portal value", "money"),
            C("Books value", "money"), C("Difference", "money"), C("Tax difference", "money")]

    def rows(ms, status):
        out = []
        for m in ms:
            p, v = m.portal, m.book
            gstin = p.gstin if p else v.party_gstin
            name = (p.name if p and p.name else (v.party_name if v else ""))
            out.append(R(gstin, name, p.number if p else v.supplier_invoice_no, p.date if p else v.date,
                         p.value if p else None, v.total if v else None, m.diff_value if (p and v) else None,
                         m.diff_tax if (p and v) else None,
                         link=reverse("accounts:voucher", args=[v.id]) if v else None, cls=status))
        return out
    tables = [
        table(request, f"Differences ({len(res.differs)})", cols, rows(res.differs, ""), param="p1", empty="None.",
              after="Same invoice in both, but the value or the tax is different by more than ₹1."),
        table(request, f"In the portal file but not in the books ({len(res.only_portal)})", cols, rows(res.only_portal, ""),
              param="p2", empty="None.", after=f"Tax on these ₹{res.itc_portal_only:,.2f} — enter the purchase, or ask the supplier."),
        table(request, f"In the books but not in the portal file ({len(res.only_books)})", cols, rows(res.only_books, ""),
              param="p3", empty="None.", after=f"Input tax already taken on these: ₹{res.itc_books_only:,.2f} — the supplier may not have filed."),
        table(request, f"Matched ({len(res.matched)})", cols, rows(res.matched, ""), param="p4", empty="None."),
    ]
    cards = [{"label": "Matched", "value": str(len(res.matched))}, {"label": "Differences", "value": str(len(res.differs))},
             {"label": "Only in portal", "value": str(len(res.only_portal))},
             {"label": "Only in books", "value": str(len(res.only_books))}]
    filters = _range_filters(res.d_from or timezone.localdate(), res.d_to or timezone.localdate())
    return show(request, "GSTR-2A / 2B reconciliation", tables, filters, name="GSTR2_RECON", template="accounts/reconcile.html",
                cards=cards, hidden={"token": token}, token=token,
                subtitle=f"Purchases from {res.d_from:%d-%m-%Y} to {res.d_to:%d-%m-%Y}" if res.d_from else "",
                note=(f"{len(invoices)} supplier invoices in the file." +
                      (f" {notes} credit / debit note(s) in the file are not matched here." if notes else "")))


# --------------------------------------------------------------------------- import GST invoices from CSV
@company_required
def gst_import(request):
    """CSV of GST invoices -> GST entries. Every row is checked first; nothing is saved unless all are fine."""
    c = request.company
    if request.GET.get("template") == "1":
        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = 'attachment; filename="gst_invoices_template.csv"'
        w = csv.writer(resp)
        w.writerow(gst_csv.COLUMNS)
        w.writerows(gst_csv.SAMPLE)
        return resp
    token = request.POST.get("token", "")
    path = None
    if request.method == "POST" and request.FILES.get("file"):
        f = request.FILES["file"]
        if f.size > 5 * 1024 * 1024:
            messages.error(request, "This file is too large (over 5 MB)")
            return redirect("accounts:gst_import")
        token = uuid.uuid4().hex
        path = import_dir() / f"{token}.csv"
        path.write_bytes(f.read())
    elif token.isalnum() and (import_dir() / f"{token}.csv").exists():
        path = import_dir() / f"{token}.csv"
    rows, error = [], ""
    if path:
        try:
            rows = gst_csv.check(c, path.read_bytes())
        except BillError as e:
            error = e.message
            path.unlink(missing_ok=True)
            token = ""
    if rows and request.POST.get("confirm") == "1":
        try:
            made = gst_csv.apply(c, path.read_bytes(), request.user.username)
        except BillError as e:
            messages.error(request, e.message)
        else:
            path.unlink(missing_ok=True)
            messages.success(request, f"Entered {len(made)} GST invoice(s).")
            return redirect("accounts:gst_entry")
    if error:
        messages.error(request, error)
    bad = [r for r in rows if r.error]
    return render(request, "accounts/gst_import.html", {
        "rows": rows, "token": token if rows else "", "bad": len(bad), "ok": len(rows) - len(bad),
        "total": sum((r.total for r in rows if not r.error), ZERO), "columns": gst_csv.COLUMNS})


# --------------------------------------------------------------------------- legacy "Conversion" items that are not screens here
CONVERSION_INFO = {
    # (title, what the old one did, what to do in Merdiban, link, query, button)
    "hsn-gstr3b": ("HSN Conversion from GSTR3B XL to JSON",
                   "The old screen turned an Excel HSN summary into the portal's JSON.",
                   "Merdiban builds the HSN summary straight from the bills (GST reports › HSN summary) and the GSTR-1 JSON "
                   "(GST reports › JSON), so no Excel sheet is needed.", "accounts:gst", "?tab=hsn", "Open the HSN summary"),
    "dbf": ("dbf conversion · DBF Convert",
            "These copied data out of the even older FoxPro / DBF software into the old program.",
            "Merdiban doesn't read FoxPro files. To bring data from the old program use Opening Conversion "
            "(Setting › Import from old software — its MySQL backup).", "accounts:legacy_import", "", "Open Import from old software"),
    "tally": ("Purchase Convert from Tally",
              "This read a Tally export and made purchase entries.",
              "Export the purchases from Tally to Excel, save as CSV, and use B2B Conversion / Sales Conversion "
              "(Import GST invoices).", "accounts:gst_import", "", "Open Import GST invoices"),
    "global": ("Global Convert · Auto DB Conversion",
               "These moved one company's whole database into the old program's newer layout.",
               "Merdiban has its own database and upgrades it by itself on every start. To bring in the old program's data "
               "use Opening Conversion (Import from old software).", "accounts:legacy_import", "", "Open Import from old software"),
    "brand": ("Brand · Class",
              "These two Master menu items were there but opened nothing.",
              "Brand and class are plain fields on each item (Item › edit) and drive Category Sales / Category Stock.",
              "accounts:items", "", "Open Items"),
    "einvoice": ("E-INVOICE",
                 "A bill list with a button that made the e-invoice JSON.",
                 "Not needed for this client (answer R6). If the turnover ever needs e-invoicing it can be added; "
                 "the bills already carry the GST facts it needs.", "accounts:gst", "", "Open GST reports"),
    "cake": ("CAKE",
             "A bill screen made for a cake shop (demand items, extra fields).",
             "It belongs to another business, not an oil shop. Use the normal bill screen.", "biller:billing", "", "Open the bill screen"),
    "audit": ("Sal/Pur Audit",
              "A bill list where bills could be marked \"audited\" — and deleted.",
              "Not built: marking is not needed and deleting a bill breaks the gap-free numbering the GST returns rely on. "
              "Cancel a bill with a reason instead, and see every change on the bill's page.",
              "accounts:vouchers", "?type=", "Open All vouchers"),
    "billclose": ("Bill Close",
                  "Deleted bills and gave the stock back.",
                  "Not built: a deleted bill leaves a hole in the numbers and nothing in the audit trail. Cancel the bill "
                  "with a reason (the bill's page › Cancel) — the stock and ledgers are reversed and the bill stays visible as cancelled.",
                  "accounts:vouchers", "?type=", "Open All vouchers"),
    "provisional": ("BS Provisional · TB Provisional",
                    "Applied a percentage to every ledger's closing balance and saved the scaled figures to print a "
                    "\"provisional\" statement.",
                    "Not built: it produces figures that are not in the books. For a statement before the year is closed, "
                    "use the Trial Balance or Balance Sheet for any date range — they show exactly what has been entered.",
                    "accounts:trial_balance", "", "Open Trial Balance"),
    "reprocess": ("Reprocess · reprocess1",
                  "Recalculated every balance and the stock from the entries.",
                  "Not needed: Merdiban works balances and stock out from the entries every time you open a screen. "
                  "To prove the books agree, run check_books (README › Tests and self-checks).", "accounts:trial_balance", "", "Open Trial Balance"),
    "transfer": ("Transfer Data",
                 "Copied masters and balances into the next year's database.",
                 "Not needed: the financial year changes by itself on 1 April and balance-sheet ledgers carry forward. "
                 "The Close-FY wizard (lock the old year) is planned.", "accounts:trial_balance", "", "Open Trial Balance"),
    "checks": ("check · check1 · check2 · Bill Check",
               "Maintenance tools: a FoxPro item copy, a backup with a hard-coded password, a GSTR text compare, and a "
               "bill-against-ledger check.",
               "Not built. The checks are done by check_books (bills add up, numbers gap-free, Day Book chain, GST agrees). "
               "Backups: Setting › Backup.", "accounts:backup", "", "Open Backup"),
    "queryupdate": ("Query Update",
                    "Ran a raw SQL UPDATE typed into a box.",
                    "Not built: a typed SQL statement can silently break the books. Change data through the screens, "
                    "which keep a revision history.", "accounts:dashboard", "", "Open the Dashboard"),
    "reset": ("RESET (DONOT USE)",
              "Deleted every ledger entry and GST sale of the company (it was meant for the demo).",
              "Not built: nothing in a real accounts program should wipe the books. Start a fresh database for a demo "
              "(start-dev --reset).", "accounts:dashboard", "", "Open the Dashboard"),
    "posting": ("BILL POSTING",
                "Posted cash bills to the ledger in a batch, after the day.",
                "Not needed: every bill posts to the ledgers the moment it is saved (counter bills as soon as they reach the Master).",
                "accounts:daybook", "", "Open the Day Book"),
    "windows": ("Win · Cascade · Vertical · Horizondal · Close all",
                "Arranged the program's open windows.",
                "Not needed in a browser: use browser tabs and windows.", "accounts:dashboard", "", "Open the Dashboard"),
}


@company_required
def conversion_info(request, key):
    if key not in CONVERSION_INFO:
        raise Http404("No such page")
    title, was, now, url, qs, label = CONVERSION_INFO[key]
    return render(request, "accounts/conversion_info.html", {"title": title, "was": was, "now": now,
                                                             "link": reverse(url) + qs, "label": label})
