"""Master only: turn the latest revision of a voucher into stock movements + ledger postings.

Re-posting = remove what this voucher posted, post the latest revision again, in one transaction.
Full history stays in VoucherRevision.

SALE (design v2 §6.4) — the full bill goes to the customer, then each paid part settles it:
    Dr Customer total  |  Cr Sales (taxable), Cr Output CGST/SGST/IGST, Cr/Dr Round off
    Dr Cash / Bank     |  Cr Customer          (for each cash / bank part; credit part stays)
PURCHASE — the mirror image:
    Dr Purchase (taxable), Dr Input CGST/SGST/IGST, Dr/Cr Round off  |  Cr Supplier total
    Dr Supplier        |  Cr Cash / Bank        (for each paid part; credit part = we owe)
Without a customer/supplier the cash/bank legs post directly.
Bill discount and other charges (after tax):
    SALE      Dr Discount allowed  |  Cr Freight / charges collected
    PURCHASE  Cr Discount received |  Dr Freight / charges on purchases
SALE_RETURN (credit note) — a sale backwards, to "Sales returns", reversing output GST:
    Dr Sales returns (taxable), Dr Output GST  |  Cr Customer;  refund: Dr Customer | Cr Cash / Bank
PURCHASE_RETURN (debit note) — a purchase backwards, to "Purchase returns", reversing input GST:
    Dr Supplier  |  Cr Purchase returns (taxable), Cr Input GST;  refund: Dr Cash / Bank | Cr Supplier
DAY_ENTRY — each line posts to its ledger (D or C); the other side is Cash in hand (CASH) or Bank (CJO).
CONVERSION / ADJUST — stock only.

Stock value is at weighted-average cost without GST (Q20 default, switchable later).
"""
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum

from core.calc import ZERO, money
from masters.models import Item, system_ledger
from vouchers.models import PaymentSplit, Voucher, VoucherLine

from .models import LedgerPosting, StockMovement


def avg_cost(item: Item, exclude_voucher=None, upto=None) -> Decimal:
    """(opening value + value of everything that came in) / (opening qty + qty that came in).
    ``upto``: only what came in on or before that date (stock value "as of" a past date)."""
    ins = StockMovement.objects.filter(item=item, qty__gt=0)
    if upto is not None:
        ins = ins.filter(date__lte=upto)
    if exclude_voucher is not None:
        ins = ins.exclude(voucher=exclude_voucher)
    agg = ins.aggregate(q=Sum("qty"), v=Sum("value"))
    qty = item.opening_stock + (agg["q"] or ZERO)
    value = item.opening_stock * (item.opening_rate or item.cost_rate) + (agg["v"] or ZERO)
    if qty <= 0:
        return item.cost_rate
    return (value / qty).quantize(Decimal("0.0001"))


@transaction.atomic
def post_voucher(v: Voucher):
    LedgerPosting.objects.filter(voucher=v).delete()
    StockMovement.objects.filter(voucher=v).delete()
    if v.is_cancelled:
        return
    if v.vtype in Voucher.TRADE:
        _post_trade(v)
    elif v.vtype == Voucher.DAY_ENTRY:
        _post_day_entry(v)
    elif v.vtype == Voucher.TCS_BILL:
        _post_tcs_bill(v)
    elif v.vtype in (Voucher.CONVERSION, Voucher.ADJUST):
        _post_stock_only(v)
    elif v.vtype in Voucher.OPENINGS:
        return  # opening bill: the party's opening balance already holds the amount
    else:
        raise NotImplementedError(v.vtype)


class _Rows:
    def __init__(self, v: Voucher):
        self.v, self.rows = v, []

    def add(self, ledger, debit=ZERO, credit=ZERO, text=""):
        if debit == ZERO and credit == ZERO:
            return
        if debit < 0 or credit < 0:  # keep both columns positive
            debit, credit = -credit, -debit
        v = self.v
        self.rows.append(LedgerPosting(company=v.company, fy=v.fy, ledger=ledger, voucher=v, date=v.date,
                                       sno=len(self.rows) + 1, debit=debit, credit=credit, narration=text[:200]))

    def save(self):
        dr = sum((r.debit for r in self.rows), ZERO)
        cr = sum((r.credit for r in self.rows), ZERO)
        if dr != cr:
            raise ValueError(f"Posting for {self.v.number} not balanced: Dr {dr} Cr {cr}")
        LedgerPosting.objects.bulk_create(self.rows)


