"""Reports menu: final accounts, outstanding, sales / purchase analysis, cash & bank book, stock for a period,
tax report, Day Book search, day-close cash count.

Every report is a list of tables drawn by accounts/report.html; each can be printed in full (?print=1) or
downloaded for Excel (?export=csv) with the filters on screen.
"""
from __future__ import annotations

import csv
import datetime as dt
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from core.calc import ZERO, money
from core.fy import fy_bounds
from core.paging import paginate
from core.safe import safe_date, safe_get
from masters.models import Item, Ledger, system_ledger
from masters.templatetags.merdiban import indian
from masters.views import company_required
from reports import analysis as an
from reports import books
from reports import services as rep
from vouchers.models import CashCount, Voucher


# --------------------------------------------------------------------------- helpers
def C(label, kind="text"):
    return {"label": label, "kind": kind}


def R(*cells, link=None, cls="", indent=False):
    return {"cells": list(cells), "link": link, "cls": cls, "indent": indent}


def _printing(request):
    return request.GET.get("print") == "1"


def table(request, title, cols, rows, foot=None, param="page", **extra):
    """One table of a report; paged on screen, complete when printing or exporting."""
    if _printing(request) or request.GET.get("export"):
        page, paged = rows, False
    else:
        page, paged = paginate(request, rows, param=param), True
    return {"title": title, "cols": cols, "rows": rows, "page": page, "paged": paged, "foot": foot or [], **extra}


def _plain(v, kind="text"):
    """A cell as Excel should get it: plain numbers (no grouping), dates as dd-mm-yyyy."""
    if isinstance(v, dt.date):
        return v.strftime("%d-%m-%Y")
    if isinstance(v, Decimal):
        if kind == "qty":
            return f"{v.quantize(Decimal('0.001')).normalize():f}"
        return f"{v.quantize(Decimal('0.01')):f}"
    return "" if v is None else v


def show(request, title, tables, filters=(), name="report", **ctx):
    """Render the report, or send it as CSV (Excel) when ?export=csv."""
    if request.GET.get("export") == "csv":
        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        tag = f"{request.company.code}_{timezone.localdate():%Y%m%d}"
        resp["Content-Disposition"] = f'attachment; filename="{name}_{tag}.csv"'
        resp.write("﻿")  # Excel: Tamil and ₹ correct
        w = csv.writer(resp)
        w.writerow([title, request.company.name, ctx.get("subtitle", "")])
        for t in tables:
            w.writerow([])
            if t.get("title"):
                w.writerow([t["title"]])
            w.writerow([c["label"] for c in t["cols"]])
            kinds = [c["kind"] for c in t["cols"]]
            for r in t["rows"]:
                w.writerow([_plain(v, k) for v, k in zip(r["cells"], kinds)])
            for f in t["foot"]:
                w.writerow([_plain(v, k) for v, k in zip(f, kinds)])
        return resp
    template = ctx.pop("template", "accounts/report.html")
    return render(request, template, {"title": title, "tables": tables, "filters": filters,
                                      "printing": _printing(request), **ctx})


def _fy_start(day):
    return fy_bounds(day)[0]


def _range(request, default_from=None):
    today = timezone.localdate()
    d_to = safe_date(request.GET.get("to"), today)
    d_from = safe_date(request.GET.get("from"), default_from or _fy_start(d_to))
    if d_from > d_to:
        d_from, d_to = d_to, d_from
    return d_from, d_to


def _range_filters(d_from, d_to):
    return [{"name": "from", "label": "From", "type": "date", "value": d_from},
            {"name": "to", "label": "To", "type": "date", "value": d_to}]


def _dr(x):
    return x if x > 0 else ZERO


def _cr(x):
    return -x if x < 0 else ZERO


def _stmt_link(ledger_id, d_from, d_to):
    return f"{reverse('accounts:statement')}?{urlencode({'ledger': ledger_id, 'from': d_from, 'to': d_to})}"


def _dec(value):
    try:
        d = Decimal(str(value).replace(",", "")) if value not in (None, "") else None
    except InvalidOperation:
        return None
    return d if d is not None and d.is_finite() else None


