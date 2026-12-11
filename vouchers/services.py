"""Create / edit / cancel vouchers.

Trade vouchers (SALE, PURCHASE) are made on counters (offline) or on the Master.
DAY_ENTRY, CONVERSION and ADJUST are made in Accounts on the Master.

Trade input (``data``) — what the billing screen posts:
{
  "date": "2026-11-15",
  "party_id": "<uuid>" | null,          # null = cash bill / cash purchase
  "include_tax": true, "round_off": true, "narration": "",
  "supplier_invoice_no": "", "supplier_invoice_date": "",          # purchase only
  "discount": "0", "other_charges": "0",  # bill discount / freight etc., after tax
  "vehicle_no": "", "eway_bill_no": "",
  "against_id": "<uuid>" | null,  # returns: the original bill (optional)
  "lines": [{"item_id": "<uuid>", "qty": "2", "rate": "105" | null, "rate1": null, "stock_override": false}],
  "payments": [{"mode": "CASH"|"BANK"|"CREDIT", "amount": "100.00", "ledger_id": null, "reference": ""}]
}
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from core.calc import (
    ZERO, LineInput, calc_bill, d, is_inter_state, money, rate1_from_rate, rate4, rate_from_rate1, state_from_gstin,
)
from core.fy import voucher_number
from masters.models import Company, FinancialYear, Item, Ledger, price_for

from .models import BillAllocation, PaymentSplit, Series, Voucher, VoucherLine, VoucherRevision

IN, OUT = VoucherLine.IN, VoucherLine.OUT


class BillError(Exception):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message = message
        self.field = field


@dataclass
class Computed:
    party: Ledger | None
    inter_state: bool
    lines: list[dict]
    totals: dict
    against: Voucher | None = None


def _get(model, pk, **filters):
    """Lookup by a user-supplied id; blank or malformed ids just mean "not found"."""
    if not pk:
        return None
    try:
        return model.objects.filter(pk=pk, **filters).first()
    except (ValidationError, ValueError):
        return None


def party_state(party: Ledger | None) -> str:
    if party is None:
        return ""
    return party.state_code or state_from_gstin(party.gstin)


def purchase_price(item: Item):
    rate1 = item.cost_rate or item.rate1
    return rate_from_rate1(rate1, item.gst_pct), rate4(rate1), "COST"


RULES = ("STD", "GRP", "GRP%", "CUST", "CUST%", "CUSTU", "COST", "MAN")


def _rate(value, i) -> Decimal:
    try:
        r = rate4(value)
    except ArithmeticError:
        raise BillError(f"Line {i}: rate is not a number", "lines")
    if not r.is_finite() or r < 0:
        raise BillError(f"Line {i}: rate can't be negative", "lines")
    return r


def _money_in(value, what) -> Decimal:
    try:
        m = money(value)
    except ArithmeticError:
        raise BillError(f"{what} is not a number", "payments")
    if not m.is_finite():
        raise BillError(f"{what} is not a number", "payments")
    return m


def _qty(value, i, allow_zero=False, decimals=3) -> Decimal:
    try:
        q = d(value)
    except ArithmeticError:
        raise BillError(f"Line {i}: quantity is not a number", "lines")
    if not q.is_finite():
        raise BillError(f"Line {i}: quantity is not a number", "lines")
    q = q.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)  # what the database keeps: price the same qty the Master will check
    if q < 0 or (q == 0 and not allow_zero):
        raise BillError(f"Line {i}: quantity must be more than 0", "lines")
    if q > Decimal("99999999"):
        raise BillError(f"Line {i}: quantity is too large", "lines")
    if decimals < 3 and q != q.quantize(Decimal(1).scaleb(-decimals)):
        raise BillError(f"Line {i}: this item is sold in whole units" if decimals == 0 else
                        f"Line {i}: only {decimals} decimal place(s) allowed for this item "
                        f"(change Decimals on the item to allow more)", "lines")
    return q


# --------------------------------------------------------------------------- trade (sale / purchase)
def compute(company: Company, data: dict, vtype: str = Voucher.SALE, keep=()) -> Computed:
    """Price + tax every line and total the voucher. No DB writes — used for live preview and save.
    ``keep``: ids of items / party already on the bill being edited (allowed even if now inactive)."""
    keep_items = {str(k) for k in keep}
    party = None
    if data.get("party_id"):
        party = _get(Ledger, data["party_id"])
        if party is None:
            raise BillError("Customer / supplier not found", "party")
        if not party.is_active and str(party.id) not in keep_items:
            raise BillError(f"{party.name} is marked inactive — choose another customer / supplier", "party")
    inter = is_inter_state(company.state_code, party_state(party))
    include_tax = bool(data.get("include_tax", True))
    direction = IN if vtype in Voucher.STOCK_IN else OUT

    lines, inputs = [], []
    for i, raw in enumerate(data.get("lines") or [], start=1):
        item = _get(Item, raw.get("item_id"), company=company)
        if item is None:
            raise BillError(f"Line {i}: item not found in {company.code}", "lines")
        if not item.is_active and str(item.id) not in keep_items:
            raise BillError(f"Line {i}: {item.name} is no longer sold (inactive item)", "lines")
        qty = _qty(raw.get("qty"), i, decimals=item.decimals)
        kept_rule = raw.get("rule") if raw.get("frozen") and raw.get("rule") in RULES else "MAN"
        if raw.get("rate1") not in (None, ""):  # typed without tax (or kept from the bill being edited)
            rate1, rule = _rate(raw["rate1"], i), kept_rule
            rate = rate_from_rate1(rate1, item.gst_pct)
        elif raw.get("rate") not in (None, ""):  # typed with tax
            rate, rule = _rate(raw["rate"], i), kept_rule
            rate1 = rate1_from_rate(rate, item.gst_pct)
        elif vtype in Voucher.SUPPLIER_SIDE:
            rate, rate1, rule = purchase_price(item)
        else:
            p = price_for(item, party)
            rate, rate1, rule = p.rate, p.rate1, p.rule
        inputs.append(LineInput(qty=qty, rate=rate, rate1=rate1, gst_pct=item.gst_pct))
        lines.append({
            "sno": i, "item": item, "qty": qty, "rate": rate, "rate1": rate1, "rule": rule, "direction": direction,
            "stock_seen": raw.get("stock_seen"), "stock_override": bool(raw.get("stock_override")),
        })

    discount = _extra(data.get("discount"), "Discount")
    other = _extra(data.get("other_charges"), "Other charges")
    gross = calc_bill(inputs, include_tax, inter, False).gross
    tcs = tcs_for(company, vtype, party, gross - discount + other, data)
    bill = calc_bill(inputs, include_tax, inter, bool(data.get("round_off", True)), discount, other, tcs)
    if discount > bill.gross + other:
        raise BillError(f"Discount ₹{discount} is more than the bill ₹{bill.gross + other}", "discount")
    for line, res in zip(lines, bill.lines):
        line.update(taxable=res.taxable, cgst=res.cgst, sgst=res.sgst, igst=res.igst, amount=res.amount,
                    cost_value=res.taxable if vtype == Voucher.PURCHASE else ZERO)
    return Computed(party=party, inter_state=inter, lines=lines, totals=bill.as_dict())


def turnover_before(company, party, day, exclude_id=None) -> Decimal:
    """Sales to this customer in the bill's financial year up to the bill date (this bill left out)."""
    from django.db.models import Sum

    from core.fy import fy_bounds

    qs = Voucher.objects.filter(company=company, party=party, vtype=Voucher.SALE, status=Voucher.ACTIVE,
                                date__gte=fy_bounds(day)[0], date__lte=day)
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    return qs.aggregate(s=Sum("total"))["s"] or ZERO


