"""Business reports for one company: outstanding bills with ageing, sales / purchase analysis, cash & bank
book over a date range, stock for a period (with item bin card), rate-wise tax report and month-wise GST.

Bill figures come from the stored bill lines (cancelled bills left out); money and stock movements come from
the posting tables, so the numbers agree with the account statements, Day Book and stock report.
"""
from __future__ import annotations

import datetime as dt
from collections import OrderedDict
from dataclasses import dataclass, field
from decimal import Decimal

from django.db.models import Q, Sum

from core.calc import ZERO, money
from masters.models import Item, Ledger
from posting.models import LedgerPosting, StockMovement
from vouchers.models import BillAllocation, PaymentSplit, Voucher, VoucherLine

from .services import ledger_balances, ledger_opening

AGE_BUCKETS = [(0, 30, "0–30 days"), (31, 60, "31–60 days"), (61, 90, "61–90 days"), (91, None, "Over 90 days")]


def bucket(days: int) -> int:
    for i, (lo, hi, _) in enumerate(AGE_BUCKETS):
        if days >= lo and (hi is None or days <= hi):
            return i
    return 0


# --------------------------------------------------------------------------- outstanding
@dataclass
class OpenBill:
    bill: Voucher
    credit: Decimal  # the pay-later part of the bill
    settled: Decimal
    due: Decimal
    days: int


@dataclass
class PartyDue:
    ledger: Ledger
    balance: Decimal  # ledger balance on the day, + = they owe us
    bills: list[OpenBill] = field(default_factory=list)
    ages: list[Decimal] = field(default_factory=lambda: [ZERO] * len(AGE_BUCKETS))

    @property
    def bills_due(self):
        return sum((b.due for b in self.bills), ZERO)

    @property
    def on_account(self):
        """Part of the balance not tied to a bill: opening balance, advances, receipts not set against bills."""
        return self.balance - self.bills_due


def outstanding(company, day: dt.date, kind: str = "receivable", ledger=None) -> list[PartyDue]:
    """Unpaid bills on ``day`` (bill date and settlements up to that day), oldest first, per party.
    receivable = customers' sales bills, payable = suppliers' purchases (amounts shown positive)."""
    sale = kind != "payable"
    vtype, klass = (Voucher.SALE, "CUSTOMERS") if sale else (Voucher.PURCHASE, "SUPPLIERS")
    sign = 1 if sale else -1
    bills = (Voucher.objects.filter(company=company, vtype__in=(vtype, Voucher.OPENING_OF[vtype]),
                                    status=Voucher.ACTIVE, date__lte=day,
                                    party__isnull=False, payments__mode=PaymentSplit.CREDIT)
             .distinct().select_related("party").prefetch_related("payments").order_by("date", "created_at"))
    if ledger is not None:
        bills = bills.filter(party=ledger)
    settled = dict(BillAllocation.objects.filter(bill__in=bills, line__voucher__status=Voucher.ACTIVE,
                                                 line__voucher__date__lte=day)
                   .values_list("bill_id").annotate(s=Sum("amount")))
    balances = ledger_balances(company, day)
    parties: dict = {}
    for b in bills:
        credit = sum((p.amount for p in b.payments.all() if p.mode == PaymentSplit.CREDIT), ZERO)
        got = settled.get(b.id, ZERO)
        due = credit - got
        if due <= 0:
            continue
        pd = parties.get(b.party_id)
        if pd is None:
            pd = parties[b.party_id] = PartyDue(b.party, sign * balances.get(b.party_id, ZERO))
        days = (day - b.date).days
        pd.bills.append(OpenBill(b, credit, got, due, days))
        pd.ages[bucket(days)] += due
    # parties that owe (or are owed) without any open bill: opening balances, on-account amounts
    others = Ledger.objects.filter(klass=klass).exclude(pk__in=list(parties))
    if ledger is not None:
        others = others.filter(pk=ledger.pk)
    for led in others:
        bal = sign * balances.get(led.id, ZERO)
        if bal:
            parties[led.id] = PartyDue(led, bal)
    return sorted(parties.values(), key=lambda p: p.ledger.name.lower())


