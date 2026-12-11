"""Reports carried over from the current (legacy) software: bill-wise register, receipts / payments register,
party x month and rate x month matrices, month-wise ledger grid, Trial Balance year comparison, production.
All use the shared report page (screen, Print, Excel)."""
from __future__ import annotations

import datetime as dt

from django.urls import reverse
from django.utils import timezone

from core.calc import ZERO
from core.safe import safe_date, safe_get
from masters.models import Ledger, Terminal
from masters.views import company_required
from reports import legacy_reports as lr

from .report_views import C, R, _fy_start, _range, _range_filters, _stmt_link, show, table


def _year(request, key="to"):
    """The financial year being looked at: the one containing ?to= (today by default)."""
    day = safe_date(request.GET.get(key), timezone.localdate())
    return day, _fy_start(day)


def _year_filter(day):
    return [{"name": "to", "label": "Year containing", "type": "date", "value": day}]


def _kind_filter(kind):
    return {"name": "kind", "label": "Of", "type": "select", "value": kind,
            "choices": [("sales", "Sales"), ("purchases", "Purchases")]}


def _kind(request):
    return "purchases" if request.GET.get("kind") == "purchases" else "sales"


# --------------------------------------------------------------------------- bill-wise register
@company_required
def bill_register(request):
    c = request.company
    d_from, d_to = _range(request, timezone.localdate().replace(day=1))
    kind = _kind(request)
    est = request.GET.get("est", "")
    est = est if est in ("only", "no") else ""
    term = request.GET.get("counter", "")
    q = request.GET.get("q", "").strip()[:60]
    bk = request.GET.get("bk", "")
    bk = bk if bk in lr.KIND_ORDER else ""
    reg = lr.bill_register(c, d_from, d_to, kind, q, term, est, bk)
    cols = [C("Bill no"), C("Date", "date"), C("Party"), C("City"), C("Kind"), C("Bill value", "money"), C("Taxable", "money"),
            C("CGST", "money"), C("SGST", "money"), C("IGST", "money"), C("Round off", "money")]
    rows = [R(r.voucher.number, r.voucher.date, r.voucher.party_name or "—", r.voucher.party.city if r.voucher.party_id else "",
              r.kind, r.total, r.taxable, r.cgst, r.sgst, r.igst, r.round_off,
              link=reverse("accounts:voucher", args=[r.voucher.id])) for r in reg.rows]
    s = lambda attr: sum((getattr(r, attr) for r in reg.rows), ZERO)  # noqa: E731
    foot = [["Total", "", "", "", "", s("total"), s("taxable"), s("cgst"), s("sgst"), s("igst"), s("round_off")]]
    cards = [{"label": k, "value": "₹" + f"{reg.by_kind[k][1]:,.2f}", "sub": f"{reg.by_kind[k][0]} bill(s)"}
             for k in lr.KIND_ORDER if reg.by_kind[k][0]]
    filters = _range_filters(d_from, d_to) + [
        _kind_filter(kind),
        {"name": "est", "label": "Estimates", "type": "select", "value": est,
         "choices": [("", "With estimates"), ("no", "Without estimates"), ("only", "Only estimates")]},
        {"name": "bk", "label": "Kind of bill", "type": "select", "value": bk,
         "choices": [("", "All")] + [(k, k) for k in lr.KIND_ORDER]},
        {"name": "counter", "label": "Counter", "type": "select", "value": term,
         "choices": [("", "All")] + [("M", "Accounts")] + [(t.code, t.code) for t in Terminal.objects.order_by("code")]},
        {"name": "q", "label": "Party / bill no / city", "type": "text", "value": q}]
    name = "Sales" if kind == "sales" else "Purchase"
    return show(request, f"{name} register (bill-wise)", [table(request, "", cols, rows, foot, compact=True)], filters,
                name=f"{name.upper()}_REGISTER", cards=cards,
                subtitle=f"{d_from:%d-%m-%Y} to {d_to:%d-%m-%Y}",
                note="One row per bill. A bill with a pay-later part is a credit bill. Returns are shown negative.")