def tcs_for(company, vtype, party, base, data) -> Decimal:
    """TCS like the old software: sales only, a customer (not a cash bill); always for a customer marked TCS = Yes,
    never for No, otherwise once the customer's sales this year passed the company's turnover limit — then on the
    whole bill. Base = bill value with GST, after discount and other charges; 2 decimals.
    Purchases: the TCS the supplier charged, as typed."""
    if vtype == Voucher.PURCHASE:
        return _extra(data.get("tcs_amount"), "TCS")
    if vtype != Voucher.SALE or party is None or not company.tcs_enabled or party.tcs == "NO":
        return ZERO
    if party.tcs != "YES":
        try:
            day = dt.date.fromisoformat(data.get("date")) if data.get("date") else timezone.localdate()
        except ValueError:
            day = timezone.localdate()
        if turnover_before(company, party, day, data.get("edit_id")) <= company.tcs_turnover:
            return ZERO
    return money(base * company.tcs_pct / 100)


def _extra(value, what) -> Decimal:
    """Bill discount / other charges: blank = 0, never negative."""
    if value in (None, ""):
        return ZERO
    m = _money_in(value, what)
    if m < 0:
        raise BillError(f"{what} can't be negative", "discount")
    if m > Decimal("99999999"):
        raise BillError(f"{what} is too large", "discount")
    return m


def check_return_against(company: Company, vtype: str, data: dict, lines: list[dict], party, editing=None):
    """A return may name its original bill: same company, same customer / supplier, still active, and no item
    returned more than was on the bill (less what earlier returns already took back)."""
    bill_id = data.get("against_id")
    if vtype not in Voucher.RETURNS or not bill_id:
        return None
    bill = _get(Voucher, bill_id, company=company, vtype=Voucher.RETURN_OF[vtype])
    if bill is None:
        raise BillError("Original bill not found", "against")
    if bill.is_cancelled:
        raise BillError(f"{bill.number} is cancelled — nothing to return against it", "against")
    if (bill.party_id or None) != (party.id if party else None):
        raise BillError(f"{bill.number} belongs to {bill.party_name or 'a cash bill'} — choose the same "
                        f"{'supplier' if vtype == Voucher.PURCHASE_RETURN else 'customer'}", "party")
    sold: dict = {}
    for l in bill.lines.all():
        sold[l.item_id] = sold.get(l.item_id, ZERO) + l.qty
    earlier = VoucherLine.objects.filter(voucher__against=bill, voucher__status=Voucher.ACTIVE)
    if editing is not None:
        earlier = earlier.exclude(voucher=editing)
    for l in earlier:
        sold[l.item_id] = sold.get(l.item_id, ZERO) - l.qty
    asked: dict = {}
    for l in lines:
        asked[l["item"].id] = asked.get(l["item"].id, ZERO) + l["qty"]
    for item_id, q in asked.items():
        left = sold.get(item_id, ZERO)
        name = next(l["item"].name for l in lines if l["item"].id == item_id)
        if item_id not in sold:
            raise BillError(f"{name} is not on bill {bill.number}", "lines")
        if q > left:
            raise BillError(f"{name}: only {left.normalize():f} left to return on bill {bill.number}", "lines")
    return bill


def _check_payments(data: dict, total: Decimal, party: Ledger | None, company: Company, vtype: str) -> list[dict]:
    who = "supplier" if vtype in Voucher.SUPPLIER_SIDE else "customer"
    pays = []
    for p in data.get("payments") or []:
        amount = _money_in(p.get("amount"), "Payment amount")
        if amount == ZERO:
            continue
        if amount < 0:
            raise BillError("Payment amount can't be negative", "payments")
        mode = p.get("mode")
        if mode not in (PaymentSplit.CASH, PaymentSplit.BANK, PaymentSplit.CREDIT):
            raise BillError(f"Unknown payment mode {mode}", "payments")
        ledger = None
        if mode == PaymentSplit.BANK:
            ledger = _get(Ledger, p.get("ledger_id"), klass="BANK") or company.default_bank
            if ledger is None:
                raise BillError(f"No bank account set for company {company.code}", "payments")
        if mode == PaymentSplit.CREDIT and party is None:
            raise BillError(f"Credit (pay later) needs a {who} — select a {who} first", "party")
        pays.append({"mode": mode, "amount": amount, "ledger": ledger, "reference": (p.get("reference") or "")[:60]})
    if not pays:  # nothing entered = full cash
        pays = [{"mode": PaymentSplit.CASH, "amount": total, "ledger": None, "reference": ""}]
    paid = sum((p["amount"] for p in pays), ZERO)
    if paid != total:
        raise BillError(f"Payment ₹{paid} does not match total ₹{total} (difference ₹{total - paid})", "payments")
    return pays