# --------------------------------------------------------------------------- sales / purchase analysis
GROUPINGS = OrderedDict([
    ("item", "Item"), ("grr", "GRR name"), ("brand", "Brand"), ("klass", "Class"), ("party", "Customer / supplier"),
    ("day", "Day"), ("month", "Month"), ("rate", "GST rate"), ("hsn", "HSN"), ("counter", "Counter"),
])


def _key(line: VoucherLine, by: str):
    v, it = line.voucher, line.item
    if by == "item":
        return (line.item_code, f"{line.item_code} {line.item_name}")
    if by == "grr":
        name = (it.grr_name if it else "") or line.item_name
        return (name.lower(), name)
    if by == "brand":
        name = (it.brand if it else "") or "(no brand)"
        return (name.lower(), name)
    if by == "klass":
        name = (it.klass if it else "") or "(no class)"
        return (name.lower(), name)
    if by == "party":
        name = v.party_name or ("Cash bills" if v.vtype in (Voucher.SALE, Voucher.SALE_RETURN) else "Cash purchases")
        return (name.lower(), name)
    if by == "day":
        return (v.date.isoformat(), v.date.strftime("%d-%m-%Y %a"))
    if by == "month":
        return (v.date.strftime("%Y-%m"), v.date.strftime("%b %Y"))
    if by == "rate":
        return (f"{line.gst_pct:06.2f}", f"{line.gst_pct.normalize():f}%")
    if by == "hsn":
        return (line.hsn or "", line.hsn or "(no HSN)")
    if by == "counter":
        return (v.terminal_code, "Accounts" if v.terminal_code == "M" else v.terminal_code)
    raise ValueError(by)


@dataclass
class AnalysisRow:
    key: str
    name: str
    bills: set = field(default_factory=set)
    qty: Decimal = ZERO
    litres: Decimal = ZERO
    taxable: Decimal = ZERO
    tax: Decimal = ZERO
    amount: Decimal = ZERO
    cost: Decimal = ZERO  # sales: stock value of what was sold (for margin)
    uom: str = ""

    @property
    def bill_count(self):
        return len(self.bills)

    @property
    def margin(self):
        return self.taxable - self.cost


def analysis(company, d_from: dt.date, d_to: dt.date, by: str = "item", kind: str = "sales",
             only: str = "", party=None) -> list[AnalysisRow]:
    """Sales (or purchases) between two dates, totalled by ``by``. Returns subtract (sales / purchase returns).
    only = "cash" (bills with no pay-later part) or "credit" (bills with a pay-later part)."""
    if by not in GROUPINGS:
        by = "item"
    sale = kind != "purchases"
    main, ret = (Voucher.SALE, Voucher.SALE_RETURN) if sale else (Voucher.PURCHASE, Voucher.PURCHASE_RETURN)
    vs = Voucher.objects.filter(company=company, vtype__in=(main, ret), status=Voucher.ACTIVE,
                                date__gte=d_from, date__lte=d_to)
    if party is not None:
        vs = vs.filter(party=party)
    if only in ("cash", "credit"):
        credit_ids = PaymentSplit.objects.filter(voucher__in=vs, mode=PaymentSplit.CREDIT).values("voucher_id")
        vs = vs.exclude(pk__in=credit_ids) if only == "cash" else vs.filter(pk__in=credit_ids)
    lines = VoucherLine.objects.filter(voucher__in=vs, item__isnull=False).select_related("voucher", "item")
    cost = {}
    if sale:  # cost of what was sold, from the stock movements the bills posted
        for m in StockMovement.objects.filter(voucher__in=vs).values("voucher_id", "item_id", "value"):
            k = (m["voucher_id"], m["item_id"])
            cost[k] = cost.get(k, ZERO) - m["value"]
        qty_in_voucher = {}
        for l in lines:
            k = (l.voucher_id, l.item_id)
            qty_in_voucher[k] = qty_in_voucher.get(k, ZERO) + l.qty
    rows: dict[str, AnalysisRow] = {}
    for l in lines:
        sign = -1 if l.voucher.vtype == ret else 1
        key, name = _key(l, by)
        r = rows.get(key)
        if r is None:
            r = rows[key] = AnalysisRow(key, name, uom=l.uom)
        elif r.uom != l.uom:
            r.uom = ""
        r.bills.add(l.voucher_id)
        r.qty += sign * l.qty
        r.litres += sign * l.item.litres(l.qty)
        r.taxable += sign * l.taxable
        r.tax += sign * (l.cgst + l.sgst + l.igst)
        r.amount += sign * l.amount
        if sale:
            k = (l.voucher_id, l.item_id)
            total_q = qty_in_voucher.get(k) or Decimal("1")
            r.cost += money(cost.get(k, ZERO) * l.qty / total_q)  # cost value already carries its own sign
    return sorted(rows.values(), key=lambda r: r.key)