# --------------------------------------------------------------------------- trial balance
@company_required
def trial_balance(request):
    c = request.company
    d_from, d_to = _range(request)
    by = request.GET.get("by", "ledger")
    tb = books.trial_balance(c, d_from, d_to)
    t = tb.totals()
    cols = [C("Ledger" if by == "ledger" else "Group"), C("Class"), C("Opening Dr", "money"), C("Opening Cr", "money"),
            C("Debit", "money"), C("Credit", "money"), C("Closing Dr", "money"), C("Closing Cr", "money")]
    rows = []
    if by == "ledger":
        for r in tb.all_rows:
            klass = books.class_name(r.klass)
            rows.append(R(r.name, klass + (f" · {r.group}" if r.group else ""), _dr(r.opening), _cr(r.opening),
                          r.debit, r.credit, _dr(r.closing), _cr(r.closing),
                          link=_stmt_link(r.ledger.id, tb.date_from, d_to) if r.ledger else None,
                          cls="" if r.ledger else "muted"))
    else:
        for g in books.group_tb(tb, "class" if by == "class" else "group"):
            rows.append(R(g["name"], f"{g['ledgers']} ledger(s)", _dr(g["opening"]), _cr(g["opening"]), g["debit"],
                          g["credit"], _dr(g["closing"]), _cr(g["closing"])))
    foot = [["Total", "", t["opening_dr"], t["opening_cr"], t["debit"], t["credit"], t["closing_dr"], t["closing_cr"]]]
    ok = money(t["closing_dr"]) == money(t["closing_cr"])
    filters = _range_filters(tb.date_from, d_to) + [
        {"name": "by", "label": "Show", "type": "select", "value": by,
         "choices": [("ledger", "Every ledger"), ("class", "Total by class"), ("group", "Total by ledger group")]}]
    note = None
    if any(not r.ledger and "Difference" in r.name for r in tb.extra):
        note = "“Difference in opening balances”: the opening balances entered for ledgers don't add up (Dr ≠ Cr)."
    return show(request, "Trial Balance", [table(request, "", cols, rows, foot)], filters, name="TRIAL_BALANCE",
                subtitle=f"{tb.date_from:%d-%m-%Y} to {d_to:%d-%m-%Y}" + ("" if ok else " · NOT BALANCED"),
                note=note)


# --------------------------------------------------------------------------- profit & loss
def _sides(dr, cr, left="Dr", right="Cr"):
    """Two-sided account (T format) as rows: particulars | amount | particulars | amount."""
    n = max(len(dr), len(cr))
    rows = []
    for i in range(n):
        a = dr[i] if i < len(dr) else ("", None)
        b = cr[i] if i < len(cr) else ("", None)
        rows.append(R(a[0], a[1], b[0], b[1]))
    return rows


@company_required
def profit_loss(request):
    c = request.company
    d_from, d_to = _range(request)
    pl = books.profit_and_loss(c, d_from, d_to)
    cols = [C("Particulars (Dr)"), C("Amount", "money"), C("Particulars (Cr)"), C("Amount", "money")]
    tdr, tcr = pl.trading_sides()
    pdr, pcr = pl.pl_sides()
    total = lambda side: sum((a for _, a in side), ZERO)  # noqa: E731
    tables = [
        table(request, "Trading account", cols, _sides(tdr, tcr), [["Total", total(tdr), "Total", total(tcr)]],
              param="t_page"),
        table(request, "Profit & Loss account", cols, _sides(pdr, pcr), [["Total", total(pdr), "Total", total(pcr)]],
              param="p_page"),
    ]
    net = pl.net_profit
    cards = [{"label": "Sales (net of returns)", "value": "₹" + indian(pl.total_sales)},
             {"label": "Gross profit", "value": "₹" + indian(pl.gross_profit), "cls": "good" if pl.gross_profit >= 0 else "bad",
              "sub": f"{(pl.gross_profit / pl.total_sales * 100):.1f}% of sales" if pl.total_sales else ""},
             {"label": "Net profit" if net >= 0 else "Net loss", "value": "₹" + indian(abs(net)),
              "cls": "good" if net >= 0 else "bad"},
             {"label": "Closing stock", "value": "₹" + indian(pl.closing_stock), "sub": "at average cost, no GST"}]
    return show(request, "Profit & Loss", tables, _range_filters(pl.date_from, d_to), name="PROFIT_LOSS",
                template="accounts/stock_value_report.html", stock_box=_stock_box(request, d_to, request.get_full_path()),
                subtitle=f"{pl.date_from:%d-%m-%Y} to {d_to:%d-%m-%Y}", cards=cards,
                note="Stock is valued at weighted-average cost without GST (opening stock = value on the day before "
                     "the period). Income and expense ledgers count from 1 April.")


# --------------------------------------------------------------------------- balance sheet
@company_required
def balance_sheet(request):
    c = request.company
    day = safe_date(request.GET.get("to"), timezone.localdate())
    bs = books.balance_sheet(c, day)
    detail = request.GET.get("detail", "1") == "1"
    fy_start = _fy_start(day)

    def side_rows(side):
        rows = []
        for g in bs.grouped(side):
            rows.append(R(g["name"], g["amount"], cls="sub" if detail and g["lines"] else ""))
            if detail:
                for x in g["lines"]:
                    rows.append(R(x.name, x.amount, link=_stmt_link(x.ledger.id, fy_start, day), indent=True,
                                  cls="muted"))
        return rows

    cols_l, cols_a = [C("Liabilities"), C("Amount", "money")], [C("Assets"), C("Amount", "money")]
    tables = [table(request, "Liabilities", cols_l, side_rows("liabilities"), [["Total", bs.total_liabilities]],
                    param="l_page"),
              table(request, "Assets", cols_a, side_rows("assets"), [["Total", bs.total_assets]], param="a_page")]
    filters = [{"name": "to", "label": "As on", "type": "date", "value": day},
               {"name": "detail", "label": "Show", "type": "select", "value": "1" if detail else "0",
                "choices": [("1", "Groups and ledgers"), ("0", "Groups only")]}]
    ok = money(bs.total_assets) == money(bs.total_liabilities)
    return show(request, "Balance Sheet", tables, filters, name="BALANCE_SHEET",
                template="accounts/stock_value_report.html", stock_box=_stock_box(request, day, request.get_full_path()),
                subtitle=f"As on {day:%d-%m-%Y}" + ("" if ok else " · NOT BALANCED"),
                note="Customers who owe us are assets, suppliers we owe are liabilities; an advance shows on the "
                     "other side. Closing stock at average cost without GST.")