# --------------------------------------------------------------------------- receipts / payments
@company_required
def receipt_register(request):
    c = request.company
    d_from, d_to = _range(request, timezone.localdate().replace(day=1))
    direction = request.GET.get("dir", "C")
    direction = direction if direction in ("C", "D", "") else "C"
    party = safe_get(Ledger, request.GET.get("party"))
    lines = lr.day_entry_lines(c, d_from, d_to, direction, party)
    cols = [C("Date", "date"), C("Voucher"), C("Party"), C("Mode"), C("Narration"), C("Received", "money"), C("Paid", "money")]
    rows = [R(l.voucher.date, l.voucher.number, l.ledger.name, l.mode, l.narration,
              l.amount if l.direction == "C" else None, l.amount if l.direction == "D" else None,
              link=reverse("accounts:voucher", args=[l.voucher.id])) for l in lines]
    rec = sum((l.amount for l in lines if l.direction == "C"), ZERO)
    paid = sum((l.amount for l in lines if l.direction == "D"), ZERO)
    filters = _range_filters(d_from, d_to) + [
        {"name": "dir", "label": "Show", "type": "select", "value": direction,
         "choices": [("C", "Receipts (money in)"), ("D", "Payments (money out)"), ("", "Both")]}]
    cards = [{"label": "Received", "value": f"₹{rec:,.2f}", "cls": "pos"}, {"label": "Paid", "value": f"₹{paid:,.2f}"},
             {"label": "Entries", "value": str(len(lines))}]
    return show(request, "Receipts & payments", [table(request, "", cols, rows, [["Total", "", "", "", "", rec, paid]])],
                filters, name="RECEIPTS", cards=cards, subtitle=f"{d_from:%d-%m-%Y} to {d_to:%d-%m-%Y}",
                hidden={"party": party.id} if party else {},
                note="Receipt = a Day Entry line where the party is credited and cash / bank is debited. "
                     "Payment = the other way round. Open a voucher to print it.")


# --------------------------------------------------------------------------- party x month, rate x month
@company_required
def party_month(request):
    day, start = _year(request)
    kind = _kind(request)
    months, data = lr.party_month_matrix(request.company, start, kind)
    cols = [C("Customer" if kind == "sales" else "Supplier")] + [C(m.strftime("%b %y"), "money0") for m in months] + [C("Total", "money0")]
    rows = [R(name, *vals, total) for name, vals, total in data]
    foot = [["Total", *[sum((r[1][i] for r in data), ZERO) for i in range(12)], sum((r[2] for r in data), ZERO)]]
    name = "Sales" if kind == "sales" else "Purchase"
    return show(request, f"{name} by party and month", [table(request, "", cols, rows, foot, compact=True)],
                _year_filter(day) + [_kind_filter(kind)], name=f"{name.upper()}_PARTY_MONTH",
                subtitle=f"Financial year from {start:%d-%m-%Y}", note="Bill value including GST; returns subtracted.")


@company_required
def rate_month(request):
    day, start = _year(request)
    kind = _kind(request)
    rates, months, cells = lr.rate_month_matrix(request.company, start, kind)
    cols = [C("Month")] + [C(f"Taxable @{r:f}%", "money") for r in rates] + [C("Taxable", "money"), C("CGST", "money"),
                                                                              C("SGST", "money"), C("IGST", "money"), C("Tax", "money")]
    rows, tot = [], [ZERO] * (len(rates) + 5)
    for m in months:
        per = [cells.get((m, r), {}) for r in rates]
        vals = [p.get("taxable", ZERO) for p in per]
        t = sum(vals, ZERO)
        cg, sg, ig = (sum((p.get(k, ZERO) for p in per), ZERO) for k in ("cgst", "sgst", "igst"))
        row = [*vals, t, cg, sg, ig, cg + sg + ig]
        rows.append(R(m.strftime("%b %Y"), *row))
        tot = [a + b for a, b in zip(tot, row)]
    name = "Sales" if kind == "sales" else "Purchase"
    return show(request, f"{name} by GST rate and month", [table(request, "", cols, rows, [["Total", *tot]], compact=True)],
                _year_filter(day) + [_kind_filter(kind)], name=f"{name.upper()}_RATE_MONTH",
                subtitle=f"Financial year from {start:%d-%m-%Y}", note="Returns are subtracted.")


