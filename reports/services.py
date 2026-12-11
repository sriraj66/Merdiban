"""Reports read only the posting tables (LedgerPosting, StockMovement)."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal

from django.db.models import Sum

from core.calc import HUNDRED, ZERO, money
from core.fy import fy_bounds, fy_label
from masters.models import Item, Ledger, LedgerOpening, system_ledger
from posting.models import LedgerPosting, StockMovement


def _sum(qs) -> Decimal:
    r = qs.aggregate(dr=Sum("debit"), cr=Sum("credit"))
    return (r["dr"] or ZERO) - (r["cr"] or ZERO)


# Income / expense accounts start every financial year at zero (their total is the year's profit);
# everything else — cash, bank, customers, suppliers, GST, capital, assets — carries forward.
YEARLY_CLASSES = ("SALES", "PURCHASE", "EXPENSES", "INCOME")


def carries_forward(ledger: Ledger) -> bool:
    return ledger.klass not in YEARLY_CLASSES


def _openings(company_filter: dict, day: dt.date, yearly: bool):
    """Opening amounts that apply on ``day``.
    Balance accounts: every LedgerOpening dated on/before ``day`` (an opening is money brought in once).
    Income / expense accounts: only this year's opening."""
    qs = LedgerOpening.objects.filter(**company_filter)
    return qs.filter(fy__label=fy_label(day)) if yearly else qs.filter(fy__start__lte=day)


def ledger_opening(ledger: Ledger, companies, day: dt.date) -> Decimal:
    """Balance at the start of ``day``. Balance accounts carry over from earlier years (31 Mar closing =
    1 Apr opening); income / expense accounts count from 1 April of ``day``'s year."""
    yearly = not carries_forward(ledger)
    opening = _openings({"ledger": ledger, "company__in": companies}, day, yearly).aggregate(
        s=Sum("amount"))["s"] or ZERO
    posts = LedgerPosting.objects.filter(ledger=ledger, company__in=companies, date__lt=day)
    if yearly:
        posts = posts.filter(date__gte=fy_bounds(day)[0])
    return opening + _sum(posts)


def ledger_balances(company, day: dt.date) -> dict:
    """Closing balance of every ledger in one company at the end of ``day``. + = Dr. Same rule as
    ledger_opening, so the balance list always equals each ledger's own statement."""
    start, _ = fy_bounds(day)
    yearly_ids = set(Ledger.objects.filter(klass__in=YEARLY_CLASSES).values_list("id", flat=True))
    out: dict = {}
    for yearly in (False, True):
        for r in _openings({"company": company}, day, yearly).values("ledger_id").annotate(s=Sum("amount")):
            if (r["ledger_id"] in yearly_ids) == yearly:
                out[r["ledger_id"]] = out.get(r["ledger_id"], ZERO) + (r["s"] or ZERO)
    for r in (LedgerPosting.objects.filter(company=company, date__lte=day)
              .values("ledger_id").annotate(dr=Sum("debit"), cr=Sum("credit"))):
        if r["ledger_id"] in yearly_ids:
            continue
        out[r["ledger_id"]] = out.get(r["ledger_id"], ZERO) + (r["dr"] or ZERO) - (r["cr"] or ZERO)
    for r in (LedgerPosting.objects.filter(company=company, date__gte=start, date__lte=day, ledger_id__in=yearly_ids)
              .values("ledger_id").annotate(dr=Sum("debit"), cr=Sum("credit"))):
        out[r["ledger_id"]] = out.get(r["ledger_id"], ZERO) + (r["dr"] or ZERO) - (r["cr"] or ZERO)
    return out


@dataclass
class Row:
    date: dt.date
    ref: str
    name: str
    debit: Decimal = ZERO
    credit: Decimal = ZERO
    qty: Decimal | None = None
    balance: Decimal = ZERO
    company: str = ""
    voucher_id: str = ""


@dataclass
class DayBook:
    day: dt.date
    companies: list
    opening: Decimal
    rows: list[Row] = field(default_factory=list)
    total_debit: Decimal = ZERO
    total_credit: Decimal = ZERO
    closing: Decimal = ZERO


def day_book(companies, day: dt.date, terminal: str = "") -> DayBook:
    """Cash in hand only (Q9). One company, or several combined (R8). ``terminal``: one counter's own cash
    (what that counter took in and paid out; its opening is what it collected before ``day``)."""
    cash = system_ledger("CASH")
    if terminal:
        before = LedgerPosting.objects.filter(ledger=cash, company__in=companies, date__lt=day,
                                              voucher__terminal_code=terminal)
        book = DayBook(day=day, companies=list(companies), opening=_sum(before))
    else:
        book = DayBook(day=day, companies=list(companies), opening=ledger_opening(cash, companies, day))
    qs = (LedgerPosting.objects.filter(ledger=cash, company__in=companies, date=day)
          .select_related("voucher", "company").order_by("voucher__created_at", "id"))
    if terminal:
        qs = qs.filter(voucher__terminal_code=terminal)
    for p in qs:
        book.rows.append(Row(date=p.date, ref=p.voucher.number, name=p.narration.replace(p.voucher.number, "").strip(),
                             debit=p.debit, credit=p.credit, company=p.company.code, voucher_id=str(p.voucher_id)))
        book.total_debit += p.debit
        book.total_credit += p.credit
    book.closing = book.opening + book.total_debit - book.total_credit
    return book