# --------------------------------------------------------------------------- outstanding
@company_required
def outstanding(request):
    c = request.company
    day = safe_date(request.GET.get("to"), timezone.localdate())
    kind = "payable" if request.GET.get("kind") == "payable" else "receivable"
    view = request.GET.get("view", "summary")
    ledger = safe_get(Ledger, request.GET.get("ledger"))
    parties = an.outstanding(c, day, kind, ledger)
    ages = [b[2] for b in an.AGE_BUCKETS]
    who = "Customer" if kind == "receivable" else "Supplier"
    tables = []
    if view == "summary":
        cols = [C(who), C("City"), C("Mobile"), C("Balance", "money0"), C("Bills due", "money"),
                C("On account / opening", "money")] + [C(a, "money") for a in ages] + [C("Oldest (days)", "int")]
        rows, tot = [], [ZERO] * (3 + len(ages))
        for p in parties:
            oldest = max((b.days for b in p.bills), default=None)
            vals = [p.balance, p.bills_due, p.on_account] + p.ages
            tot = [a + b for a, b in zip(tot, vals)]
            rows.append(R(p.ledger.name, p.ledger.city, p.ledger.mobile, *vals, oldest,
                          link=f"?{urlencode({'kind': kind, 'to': day, 'view': 'bills', 'ledger': p.ledger.id})}"))
        tables.append(table(request, "", cols, rows, [["Total", "", "", *tot, ""]]))
    else:
        rate = _dec(request.GET.get("rate")) or ZERO
        cols = [C("Bill"), C("Date", "date"), C("Days", "int"), C("Bill total", "money"), C("Pay-later part", "money"),
                C("Received" if kind == "receivable" else "Paid", "money"), C("Due", "money0")]
        if rate:
            cols.append(C(f"Interest @ {rate.normalize():f}%", "money"))
        for p in parties:
            rows = []
            for b in p.bills:
                cells = [b.bill.number, b.bill.date, b.days, b.bill.total, b.credit, b.settled, b.due]
                if rate:
                    cells.append(money(b.due * rate / 100 / 365 * b.days))
                rows.append(R(*cells, link=reverse("accounts:voucher", args=[b.bill.id])))
            pad = [""] if rate else []
            foot = [["Bills due", "", "", "", "", "", p.bills_due,
                     *([money(sum((b.due * rate / 100 / 365 * b.days for b in p.bills), ZERO))] if rate else [])]]
            if p.on_account:
                foot.append(["On account / opening balance", "", "", "", "", "", p.on_account, *pad])
            foot.append(["Balance", "", "", "", "", "", p.balance, *pad])
            tables.append(table(request, f"{p.ledger.name}" + (f" · {p.ledger.city}" if p.ledger.city else ""),
                                cols, rows, foot, param=f"p{p.ledger.id.hex[:6]}_page", empty="No open bills."))
        if not tables:
            tables.append(table(request, "", cols, [], empty="Nothing outstanding."))
    total = sum((p.balance for p in parties), ZERO)
    cards = [{"label": "Total " + ("they owe us" if kind == "receivable" else "we owe"), "value": "₹" + indian(total)},
             {"label": "Parties", "value": str(len(parties))}] + [
        {"label": a, "value": "₹" + indian(sum((p.ages[i] for p in parties), ZERO))} for i, a in enumerate(ages)]
    filters = [{"name": "kind", "label": "Show", "type": "select", "value": kind,
                "choices": [("receivable", "Receivable (customers)"), ("payable", "Payable (suppliers)")]},
               {"name": "view", "label": "View", "type": "select", "value": view,
                "choices": [("summary", "Party-wise with ageing"), ("bills", "Bill-wise")]},
               {"name": "to", "label": "As on", "type": "date", "value": day}]
    if view == "bills":
        filters.append({"name": "rate", "label": "Interest % a year (optional)", "type": "number",
                        "value": request.GET.get("rate") or None})
    hidden = {"ledger": ledger.id} if ledger else {}
    return show(request, "Outstanding" + (f" · {ledger.name}" if ledger else ""), tables, filters,
                name="OUTSTANDING", subtitle=f"As on {day:%d-%m-%Y}", cards=cards, hidden=hidden,
                note="Bills due = pay-later part of each bill less what Day Entry set against it. "
                     "On account = opening balance, advances and money not set against a bill.")