# --------------------------------------------------------------------------- month-wise ledger grid
@company_required
def ledger_months(request):
    c = request.company
    day, start = _year(request)
    klass = request.GET.get("klass", "")
    klass = klass if klass in dict(Ledger.CLASSES) else ""
    group = request.GET.get("group", "").strip()[:60]
    view = request.GET.get("view", "net")
    view = view if view in ("net", "debit", "credit") else "net"
    ids = {l.id for l in Ledger.objects.filter(name__icontains=request.GET["q"].strip()[:60])} if request.GET.get("q", "").strip() else None
    months, data = lr.monthly_ledger_summary(c, start, klass, group, ids)
    pick = {"net": lambda r, i: r.net(i), "debit": lambda r, i: r.debit[i], "credit": lambda r, i: r.credit[i]}[view]
    cols = [C("Ledger"), C("Class"), C("Opening", "money")] + [C(m.strftime("%b %y"), "money") for m in months] + [C("Closing", "money")]
    rows = [R(r.name, r.klass.title(), r.opening, *[pick(r, i) for i in range(12)], r.closing,
              link=_stmt_link(r.ledger.id, start, day) if r.ledger else None) for r in data]
    foot = [["Total", "", sum((r.opening for r in data), ZERO), *[sum((pick(r, i) for r in data), ZERO) for i in range(12)],
             sum((r.closing for r in data), ZERO)]]
    filters = _year_filter(day) + [
        {"name": "klass", "label": "Class", "type": "select", "value": klass, "choices": [("", "All")] + list(Ledger.CLASSES)},
        {"name": "group", "label": "Group", "type": "text", "value": group},
        {"name": "q", "label": "Ledger name", "type": "text", "value": request.GET.get("q", "")},
        {"name": "view", "label": "Months show", "type": "select", "value": view,
         "choices": [("net", "Net (Dr − Cr)"), ("debit", "Debit"), ("credit", "Credit")]}]
    return show(request, "Ledgers month by month", [table(request, "", cols, rows, foot, compact=True)], filters, name="LEDGER_MONTHS",
                subtitle=f"Financial year from {start:%d-%m-%Y}",
                note="+ = Dr, − = Cr. Opening and closing are the Trial Balance figures. Click a ledger for its statement.")


@company_required
def tb_compare(request):
    day, start = _year(request)
    data = lr.tb_compare(request.company, start)
    prev_end = start - dt.timedelta(days=1)
    cols = [C("Ledger"), C("Class"), C(f"Closing {day:%d-%m-%Y}" if day < _fy_end(start) else "Closing this year", "money"),
            C(f"Closing {prev_end:%d-%m-%Y}", "money"), C("Change", "money")]
    rows = [R(r.ledger.name, r.ledger.get_klass_display(), r.this_year, r.last_year, r.change,
              link=_stmt_link(r.ledger.id, start, _fy_end(start))) for r in data]
    foot = [["Total", "", *[sum((getattr(r, k) for r in data), ZERO) for k in ("this_year", "last_year", "change")]]]
    return show(request, "Trial Balance — this year and last", [table(request, "", cols, rows, foot)], _year_filter(day),
                name="TB_COMPARE", subtitle=f"Financial year from {start:%d-%m-%Y}",
                note="+ = Dr, − = Cr. Income and expense ledgers start every year at zero, so their last-year column "
                     "is that year's full total.")


def _fy_end(start):
    from core.fy import fy_bounds
    return fy_bounds(start)[1]