@dataclass
class Statement:
    ledger: Ledger
    company: object
    date_from: dt.date
    date_to: dt.date
    opening: Decimal
    rows: list[Row] = field(default_factory=list)
    total_debit: Decimal = ZERO
    total_credit: Decimal = ZERO
    closing: Decimal = ZERO
    meaning: str = ""  # closing balance in words for this kind of account


def balance_meaning(ledger: Ledger, amount) -> str:
    """Plain words for a balance, by kind of account (+ = Dr). 'Dr — they owe us' only fits customers."""
    if not amount:
        return "nothing due"
    words = {
        "CUSTOMERS": ("Dr — they owe us", "Cr — we owe them (advance)"),
        "SUPPLIERS": ("Dr — they owe us (advance paid)", "Cr — we owe them"),
        "CASH": ("Dr — cash in hand", "Cr — more paid than received: check entries"),
        "BANK": ("Dr — money in the bank", "Cr — overdrawn"),
        "EXPENSES": ("Dr — spent", "Cr — refund / reversal"),
        "PURCHASE": ("Dr — bought", "Cr — returns"),
        "SALES": ("Dr — returns", "Cr — sold"),
        "INCOME": ("Dr — reversal", "Cr — earned"),
        "DUTIES": ("Dr — GST credit (input more than output)", "Cr — GST to pay"),
        "CAPITAL": ("Dr — drawings", "Cr — owner's capital"),
        "ASSETS": ("Dr — asset value", "Cr — check entries"),
    }.get(ledger.klass, ("Dr — they owe us", "Cr — we owe them"))
    return words[0] if amount > 0 else words[1]


def statement(ledger: Ledger, company, date_from: dt.date, date_to: dt.date) -> Statement:
    st = Statement(ledger, company, date_from, date_to, opening=ledger_opening(ledger, [company], date_from))
    bal = st.opening
    qs = (LedgerPosting.objects.filter(ledger=ledger, company=company, date__gte=date_from, date__lte=date_to)
          .select_related("voucher").prefetch_related("voucher__lines").order_by("date", "voucher__created_at", "id"))
    for p in qs:
        bal += p.debit - p.credit
        is_bill_line = p.sno == 1 and p.voucher.party_id == ledger.id and p.voucher.vtype in ("SALE", "PURCHASE")
        qty = sum((l.qty for l in p.voucher.lines.all()), ZERO) if is_bill_line else None
        name = p.narration.replace(p.voucher.number, "").strip()
        st.rows.append(Row(date=p.date, ref=p.voucher.number, name=name, debit=p.debit, credit=p.credit,
                           qty=qty, balance=bal, voucher_id=str(p.voucher_id)))
        st.total_debit += p.debit
        st.total_credit += p.credit
    st.closing = bal
    st.meaning = balance_meaning(ledger, bal)
    return st


@dataclass
class StockRow:
    item: Item
    opening: Decimal
    inward: Decimal
    outward: Decimal
    closing: Decimal
    value_ex: Decimal
    value_inc: Decimal
    avg_cost: Decimal = ZERO
    litres: Decimal = ZERO  # closing x formula

    @property
    def value_sell(self):
        """Closing x the item's selling rate (with GST) — how the old program's item stock statements valued stock."""
        return money(self.closing * self.item.rate)


def stock_report(company, upto: dt.date | None = None) -> list[StockRow]:
    """Closing stock at weighted-average cost, valued both without and with GST (R3: "both")."""
    from posting.services import avg_cost

    moves = StockMovement.objects.filter(company=company)
    if upto:
        moves = moves.filter(date__lte=upto)
    inward = {r["item_id"]: r["q"] for r in moves.filter(qty__gt=0).values("item_id").annotate(q=Sum("qty"))}
    outward = {r["item_id"]: -r["q"] for r in moves.filter(qty__lt=0).values("item_id").annotate(q=Sum("qty"))}
    rows = []
    for item in Item.objects.filter(company=company, is_active=True).order_by("code"):
        i, o = inward.get(item.id, ZERO), outward.get(item.id, ZERO)
        closing = item.opening_stock + i - o
        cost = avg_cost(item, upto=upto)
        ex = money(closing * cost)
        rows.append(StockRow(item, item.opening_stock, i, o, closing, ex, money(ex * (1 + item.gst_pct / HUNDRED)),
                             cost, item.litres(closing)))
    return rows


def grr_summary(rows: list[StockRow]) -> list[dict]:
    """Closing stock grouped by GRR name (falls back to the item name): units, litres and value."""
    groups: dict[str, dict] = {}
    for r in rows:
        key = r.item.grr_name or r.item.name
        g = groups.setdefault(key, {"grr": key, "items": 0, "qty": ZERO, "litres": ZERO, "value_ex": ZERO})
        g["items"] += 1
        g["qty"] += r.closing
        g["litres"] += r.litres
        g["value_ex"] += r.value_ex
    return sorted(groups.values(), key=lambda g: g["grr"].lower())