# --------------------------------------------------------------------------- sales / purchase analysis
@company_required
def sales_analysis(request):
    c = request.company
    today = timezone.localdate()
    d_from, d_to = _range(request, today.replace(day=1))
    kind = "purchases" if request.GET.get("kind") == "purchases" else "sales"
    by = request.GET.get("by", "item")
    by = by if by in an.GROUPINGS or by == "pay" else "item"
    only = request.GET.get("only", "")
    party = safe_get(Ledger, request.GET.get("party"))
    sale = kind == "sales"
    tables, cards = [], []
    if by == "pay":
        days = an.payment_by_day(c, d_from, d_to, kind)
        cols = [C("Day", "date"), C("Bills", "int"), C("Cash", "money"), C("Bank / UPI", "money"),
                C("Credit (pay later)", "money"), C("Total", "money0")]
        rows = [R(x["date"], x["bills"], x["CASH"], x["BANK"], x["CREDIT"], x["total"]) for x in days]
        tot = [sum((x[k] for x in days), ZERO) for k in ("CASH", "BANK", "CREDIT", "total")]
        tables.append(table(request, "", cols, rows, [["Total", sum(x["bills"] for x in days), *tot]]))
    else:
        rows_data = an.analysis(c, d_from, d_to, by, kind, only, party)
        cols = [C(an.GROUPINGS[by]), C("Bills", "int"), C("Qty", "qty"), C("UOM"), C("Litres", "qty"),
                C("Taxable", "money"), C("GST", "money"), C("Amount", "money0")]
        if sale:
            cols += [C("Cost", "money"), C("Margin", "money"), C("Margin %")]
        rows = []
        for r in rows_data:
            cells = [r.name, r.bill_count, r.qty if r.uom or by == "item" else None, r.uom, r.litres, r.taxable, r.tax,
                     r.amount]
            if sale:
                pct = f"{(r.margin / r.taxable * 100):.1f}%" if r.taxable else ""
                cells += [r.cost, r.margin, pct]
            rows.append(R(*cells))
        sums = {k: sum((getattr(r, k) for r in rows_data), ZERO) for k in ("litres", "taxable", "tax", "amount", "cost")}
        foot = ["Total", "", "", "", sums["litres"], sums["taxable"], sums["tax"], sums["amount"]]
        if sale:
            m = sums["taxable"] - sums["cost"]
            foot += [sums["cost"], m, f"{(m / sums['taxable'] * 100):.1f}%" if sums["taxable"] else ""]
        tables.append(table(request, "", cols, rows, [foot]))
        cards = [{"label": "Amount", "value": "₹" + indian(sums['amount'])},
                 {"label": "Taxable", "value": "₹" + indian(sums['taxable'])},
                 {"label": "Litres", "value": indian(sums['litres'], 3) + " L"}]
        if sale:
            cards.append({"label": "Margin (taxable − cost)", "value": "₹" + indian(sums['taxable'] - sums['cost'])})
    groupings = list(an.GROUPINGS.items()) + [("pay", "Day — cash / bank / credit")]
    filters = _range_filters(d_from, d_to) + [
        {"name": "kind", "label": "Of", "type": "select", "value": kind,
         "choices": [("sales", "Sales"), ("purchases", "Purchases")]},
        {"name": "by", "label": "Total by", "type": "select", "value": by, "choices": groupings},
        {"name": "only", "label": "Bills", "type": "select", "value": only,
         "choices": [("", "All"), ("cash", "Paid at once (no credit)"), ("credit", "With credit (pay later)")]}]
    hidden = {"party": party.id} if party else {}
    title = ("Sales" if sale else "Purchase") + " analysis" + (f" · {party.name}" if party else "")
    return show(request, title, tables, filters, name="SALES_ANALYSIS" if sale else "PURCHASE_ANALYSIS",
                subtitle=f"{d_from:%d-%m-%Y} to {d_to:%d-%m-%Y} · by {dict(groupings)[by].lower()}", cards=cards,
                hidden=hidden, note="Returns are subtracted. Litres = qty × the item's formula. "
                                    + ("Cost = stock value of what was sold (average cost)." if sale else ""))