def _post_trade(v: Voucher):
    # "sale" = the party side is a debit and money comes in: a sales bill, or goods returned to a supplier.
    sale = v.vtype in (Voucher.SALE, Voucher.PURCHASE_RETURN)
    supplier = v.vtype in Voucher.SUPPLIER_SIDE
    r = _Rows(v)
    who = v.party_name or ("Cash purchase" if supplier else "Cash bill")
    # Narrations say what happened, so a statement reads on its own:
    #   "Sales bill" / "Purchase · their inv 001"  then  "… · received in cash" / "… · paid by bank UPI123"
    against = f" against {v.against_number}" if v.against_number else ""
    if v.vtype == Voucher.SALE:
        bill_text = "Sales bill"
    elif v.vtype == Voucher.PURCHASE:
        bill_text = "Purchase" + (f" · their inv {v.supplier_invoice_no}" if v.supplier_invoice_no else "")
    elif v.vtype == Voucher.SALE_RETURN:
        bill_text = "Sales return" + against
    else:
        bill_text = "Purchase return" + against

    def side(ledger, amount, text, party_side=True):
        """party_side=True: the customer/supplier side of the entry (Dr for sale, Cr for purchase)."""
        if party_side == sale:
            r.add(ledger, debit=amount, text=text)
        else:
            r.add(ledger, credit=amount, text=text)

    if v.party_id:
        side(v.party, v.total, bill_text)
    tax = "IN" if supplier else "OUT"
    goods = {Voucher.SALE: "SALES", Voucher.PURCHASE: "PURCHASE", Voucher.SALE_RETURN: "SALES_RETURN",
             Voucher.PURCHASE_RETURN: "PURCHASE_RETURN"}[v.vtype]
    other = f"{who} · {bill_text.lower()}" if v.party_id else bill_text
    for ledger, taxable in _goods_split(v, system_ledger(goods)):
        side(ledger, taxable, other, party_side=False)
    side(system_ledger(f"CGST_{tax}"), v.cgst, other, party_side=False)
    side(system_ledger(f"SGST_{tax}"), v.sgst, other, party_side=False)
    side(system_ledger(f"IGST_{tax}"), v.igst, other, party_side=False)
    side(system_ledger("ROUND_OFF"), v.round_off, other, party_side=False)
    if v.discount:  # reduces what the party pays (sale) / what we pay (purchase)
        side(system_ledger("DISC_RECEIVED" if supplier else "DISC_ALLOWED"), v.discount, f"{other} · discount")
    if v.other_charges:
        side(system_ledger("CHARGES_PAID" if supplier else "CHARGES_COLLECTED"), v.other_charges,
             f"{other} · freight / charges", party_side=False)
    if v.tcs_amount:  # collected from the customer (we owe it to the government) / paid to the supplier
        side(system_ledger("TCS_PAID" if supplier else "TCS_PAYABLE"), v.tcs_amount, f"{other} · TCS",
             party_side=False)

    for p in v.payments.all():
        if p.mode == PaymentSplit.CREDIT or p.amount == ZERO:
            continue
        cash_or_bank = system_ledger("CASH") if p.mode == PaymentSplit.CASH else p.ledger
        how = "in cash" if p.mode == PaymentSplit.CASH else f"by bank {p.reference}".strip()
        verb = ("refund received" if v.is_return else "received") if sale else ("refunded" if v.is_return else "paid")
        text = f"{who} · {verb} {how}"
        side(cash_or_bank, p.amount, text)  # money in (sale) / money out (purchase)
        if v.party_id:
            side(v.party, p.amount, text, party_side=False)
    r.save()

    moves = []
    for l in v.lines.select_related("item__stock_item"):
        if not l.item_id:  # GST entry: money only, no stock
            continue
        item, factor = l.item.stock_unit()  # a pack sold from bulk moves the bulk item
        qty = l.qty * factor
        if v.vtype == Voucher.SALE:
            value = -money(qty * avg_cost(item, upto=v.date))  # cost as it was on the bill date
            moves.append(_move(v, item, -qty, value))
        elif v.vtype == Voucher.PURCHASE:
            moves.append(_move(v, item, qty, l.taxable))  # cost without GST
        elif v.vtype == Voucher.SALE_RETURN:  # goods come back at what they cost us
            moves.append(_move(v, item, qty, money(qty * avg_cost(item, exclude_voucher=v, upto=v.date))))
        else:  # purchase return: goods go back at the value they are returned for (without GST)
            moves.append(_move(v, item, -qty, -l.taxable))
    StockMovement.objects.bulk_create(moves)


