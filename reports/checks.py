"""Book-keeping self-checks: every screen must agree with the ledger.

Each check returns problems as plain sentences. An empty list = the books are consistent.
Used by `manage.py check_books` (any database) and by the test suite (on dummy data), so a
report that counts the wrong thing — like a dashboard adding day entries to "sales" — fails loudly.
"""
from __future__ import annotations

import datetime as dt
from collections import defaultdict
from decimal import Decimal

from django.db.models import Count, Max, Min, Sum

from core.calc import ZERO, money
from core.fy import fy_bounds, voucher_number
from masters.models import Company, Ledger, system_ledger
from posting.models import LedgerPosting, StockMovement
from vouchers.models import Voucher

from . import gst
from . import services as rep

PAISA = Decimal("0.01")


def _active(company, **kw):
    return Voucher.objects.filter(company=company, status=Voucher.ACTIVE, **kw)


def check_vouchers(company) -> list[str]:
    """Each bill adds up, balances, and posts exactly what it says."""
    out = []
    moves = defaultdict(Decimal)
    for r in StockMovement.objects.filter(company=company).values("voucher_id", "item_id").annotate(q=Sum("qty")):
        moves[(r["voucher_id"], r["item_id"])] = r["q"]
    posts = {r["voucher_id"]: (money(r["dr"] or ZERO), money(r["cr"] or ZERO)) for r in
             LedgerPosting.objects.filter(company=company).values("voucher_id").annotate(dr=Sum("debit"), cr=Sum("credit"))}

    for v in Voucher.objects.filter(company=company).prefetch_related("lines", "payments"):
        n = v.number
        dr, cr = posts.get(v.id, (ZERO, ZERO))
        if v.is_cancelled:
            if dr or cr or any(k[0] == v.id for k in moves):
                out.append(f"{n}: cancelled but still has ledger or stock entries")
            continue
        if dr != cr:
            out.append(f"{n}: debit {dr} ≠ credit {cr}")
        lines = list(v.lines.all())
        if v.vtype in Voucher.TRADE:
            parts = v.taxable + v.cgst + v.sgst + v.igst - v.discount + v.other_charges + v.tcs_amount + v.round_off
            if parts != v.total:
                out.append(f"{n}: taxable+tax-discount+charges+round off = {parts} but total = {v.total}")
            for f in ("taxable", "cgst", "sgst", "igst"):
                s = sum((getattr(l, f) for l in lines), ZERO)
                if s != getattr(v, f):
                    out.append(f"{n}: lines {f} {s} ≠ bill {f} {getattr(v, f)}")
            paid = sum((p.amount for p in v.payments.all()), ZERO)
            if paid != v.total:
                out.append(f"{n}: payments {paid} ≠ total {v.total}")
            if v.inter_state and (v.cgst or v.sgst):
                out.append(f"{n}: inter-state bill has CGST/SGST")
            if not v.inter_state and v.igst:
                out.append(f"{n}: intra-state bill has IGST")
            if abs(v.cgst - v.sgst) > PAISA * len(lines):
                out.append(f"{n}: CGST {v.cgst} and SGST {v.sgst} differ by more than a paisa per line")
        if v.vtype == Voucher.TCS_BILL:
            if v.tcs_amount != v.total or v.taxable or v.cgst or v.sgst or v.igst or lines:
                out.append(f"{n}: a TCS bill must be only TCS (no items or GST), amount = total")
            if sum((p.amount for p in v.payments.all()), ZERO) != v.total:
                out.append(f"{n}: payments ≠ total")
        sign = {Voucher.SALE: -1, Voucher.PURCHASE: 1}.get(v.vtype)
        want = defaultdict(Decimal)
        for l in lines:
            if l.item_id:
                s = sign if sign is not None else (1 if l.direction == "IN" else -1)
                target, factor = l.item.stock_unit() if v.vtype in Voucher.TRADE else (l.item, 1)
                want[target.id] += s * l.qty * factor
        for item_id, q in want.items():
            if moves.get((v.id, item_id), ZERO) != q:
                out.append(f"{n}: stock moved {moves.get((v.id, item_id), ZERO)} but lines say {q}")
        if v.vtype == Voucher.DAY_ENTRY and v.total != sum((l.amount for l in lines), ZERO):
            out.append(f"{n}: day entry total ≠ sum of lines")
    return out