# --------------------------------------------------------------------------- cash / bank book
@company_required
def cash_book(request):
    c = request.company
    today = timezone.localdate()
    d_from, d_to = _range(request, today.replace(day=1))
    banks = list(Ledger.objects.filter(klass="BANK").order_by("name"))
    cash = system_ledger("CASH")
    ledger = safe_get(Ledger, request.GET.get("ledger")) or cash
    if ledger.klass not in ("CASH", "BANK"):
        ledger = cash
    view = request.GET.get("view", "daily")
    from masters.models import Terminal

    terminals = ["M"] + list(Terminal.objects.values_list("code", flat=True))
    terminal = request.GET.get("terminal", "")
    terminal = terminal if terminal in terminals else ""
    days = an.cash_book(c, ledger, d_from, d_to, terminal)
    opening = days[0].opening if days else (
        an._sum_posts(an.LedgerPosting.objects.filter(company=c, ledger=ledger, date__lt=d_from,
                                                      voucher__terminal_code=terminal))
        if terminal else rep.ledger_opening(ledger, [c], d_from))
    closing = days[-1].closing if days else opening
    receipts = sum((x.receipts for x in days), ZERO)
    payments = sum((x.payments for x in days), ZERO)
    tables = []
    if view == "daily":
        cols = [C("Day", "date"), C("Opening", "money0"), C("Received (Dr)", "money"), C("Paid (Cr)", "money"),
                C("Closing", "money0")]
        rows = [R(x.date, x.opening, x.receipts, x.payments, x.closing,
                  link=f"?{urlencode({'ledger': ledger.id, 'from': x.date, 'to': x.date, 'view': 'detail'})}")
                for x in days]
        tables.append(table(request, "", cols, rows, [["Total", opening, receipts, payments, closing]]))
    else:
        cols = [C("Voucher"), C("Particulars"), C("Received (Dr)", "money"), C("Paid (Cr)", "money"),
                C("Balance", "money0")]
        rows = []
        for x in days:
            rows.append(R(x.date.strftime("%d-%m-%Y %a"), "Opening", None, None, x.opening, cls="head"))
            rows += [R(r["ref"], r["name"], r["debit"], r["credit"], r["balance"],
                       link=reverse("accounts:voucher", args=[r["voucher_id"]])) for r in x.rows]
        tables.append(table(request, "", cols, rows, [["Total", "", receipts, payments, closing]]))
    cards = [{"label": "Opening", "value": "₹" + indian(opening)}, {"label": "Received", "value": "₹" + indian(receipts)},
             {"label": "Paid", "value": "₹" + indian(payments)},
             {"label": "Closing", "value": "₹" + indian(closing), "cls": "bad" if closing < 0 else ""}]
    filters = _range_filters(d_from, d_to) + [
        {"name": "ledger", "label": "Book", "type": "select", "value": ledger.id,
         "choices": [(cash.id, "Cash in hand")] + [(b.id, b.name) for b in banks]},
        {"name": "view", "label": "View", "type": "select", "value": view,
         "choices": [("daily", "Day-wise balance"), ("detail", "Every entry")]},
        {"name": "terminal", "label": "Counter", "type": "select", "value": terminal,
         "choices": [("", "All (combined)")] + [(t, "Accounts (M)" if t == "M" else t) for t in terminals]}]
    return show(request, ("Cash book" if ledger.klass == "CASH" else f"Bank book · {ledger.name}")
                + (f" · counter {terminal}" if terminal else ""), tables, filters,
                name="CASH_BOOK", subtitle=f"{d_from:%d-%m-%Y} to {d_to:%d-%m-%Y}", cards=cards)


# --------------------------------------------------------------------------- stock for a period
@company_required
def stock_period(request):
    c = request.company
    today = timezone.localdate()
    d_from, d_to = _range(request, today.replace(day=1))
    item = safe_get(Item, request.GET.get("item"), company=c)
    by = request.GET.get("by", "item")
    if item:  # bin card
        card = an.bin_card(c, item, d_from, d_to)
        cols = [C("Voucher"), C("Date", "date"), C("Type"), C("Party / narration"), C("In", "qty"), C("Out", "qty"),
                C("Balance", "qty")]
        rows = [R(r["ref"], r["date"], r["type"], r["party"], r["in"], r["out"], r["balance"],
                  link=reverse("accounts:voucher", args=[r["voucher_id"]])) for r in card["rows"]]
        rows = [R("Opening", None, "", "", None, None, card["opening"], cls="head")] + rows
        tables = [table(request, "", cols, rows, [["Total / closing", "", "", "", card["in"], card["out"],
                                                   card["closing"]]])]
        filters = _range_filters(d_from, d_to)
        return show(request, f"Bin card · {item.code} {item.name}", tables, filters, name="BIN_CARD",
                    subtitle=f"{d_from:%d-%m-%Y} to {d_to:%d-%m-%Y} · {item.uom}", hidden={"item": item.id},
                    note=f"Every stock movement of this item. Back to the "
                         f"stock statement: choose “Stock for a period” in the menu.")
    rows_data = an.stock_period(c, d_from, d_to, by)
    label = {"item": "Item", "grr": "GRR name", "brand": "Brand", "klass": "Class"}.get(by, "Item")
    cols = [C(label), C("UOM"), C("Opening qty", "qty"), C("Opening value", "money"), C("In qty", "qty"),
            C("In value", "money"), C("Out qty", "qty"), C("Out value", "money"), C("Closing qty", "qty"),
            C("Litres", "qty"), C("Closing value", "money")]
    rows = []
    for r in rows_data:
        link = f"?{urlencode({'item': r.item.id, 'from': d_from, 'to': d_to})}" if r.item else None
        rows.append(R(r.name, r.uom, r.open_qty, r.open_value, r.in_qty, r.in_value, r.out_qty, r.out_value,
                      r.close_qty, r.litres, r.close_value, link=link, cls="muted" if r.close_qty < 0 else ""))
    tot = {k: sum((getattr(r, k) for r in rows_data), ZERO) for k in
           ("open_value", "in_value", "out_value", "close_value", "litres")}
    foot = [["Total", "", "", tot["open_value"], "", tot["in_value"], "", tot["out_value"], "", tot["litres"],
             tot["close_value"]]]
    filters = _range_filters(d_from, d_to) + [
        {"name": "by", "label": "Show", "type": "select", "value": by,
         "choices": [("item", "Every item"), ("grr", "By GRR name"), ("brand", "By brand"), ("klass", "By class")]}]
    return show(request, "Stock for a period", [table(request, "", cols, rows, foot)], filters, name="STOCK_PERIOD",
                subtitle=f"{d_from:%d-%m-%Y} to {d_to:%d-%m-%Y}",
                note="Values at weighted-average cost without GST. Out = sales, production inputs, returns to "
                     "suppliers and shortages. Click an item for its bin card (every movement).")


