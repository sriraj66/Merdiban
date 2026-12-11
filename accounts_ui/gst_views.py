"""GST section: GSTR-1, GSTR-3B, HSN summary, sales / purchase registers, CSV export."""
import csv
import datetime as dt

from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from core.paging import paginate
from core.safe import safe_date
from masters.views import company_required
from reports import gst
from vouchers.models import Voucher

TABS = [("gstr1", "GSTR-1"), ("gstr3b", "GSTR-3B"), ("hsn", "HSN summary"), ("sales", "Sales register"),
        ("purchase", "Purchase register"), ("credit", "Credit notes"), ("debit", "Debit notes")]
REGISTERS = {"sales": (Voucher.SALE, "SALES_REGISTER"), "purchase": (Voucher.PURCHASE, "PURCHASE_REGISTER"),
             "credit": (Voucher.SALE_RETURN, "CREDIT_NOTES"), "debit": (Voucher.PURCHASE_RETURN, "DEBIT_NOTES")}


def _period(request):
    """?month=2026-11 (default this month) or ?from=&to=."""
    today = timezone.localdate()
    if request.GET.get("from") and request.GET.get("to"):
        d_from, d_to = safe_date(request.GET["from"], None), safe_date(request.GET["to"], None)
        if d_from and d_to and d_from <= d_to:
            return d_from, d_to
    try:
        y, m = (int(x) for x in (request.GET.get("month") or today.strftime("%Y-%m")).split("-"))
        start = dt.date(y, m, 1)
        if not 2000 <= y <= 2099:
            raise ValueError
    except (ValueError, TypeError):
        start = today.replace(day=1)
    end = (start.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
    return start, end


def _csv(name, header, rows):
    resp = HttpResponse(content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{name}.csv"'
    resp.write("﻿")  # so Excel opens Tamil / ₹ correctly
    w = csv.writer(resp)
    w.writerow(header)
    w.writerows(rows)
    return resp


def _tax_cols(t):
    return [t.taxable, t.igst, t.cgst, t.sgst, t.total]


@company_required
def gst_reports(request):
    c = request.company
    d_from, d_to = _period(request)
    tab = request.GET.get("tab", "gstr1")
    export = request.GET.get("export")
    tag = f"{c.code}_{d_from:%Y%m%d}_{d_to:%Y%m%d}"
    ctx = {"tab": tab, "tabs": TABS, "from": d_from, "to": d_to, "month": d_from.strftime("%Y-%m")}

    if tab in ("gstr1", "hsn"):
        r = gst.gstr1(c, d_from, d_to)
        if export == "b2b":
            return _csv(f"GSTR1_B2B_{tag}", ["GSTIN", "Name", "Invoice no", "Date", "Invoice value", "Place of supply",
                                             "Rate", "Taxable", "IGST", "CGST", "SGST", "Total"],
                        [[x["gstin"], x["name"], x["number"], x["date"].strftime("%d-%m-%Y"), x["value"], x["pos"],
                          x["rate"], *_tax_cols(x["tax"])] for x in r.b2b])
        if export == "b2cl":
            return _csv(f"GSTR1_B2CL_{tag}", ["Invoice no", "Date", "Invoice value", "Place of supply", "Rate", "Taxable",
                                              "IGST", "CGST", "SGST", "Total"],
                        [[x["number"], x["date"].strftime("%d-%m-%Y"), x["value"], x["pos"], x["rate"],
                          *_tax_cols(x["tax"])] for x in r.b2cl])
        if export == "b2cs":
            return _csv(f"GSTR1_B2CS_{tag}", ["Type", "Place of supply", "Rate", "Taxable", "IGST", "CGST", "SGST", "Total"],
                        [[x["type"], x["pos"], x["rate"], *_tax_cols(x["tax"])] for x in r.b2cs])
        if export == "hsn":
            return _csv(f"GSTR1_HSN_{tag}", ["Customers", "HSN", "UQC", "Rate", "Total qty", "Taxable", "IGST", "CGST", "SGST", "Total"],
                        [[x["kind"], x["hsn"], x["uqc"], x["rate"], x["qty"], *_tax_cols(x["tax"])] for x in r.hsn])
        if export == "cdnr":
            return _csv(f"GSTR1_CDNR_{tag}", ["GSTIN", "Name", "Note no", "Date", "Against bill", "Note value",
                                              "Place of supply", "Rate", "Taxable", "IGST", "CGST", "SGST", "Total"],
                        [[x["gstin"], x["name"], x["number"], x["date"].strftime("%d-%m-%Y"), x["against"], x["value"],
                          x["pos"], x["rate"], *_tax_cols(x["tax"])] for x in r.cdnr])
        if export == "json":
            import json

            resp = HttpResponse(json.dumps(gst.gstr1_json(c, r, d_from), indent=1), content_type="application/json")
            resp["Content-Disposition"] = f'attachment; filename="GSTR1_{c.gstin or c.code}_{d_from:%m%Y}.json"'
            return resp
        if export == "docs":
            return _csv(f"GSTR1_DOCS_{tag}", ["Series", "From", "To", "Total", "Cancelled", "Net issued"],
                        [[x["series"], x["from"], x["to"], x["count"], x["cancelled"], x["net"]] for x in r.docs])
        ctx["r"] = r
        # each table pages on its own (CSV downloads always contain every row)
        ctx.update(b2b=paginate(request, r.b2b, "b2b_page"), b2cl=paginate(request, r.b2cl, "b2cl_page"),
                   b2cs=paginate(request, r.b2cs, "b2cs_page"), docs=paginate(request, r.docs, "docs_page"),
                   hsn=paginate(request, r.hsn, "hsn_page"), cdnr=paginate(request, r.cdnr, "cdnr_page"),
                   cdnur=r.cdnur)
    elif tab == "gstr3b":
        ctx["r"] = gst.gstr3b(c, d_from, d_to)
    elif tab in REGISTERS:
        vtype, name = REGISTERS[tab]
        rows, total = gst.register(c, d_from, d_to, vtype)
        if export == "register":
            return _csv(f"{name}_{tag}",
                        ["Date", "Number", "Supplier invoice", "Party", "GSTIN", "Status", "Taxable", "IGST", "CGST",
                         "SGST", "Round off", "Total"],
                        [[x["v"].date.strftime("%d-%m-%Y"), x["v"].number, x["v"].supplier_invoice_no,
                          x["v"].party_name or "Cash", x["gstin"], x["v"].status, x["tax"].taxable, x["tax"].igst,
                          x["tax"].cgst, x["tax"].sgst, 0 if x["v"].is_cancelled else x["v"].round_off, x["total"]]
                         for x in rows])
        ctx.update(rows=paginate(request, rows), total=total)
    return render(request, "accounts/gst.html", ctx)