def check_numbering(company) -> list[str]:
    """Bill numbers: unique, and each series gap-free from 1 (never reused, never skipped)."""
    out = []
    dup = (Voucher.objects.filter(company=company).values("number").annotate(n=Count("id")).filter(n__gt=1))
    out += [f"bill number {d['number']} used {d['n']} times" for d in dup]
    for v in Voucher.objects.filter(company=company).select_related("fy"):
        want = voucher_number(company.code, v.type_prefix, v.terminal_code, v.fy.label, v.seq)
        if v.number != want:
            out.append(f"bill number {v.number} should be {want} (company / counter / year / sequence)")
        if not (v.fy.start <= v.date <= v.fy.end):
            out.append(f"{v.number}: date {v.date} is outside its financial year {v.fy.label}")
    for r in (Voucher.objects.filter(company=company).values("vtype", "terminal_code", "fy__label")
              .annotate(lo=Min("seq"), hi=Max("seq"), n=Count("id"))):
        if r["vtype"] != Voucher.SALE:
            continue  # other series may run across years
        if r["lo"] != 1 or r["hi"] != r["n"]:
            out.append(f"sales series {company.code}/{r['terminal_code']}/{r['fy__label']}: {r['n']} bills "
                       f"numbered {r['lo']}..{r['hi']} (gap or not starting at 1)")
    return out


def check_day(company, day: dt.date) -> list[str]:
    """One day: Day Book = Cash ledger = dashboard; sales register = dashboard figures."""
    out = []
    cash = system_ledger("CASH")
    start, _ = fy_bounds(day)
    book = rep.day_book([company], day)
    st = rep.statement(cash, company, start, day)
    if book.closing != st.closing:
        out.append(f"{day}: Day Book closing {book.closing} ≠ Cash in hand statement {st.closing}")
    nxt = rep.day_book([company], day + dt.timedelta(days=1))
    if nxt.opening != book.closing:
        out.append(f"{day}: closing cash {book.closing} ≠ next day's opening {nxt.opening}")
    if book.opening + book.total_debit - book.total_credit != book.closing:
        out.append(f"{day}: Day Book opening + debit − credit ≠ closing")
    rows, total = gst.register(company, day, day, Voucher.SALE)
    bills = _active(company, vtype=Voucher.SALE, date=day)
    bill_total = bills.aggregate(s=Sum("total"))["s"] or ZERO
    reg_total = sum((r["total"] for r in rows), ZERO)
    if reg_total != bill_total:
        out.append(f"{day}: sales register {reg_total} ≠ sales bills {bill_total}")
    return out


def check_balances(company, day: dt.date) -> list[str]:
    """Balance list (statement page / picker) = each ledger's own statement; trial balance = 0."""
    out = []
    start, _ = fy_bounds(day)
    bal = rep.ledger_balances(company, day)
    for led in Ledger.objects.filter(pk__in=list(bal.keys())):
        st = rep.statement(led, company, start, day)
        if st.closing != bal[led.id]:
            out.append(f"{led.name}: balance list {bal[led.id]} ≠ statement {st.closing}")
    t = LedgerPosting.objects.filter(company=company, date__gte=start, date__lte=day).aggregate(
        d=Sum("debit"), c=Sum("credit"))
    if money(t["d"] or ZERO) != money(t["c"] or ZERO):
        out.append(f"trial balance {start}..{day}: debit {money(t['d'] or ZERO)} ≠ credit {money(t['c'] or ZERO)}")
    return out