# --------------------------------------------------------------------------- tax report
@company_required
def tax_report(request):
    c = request.company
    today = timezone.localdate()
    tab = request.GET.get("tab", "rate")
    if tab == "month":
        fy_from = safe_date(request.GET.get("to"), today)
        start = _fy_start(fy_from)
        months = an.gst_by_month(c, start)
        cols = [C("Month"), C("Sales (taxable)", "money"), C("Output GST", "money"), C("Purchases (taxable)", "money"),
                C("Input GST (ITC)", "money"), C("GST to pay", "money0")]
        rows = [R(m["month"].strftime("%b %Y"), m["sales"], m["out_tax"], m["purchases"], m["in_tax"], m["payable"])
                for m in months]
        tot = [sum((m[k] for m in months), ZERO) for k in ("sales", "out_tax", "purchases", "in_tax", "payable")]
        tables = [table(request, "", cols, rows, [["Total", *tot]])]
        filters = [{"name": "to", "label": "Year containing", "type": "date", "value": fy_from}]
        subtitle = f"Financial year from {start:%d-%m-%Y}"
    else:
        d_from, d_to = _range(request, today.replace(day=1))
        data = an.tax_by_rate(c, d_from, d_to)
        cols = [C("GST rate"), C("Party"), C("Taxable", "money"), C("CGST", "money"), C("SGST", "money"),
                C("IGST", "money"), C("Total GST", "money")]
        tables = []
        for kind, title in (("sales", "Sales (returns subtracted)"), ("purchases", "Purchases (returns subtracted)")):
            rows = [R(f"{x['rate'].normalize():f}%", x["type"], x["taxable"], x["cgst"], x["sgst"], x["igst"],
                      x["tax"], cls="sub" if x["type"] == "Total" else "") for x in data[kind]]
            totals = [x for x in data[kind] if x["type"] == "Total"]
            foot = [["All rates", "", *[sum((x[k] for x in totals), ZERO) for k in
                                        ("taxable", "cgst", "sgst", "igst", "tax")]]]
            tables.append(table(request, title, cols, rows, foot, param=f"{kind}_page"))
        filters = _range_filters(d_from, d_to)
        subtitle = f"{d_from:%d-%m-%Y} to {d_to:%d-%m-%Y}"
    return show(request, "Tax report", tables, filters, name="TAX_REPORT", subtitle=subtitle,
                tabs=[("rate", "By GST rate"), ("month", "Month-wise GST (year)")], tab=tab, tab_param="tab",
                hidden={"tab": tab})


# --------------------------------------------------------------------------- Day Book search
@company_required
def voucher_search(request):
    c = request.company
    today = timezone.localdate()
    d_from, d_to = _range(request, today - dt.timedelta(days=30))
    text = request.GET.get("q", "").strip()[:60]
    lo, hi = _dec(request.GET.get("min")), _dec(request.GET.get("max"))
    vtype = request.GET.get("type", "")
    qs = an.voucher_search(c, d_from, d_to, text, lo, hi, vtype if vtype in dict(Voucher.TYPES) else "")
    cols = [C("Number"), C("Date", "date"), C("Type"), C("Party / narration"), C("Status"), C("Total", "money0")]
    rows = [R(v.number, v.date, v.get_vtype_display(), v.party_name or v.narration, v.get_status_display(), v.total,
              link=reverse("accounts:voucher", args=[v.id]), cls="muted" if v.is_cancelled else "")
            for v in qs[:5000]]
    filters = _range_filters(d_from, d_to) + [
        {"name": "q", "label": "Party / narration / number / item", "type": "text", "value": text},
        {"name": "min", "label": "Amount from", "type": "number", "value": lo},
        {"name": "max", "label": "to", "type": "number", "value": hi},
        {"name": "type", "label": "Type", "type": "select", "value": vtype,
         "choices": [("", "All")] + list(Voucher.TYPES)}]
    return show(request, "Find vouchers", [table(request, "", cols, rows, empty="No vouchers match.")], filters,
                name="VOUCHER_SEARCH", subtitle=f"{d_from:%d-%m-%Y} to {d_to:%d-%m-%Y}")


# --------------------------------------------------------------------------- day close: cash count
@company_required
def cash_count(request):
    c = request.company
    day = safe_date(request.POST.get("date") or request.GET.get("date"), timezone.localdate())
    book = rep.day_book([c], day)
    existing = CashCount.objects.filter(company=c, date=day).first()
    if request.method == "POST":
        counts, total = {}, ZERO
        for d in CashCount.DENOMINATIONS:
            try:
                n = int(request.POST.get(f"n{d}") or 0)
            except ValueError:
                n = 0
            n = max(0, min(n, 100000))
            if n:
                counts[str(d)] = n
                total += Decimal(d) * n
        coins = _dec(request.POST.get("coins")) or ZERO
        total += max(coins, ZERO)
        obj = existing or CashCount(company=c, date=day)
        obj.counts, obj.coins, obj.counted, obj.book_cash = counts, max(coins, ZERO), total, book.closing
        obj.note, obj.username = (request.POST.get("note") or "")[:200], request.user.username
        obj.save()
        diff = obj.difference
        msg = "matches the books" if not diff else (f"₹{diff:,.2f} more than the books" if diff > 0
                                                    else f"₹{-diff:,.2f} short")
        messages.success(request, f"Cash count saved for {day:%d-%m-%Y}: ₹{total:,.2f} — {msg}.")
        return redirect(f"{reverse('accounts:cash_count')}?date={day.isoformat()}")
    rows = [{"d": d, "n": (existing.counts.get(str(d), "") if existing else "")} for d in CashCount.DENOMINATIONS]
    recent = CashCount.objects.filter(company=c).order_by("-date")[:15]
    return render(request, "accounts/cash_count.html", {"day": day, "book": book, "rows": rows, "existing": existing,
                                                        "recent": recent})