# --------------------------------------------------------------------------- numbering / revisions
def series_key(vtype: str, estimate: bool = False) -> str:
    return f"{vtype}_EST" if estimate else vtype


def next_seq(company: Company, fy: FinancialYear, vtype: str, terminal_code: str, estimate: bool = False) -> int:
    restart = settings.MERDIBAN_SERIES_RESTART.get(vtype, False)
    series, created = Series.objects.select_for_update().get_or_create(
        company=company, fy_label=fy.label if restart else "ALL", vtype=series_key(vtype, estimate),
        terminal_code=terminal_code, defaults={"restart_each_fy": restart},
    )
    if created:  # continue after any bills that already exist for this series (never reuse a number)
        existing = Voucher.objects.filter(company=company, vtype=vtype, terminal_code=terminal_code,
                                          is_estimate=estimate)
        if restart:
            existing = existing.filter(fy=fy)
        series.last = existing.aggregate(m=Max("seq"))["m"] or 0
    series.last += 1
    series.save(update_fields=["last"])
    return series.last


def _new_voucher(company, vtype, day, terminal_code, username, estimate=False) -> Voucher:
    fy = FinancialYear.for_date(company, day)
    _ensure_open(fy)
    seq = next_seq(company, fy, vtype, terminal_code, estimate)
    v = Voucher(company=company, fy=fy, vtype=vtype, terminal_code=terminal_code, seq=seq, date=day,
                created_by=username, rev=1, is_estimate=estimate)
    prefix = {Voucher.SALE: "E", Voucher.PURCHASE: "PUE"}[vtype] if estimate else v.type_prefix
    v.number = voucher_number(company.code, prefix, terminal_code, fy.label, seq)
    return v


def _day(data) -> dt.date:
    try:
        return dt.date.fromisoformat(data["date"]) if data.get("date") else timezone.localdate()
    except ValueError:
        raise BillError("Invalid date", "date")


def _ensure_open(fy: FinancialYear):
    if fy.status == FinancialYear.CLOSED:
        raise BillError(f"Financial year {fy.label} is closed. Ask admin to reopen it.", "date")


def voucher_payload(v: Voucher) -> dict:
    """What goes to the Master (and into the revision history)."""
    return {
        "id": str(v.id), "company_id": str(v.company_id), "fy_id": str(v.fy_id), "fy_label": v.fy.label,
        "vtype": v.vtype, "terminal_code": v.terminal_code, "seq": v.seq, "number": v.number,
        "date": v.date.isoformat(),
        "party_id": str(v.party_id) if v.party_id else None, "party_name": v.party_name, "narration": v.narration,
        "party_gstin": v.party_gstin, "party_state": v.party_state,
        "supplier_invoice_no": v.supplier_invoice_no,
        "supplier_invoice_date": v.supplier_invoice_date.isoformat() if v.supplier_invoice_date else None,
        "entry_code": v.entry_code,
        "cash_bank_ledger_id": str(v.cash_bank_ledger_id) if v.cash_bank_ledger_id else None,
        "header": v.header,
        "include_tax": v.include_tax, "round_off_enabled": v.round_off_enabled, "inter_state": v.inter_state,
        "taxable": str(v.taxable), "cgst": str(v.cgst), "sgst": str(v.sgst), "igst": str(v.igst),
        "round_off": str(v.round_off), "total": str(v.total),
        "discount": str(v.discount), "other_charges": str(v.other_charges),
        "vehicle_no": v.vehicle_no, "eway_bill_no": v.eway_bill_no,
        "against_id": str(v.against_id) if v.against_id else None, "against_number": v.against_number,
        "tcs_amount": str(v.tcs_amount), "is_estimate": v.is_estimate, "gst_entry": v.gst_entry,
        "status": v.status, "rev": v.rev, "created_by": v.created_by,
        "lines": [
            {
                "id": str(l.id), "sno": l.sno, "direction": l.direction,
                "item_id": str(l.item_id) if l.item_id else None, "item_code": l.item_code, "item_name": l.item_name,
                "tamil_name": l.tamil_name, "uom": l.uom, "hsn": l.hsn,
                "ledger_id": str(l.ledger_id) if l.ledger_id else None, "dc": l.dc, "description": l.description,
                "line_narration": l.line_narration,
                "gst_pct": str(l.gst_pct), "qty": str(l.qty), "rate": str(l.rate), "rate1": str(l.rate1),
                "rule": l.rule, "taxable": str(l.taxable), "cgst": str(l.cgst), "sgst": str(l.sgst),
                "igst": str(l.igst), "amount": str(l.amount), "cost_value": str(l.cost_value),
                "stock_seen": None if l.stock_seen is None else str(l.stock_seen), "stock_override": l.stock_override,
                **({"allocations": [{"bill_id": str(a.bill_id), "amount": str(a.amount)} for a in l.allocations.all()]}
                   if v.vtype == Voucher.DAY_ENTRY else {}),
            }
            for l in v.lines.all()
        ],
        "payments": [
            {"id": str(p.id), "mode": p.mode, "ledger_id": str(p.ledger_id) if p.ledger_id else None,
             "amount": str(p.amount), "reference": p.reference}
            for p in v.payments.all()
        ],
    }


def _record_revision(v: Voucher, action: str, base_rev: int, terminal_code: str, username: str, reason: str = ""):
    v.refresh_from_db()
    revision = VoucherRevision.objects.create(
        voucher=v, rev=v.rev, base_rev=base_rev, action=action, terminal_code=terminal_code, username=username,
        at=timezone.now(), reason=reason, payload=voucher_payload(v),
    )
    if settings.MERDIBAN_MODE == "biller":
        # Same transaction as the voucher: it can't exist without its outbox row.
        from sync.biller import enqueue_revision

        enqueue_revision(v, revision)
    else:
        from posting.services import post_voucher

        post_voucher(v)
    return revision