def _goods_split(v: Voucher, default):
    """Taxable value per sales / purchase ledger: items whose class has its own ledger (Setup > Item class
    accounts) go there, everything else to ``default``. Returns keep their own returns ledgers."""
    from masters.models import ItemClassLedger

    if v.vtype not in (Voucher.SALE, Voucher.PURCHASE):
        return [(default, v.taxable)]
    if v.gst_entry:  # an invoice without items: its line names the ledger the value is booked to
        parts: dict = {}
        for l in v.lines.select_related("ledger"):
            parts[l.ledger or default] = parts.get(l.ledger or default, ZERO) + l.taxable
        return list(parts.items()) or [(default, v.taxable)]
    field = "sales_ledger" if v.vtype == Voucher.SALE else "purchase_ledger"
    maps = {m.klass.strip().lower(): getattr(m, field) for m in
            ItemClassLedger.objects.filter(company=v.company).select_related(field) if getattr(m, field + "_id")}
    if not maps:
        return [(default, v.taxable)]
    parts: dict = {}
    for l in v.lines.select_related("item"):
        led = maps.get((l.item.klass or "").strip().lower(), default) if l.item_id else default
        parts[led] = parts.get(led, ZERO) + l.taxable
    return list(parts.items())


def _post_tcs_bill(v: Voucher):
    """TCS collected from a customer on its own: Dr Customer, Cr TCS payable; money received: Dr Cash / Bank, Cr Customer."""
    r = _Rows(v)
    text = f"{v.party_name} · TCS bill" + (f" · {v.narration}" if v.narration else "")
    r.add(v.party, debit=v.total, text=text)
    r.add(system_ledger("TCS_PAYABLE"), credit=v.total, text=text)
    for p in v.payments.all():
        if p.mode == PaymentSplit.CREDIT or p.amount == ZERO:
            continue
        cash_or_bank = system_ledger("CASH") if p.mode == PaymentSplit.CASH else p.ledger
        how = "in cash" if p.mode == PaymentSplit.CASH else f"by bank {p.reference}".strip()
        r.add(cash_or_bank, debit=p.amount, text=f"{v.party_name} · TCS received {how}")
        r.add(v.party, credit=p.amount, text=f"{v.party_name} · TCS received {how}")
    r.save()


def _post_day_entry(v: Voucher):
    r = _Rows(v)
    contra = system_ledger("CASH") if v.entry_code == Voucher.CASH else v.cash_bank_ledger
    for l in v.lines.select_related("ledger"):
        text = " – ".join(x for x in [l.ledger.name, l.line_narration or l.description] if x)  # description: old rows
        if v.party_name and v.party_name != l.ledger.name:
            text = f"{v.party_name}: {text}"
        if l.dc == "D":  # money paid out for this ledger
            r.add(l.ledger, debit=l.amount, text=text)
            r.add(contra, credit=l.amount, text=text)
        else:  # money received against this ledger
            r.add(contra, debit=l.amount, text=text)
            r.add(l.ledger, credit=l.amount, text=text)
    r.save()


def _post_stock_only(v: Voucher):
    lines = list(v.lines.select_related("item"))
    outs = [l for l in lines if l.direction == VoucherLine.OUT]
    ins = [l for l in lines if l.direction == VoucherLine.IN]
    moves, out_value = [], ZERO
    for l in outs:
        value = money(l.qty * avg_cost(l.item, exclude_voucher=v, upto=v.date))
        out_value += value
        moves.append(_move(v, l.item, -l.qty, -value))
    if v.vtype == Voucher.CONVERSION:
        # Cost of the inputs moves to the outputs, shared by each output's normal value.
        weights = [l.qty * (l.item.cost_rate or l.item.rate1 or 1) for l in ins]
        total_w = sum(weights, ZERO) or Decimal("1")
        given = ZERO
        for idx, (l, w) in enumerate(zip(ins, weights)):
            value = out_value - given if idx == len(ins) - 1 else money(out_value * w / total_w)
            given += value
            moves.append(_move(v, l.item, l.qty, value))
    else:  # adjustment: found stock comes in at average cost
        for l in ins:
            moves.append(_move(v, l.item, l.qty, money(l.qty * avg_cost(l.item, exclude_voucher=v, upto=v.date))))
    StockMovement.objects.bulk_create(moves)


def _move(v, item, qty, value):
    return StockMovement(company=v.company, fy=v.fy, item=item, voucher=v, date=v.date, qty=qty, value=value)
