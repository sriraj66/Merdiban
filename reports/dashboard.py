"""Numbers for the dashboard charts. Every figure comes from the same tables the reports use
(vouchers for sales / purchases, ledger postings for cash), so a chart can never disagree with a report."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

from django.db.models import Count, Sum

from core.calc import ZERO
from masters.models import system_ledger
from posting.models import LedgerPosting
from vouchers.models import PaymentSplit, Voucher, VoucherLine

from . import services as rep

RANGES = {"7": 7, "30": 30, "90": 90}


def _days(end: dt.date, n: int) -> list[dt.date]:
    return [end - dt.timedelta(days=i) for i in range(n - 1, -1, -1)]


def trend(company, end: dt.date, n: int) -> dict:
    """Sales and purchases per day (active vouchers, totals with GST), and cash in hand at the end of each day."""
    start = end - dt.timedelta(days=n - 1)
    days = _days(end, n)
    active = Voucher.objects.filter(company=company, status=Voucher.ACTIVE, date__gte=start, date__lte=end)
    by = {(r["vtype"], r["date"]): r["s"] for r in
          active.filter(vtype__in=Voucher.TRADE).values("vtype", "date").annotate(s=Sum("total"))}
    cash = system_ledger("CASH")
    closing = rep.ledger_opening(cash, [company], start)  # cash at the start of the first day
    moves = {r["date"]: (r["d"] or ZERO) - (r["c"] or ZERO) for r in
             LedgerPosting.objects.filter(ledger=cash, company=company, date__gte=start, date__lte=end)
             .values("date").annotate(d=Sum("debit"), c=Sum("credit"))}
    cash_line = []
    for d in days:
        closing += moves.get(d, ZERO)
        cash_line.append(closing)
    sales = [by.get((Voucher.SALE, d), ZERO) for d in days]
    purchases = [by.get((Voucher.PURCHASE, d), ZERO) for d in days]
    return {"labels": [d.strftime("%d %b") for d in days], "sales": sales, "purchases": purchases, "cash": cash_line,
            "sales_total": sum(sales, ZERO), "purchase_total": sum(purchases, ZERO),
            "bills": active.filter(vtype=Voucher.SALE).count()}


def payment_split(company, start: dt.date, end: dt.date) -> dict:
    """How sales bills were paid in the period: cash / bank / credit (pay later)."""
    rows = (PaymentSplit.objects.filter(voucher__company=company, voucher__vtype=Voucher.SALE,
                                        voucher__status=Voucher.ACTIVE, voucher__date__gte=start, voucher__date__lte=end)
            .values("mode").annotate(s=Sum("amount")))
    got = {r["mode"]: r["s"] or ZERO for r in rows}
    return {m: got.get(m, ZERO) for m in (PaymentSplit.CASH, PaymentSplit.BANK, PaymentSplit.CREDIT)}


def top_items(company, start: dt.date, end: dt.date, limit: int = 6) -> list[dict]:
    """Best-selling items in the period by sales value (with GST)."""
    rows = (VoucherLine.objects.filter(voucher__company=company, voucher__vtype=Voucher.SALE,
                                       voucher__status=Voucher.ACTIVE, voucher__date__gte=start, voucher__date__lte=end,
                                       item__isnull=False)
            .values("item_id", "item_code", "item_name").annotate(amount=Sum("amount"), qty=Sum("qty"))
            .order_by("-amount")[:limit])
    rows = list(rows)
    top = rows[0]["amount"] if rows else ZERO
    for r in rows:
        r["pct"] = int(r["amount"] / top * 100) if top else 0
    return rows


def receivable(company, day: dt.date) -> tuple[Decimal, Decimal]:
    """(customers owe us, we owe suppliers) at the end of ``day`` — from the ledger, like the statements."""
    from masters.models import Ledger

    bal = rep.ledger_balances(company, day)
    kinds = dict(Ledger.objects.filter(klass__in=["CUSTOMERS", "SUPPLIERS"]).values_list("id", "klass"))
    owe_us = sum((b for k, b in bal.items() if kinds.get(k) == "CUSTOMERS" and b > 0), ZERO)
    we_owe = sum((-b for k, b in bal.items() if kinds.get(k) == "SUPPLIERS" and b < 0), ZERO)
    return owe_us, we_owe


def pct_change(now: Decimal, before: Decimal):
    if not before:
        return None
    return int(round((now - before) / before * 100))


def recent(company, limit: int = 8):
    return (Voucher.objects.filter(company=company).exclude(vtype=Voucher.ADJUST)
            .order_by("-date", "-created_at")[:limit])


def counter_activity(company, day: dt.date):
    """Active sales bills today per counter (this company)."""
    return dict(Voucher.objects.filter(company=company, date=day, status=Voucher.ACTIVE, vtype=Voucher.SALE)
                .values_list("terminal_code").annotate(n=Count("id")))