def _item_line(v, l: dict) -> VoucherLine:
    item = l["item"]
    return VoucherLine(
        voucher=v, sno=l["sno"], direction=l.get("direction", OUT), item=item, item_code=item.code,
        item_name=item.name, tamil_name=item.tamil_name, uom=item.uom, hsn=item.hsn, gst_pct=item.gst_pct,
        qty=l["qty"], rate=l.get("rate", ZERO), rate1=l.get("rate1", ZERO), rule=l.get("rule", ""),
        taxable=l.get("taxable", ZERO), cgst=l.get("cgst", ZERO), sgst=l.get("sgst", ZERO), igst=l.get("igst", ZERO),
        amount=l.get("amount", ZERO), cost_value=l.get("cost_value", ZERO),
        stock_seen=None if l.get("stock_seen") in (None, "") else d(l["stock_seen"]),
        stock_override=l.get("stock_override", False),
    )


def _replace_lines(v: Voucher, lines: list[VoucherLine], pays: list[dict] | None = None):
    v.lines.all().delete()
    v.payments.all().delete()
    VoucherLine.objects.bulk_create(lines)
    if pays:
        PaymentSplit.objects.bulk_create([
            PaymentSplit(voucher=v, mode=p["mode"], amount=p["amount"], ledger=p["ledger"], reference=p["reference"])
            for p in pays
        ])


def _apply_trade_header(v: Voucher, comp: Computed, data: dict):
    t = comp.totals
    v.party = comp.party
    v.party_name = comp.party.name if comp.party else ""
    v.party_gstin = (comp.party.gstin or "") if comp.party else ""
    v.party_state = party_state(comp.party) if comp.party else ""
    v.narration = (data.get("narration") or "")[:200]
    v.include_tax = bool(data.get("include_tax", True))
    v.round_off_enabled = bool(data.get("round_off", True))
    v.inter_state = comp.inter_state
    v.vehicle_no = (data.get("vehicle_no") or "").strip().upper()[:20]
    v.eway_bill_no = (data.get("eway_bill_no") or "").strip()[:20]
    if v.vtype in Voucher.SUPPLIER_SIDE:
        v.supplier_invoice_no = (data.get("supplier_invoice_no") or "")[:40]
        sid = data.get("supplier_invoice_date")
        try:
            v.supplier_invoice_date = dt.date.fromisoformat(sid) if sid else None
        except ValueError:
            raise BillError("Supplier invoice date is not a valid date", "supplier_invoice_date")
    for k in ("taxable", "cgst", "sgst", "igst", "round_off", "total"):
        setattr(v, k, Decimal(t[k]))
    v.discount, v.other_charges = Decimal(t["discount"]), Decimal(t["other_charges"])
    v.tcs_amount = Decimal(t["tcs_amount"])
    v.against = comp.against
    v.against_number = comp.against.number if comp.against else ""


def _trade_parts(company, vtype, data, keep=(), editing=None):
    comp = compute(company, data, vtype, keep)
    if not comp.lines:
        raise BillError("Add at least one item", "lines")
    comp.against = check_return_against(company, vtype, data, comp.lines, comp.party, editing)
    pays = _check_payments(data, Decimal(comp.totals["total"]), comp.party, company, vtype)
    return comp, pays


@transaction.atomic
def create_voucher(company: Company, vtype: str, data: dict, *, terminal_code: str, username: str) -> Voucher:
    """Create a sale or purchase."""
    if vtype not in Voucher.TRADE:
        raise BillError(f"Use the {vtype} screen for this voucher type")
    comp, pays = _trade_parts(company, vtype, data)
    estimate = bool(data.get("is_estimate")) and vtype in (Voucher.SALE, Voucher.PURCHASE)
    v = _new_voucher(company, vtype, _day(data), terminal_code, username, estimate)
    _apply_trade_header(v, comp, data)
    v.save()
    _replace_lines(v, [_item_line(v, l) for l in comp.lines], pays)
    _record_revision(v, VoucherRevision.CREATE, 0, terminal_code, username)
    return v


def create_sale(company, data, *, terminal_code, username):
    return create_voucher(company, Voucher.SALE, data, terminal_code=terminal_code, username=username)


def create_purchase(company, data, *, terminal_code, username):
    return create_voucher(company, Voucher.PURCHASE, data, terminal_code=terminal_code, username=username)


@transaction.atomic
def edit_voucher(v: Voucher, data: dict, *, terminal_code: str, username: str, reason: str = "") -> Voucher:
    """Any user may edit (Q6). Number and FY stay; a new revision is recorded."""
    if v.is_cancelled:
        raise BillError("Cancelled voucher can't be edited")
    if v.gst_entry:
        raise BillError("A GST entry is edited on the GST Entry screen")
    _ensure_open(v.fy)
    base = v.rev
    if data.get("date") and _day(data) != v.date:
        raise BillError("A saved bill's date can't be changed — cancel it and make a new bill", "date")
    if v.vtype in Voucher.TRADE:
        data = {**data, "edit_id": str(v.id), "is_estimate": v.is_estimate}  # TCS turnover leaves this bill out
        keep = [l.item_id for l in v.lines.all()] + ([v.party_id] if v.party_id else [])
        comp, pays = _trade_parts(v.company, v.vtype, data, keep, editing=v)
        _apply_trade_header(v, comp, data)
        lines = [_item_line(v, l) for l in comp.lines]
    elif v.vtype == Voucher.DAY_ENTRY:
        lines, pays = _day_entry_parts(v, data), None
    else:
        raise BillError("This voucher type can't be edited; cancel it and enter again")
    v.rev = base + 1
    v.sync_status = Voucher.PENDING
    v.save()
    _replace_lines(v, lines, pays)
    if v.vtype == Voucher.DAY_ENTRY:
        _save_allocations(lines)
    _record_revision(v, VoucherRevision.EDIT, base, terminal_code, username, reason)
    return v


edit_sale = edit_voucher


@transaction.atomic
def cancel_voucher(v: Voucher, *, terminal_code: str, username: str, reason: str = "") -> Voucher:
    if v.is_cancelled:
        return v
    _ensure_open(v.fy)
    base = v.rev
    v.status = Voucher.CANCELLED
    v.rev = base + 1
    v.sync_status = Voucher.PENDING
    v.save()
    _record_revision(v, VoucherRevision.CANCEL, base, terminal_code, username, reason)
    return v