def payment_by_day(company, d_from, d_to, kind="sales") -> list[dict]:
    """Day-wise cash / bank / credit split of sales (or purchases), with returns subtracted."""
    main, ret = (Voucher.SALE, Voucher.SALE_RETURN) if kind != "purchases" else (Voucher.PURCHASE,
                                                                                Voucher.PURCHASE_RETURN)
    out: dict = {}
    qs = (PaymentSplit.objects.filter(voucher__company=company, voucher__vtype__in=(main, ret),
                                      voucher__status=Voucher.ACTIVE,
                                      voucher__date__gte=d_from, voucher__date__lte=d_to)
          .values("voucher__date", "voucher__vtype", "mode").annotate(s=Sum("amount")))
    for r in qs:
        day = out.setdefault(r["voucher__date"], {"date": r["voucher__date"], "CASH": ZERO, "BANK": ZERO,
                                                  "CREDIT": ZERO, "bills": 0})
        day[r["mode"]] += (-1 if r["voucher__vtype"] == ret else 1) * r["s"]
    for r in Voucher.objects.filter(company=company, vtype=main, status=Voucher.ACTIVE, date__gte=d_from,
                                    date__lte=d_to).values_list("date", flat=True):
        if r in out:
            out[r]["bills"] += 1
    rows = sorted(out.values(), key=lambda x: x["date"])
    for x in rows:
        x["total"] = x["CASH"] + x["BANK"] + x["CREDIT"]
    return rows


def _sum_posts(qs) -> Decimal:
    r = qs.aggregate(dr=Sum("debit"), cr=Sum("credit"))
    return (r["dr"] or ZERO) - (r["cr"] or ZERO)


# --------------------------------------------------------------------------- cash / bank book
@dataclass
class BookDay:
    date: dt.date
    opening: Decimal
    receipts: Decimal = ZERO
    payments: Decimal = ZERO
    closing: Decimal = ZERO
    rows: list = field(default_factory=list)


def cash_book(company, ledger: Ledger, d_from: dt.date, d_to: dt.date, terminal: str = "") -> list[BookDay]:
    """Cash in hand or a bank, day by day: opening, money in, money out, closing (days with entries only).
    ``terminal``: only what one counter took in / paid out (its own cash book; opening = 0 for a counter)."""
    qs = (LedgerPosting.objects.filter(company=company, ledger=ledger, date__gte=d_from, date__lte=d_to)
          .select_related("voucher").order_by("date", "voucher__created_at", "id"))
    if terminal:
        qs = qs.filter(voucher__terminal_code=terminal)
        bal = _sum_posts(LedgerPosting.objects.filter(company=company, ledger=ledger, date__lt=d_from,
                                                      voucher__terminal_code=terminal))
    else:
        bal = ledger_opening(ledger, [company], d_from)
    days: list[BookDay] = []
    cur = None
    for p in qs:
        if cur is None or cur.date != p.date:
            cur = BookDay(p.date, bal)
            days.append(cur)
        cur.receipts += p.debit
        cur.payments += p.credit
        bal += p.debit - p.credit
        cur.closing = bal
        cur.rows.append({"ref": p.voucher.number, "voucher_id": str(p.voucher_id),
                         "name": p.narration.replace(p.voucher.number, "").strip(),
                         "debit": p.debit, "credit": p.credit, "balance": bal})
    return days


# --------------------------------------------------------------------------- stock for a period
@dataclass
class StockPeriodRow:
    key: str
    name: str
    uom: str = ""
    items: int = 0
    open_qty: Decimal = ZERO
    open_value: Decimal = ZERO
    in_qty: Decimal = ZERO
    in_value: Decimal = ZERO
    out_qty: Decimal = ZERO
    out_value: Decimal = ZERO
    close_qty: Decimal = ZERO
    close_value: Decimal = ZERO
    litres: Decimal = ZERO
    item: Item | None = None