# --------------------------------------------------------------------------- interest, commission, TCS, qty
@company_required
def interest(request):
    c = request.company
    d_from, d_to = _range(request)
    rate = _dec(request.GET.get("rate"))
    rate = Decimal("6") if rate is None else rate  # the old software's default
    ledger = safe_get(Ledger, request.GET.get("ledger"))
    tables, cards = [], []
    if ledger:
        st = an.interest_statement(c, ledger, d_from, d_to, rate)
        cols = [C("Date", "date"), C("Voucher"), C("Particulars"), C("Debit", "money"), C("Credit", "money"),
                C("Balance (+Dr / −Cr)", "money0"), C("Days", "int"), C("Interest", "money"), C("Running total", "money")]
        rows = [R(r["date"], r["ref"], r["name"], r["debit"], r["credit"], r["balance"], r["days"], r["interest"],
                  r["total"]) for r in st["rows"]]
        tables.append(table(request, "", cols, rows, [["", "", "Total interest", "", "", "", "", st["interest"], ""]]))
        cards = [{"label": f"Interest @ {rate.normalize():f}% a year", "value": "₹" + indian(st["interest"])},
                 {"label": "Balance on " + d_to.strftime("%d-%m-%Y"), "value": "₹" + indian(st["closing"])}]
    else:  # every customer with a balance
        cols = [C("Customer"), C("City"), C("Closing balance", "money0"), C("Interest", "money0")]
        rows, total = [], ZERO
        bal = rep.ledger_balances(c, d_to)
        for led in Ledger.objects.filter(klass="CUSTOMERS").order_by("name"):
            if not bal.get(led.id) and not rep.ledger_opening(led, [c], d_from):
                continue
            st = an.interest_statement(c, led, d_from, d_to, rate)
            if not st["interest"]:
                continue
            total += st["interest"]
            rows.append(R(led.name, led.city, st["closing"], st["interest"],
                          link=f"?{urlencode({'ledger': led.id, 'from': d_from, 'to': d_to, 'rate': rate})}"))
        tables.append(table(request, "", cols, rows, [["Total", "", "", total]]))
    filters = _range_filters(d_from, d_to) + [{"name": "rate", "label": "Interest % a year", "type": "number",
                                               "value": rate}]
    hidden = {"ledger": ledger.id} if ledger else {}
    return show(request, "Interest statement" + (f" · {ledger.name}" if ledger else ""), tables, filters,
                name="INTEREST", subtitle=f"{d_from:%d-%m-%Y} to {d_to:%d-%m-%Y} @ {rate.normalize():f}% a year",
                cards=cards, hidden=hidden,
                note="As in the old software: each balance earns the rate (365-day year) for the days until the next "
                     "entry. + = interest they owe on a Dr balance, − = on a Cr balance. Report only — nothing is "
                     "posted." + ("" if ledger else " Click a customer for the day-by-day working."))


@company_required
def commission_report(request):
    c = request.company
    today = timezone.localdate()
    d_from, d_to = _range(request, today.replace(day=1))
    cols = [C("Customer"), C("BOX qty", "qty"), C("₹ / BOX", "money"), C("BOX commission", "money"),
            C("NOS qty", "qty"), C("₹ / NOS", "money"), C("NOS commission", "money"), C("Total", "money0")]
    tables, grand = [], ZERO
    for g in an.commission(c, d_from, d_to):
        rows = [R(r["customer"].name, r["box"], r["comm_box"], r["amt_box"], r["nos"], r["comm_nos"], r["amt_nos"],
                  r["total"]) for r in g["rows"]]
        tables.append(table(request, f"Agent: {g['agent'].name}", cols, rows,
                            [["Total", "", "", "", "", "", "", g["total"]]], param=f"a{g['agent'].id.hex[:6]}_page"))
        grand += g["total"]
    if not tables:
        tables.append(table(request, "", cols, [], empty="No customer has an agent yet (Ledger › Agent commission)."))
    return show(request, "Commission report", tables, _range_filters(d_from, d_to), name="COMMISSION",
                subtitle=f"{d_from:%d-%m-%Y} to {d_to:%d-%m-%Y}", cards=[{"label": "Total commission",
                                                                          "value": "₹" + indian(grand)}],
                note="Sales to each customer in BOX and NOS (returns subtracted) × the customer's commission per unit. "
                     "Report only, like the old software.")