cancel_sale = cancel_voucher


def bill_to_form_data(v: Voucher) -> dict:
    """Load an existing sale / purchase back into the billing screen for editing."""
    return {
        "id": str(v.id), "vtype": v.vtype, "number": v.number, "date": v.date.isoformat(),
        "party_id": str(v.party_id) if v.party_id else None, "party_name": v.party_name,
        "include_tax": v.include_tax, "round_off": v.round_off_enabled, "narration": v.narration,
        "discount": str(v.discount), "other_charges": str(v.other_charges),
        "vehicle_no": v.vehicle_no, "eway_bill_no": v.eway_bill_no,
        "against_id": str(v.against_id) if v.against_id else None, "against_number": v.against_number,
        "tcs_amount": str(v.tcs_amount), "is_estimate": v.is_estimate,
        "supplier_invoice_no": v.supplier_invoice_no,
        "supplier_invoice_date": v.supplier_invoice_date.isoformat() if v.supplier_invoice_date else "",
        "lines": [
            {"item_id": str(l.item_id), "qty": str(l.qty),
             "rate": str(l.rate) if v.include_tax else None,
             "rate1": str(l.rate1) if not v.include_tax else None,
             "rule": l.rule, "frozen": True,  # keep the bill's own price; only a typed change re-prices
             "stock_override": l.stock_override}
            for l in v.lines.all()
        ],
        "payments": [
            {"mode": p.mode, "amount": str(p.amount), "ledger_id": str(p.ledger_id) if p.ledger_id else None,
             "reference": p.reference}
            for p in v.payments.all()
        ],
    }



# --------------------------------------------------------------------------- bill-wise settlement
def settles(ledger: Ledger, dc: str) -> str | None:
    """Which bills a day entry line can settle: money received (C) from a customer -> their sales bills,
    money paid (D) to a supplier -> their purchases. Anything else is never bill-wise."""
    if ledger.klass == "CUSTOMERS" and dc == "C":
        return Voucher.SALE
    if ledger.klass == "SUPPLIERS" and dc == "D":
        return Voucher.PURCHASE
    return None


def open_bills(company: Company, ledger: Ledger, vtype: str, exclude_voucher=None, include=()) -> list[dict]:
    """Bills of this customer / supplier with a credit (pay later) part, oldest first, with what was settled
    so far by day entries and what is still due. ``exclude_voucher``: the day entry being edited (its own
    settlements are not "earlier"). ``include``: bill ids to list even when fully settled (already on the entry)."""
    from django.db.models import Q, Sum

    include = {str(b) for b in include}
    bills = (Voucher.objects.filter(company=company, party=ledger, vtype__in=(vtype, Voucher.OPENING_OF[vtype]),
                                    status=Voucher.ACTIVE, payments__mode=PaymentSplit.CREDIT)
             .distinct().prefetch_related("lines", "payments").order_by("date", "created_at"))
    done = BillAllocation.objects.filter(bill__in=bills, line__voucher__status=Voucher.ACTIVE)
    if exclude_voucher is not None:
        done = done.exclude(line__voucher=exclude_voucher)
    settled = dict(done.values_list("bill_id").annotate(s=Sum("amount")))
    out = []
    for b in bills:
        credit = sum((p.amount for p in b.payments.all() if p.mode == PaymentSplit.CREDIT), ZERO)
        got = settled.get(b.id, ZERO)
        due = credit - got
        if due <= 0 and str(b.id) not in include:
            continue
        out.append({
            "bill": b, "id": str(b.id), "number": b.number, "date": b.date, "total": b.total, "credit": credit,
            "settled": got, "due": due,
            # what was bought (sale) / sold to us (purchase) on this bill
            "items": [{"code": l.item_code, "name": l.item_name, "qty": l.qty, "uom": l.uom, "amount": l.amount}
                      for l in b.lines.all()],
        })
    return out


def _line_allocations(v: Voucher, i: int, led: Ledger, dc: str, amount: Decimal, raw: list, claimed: dict):
    """Check "this much of the line goes to that bill". Returns [(bill, amount)]."""
    wanted = []
    for a in raw:
        amt = _money_in(a.get("amount"), f"Line {i}: amount for a bill")
        if amt == ZERO:
            continue
        if amt < 0:
            raise BillError(f"Line {i}: amount against a bill can't be negative", "lines")
        wanted.append((str(a.get("bill_id") or ""), amt))
    if not wanted:
        return []
    vtype = settles(led, dc)
    if vtype is None:
        raise BillError(f"Line {i}: only money received from a customer (C) or paid to a supplier (D) "
                        f"can be set against bills", "lines")
    editing = None if v._state.adding else v  # an edit: this entry's own old settlements don't count
    due = {b["id"]: b for b in open_bills(v.company, led, vtype, exclude_voucher=editing,
                                          include=[b for b, _ in wanted])}
    out, given = [], ZERO
    for bill_id, amt in wanted:
        b = due.get(bill_id)
        if b is None:
            raise BillError(f"Line {i}: bill not found among {led.name}'s unpaid bills", "lines")
        left = b["due"] - claimed.get(bill_id, ZERO)
        if amt > left:
            raise BillError(f"Line {i}: {b['number']} has only ₹{max(left, ZERO)} due — ₹{amt} is more than that",
                            "lines")
        claimed[bill_id] = claimed.get(bill_id, ZERO) + amt
        given += amt
        out.append((b["bill"], amt))
    if given > amount:
        raise BillError(f"Line {i}: ₹{given} set against bills is more than the line amount ₹{amount}", "lines")
    return out


def _save_allocations(lines: list[VoucherLine]):
    BillAllocation.objects.bulk_create([BillAllocation(line=l, bill=b, amount=a)
                                        for l in lines for b, a in getattr(l, "_allocs", [])])