def check_month_gst(company, first: dt.date, last: dt.date) -> list[str]:
    """GSTR-1 taxable = sales register = sum of active sales bills, for the month."""
    out = []
    g = gst.gstr1(company, first, last)
    _, reg = gst.register(company, first, last, Voucher.SALE)
    bills = _active(company, vtype=Voucher.SALE, date__gte=first, date__lte=last).aggregate(
        t=Sum("taxable"), i=Sum("igst"), c=Sum("cgst"), s=Sum("sgst"))
    for name, a, b, c in (("taxable", g.totals.taxable, reg.taxable, bills["t"]),
                          ("IGST", g.totals.igst, reg.igst, bills["i"]),
                          ("CGST", g.totals.cgst, reg.cgst, bills["c"]),
                          ("SGST", g.totals.sgst, reg.sgst, bills["s"])):
        c = c or ZERO
        if not (a == b == c):
            out.append(f"{first:%b %Y} {name}: GSTR-1 {a} / register {b} / bills {c} disagree")
    pieces = sum((x["tax"].taxable for x in g.b2b + g.b2cl + g.b2cs), ZERO)
    if pieces != g.totals.taxable:
        out.append(f"{first:%b %Y}: B2B + B2CL + B2CS taxable {pieces} ≠ GSTR-1 total {g.totals.taxable}")
    hsn = sum((h["tax"].taxable for h in g.hsn), ZERO)
    if hsn != g.totals.taxable:
        out.append(f"{first:%b %Y}: HSN summary taxable {hsn} ≠ GSTR-1 total {g.totals.taxable}")
    docs = sum(d["count"] for d in g.docs)
    n = Voucher.objects.filter(company=company, vtype=Voucher.SALE, date__gte=first, date__lte=last).count()
    if docs != n:
        out.append(f"{first:%b %Y}: documents issued {docs} ≠ sales bills incl. cancelled {n}")
    return out


def check_stock(company) -> list[str]:
    out = []
    for r in rep.stock_report(company):
        if r.opening + r.inward - r.outward != r.closing:
            out.append(f"stock {r.item.code}: opening + in − out ≠ closing")
        if r.avg_cost < 0:
            out.append(f"stock {r.item.code}: average cost is negative ({r.avg_cost})")
    return out


def check_settlements(company) -> list[str]:
    """Day Entry bill-wise receipts: never more received against a bill than its credit (pay later) part,
    and never against a cancelled bill."""
    from vouchers.models import BillAllocation, PaymentSplit

    out = []
    got = (BillAllocation.objects.filter(bill__company=company, line__voucher__status=Voucher.ACTIVE)
           .values("bill_id", "bill__number", "bill__status").annotate(s=Sum("amount")))
    credit = dict(PaymentSplit.objects.filter(voucher__company=company, mode=PaymentSplit.CREDIT)
                  .values_list("voucher_id").annotate(s=Sum("amount")))
    for r in got:
        if r["bill__status"] != Voucher.ACTIVE:
            out.append(f"{r['bill__number']}: cancelled, but ₹{r['s']} is still set against it in Day Entry")
        elif r["s"] > credit.get(r["bill_id"], ZERO):
            out.append(f"{r['bill__number']}: ₹{r['s']} received against it, more than its credit part "
                       f"₹{credit.get(r['bill_id'], ZERO)}")
    return out


def check_company(company, day: dt.date | None = None, days: int = 0) -> list[str]:
    """All checks for one company. `days` > 0 also walks back that many days (Day Book chain, dashboard)."""
    from django.utils import timezone

    day = day or timezone.localdate()
    probs = (check_vouchers(company) + check_numbering(company) + check_stock(company) + check_balances(company, day)
             + check_settlements(company))
    for i in range(days + 1):
        probs += check_day(company, day - dt.timedelta(days=i))
    first = day.replace(day=1)
    probs += check_month_gst(company, first, day)
    if days > 31:
        prev_last = first - dt.timedelta(days=1)
        probs += check_month_gst(company, prev_last.replace(day=1), prev_last)
    return [f"[{company.code}] {p}" for p in probs]


def check_all(day: dt.date | None = None, days: int = 0) -> list[str]:
    out = []
    companies = list(Company.objects.all())
    for c in companies:
        out += check_company(c, day, days)
    if len(companies) > 1:  # combined Day Book = sum of the companies' Day Books
        from django.utils import timezone

        d = day or timezone.localdate()
        combined = rep.day_book(companies, d).closing
        parts = sum((rep.day_book([c], d).closing for c in companies), ZERO)
        if combined != parts:
            out.append(f"combined Day Book {combined} ≠ sum of companies {parts}")
    return out