def stock_period(company, d_from: dt.date, d_to: dt.date, by: str = "item") -> list[StockPeriodRow]:
    """Opening, in, out and closing — quantity and value at cost — for a period, per item or grouped by
    GRR name / brand / class."""
    from posting.services import avg_cost

    before = d_from - dt.timedelta(days=1)
    q_before = {r["item_id"]: r["q"] for r in StockMovement.objects.filter(company=company, date__lte=before)
                .values("item_id").annotate(q=Sum("qty"))}
    period = StockMovement.objects.filter(company=company, date__gte=d_from, date__lte=d_to)
    ins = {r["item_id"]: (r["q"], r["v"]) for r in period.filter(qty__gt=0).values("item_id")
           .annotate(q=Sum("qty"), v=Sum("value"))}
    outs = {r["item_id"]: (-r["q"], -r["v"]) for r in period.filter(qty__lt=0).values("item_id")
            .annotate(q=Sum("qty"), v=Sum("value"))}
    rows: dict[str, StockPeriodRow] = {}
    for it in Item.objects.filter(company=company).order_by("code"):
        oq = it.opening_stock + q_before.get(it.id, ZERO)
        iq, iv = ins.get(it.id, (ZERO, ZERO))
        xq, xv = outs.get(it.id, (ZERO, ZERO))
        if not it.is_active and not (oq or iq or xq):
            continue
        ov = money(oq * avg_cost(it, upto=before)) if oq else ZERO
        cq = oq + iq - xq
        cv = money(cq * avg_cost(it, upto=d_to)) if cq else ZERO
        if by == "item":
            key, name = it.code, f"{it.code} {it.name}"
        elif by == "grr":
            name = it.grr_name or it.name
            key = name.lower()
        elif by == "brand":
            name = it.brand or "(no brand)"
            key = name.lower()
        else:
            name = it.klass or "(no class)"
            key = name.lower()
        r = rows.get(key)
        if r is None:
            r = rows[key] = StockPeriodRow(key, name, uom=it.uom, item=it if by == "item" else None)
        elif r.uom != it.uom:
            r.uom = ""
        r.items += 1
        r.open_qty += oq
        r.open_value += ov
        r.in_qty += iq
        r.in_value += iv
        r.out_qty += xq
        r.out_value += xv
        r.close_qty += cq
        r.close_value += cv
        r.litres += it.litres(cq)
    return sorted(rows.values(), key=lambda r: r.key)


def bin_card(company, item: Item, d_from: dt.date, d_to: dt.date) -> dict:
    """Every stock movement of one item in a period with the running balance (opening from earlier moves)."""
    before = StockMovement.objects.filter(company=company, item=item, date__lt=d_from).aggregate(q=Sum("qty"))["q"]
    bal = item.opening_stock + (before or ZERO)
    opening = bal
    rows = []
    for m in (StockMovement.objects.filter(company=company, item=item, date__gte=d_from, date__lte=d_to)
              .select_related("voucher").order_by("date", "voucher__created_at", "id")):
        bal += m.qty
        v = m.voucher
        rows.append({"date": m.date, "ref": v.number, "voucher_id": str(v.id), "type": v.get_vtype_display(),
                     "party": v.party_name or v.narration, "in": m.qty if m.qty > 0 else ZERO,
                     "out": -m.qty if m.qty < 0 else ZERO, "value": m.value, "balance": bal})
    return {"item": item, "opening": opening, "rows": rows, "closing": bal,
            "in": sum((r["in"] for r in rows), ZERO), "out": sum((r["out"] for r in rows), ZERO)}