# --------------------------------------------------------------------------- day entry
def _day_entry_parts(v: Voucher, data: dict) -> list[VoucherLine]:
    """Validate a day entry and fill the header; returns the lines.

    data = {"date", "entry_code": "CASH"|"CJO", "bank_ledger_id", "header": {name,address,city,gstin}, "narration",
            "lines": [{"ledger_id", "narration", "amount", "dc": "D"|"C", "qty",
                       "allocations": [{"bill_id", "amount"}]}]}   # optional: which bills this money settles
    (Description and narration are the same thing in this business — only narration is kept.)
    Each line posts to its ledger; the other side is Cash in hand (CASH) or the bank (CJO).
    """
    code = data.get("entry_code")
    if code not in (Voucher.CASH, Voucher.CJO):
        raise BillError("Code must be CASH or CJO", "entry_code")
    bank = None
    if code == Voucher.CJO:
        bank = _get(Ledger, data.get("bank_ledger_id"), klass="BANK") or v.company.default_bank
        if bank is None:
            raise BillError("Choose the bank account for CJO", "bank")
    lines, total = [], ZERO
    claimed: dict = {}  # bill id -> amount given to it by earlier lines of this entry
    for i, raw in enumerate(data.get("lines") or [], start=1):
        try:
            amount = money(raw.get("amount"))
        except ArithmeticError:
            raise BillError(f"Line {i}: amount is not a number", "lines")
        if amount <= 0:
            raise BillError(f"Line {i}: amount must be more than 0", "lines")
        led = _get(Ledger, raw.get("ledger_id"))
        if led is None:
            raise BillError(f"Line {i}: choose an account", "lines")
        if led.system_code == "CASH" or (bank and led.pk == bank.pk):
            raise BillError(f"Line {i}: {led.name} is the other side of this entry already", "lines")
        dc = (raw.get("dc") or "").upper()[:1]
        if dc not in ("D", "C"):
            raise BillError(f"Line {i}: D/C must be D or C", "lines")
        total += amount
        line = VoucherLine(voucher=v, sno=i, direction="", ledger=led, dc=dc, item_code=led.code,
                           item_name=led.name,
                           line_narration=(raw.get("narration") or raw.get("description")
                                           or led.default_narration or "")[:200],
                           qty=_qty(raw.get("qty"), i, allow_zero=True), amount=amount)
        line._allocs = _line_allocations(v, i, led, dc, amount, raw.get("allocations") or [], claimed)
        lines.append(line)
    if not lines:
        raise BillError("Add at least one line", "lines")
    header = data.get("header") or {}
    v.entry_code, v.cash_bank_ledger = code, bank
    v.header = {k: (header.get(k) or "")[:150] for k in ("name", "address", "city", "gstin")}
    v.party_name = v.header["name"]
    v.narration = (data.get("narration") or "")[:200]
    v.total = total
    return lines


@transaction.atomic
def create_day_entry(company: Company, data: dict, *, terminal_code: str, username: str) -> Voucher:
    v = _new_voucher(company, Voucher.DAY_ENTRY, _day(data), terminal_code, username)
    lines = _day_entry_parts(v, data)
    v.save()
    _replace_lines(v, lines)
    _save_allocations(lines)
    _record_revision(v, VoucherRevision.CREATE, 0, terminal_code, username)
    return v


# --------------------------------------------------------------------------- GST entry (an invoice without items)
GST_RATES = [Decimal("0"), Decimal("0.25"), Decimal("3"), Decimal("5"), Decimal("12"), Decimal("18"), Decimal("28")]
GST_ENTRY_BAD_LEDGERS = ("CASH", "BANK", "DUTIES")


def snap_rate(pct: Decimal) -> Decimal:
    """The nearest standard GST rate when it is within 0.1, else the rate rounded to 2 places."""
    pct = pct.quantize(Decimal("0.01"))
    for r in GST_RATES:
        if abs(pct - r) <= Decimal("0.10"):
            return r
    return pct


def _flag(value) -> bool:
    """A tick box as it arrives from a form or JSON."""
    return value not in (False, None, "", "0", 0, "false", "off", "False")


@dataclass
class GstEntryParts:
    party: Ledger | None
    account: Ledger
    inter_state: bool
    taxable: Decimal
    cgst: Decimal
    sgst: Decimal
    igst: Decimal
    pct: Decimal
    round_off: Decimal
    total: Decimal
    pays: list[dict]


def _gst_entry_parts(company: Company, side: str, data: dict) -> GstEntryParts:
    """Check one GST entry. data = {party_id, ledger_id, taxable, gst_pct?, cgst?, sgst?, igst?, round_off?, payments,
    party_name?, gstin?, inter_state?, hsn?, supplier_invoice_no?, supplier_invoice_date?, narration?}.
    ``ledger_id`` is the account the taxable value is booked to (sales / income, or purchase / expense)."""
    sale = side == Voucher.SALE
    party = _get(Ledger, data.get("party_id"))
    account = _get(Ledger, data.get("ledger_id"))
    if account is None:
        raise BillError("Choose the account the value is booked to", "ledger_id")
    if account.klass in GST_ENTRY_BAD_LEDGERS or (account.system_code and account.system_code not in ("SALES", "PURCHASE")):
        raise BillError(f"{account.name} can't be used here — choose a sales / income or purchase / expense account",
                        "ledger_id")
    if party is not None and party.id == account.id:
        raise BillError("The party and the account must be different ledgers", "ledger_id")
    try:
        taxable = _money_in(data.get("taxable"), "Taxable value")
    except BillError as e:
        raise BillError(e.message, "taxable")
    if taxable <= 0:
        raise BillError("Taxable value must be more than zero", "taxable")
    if taxable > Decimal("99999999999"):
        raise BillError("Taxable value is too large", "taxable")

    if party is not None:
        inter = is_inter_state(company.state_code, party_state(party))
    else:
        inter = _flag(data.get("inter_state"))
    typed = [data.get(k) not in (None, "") for k in ("cgst", "sgst", "igst")]
    if any(typed):
        cgst, sgst, igst = (_money_in(data.get(k) or 0, k.upper()) for k in ("cgst", "sgst", "igst"))
        if min(cgst, sgst, igst) < 0:
            raise BillError("Tax can't be negative", "cgst")
        if inter and (cgst or sgst):
            raise BillError("This is an inter-state entry — enter IGST only", "igst")
        if not inter and igst:
            raise BillError("This is an intra-state entry — enter CGST and SGST (equal), not IGST", "cgst")
        if cgst != sgst:
            raise BillError("CGST and SGST must be equal", "sgst")
    else:
        try:
            pct = d(data.get("gst_pct") or 0)
        except ArithmeticError:
            raise BillError("GST % is not a number", "gst_pct")
        if pct < 0 or pct > 100:
            raise BillError("GST % must be between 0 and 100", "gst_pct")
        if inter:
            cgst = sgst = ZERO
            igst = money(taxable * pct / 100)
        else:
            cgst = sgst = money(taxable * pct / 200)
            igst = ZERO
    tax = cgst + sgst + igst
    if tax > taxable * 3:
        raise BillError("Tax is more than three times the taxable value — check the amounts", "cgst")
    pct = snap_rate(tax / taxable * 100) if tax else ZERO
    gross = taxable + tax
    if _flag(data.get("round_off", True)):
        total = gross.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    else:
        total = gross
    if not data.get("payments"):  # "paid by" one mode for the whole amount (the total isn't known to the form)
        data = {**data, "payments": [{"mode": data.get("mode") or PaymentSplit.CASH, "amount": str(total),
                                      "ledger_id": data.get("bank_id") or None}]}
    pays = _check_payments(data, total, party, company, side)
    return GstEntryParts(party, account, inter, taxable, cgst, sgst, igst, pct, total - gross, total, pays)