@company_required
def tcs_report(request):
    c = request.company
    today = timezone.localdate()
    d_from, d_to = _range(request, today.replace(day=1))
    kind = "purchases" if request.GET.get("kind") == "purchases" else "sales"
    view = request.GET.get("view", "bills")
    bills = list(an.tcs_bills(c, d_from, d_to, Voucher.PURCHASE if kind == "purchases" else Voucher.SALE))
    if view == "party":
        groups: dict = {}
        for v in bills:
            g = groups.setdefault(v.party_name or "Cash", {"bills": 0, "value": ZERO, "tcs": ZERO, "gstin": v.party_gstin})
            g["bills"] += 1
            g["value"] += v.total
            g["tcs"] += v.tcs_amount
        cols = [C("Party"), C("GSTIN"), C("Bills", "int"), C("Bill value", "money"), C("TCS", "money")]
        rows = [R(k, g["gstin"], g["bills"], g["value"], g["tcs"]) for k, g in sorted(groups.items())]
    else:
        cols = [C("Bill"), C("Date", "date"), C("Party"), C("GSTIN"), C("Bill value", "money"), C("TCS", "money")]
        rows = [R(v.number, v.date, v.party_name, v.party_gstin, v.total, v.tcs_amount,
                  link=reverse("accounts:voucher", args=[v.id])) for v in bills]
    tot = [sum((v.total for v in bills), ZERO), sum((v.tcs_amount for v in bills), ZERO)]
    foot = [["Total", "", "", "", *tot]] if view != "party" else [["Total", "", len(bills), *tot]]
    filters = _range_filters(d_from, d_to) + [
        {"name": "kind", "label": "Of", "type": "select", "value": kind,
         "choices": [("sales", "Sales (TCS collected)"), ("purchases", "Purchases (TCS paid)")]},
        {"name": "view", "label": "View", "type": "select", "value": view,
         "choices": [("bills", "Bill-wise"), ("party", "Party-wise")]}]
    return show(request, "TCS report", [table(request, "", cols, rows, foot, empty="No bill with TCS.")], filters,
                name="TCS", subtitle=f"{d_from:%d-%m-%Y} to {d_to:%d-%m-%Y}",
                note="TCS settings: Setup › Companies (on / % / turnover limit) and each customer's TCS (Ledger).")


@company_required
def qty_balance(request):
    c = request.company
    today = timezone.localdate()
    d_from, d_to = _range(request, today.replace(day=1))
    data = an.qty_balances(c, d_to, d_from)
    cols = [C("Ledger"), C("City"), C("Opening", "qty"), C("Given (D)", "qty"), C("Taken back (C)", "qty"),
            C("Balance with them", "qty")]
    rows = [R(x["ledger"].name, x["ledger"].city, x["opening"], x["given"], x["back"], x["balance"],
              link=_stmt_link(x["ledger"].id, d_from, d_to)) for x in data]
    foot = [["Total", "", *[sum((x[k] for x in data), ZERO) for k in ("opening", "given", "back", "balance")]]]
    return show(request, "Quantity balance (cylinders / tins)",
                [table(request, "", cols, rows, foot, empty="No ledger keeps a quantity balance yet — tick “Keep a "
                                                            "quantity balance” on the ledger.")],
                _range_filters(d_from, d_to), name="QTY_BALANCE", subtitle=f"{d_from:%d-%m-%Y} to {d_to:%d-%m-%Y}",
                note="From the Qty column of Day Entry: D = given to them, C = taken back.")


# --------------------------------------------------------------------------- typed closing stock (old "stkval")
def _stock_box(request, day, back):
    """What the Profit & Loss / Balance Sheet need to show the closing-stock form."""
    c = request.company
    fy_start = _fy_start(day)
    typed = books.typed_closing_stock(c, day)
    return {"fy_start": fy_start, "day": day, "back": back, "typed": typed,
            "computed": books.stock_value(c, day, typed=False)}


@company_required
def closing_stock(request):
    """Save or clear the closing stock typed for a financial year (admin)."""
    from masters.models import ClosingStockValue

    nxt = request.POST.get("next", "")
    nxt = nxt if nxt.startswith("/") and not nxt.startswith("//") else reverse("accounts:profit_loss")
    if request.method != "POST" or not request.user.is_superuser:
        return redirect(nxt)
    c = request.company
    day = safe_date(request.POST.get("day"), timezone.localdate())
    fy_start = _fy_start(day)
    if request.POST.get("clear") == "1":
        ClosingStockValue.objects.filter(company=c, fy_start=fy_start).delete()
        messages.success(request, f"Closing stock for the year from {fy_start:%d-%m-%Y} is calculated again (average cost)")
        return redirect(nxt)
    try:
        value = Decimal(request.POST.get("value", "").replace(",", "").strip())
        if not value.is_finite() or value < 0 or value > Decimal("99999999999"):
            raise InvalidOperation
    except InvalidOperation:
        messages.error(request, "Closing stock must be an amount, zero or more")
        return redirect(nxt)
    ClosingStockValue.objects.update_or_create(company=c, fy_start=fy_start, defaults={
        "value": value.quantize(Decimal("0.01")), "set_by": request.user.username,
        "note": request.POST.get("note", "").strip()[:200]})
    messages.success(request, f"Closing stock for the year from {fy_start:%d-%m-%Y} set to ₹{indian(value)}")
    return redirect(nxt)