# --------------------------------------------------------------------------- tax report
def tax_by_rate(company, d_from, d_to) -> dict:
    """Taxable value and tax per GST rate for sales and purchases (returns subtracted), split into
    registered (party with GSTIN) and unregistered."""
    out = {}
    for kind, main, ret in (("sales", Voucher.SALE, Voucher.SALE_RETURN),
                            ("purchases", Voucher.PURCHASE, Voucher.PURCHASE_RETURN)):
        rows: dict = {}
        qs = (VoucherLine.objects.filter(voucher__company=company, voucher__vtype__in=(main, ret),
                                         voucher__status=Voucher.ACTIVE, voucher__date__gte=d_from,
                                         voucher__date__lte=d_to)
              .values("gst_pct", "voucher__vtype", "voucher__party_gstin")
              .annotate(t=Sum("taxable"), c=Sum("cgst"), s=Sum("sgst"), i=Sum("igst")))
        for r in qs:
            sign = -1 if r["voucher__vtype"] == ret else 1
            reg = "Registered" if r["voucher__party_gstin"] else "Unregistered"
            for k in ((r["gst_pct"], reg), (r["gst_pct"], "Total")):
                x = rows.setdefault(k, {"rate": r["gst_pct"], "type": k[1], "taxable": ZERO, "cgst": ZERO,
                                        "sgst": ZERO, "igst": ZERO})
                x["taxable"] += sign * r["t"]
                x["cgst"] += sign * r["c"]
                x["sgst"] += sign * r["s"]
                x["igst"] += sign * r["i"]
        order = {"Registered": 0, "Unregistered": 1, "Total": 2}
        out[kind] = sorted(rows.values(), key=lambda x: (x["rate"], order[x["type"]]))
        for x in out[kind]:
            x["tax"] = x["cgst"] + x["sgst"] + x["igst"]
    return out