def _apply_gst_entry(v: Voucher, p: GstEntryParts, data: dict, side: str):
    v.gst_entry = True
    v.party = p.party
    v.party_name = p.party.name if p.party else (data.get("party_name") or "")[:120]
    v.party_gstin = ((p.party.gstin if p.party else data.get("gstin")) or "").strip().upper()[:15]
    v.party_state = party_state(p.party) if p.party else (state_from_gstin(v.party_gstin) or "")
    v.include_tax = False
    v.round_off_enabled = _flag(data.get("round_off", True))
    v.inter_state = p.inter_state
    v.taxable, v.cgst, v.sgst, v.igst = p.taxable, p.cgst, p.sgst, p.igst
    v.round_off, v.total = p.round_off, p.total
    v.narration = (data.get("narration") or "")[:200]
    if side == Voucher.PURCHASE:
        v.supplier_invoice_no = (data.get("supplier_invoice_no") or "")[:40]
        try:
            v.supplier_invoice_date = (dt.date.fromisoformat(data["supplier_invoice_date"])
                                       if data.get("supplier_invoice_date") else None)
        except ValueError:
            raise BillError("Invalid invoice date", "supplier_invoice_date")


def _gst_entry_line(v: Voucher, p: GstEntryParts, data: dict) -> VoucherLine:
    return VoucherLine(voucher=v, sno=1, direction=OUT, item=None, item_code="", item_name=p.account.name[:120],
                       uom="NOS", hsn=(data.get("hsn") or "").strip()[:10], gst_pct=p.pct, qty=Decimal("1"),
                       rate=p.taxable, rate1=p.taxable, taxable=p.taxable, cgst=p.cgst, sgst=p.sgst, igst=p.igst,
                       amount=p.taxable + p.cgst + p.sgst + p.igst, ledger=p.account,
                       line_narration=(data.get("narration") or "")[:200])


@transaction.atomic
def create_gst_entry(company: Company, side: str, data: dict, *, terminal_code: str, username: str) -> Voucher:
    """A sales (output GST) or purchase (input GST) invoice entered without items — rent, repairs, services,
    an invoice from a supplier whose goods are not stocked. Master only."""
    if side not in (Voucher.SALE, Voucher.PURCHASE):
        raise BillError("A GST entry is a sale or a purchase", "side")
    if settings.MERDIBAN_MODE == "biller":
        raise BillError("GST entries are made on the Master")
    p = _gst_entry_parts(company, side, data)
    v = _new_voucher(company, side, _day(data), terminal_code, username)
    _apply_gst_entry(v, p, data, side)
    v.save()
    _replace_lines(v, [_gst_entry_line(v, p, data)], p.pays)
    _record_revision(v, VoucherRevision.CREATE, 0, terminal_code, username)
    return v


@transaction.atomic
def edit_gst_entry(v: Voucher, data: dict, *, terminal_code: str, username: str, reason: str = "") -> Voucher:
    if not v.gst_entry:
        raise BillError("This is not a GST entry")
    if v.is_cancelled:
        raise BillError("Cancelled voucher can't be edited")
    _ensure_open(v.fy)
    if data.get("date") and _day(data) != v.date:
        raise BillError("A saved entry's date can't be changed — cancel it and make a new one", "date")
    base = v.rev
    p = _gst_entry_parts(v.company, v.vtype, data)
    _apply_gst_entry(v, p, data, v.vtype)
    v.rev = base + 1
    v.sync_status = Voucher.PENDING
    v.save()
    _replace_lines(v, [_gst_entry_line(v, p, data)], p.pays)
    _record_revision(v, VoucherRevision.EDIT, base, terminal_code, username, reason)
    return v


def gst_entry_form_data(v: Voucher) -> dict:
    """An existing GST entry, as the GST Entry form fills in."""
    l = v.lines.first()
    pay = next(iter(v.payments.all()), None)
    return {"side": v.vtype, "date": v.date.isoformat(), "party_id": str(v.party_id) if v.party_id else "",
            "party_name": v.party_name, "gstin": v.party_gstin, "ledger_id": str(l.ledger_id) if l and l.ledger_id else "",
            "taxable": str(v.taxable), "cgst": str(v.cgst), "sgst": str(v.sgst), "igst": str(v.igst),
            "gst_pct": str(l.gst_pct.normalize()) if l else "", "hsn": l.hsn if l else "",
            "supplier_invoice_no": v.supplier_invoice_no,
            "supplier_invoice_date": v.supplier_invoice_date.isoformat() if v.supplier_invoice_date else "",
            "narration": v.narration, "round_off": v.round_off_enabled,
            "mode": pay.mode if pay and v.payments.count() == 1 else "CASH",
            "bank_id": str(pay.ledger_id) if pay and pay.ledger_id else "", "inter_state": v.inter_state}


