"""Reports the current (legacy) software had that Merdiban was missing: bill-wise register, receipts and payments
register, party x month and GST-rate x month matrices, month-wise ledger grid (Trial Balance / Sub Ledger New),
year-on-year Trial Balance, production summary.

Every figure comes from the same tables the other reports use (vouchers, ledger postings, stock movements), so
these can never disagree with the Day Book, the Trial Balance or the GST returns.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal

from django.db.models import Q, Sum
from django.db.models.functions import TruncMonth

from core.calc import ZERO
from core.fy import fy_bounds
from masters.models import Ledger
from posting.models import LedgerPosting, StockMovement
from vouchers.models import PaymentSplit, Voucher, VoucherLine

from . import books


def fy_months(fy_start: dt.date) -> list[dt.date]:
    """The first day of each of the 12 months of the financial year (April … March)."""
    return [dt.date(fy_start.year + (fy_start.month - 1 + m) // 12, (fy_start.month - 1 + m) % 12 + 1, 1)
            for m in range(12)]


def _first(d) -> dt.date:
    """TruncMonth gives a date (SQLite / Postgres) or a datetime — always compare as the first of the month."""
    return d.date() if isinstance(d, dt.datetime) else d


def _kinds(kind: str):
    return (Voucher.PURCHASE, Voucher.PURCHASE_RETURN) if kind == "purchases" else (Voucher.SALE, Voucher.SALE_RETURN)


# --------------------------------------------------------------------------- bill-wise register
@dataclass
class BillRow:
    voucher: Voucher
    kind: str            # Cash / Credit / Estimate cash / Estimate credit / Return
    taxable: Decimal
    cgst: Decimal
    sgst: Decimal
    igst: Decimal
    round_off: Decimal
    total: Decimal

    @property
    def tax(self):
        return self.cgst + self.sgst + self.igst


@dataclass
class BillRegister:
    rows: list = field(default_factory=list)
    by_kind: dict = field(default_factory=dict)   # kind -> [bills, total]

    @property
    def total(self):
        return sum((r.total for r in self.rows), ZERO)


KIND_ORDER = ["Cash", "Credit", "Estimate cash", "Estimate credit", "Return"]


def bill_register(company, d_from, d_to, kind="sales", q="", terminal="", estimates="", bill_kind="") -> BillRegister:
    """Every bill of the period, one row each, with the GST columns and the totals by kind of bill — the old
    "Sales / Purchase View". A bill with a pay-later part is a credit bill. Returns are shown negative."""
    main, ret = _kinds(kind)
    qs = Voucher.objects.filter(company=company, vtype__in=(main, ret), status=Voucher.ACTIVE,
                                date__gte=d_from, date__lte=d_to).select_related("party")
    if q:
        qs = qs.filter(Q(party_name__icontains=q) | Q(number__icontains=q) | Q(party__city__icontains=q)
                       | Q(supplier_invoice_no__icontains=q))
    if terminal:
        qs = qs.filter(terminal_code=terminal)
    if estimates == "only":
        qs = qs.filter(is_estimate=True)
    elif estimates == "no":
        qs = qs.filter(is_estimate=False)
    qs = qs.order_by("date", "created_at")
    credit_ids = set(PaymentSplit.objects.filter(voucher__in=qs, mode=PaymentSplit.CREDIT, amount__gt=0)
                     .values_list("voucher_id", flat=True))
    reg = BillRegister(by_kind={k: [0, ZERO] for k in KIND_ORDER})
    for v in qs:
        sign = -1 if v.vtype == ret else 1
        if v.vtype == ret:
            label = "Return"
        else:
            label = ("Estimate " if v.is_estimate else "") + ("credit" if v.id in credit_ids else "cash")
            label = label[0].upper() + label[1:]
        if bill_kind and label != bill_kind:
            continue
        reg.rows.append(BillRow(v, label, sign * v.taxable, sign * v.cgst, sign * v.sgst, sign * v.igst,
                                sign * v.round_off, sign * v.total))
        reg.by_kind[label][0] += 1
        reg.by_kind[label][1] += sign * v.total
    return reg


# --------------------------------------------------------------------------- receipts and payments
@dataclass
class DayLine:
    voucher: Voucher
    ledger: Ledger
    direction: str       # C = money received, D = money paid
    mode: str            # Cash or the bank's name
    amount: Decimal
    narration: str


def day_entry_lines(company, d_from, d_to, direction="", ledger=None) -> list[DayLine]:
    """Receipts (the party is credited, cash / bank debited) and payments (the opposite) from Day Entry."""
    qs = (VoucherLine.objects.filter(voucher__company=company, voucher__vtype=Voucher.DAY_ENTRY,
                                     voucher__status=Voucher.ACTIVE, voucher__date__gte=d_from,
                                     voucher__date__lte=d_to, ledger__isnull=False)
          .select_related("voucher", "ledger", "voucher__cash_bank_ledger").order_by("voucher__date", "voucher__created_at", "id"))
    if direction in ("C", "D"):
        qs = qs.filter(dc=direction)
    if ledger is not None:
        qs = qs.filter(ledger=ledger)
    out = []
    for l in qs:
        v = l.voucher
        mode = "Cash" if v.entry_code != "CJO" else (v.cash_bank_ledger.name if v.cash_bank_ledger_id else "Bank")
        out.append(DayLine(v, l.ledger, l.dc, mode, l.amount, l.line_narration or v.narration))
    return out


# --------------------------------------------------------------------------- matrices by month
def party_month_matrix(company, fy_start: dt.date, kind="sales"):
    """Total bill value per party for each month of the year (the old "Purchase Analysis Report").
    Returns (months, rows) with rows = [(name, [12 amounts], total)], biggest first. Returns are subtracted."""
    main, ret = _kinds(kind)
    months = fy_months(fy_start)
    fy_end = fy_bounds(fy_start)[1]
    qs = (Voucher.objects.filter(company=company, vtype__in=(main, ret), status=Voucher.ACTIVE,
                                 date__gte=fy_start, date__lte=fy_end)
          .annotate(m=TruncMonth("date")).values("party_id", "party_name", "vtype", "m").annotate(s=Sum("total")))
    idx = {m: i for i, m in enumerate(months)}
    acc: dict = {}
    for r in qs:
        name = r["party_name"] or ("Cash bills" if kind == "sales" else "Cash purchases")
        key = r["party_id"] or name
        row = acc.setdefault(key, [name, [ZERO] * 12])
        row[1][idx[_first(r["m"])]] += (-1 if r["vtype"] == ret else 1) * r["s"]
    rows = [(n, vals, sum(vals, ZERO)) for n, vals in acc.values()]
    rows.sort(key=lambda x: -x[2])
    return months, rows


def rate_month_matrix(company, fy_start: dt.date, kind="sales"):
    """Taxable value and tax per GST rate for each month (the old "GSale Compare").
    Returns (rates, months, cells) with cells[(month, rate)] = {taxable, cgst, sgst, igst}."""
    main, ret = _kinds(kind)
    fy_end = fy_bounds(fy_start)[1]
    qs = (VoucherLine.objects.filter(voucher__company=company, voucher__vtype__in=(main, ret),
                                     voucher__status=Voucher.ACTIVE, voucher__date__gte=fy_start,
                                     voucher__date__lte=fy_end)
          .annotate(m=TruncMonth("voucher__date")).values("m", "gst_pct", "voucher__vtype")
          .annotate(t=Sum("taxable"), c=Sum("cgst"), s=Sum("sgst"), i=Sum("igst")))
    cells: dict = {}
    rates = set()
    for r in qs:
        sign = -1 if r["voucher__vtype"] == ret else 1
        k = (_first(r["m"]), r["gst_pct"].normalize())
        x = cells.setdefault(k, {"taxable": ZERO, "cgst": ZERO, "sgst": ZERO, "igst": ZERO})
        x["taxable"] += sign * r["t"]
        x["cgst"] += sign * r["c"]
        x["sgst"] += sign * r["s"]
        x["igst"] += sign * r["i"]
        rates.add(k[1])
    return sorted(rates), fy_months(fy_start), cells


# --------------------------------------------------------------------------- month-wise ledger grid
@dataclass
class MonthRow:
    ledger: Ledger | None
    name: str
    klass: str
    group: str
    opening: Decimal
    debit: list
    credit: list
    closing: Decimal
    note: str = ""

    def net(self, i):
        return self.debit[i] - self.credit[i]


def monthly_ledger_summary(company, fy_start: dt.date, klass="", group="", ledger_ids=None, include_zero=False):
    """Opening, Dr and Cr of every month (April … March) and closing, per ledger — the old Trial Balance grid and
    "SubLedger New". Opening and closing come from the Trial Balance, so the two always agree."""
    fy_end = fy_bounds(fy_start)[1]
    tb = books.trial_balance(company, fy_start, fy_end, include_zero=include_zero)
    months = fy_months(fy_start)
    idx = {m: i for i, m in enumerate(months)}
    dr: dict = {}
    cr: dict = {}
    qs = (LedgerPosting.objects.filter(company=company, date__gte=fy_start, date__lte=fy_end)
          .annotate(m=TruncMonth("date")).values("ledger_id", "m").annotate(d=Sum("debit"), c=Sum("credit")))
    for r in qs:
        i = idx[_first(r["m"])]
        dr.setdefault(r["ledger_id"], [ZERO] * 12)[i] += r["d"] or ZERO
        cr.setdefault(r["ledger_id"], [ZERO] * 12)[i] += r["c"] or ZERO
    rows = []
    for r in tb.all_rows:
        lid = r.ledger.id if r.ledger else None
        if lid is None:
            if not (klass or group or ledger_ids):
                rows.append(MonthRow(None, r.name, r.klass, "", r.opening, [ZERO] * 12, [ZERO] * 12, r.closing, r.note))
            continue
        if klass and r.klass != klass:
            continue
        if group and (r.group or "") != group:
            continue
        if ledger_ids and lid not in ledger_ids:
            continue
        rows.append(MonthRow(r.ledger, r.name, r.klass, r.group, r.opening, dr.get(lid, [ZERO] * 12),
                             cr.get(lid, [ZERO] * 12), r.closing))
    return months, rows


# --------------------------------------------------------------------------- Trial Balance, this year vs last
@dataclass
class CompareRow:
    ledger: Ledger
    this_year: Decimal
    last_year: Decimal

    @property
    def change(self):
        return self.this_year - self.last_year


def tb_compare(company, fy_start: dt.date, include_zero=False) -> list[CompareRow]:
    """Closing balance of every ledger at the end of this year and of the year before (+ = Dr)."""
    this = books.trial_balance(company, fy_start, fy_bounds(fy_start)[1], include_zero=include_zero)
    prev_start = fy_bounds(fy_start - dt.timedelta(days=1))[0]
    last = books.trial_balance(company, prev_start, fy_start - dt.timedelta(days=1), include_zero=include_zero)
    cur = {r.ledger.id: r for r in this.rows}
    old = {r.ledger.id: r for r in last.rows}
    out = []
    for lid in set(cur) | set(old):
        led = (cur.get(lid) or old[lid]).ledger
        out.append(CompareRow(led, cur[lid].closing if lid in cur else ZERO, old[lid].closing if lid in old else ZERO))
    out.sort(key=lambda r: (r.ledger.klass, r.ledger.name.lower()))
    return out


# --------------------------------------------------------------------------- production
@dataclass
class ProductionRow:
    item: object
    produced: Decimal = ZERO
    consumed: Decimal = ZERO
    produced_value: Decimal = ZERO
    consumed_value: Decimal = ZERO
    entries: set = field(default_factory=set)


def production_summary(company, d_from, d_to) -> list[ProductionRow]:
    """What production entries made and what they used up, per item, with litres and stock value."""
    moves = (StockMovement.objects.filter(company=company, voucher__vtype=Voucher.CONVERSION,
                                          voucher__status=Voucher.ACTIVE, date__gte=d_from, date__lte=d_to)
             .select_related("item"))
    rows: dict = {}
    for m in moves:
        r = rows.setdefault(m.item_id, ProductionRow(m.item))
        r.entries.add(m.voucher_id)
        if m.qty > 0:
            r.produced += m.qty
            r.produced_value += m.value
        else:
            r.consumed += -m.qty
            r.consumed_value += -m.value
    return sorted(rows.values(), key=lambda r: r.item.code)