def gst_by_month(company, fy_start: dt.date) -> list[dict]:
    """Output GST (sales), input GST (purchases) and the difference, month by month for one financial year."""
    rows = []
    for m in range(12):
        y, mo = fy_start.year + (fy_start.month - 1 + m) // 12, (fy_start.month - 1 + m) % 12 + 1
        start = dt.date(y, mo, 1)
        end = (start.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
        r = {"month": start, "sales": ZERO, "out_tax": ZERO, "purchases": ZERO, "in_tax": ZERO}
        qs = (VoucherLine.objects.filter(voucher__company=company, voucher__status=Voucher.ACTIVE,
                                         voucher__date__gte=start, voucher__date__lte=end,
                                         voucher__vtype__in=Voucher.ITEM_TRADE)
              .values("voucher__vtype").annotate(t=Sum("taxable"), c=Sum("cgst"), s=Sum("sgst"), i=Sum("igst")))
        for x in qs:
            vt, tax = x["voucher__vtype"], x["c"] + x["s"] + x["i"]
            if vt == Voucher.SALE:
                r["sales"] += x["t"]
                r["out_tax"] += tax
            elif vt == Voucher.SALE_RETURN:
                r["sales"] -= x["t"]
                r["out_tax"] -= tax
            elif vt == Voucher.PURCHASE:
                r["purchases"] += x["t"]
                r["in_tax"] += tax
            elif vt == Voucher.PURCHASE_RETURN:
                r["purchases"] -= x["t"]
                r["in_tax"] -= tax
        r["payable"] = r["out_tax"] - r["in_tax"]
        rows.append(r)
    return rows


def voucher_search(company, d_from, d_to, text="", amount_min=None, amount_max=None, vtype=""):
    """Find vouchers by date range, party / narration / number text and amount range (Day Book search)."""
    qs = Voucher.objects.filter(company=company, date__gte=d_from, date__lte=d_to)
    if vtype:
        qs = qs.filter(vtype=vtype)
    if text:
        qs = qs.filter(Q(party_name__icontains=text) | Q(narration__icontains=text) | Q(number__icontains=text)
                       | Q(lines__line_narration__icontains=text) | Q(lines__item_name__icontains=text)
                       | Q(supplier_invoice_no__icontains=text)).distinct()
    if amount_min is not None:
        qs = qs.filter(total__gte=amount_min)
    if amount_max is not None:
        qs = qs.filter(total__lte=amount_max)
    return qs.order_by("-date", "-created_at")


# --------------------------------------------------------------------------- interest (old software's method)
def interest_statement(company, ledger, d_from, d_to, rate) -> dict:
    """Interest on the running balance, like the old software's Interest Statement: every balance earns
    rate % a year (365 days) for the days until the next entry, the last one until ``d_to``. + = on a Dr balance
    (they owe us), − = on a Cr balance. The opening balance is the balance on ``d_from`` (the old program took the
    year's opening and skipped entries before ``d_from``; here they are carried forward)."""
    rate = Decimal(rate or 0)
    bal = ledger_opening(ledger, [company], d_from)
    rows = [{"date": d_from, "ref": "", "name": "Opening balance", "debit": ZERO, "credit": ZERO, "balance": bal}]
    for p in (LedgerPosting.objects.filter(company=company, ledger=ledger, date__gte=d_from, date__lte=d_to)
              .select_related("voucher").order_by("date", "voucher__created_at", "id")):
        bal += p.debit - p.credit
        rows.append({"date": p.date, "ref": p.voucher.number, "voucher_id": str(p.voucher_id),
                     "name": p.narration.replace(p.voucher.number, "").strip(), "debit": p.debit, "credit": p.credit,
                     "balance": bal})
    total = ZERO
    for i, r in enumerate(rows):
        nxt = rows[i + 1]["date"] if i + 1 < len(rows) else d_to
        r["days"] = (nxt - r["date"]).days
        r["interest"] = money(r["balance"] * r["days"] * rate / Decimal(36500))
        total += r["interest"]
        r["total"] = total
    return {"rows": rows, "interest": total, "closing": bal}


def commission(company, d_from, d_to) -> list[dict]:
    """Agent commission like the old Commission Report: each customer's sales in BOX and NOS (tins) between two
    dates (returns subtracted) × the customer's commission per BOX / NOS, grouped by agent. Report only."""
    customers = list(Ledger.objects.filter(agent__isnull=False).select_related("agent"))
    if not customers:
        return []
    by_cust = {c.id: c for c in customers}
    qty: dict = {}
    for l in (VoucherLine.objects.filter(voucher__company=company, voucher__status=Voucher.ACTIVE,
                                         voucher__vtype__in=(Voucher.SALE, Voucher.SALE_RETURN),
                                         voucher__date__gte=d_from, voucher__date__lte=d_to,
                                         voucher__party_id__in=list(by_cust), uom__in=("BOX", "NOS"))
              .values("voucher__party_id", "voucher__vtype", "uom").annotate(q=Sum("qty"))):
        k = (l["voucher__party_id"], l["uom"])
        qty[k] = qty.get(k, ZERO) + (-1 if l["voucher__vtype"] == Voucher.SALE_RETURN else 1) * l["q"]
    agents: dict = {}
    for c in customers:
        box, nos = qty.get((c.id, "BOX"), ZERO), qty.get((c.id, "NOS"), ZERO)
        a1, a2 = money(box * c.comm_box), money(nos * c.comm_nos)
        g = agents.setdefault(c.agent_id, {"agent": c.agent, "rows": [], "total": ZERO})
        g["rows"].append({"customer": c, "box": box, "nos": nos, "comm_box": c.comm_box, "comm_nos": c.comm_nos,
                          "amt_box": a1, "amt_nos": a2, "total": a1 + a2})
        g["total"] += a1 + a2
    return sorted(agents.values(), key=lambda g: g["agent"].name.lower())


def tcs_bills(company, d_from, d_to, vtype=Voucher.SALE):
    types = (vtype, Voucher.TCS_BILL) if vtype == Voucher.SALE else (vtype,)  # a TCS-only bill is TCS on a sale
    return (Voucher.objects.filter(company=company, vtype__in=types, status=Voucher.ACTIVE, date__gte=d_from,
                                   date__lte=d_to).exclude(tcs_amount=0).order_by("date", "number"))


def qty_balances(company, day, d_from=None) -> list[dict]:
    """Ledgers that keep a quantity balance (cylinders / tins): opening qty + Day Entry qty (D = given to them,
    C = taken back) up to ``day``; with ``d_from``, the given / taken back of that period too."""
    out = []
    for led in Ledger.objects.filter(track_qty=True).order_by("name"):
        lines = VoucherLine.objects.filter(ledger=led, voucher__company=company, voucher__status=Voucher.ACTIVE,
                                           voucher__vtype=Voucher.DAY_ENTRY, voucher__date__lte=day)
        before = given = back = ZERO
        for l in lines.values("dc", "qty", "voucher__date"):
            q = l["qty"] if l["dc"] == "D" else -l["qty"]
            if d_from and l["voucher__date"] < d_from:
                before += q
            elif q > 0:
                given += q
            else:
                back -= q
        opening = led.opening_qty + before
        out.append({"ledger": led, "opening": opening, "given": given, "back": back,
                    "balance": opening + given - back})
    return out