# --------------------------------------------------------------------------- TCS bill (TCS only, no items)
def _tcs_bill_parts(company: Company, data: dict):
    party = _get(Ledger, data.get("party_id"))
    if party is None:
        raise BillError("Choose the customer the TCS is collected from", "party_id")
    try:
        amount = _money_in(data.get("amount"), "TCS amount")
    except BillError as e:
        raise BillError(e.message, "amount")
    if amount <= 0:
        raise BillError("TCS amount must be more than zero", "amount")
    if amount > Decimal("99999999999"):
        raise BillError("TCS amount is too large", "amount")
    if not data.get("payments"):
        data = {**data, "payments": [{"mode": data.get("mode") or PaymentSplit.CASH, "amount": str(amount),
                                      "ledger_id": data.get("bank_id") or None}]}
    pays = _check_payments(data, amount, party, company, Voucher.SALE)
    return party, amount, pays


def _apply_tcs_bill(v: Voucher, party: Ledger, amount: Decimal, data: dict):
    v.party, v.party_name = party, party.name
    v.party_gstin, v.party_state = (party.gstin or ""), party_state(party)
    v.include_tax, v.round_off_enabled, v.inter_state = False, False, False
    v.taxable = v.cgst = v.sgst = v.igst = v.round_off = ZERO
    v.tcs_amount = v.total = amount
    v.narration = (data.get("narration") or "")[:200]


@transaction.atomic
def create_tcs_bill(company: Company, data: dict, *, terminal_code: str, username: str) -> Voucher:
    """TCS collected from a customer as a bill of its own (no items) — the old software's "TCS Entry", series ST.
    data = {date, party_id, amount, mode: CASH|BANK|CREDIT, bank_id?, narration?}. Master only."""
    if settings.MERDIBAN_MODE == "biller":
        raise BillError("TCS bills are made on the Master")
    party, amount, pays = _tcs_bill_parts(company, data)
    v = _new_voucher(company, Voucher.TCS_BILL, _day(data), terminal_code, username)
    _apply_tcs_bill(v, party, amount, data)
    v.save()
    _replace_lines(v, [], pays)
    _record_revision(v, VoucherRevision.CREATE, 0, terminal_code, username)
    return v


@transaction.atomic
def edit_tcs_bill(v: Voucher, data: dict, *, terminal_code: str, username: str, reason: str = "") -> Voucher:
    if v.vtype != Voucher.TCS_BILL:
        raise BillError("This is not a TCS bill")
    if v.is_cancelled:
        raise BillError("Cancelled voucher can't be edited")
    _ensure_open(v.fy)
    if data.get("date") and _day(data) != v.date:
        raise BillError("A saved bill's date can't be changed — cancel it and make a new one", "date")
    base = v.rev
    party, amount, pays = _tcs_bill_parts(v.company, data)
    _apply_tcs_bill(v, party, amount, data)
    v.rev = base + 1
    v.sync_status = Voucher.PENDING
    v.save()
    _replace_lines(v, [], pays)
    _record_revision(v, VoucherRevision.EDIT, base, terminal_code, username, reason)
    return v


def tcs_bill_form_data(v: Voucher) -> dict:
    pay = next(iter(v.payments.all()), None)
    return {"date": v.date.isoformat(), "party_id": str(v.party_id), "amount": str(v.total), "narration": v.narration,
            "mode": pay.mode if pay and v.payments.count() == 1 else "CASH",
            "bank_id": str(pay.ledger_id) if pay and pay.ledger_id else ""}


# --------------------------------------------------------------------------- conversion / adjustment
def _stock_lines(v: Voucher, company: Company, rows: list[dict], include_tax: bool) -> list[VoucherLine]:
    lines = []
    for i, raw in enumerate(rows, start=1):
        item = _get(Item, raw.get("item_id"), company=company)
        if item is None:
            raise BillError(f"Line {i}: item not found in {company.code}", "lines")
        qty = _qty(raw.get("qty"), i)
        direction = raw.get("direction")
        if direction not in (IN, OUT):
            raise BillError(f"Line {i}: direction must be IN or OUT", "lines")
        amount = money(qty * (item.rate if include_tax else item.rate1))
        lines.append(_item_line(v, {"sno": i, "item": item, "qty": qty, "direction": direction, "rate": item.rate,
                                    "rate1": item.rate1, "amount": amount}))
    return lines


@transaction.atomic
def create_conversion(company: Company, data: dict, *, terminal_code: str, username: str) -> Voucher:
    """data = {"date", "narration", "lines": [{"item_id", "qty", "direction": IN|OUT}]}
    OUT = consumed inputs, IN = produced output. Stock only; cost of inputs moves to outputs at posting.
    No GST: the amounts shown are at Rate1 (without tax) — the tax is on the items' own sale / purchase."""
    v = _new_voucher(company, Voucher.CONVERSION, _day(data), terminal_code, username)
    v.include_tax = False
    lines = _stock_lines(v, company, data.get("lines") or [], False)
    if any(l.item_id == o.item_id for l in lines if l.direction == IN for o in lines if o.direction == OUT):
        raise BillError("The same item can't be both made and used in one conversion", "lines")
    if not any(l.direction == IN for l in lines) or not any(l.direction == OUT for l in lines):
        raise BillError("A conversion needs at least one input and one output", "lines")
    v.narration = (data.get("narration") or "")[:200]
    v.total = sum((l.amount for l in lines if l.direction == IN), ZERO)
    v.save()
    _replace_lines(v, lines)
    _record_revision(v, VoucherRevision.CREATE, 0, terminal_code, username)
    return v


@transaction.atomic
def create_adjustment(company: Company, data: dict, *, terminal_code: str, username: str) -> Voucher:
    """Stock tally result: data = {"date", "narration", "lines": [{"item_id", "qty", "direction"}]}."""
    v = _new_voucher(company, Voucher.ADJUST, _day(data), terminal_code, username)
    lines = _stock_lines(v, company, data.get("lines") or [], True)
    if not lines:
        raise BillError("No differences to adjust", "lines")
    v.narration = (data.get("narration") or "Stock tally")[:200]
    v.save()
    _replace_lines(v, lines)
    _record_revision(v, VoucherRevision.CREATE, 0, terminal_code, username)
    return v