# --------------------------------------------------------------------------- production
@company_required
def production_report(request):
    c = request.company
    d_from, d_to = _range(request, timezone.localdate().replace(day=1))
    data = lr.production_summary(c, d_from, d_to)
    cols = [C("Item"), C("UOM"), C("Entries", "int"), C("Made", "qty"), C("Made (litres)", "qty"), C("Used", "qty"),
            C("Used (litres)", "qty"), C("Made value", "money"), C("Used value", "money")]
    rows = [R(f"{r.item.code} {r.item.name}", r.item.uom, len(r.entries), r.produced, r.item.litres(r.produced),
              r.consumed, r.item.litres(r.consumed), r.produced_value, r.consumed_value) for r in data]
    s = lambda f: sum((f(r) for r in data), ZERO)  # noqa: E731
    foot = [["Total", "", "", "", s(lambda r: r.item.litres(r.produced)), "", s(lambda r: r.item.litres(r.consumed)),
             s(lambda r: r.produced_value), s(lambda r: r.consumed_value)]]
    return show(request, "Production report", [table(request, "", cols, rows, foot)], _range_filters(d_from, d_to),
                name="PRODUCTION", subtitle=f"{d_from:%d-%m-%Y} to {d_to:%d-%m-%Y}",
                note="Made = what production entries added to stock; Used = what they took out. "
                     "Values are at average cost without GST.")


# --------------------------------------------------------------------------- ledger print (all ledgers)
SCREEN_LEDGERS = 25


@company_required
def ledger_print(request):
    """Statements of many ledgers one after another — the old "Ledger Print". On screen the first 25; Print gives all.
    Only ledgers with an opening balance or entries in the period are listed."""
    from reports import books
    from reports import services as rep

    c = request.company
    d_from, d_to = _range(request)
    klass = request.GET.get("klass", "")
    klass = klass if klass in dict(Ledger.CLASSES) else ""
    order = "code" if request.GET.get("order") == "code" else "name"
    tb = books.trial_balance(c, d_from, d_to)
    rows = [r for r in tb.rows if r.ledger and (not klass or r.klass == klass)]
    rows.sort(key=lambda r: ((r.ledger.code or "~").lower() if order == "code" else "", r.name.lower()))
    printing = request.GET.get("print") == "1" or bool(request.GET.get("export"))
    shown = rows if printing else rows[:SCREEN_LEDGERS]
    tables = []
    cols = [C("Date", "date"), C("Ref"), C("Particulars"), C("Debit", "money"), C("Credit", "money"), C("Balance", "money")]
    for r in shown:
        st = rep.statement(r.ledger, c, d_from, d_to)
        body = [R(x.date, x.ref, x.name, x.debit or None, x.credit or None, x.balance) for x in st.rows]
        t = table(request, f"{r.name}" + (f" [{r.ledger.code}]" if r.ledger.code else ""), cols,
                  [R(d_from, "", "Opening balance", None, None, st.opening)] + body,
                  [["Total / closing", "", "", st.total_debit, st.total_credit, st.closing]])
        t["page"], t["paged"], t["sub"] = t["rows"], False, f"{r.ledger.get_klass_display()} · + = Dr, − = Cr"
        tables.append(t)
    note = (f"Showing {len(shown)} of {len(rows)} ledgers — Print or Excel gives all of them." if len(rows) > len(shown)
            else f"{len(rows)} ledger(s) with an opening balance or entries in the period.")
    filters = _range_filters(d_from, d_to) + [
        {"name": "klass", "label": "Class", "type": "select", "value": klass, "choices": [("", "All")] + list(Ledger.CLASSES)},
        {"name": "order", "label": "Order by", "type": "select", "value": order, "choices": [("name", "Name"), ("code", "Code")]}]
    return show(request, "Ledger print", tables, filters, name="LEDGER_PRINT",
                subtitle=f"{d_from:%d-%m-%Y} to {d_to:%d-%m-%Y}", note=note)
