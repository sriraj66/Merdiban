"""Final accounts for one company: Trial Balance, Profit & Loss (with Trading account), Balance Sheet.

Everything is built from the posting tables, with the same opening / carry-forward rules as the account
statement (reports/services.py), so a ledger's line here always equals its own statement.

Signs: + = Dr, - = Cr.

Two amounts never sit in a ledger, so they are shown as their own lines:
- **Stock.** Item opening stock and every stock movement are kept per item, not in a ledger. Closing stock
  (weighted-average cost, without GST) goes into the Trading account and the Balance Sheet; the items'
  opening stock value is shown as "Opening stock brought in".
- **Earlier years' profit.** Income / expense ledgers start every financial year at zero, so earlier
  years' profit is shown as "Profit & loss b/f".
Anything left over can only come from opening balances that don't add up; it is shown as
"Difference in opening balances" (zero when the openings are right).
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal

from django.db.models import Sum

from core.calc import ZERO, money
from core.fy import fy_bounds
from masters.models import Item, Ledger, LedgerOpening
from posting.models import LedgerPosting, StockMovement

from .services import YEARLY_CLASSES, ledger_balances

CLASS_ORDER = ["CAPITAL", "SUPPLIERS", "DUTIES", "OTHER", "CUSTOMERS", "BANK", "CASH", "ASSETS",
               "SALES", "INCOME", "PURCHASE", "EXPENSES"]
CLASS_NAMES = dict(Ledger.CLASSES)


def class_name(klass: str) -> str:
    return CLASS_NAMES.get(klass, klass)


# --------------------------------------------------------------------------- stock value
def typed_closing_stock(company, upto: dt.date | None):
    """The closing stock the accountant keyed in for the financial year of ``upto`` (None = none keyed)."""
    if upto is None:
        return None
    from masters.models import ClosingStockValue

    r = ClosingStockValue.objects.filter(company=company, fy_start=fy_bounds(upto)[0]).first()
    return r.value if r else None


def stock_value(company, upto: dt.date | None, typed: bool = True) -> Decimal:
    """Value of all stock (active or not) at the end of ``upto`` (None = item opening stock only). Like the old
    program's keyed-in "stkval", a closing stock typed for that financial year wins over the computed value
    (``typed=False`` always computes: weighted-average cost without GST)."""
    from posting.services import avg_cost

    if typed:
        keyed = typed_closing_stock(company, upto)
        if keyed is not None:
            return money(keyed)
    items = list(Item.objects.filter(company=company))
    if upto is None:
        return money(sum((i.opening_stock * (i.opening_rate or i.cost_rate) for i in items), ZERO))
    qty = {r["item_id"]: r["q"] for r in StockMovement.objects.filter(company=company, date__lte=upto)
           .values("item_id").annotate(q=Sum("qty"))}
    total = ZERO
    for i in items:
        closing = i.opening_stock + qty.get(i.id, ZERO)
        if closing:
            total += money(closing * avg_cost(i, upto=upto))
    return total


def _yearly_ids():
    return set(Ledger.objects.filter(klass__in=YEARLY_CLASSES).values_list("id", flat=True))


def earlier_pl(company, fy_start: dt.date) -> Decimal:
    """Net of income / expense ledgers in all years before ``fy_start`` (+ = loss), incl. their openings."""
    ids = _yearly_ids()
    posts = LedgerPosting.objects.filter(company=company, ledger_id__in=ids, date__lt=fy_start).aggregate(
        dr=Sum("debit"), cr=Sum("credit"))
    opens = LedgerOpening.objects.filter(company=company, ledger_id__in=ids, fy__start__lt=fy_start).aggregate(
        s=Sum("amount"))["s"] or ZERO
    return (posts["dr"] or ZERO) - (posts["cr"] or ZERO) + opens


# --------------------------------------------------------------------------- trial balance
@dataclass
class TBRow:
    ledger: Ledger | None
    name: str
    klass: str
    group: str
    opening: Decimal = ZERO
    debit: Decimal = ZERO
    credit: Decimal = ZERO
    closing: Decimal = ZERO
    note: str = ""


@dataclass
class TrialBalance:
    date_from: dt.date
    date_to: dt.date
    rows: list[TBRow] = field(default_factory=list)
    extra: list[TBRow] = field(default_factory=list)  # P&L b/f, opening difference

    @property
    def all_rows(self):
        return self.rows + self.extra

    def totals(self):
        rows = self.all_rows
        return {
            "opening_dr": sum((r.opening for r in rows if r.opening > 0), ZERO),
            "opening_cr": -sum((r.opening for r in rows if r.opening < 0), ZERO),
            "debit": sum((r.debit for r in rows), ZERO),
            "credit": sum((r.credit for r in rows), ZERO),
            "closing_dr": sum((r.closing for r in rows if r.closing > 0), ZERO),
            "closing_cr": -sum((r.closing for r in rows if r.closing < 0), ZERO),
        }


def trial_balance(company, date_from: dt.date, date_to: dt.date, include_zero=False) -> TrialBalance:
    """Opening (start of ``date_from``), Dr and Cr of the period, closing (end of ``date_to``) per ledger.
    ``date_from`` is kept inside ``date_to``'s financial year so income / expense ledgers read correctly."""
    fy_start = fy_bounds(date_to)[0]
    date_from = max(date_from, fy_start) if date_from <= date_to else fy_start
    tb = TrialBalance(date_from, date_to)
    opening = ledger_balances(company, date_from - dt.timedelta(days=1)) if date_from > fy_start else None
    if opening is None:  # period starts on 1 April: income / expense ledgers start at zero, others carry over
        start_bal = ledger_balances(company, date_from - dt.timedelta(days=1))
        yearly = _yearly_ids()
        opening = {k: v for k, v in start_bal.items() if k not in yearly}
        # openings entered for this year (any ledger) count from 1 April, as on the account statement
        for r in (LedgerOpening.objects.filter(company=company, fy__start=fy_start)
                  .values("ledger_id").annotate(s=Sum("amount"))):
            opening[r["ledger_id"]] = opening.get(r["ledger_id"], ZERO) + (r["s"] or ZERO)
    closing = ledger_balances(company, date_to)
    moves = {r["ledger_id"]: (r["dr"] or ZERO, r["cr"] or ZERO) for r in
             LedgerPosting.objects.filter(company=company, date__gte=date_from, date__lte=date_to)
             .values("ledger_id").annotate(dr=Sum("debit"), cr=Sum("credit"))}
    ids = set(opening) | set(closing) | set(moves)
    for led in Ledger.objects.filter(pk__in=ids):
        dr, cr = moves.get(led.id, (ZERO, ZERO))
        row = TBRow(led, led.name, led.klass, led.group, opening.get(led.id, ZERO), dr, cr, closing.get(led.id, ZERO))
        if include_zero or row.opening or row.debit or row.credit or row.closing:
            tb.rows.append(row)
    tb.rows.sort(key=lambda r: (CLASS_ORDER.index(r.klass) if r.klass in CLASS_ORDER else 99,
                                (r.group or "").lower(), r.name.lower()))

    # earlier years' profit (income / expense ledgers were reset at 1 April)
    bf = earlier_pl(company, fy_start)
    if bf:
        tb.extra.append(TBRow(None, "Profit & loss b/f (earlier years)", "CAPITAL", "", bf, ZERO, ZERO, bf,
                              note="Income and expense of earlier years — their ledgers start each year at zero"))
    # whatever is left can only be opening balances that don't add up
    t_open = sum((r.opening for r in tb.all_rows), ZERO)
    t_close = sum((r.closing for r in tb.all_rows), ZERO)
    if t_open or t_close:
        tb.extra.append(TBRow(None, "Difference in opening balances", "OTHER", "", -t_open, ZERO, ZERO, -t_close,
                              note="Ledger opening balances don't add up — check Dr / Cr of the openings"))
    return tb


def group_tb(tb: TrialBalance, by: str = "class") -> list[dict]:
    """TB rows totalled by ledger class (or by the ledger's group field)."""
    groups: dict[str, dict] = {}
    for r in tb.all_rows:
        key = class_name(r.klass) if by == "class" else (r.group or f"({class_name(r.klass)})")
        g = groups.setdefault(key, {"name": key, "klass": r.klass, "ledgers": 0, "opening": ZERO, "debit": ZERO,
                                    "credit": ZERO, "closing": ZERO})
        g["ledgers"] += 1
        for k in ("opening", "debit", "credit", "closing"):
            g[k] += getattr(r, k)
    order = {class_name(k): i for i, k in enumerate(CLASS_ORDER)}
    return sorted(groups.values(), key=lambda g: (order.get(g["name"], 99), g["name"].lower()))


# --------------------------------------------------------------------------- profit & loss
@dataclass
class PL:
    date_from: dt.date
    date_to: dt.date
    opening_stock: Decimal
    closing_stock: Decimal
    purchases: list = field(default_factory=list)  # [(ledger, amount)]  + = Dr (cost)
    sales: list = field(default_factory=list)      # [(ledger, amount)]  + = Cr (income)
    expenses: list = field(default_factory=list)
    incomes: list = field(default_factory=list)

    @property
    def total_purchases(self):
        return sum((a for _, a in self.purchases), ZERO)

    @property
    def total_sales(self):
        return sum((a for _, a in self.sales), ZERO)

    @property
    def total_expenses(self):
        return sum((a for _, a in self.expenses), ZERO)

    @property
    def total_incomes(self):
        return sum((a for _, a in self.incomes), ZERO)

    @property
    def cost_of_goods(self):
        return self.opening_stock + self.total_purchases - self.closing_stock

    @property
    def gross_profit(self):
        return self.total_sales - self.cost_of_goods

    @property
    def net_profit(self):
        return self.gross_profit + self.total_incomes - self.total_expenses

    def trading_sides(self):
        """Trading account as two sides (Dr: opening stock, purchases, gross profit / Cr: sales, closing, loss)."""
        dr = [("Opening stock", self.opening_stock)] + [(l.name, a) for l, a in self.purchases]
        cr = [(l.name, a) for l, a in self.sales] + [("Closing stock", self.closing_stock)]
        gp = self.gross_profit
        if gp >= 0:
            dr.append(("Gross profit c/o", gp))
        else:
            cr.append(("Gross loss c/o", -gp))
        return dr, cr

    def pl_sides(self):
        gp = self.gross_profit
        dr = ([("Gross loss b/o", -gp)] if gp < 0 else []) + [(l.name, a) for l, a in self.expenses]
        cr = ([("Gross profit b/o", gp)] if gp >= 0 else []) + [(l.name, a) for l, a in self.incomes]
        net = self.net_profit
        if net >= 0:
            dr.append(("Net profit", net))
        else:
            cr.append(("Net loss", -net))
        return dr, cr


def profit_and_loss(company, date_from: dt.date, date_to: dt.date) -> PL:
    fy_start = fy_bounds(date_to)[0]
    date_from = max(date_from, fy_start) if date_from <= date_to else fy_start
    # a typed closing stock is the year's; a period that starts mid-year opens on computed stock
    pl = PL(date_from, date_to, opening_stock=stock_value(company, date_from - dt.timedelta(days=1),
                                                          typed=(date_from == fy_start)),
            closing_stock=stock_value(company, date_to))
    qs = (LedgerPosting.objects.filter(company=company, date__gte=date_from, date__lte=date_to,
                                       ledger__klass__in=YEARLY_CLASSES)
          .values("ledger_id").annotate(dr=Sum("debit"), cr=Sum("credit")))
    net = {r["ledger_id"]: (r["dr"] or ZERO) - (r["cr"] or ZERO) for r in qs}
    if date_from == fy_start:  # openings entered for income / expense ledgers belong to the year
        for r in (LedgerOpening.objects.filter(company=company, fy__start=fy_start, ledger__klass__in=YEARLY_CLASSES)
                  .values("ledger_id").annotate(s=Sum("amount"))):
            net[r["ledger_id"]] = net.get(r["ledger_id"], ZERO) + (r["s"] or ZERO)
    for led in Ledger.objects.filter(pk__in=[k for k, v in net.items() if v]).order_by("name"):
        amount = net[led.id]
        if led.klass == "PURCHASE":
            pl.purchases.append((led, amount))
        elif led.klass == "SALES":
            pl.sales.append((led, -amount))
        elif led.klass == "EXPENSES":
            pl.expenses.append((led, amount))
        else:
            pl.incomes.append((led, -amount))
    return pl


# --------------------------------------------------------------------------- balance sheet
@dataclass
class BSLine:
    name: str
    amount: Decimal  # always positive on its side
    klass: str = ""
    ledger: Ledger | None = None
    note: str = ""


@dataclass
class BalanceSheet:
    day: dt.date
    liabilities: list[BSLine] = field(default_factory=list)
    assets: list[BSLine] = field(default_factory=list)
    net_profit: Decimal = ZERO

    @property
    def total_liabilities(self):
        return sum((x.amount for x in self.liabilities), ZERO)

    @property
    def total_assets(self):
        return sum((x.amount for x in self.assets), ZERO)

    def grouped(self, side: str) -> list[dict]:
        """Lines of one side, totalled by ledger class, ledger lines kept for detail."""
        out: dict[str, dict] = {}
        for x in getattr(self, side):
            key = class_name(x.klass) if x.ledger else x.name
            g = out.setdefault(key, {"name": key, "amount": ZERO, "lines": [], "note": x.note})
            g["amount"] += x.amount
            if x.ledger:
                g["lines"].append(x)
        return list(out.values())


def balance_sheet(company, day: dt.date) -> BalanceSheet:
    fy_start = fy_bounds(day)[0]
    bs = BalanceSheet(day)
    yearly = _yearly_ids()
    balances = ledger_balances(company, day)
    leds = {l.id: l for l in Ledger.objects.filter(pk__in=list(balances))}
    yearly_sum = ZERO
    others = ZERO
    for lid, amount in balances.items():
        if not amount:
            continue
        led = leds[lid]
        if lid in yearly:
            yearly_sum += amount
            continue
        others += amount
        line = BSLine(led.name, abs(amount), led.klass, led)
        (bs.assets if amount > 0 else bs.liabilities).append(line)
    closing_stock = stock_value(company, day)
    opening_stock_fy = stock_value(company, fy_start - dt.timedelta(days=1))
    initial_stock = stock_value(company, None)
    bf_ledgers = earlier_pl(company, fy_start)

    profit = -yearly_sum + closing_stock - opening_stock_fy  # this year, up to ``day``
    earlier = -bf_ledgers + (opening_stock_fy - initial_stock)  # earlier years incl. their stock change
    bs.net_profit = profit
    if closing_stock:
        bs.assets.append(BSLine("Closing stock", closing_stock, note="Weighted-average cost, without GST"))
    if initial_stock:
        bs.liabilities.append(BSLine("Opening stock brought in", initial_stock,
                                     note="Items' opening stock value (not in any ledger)"))

    def put(name, amount, note):  # + = credit (liability side)
        if amount > 0:
            bs.liabilities.append(BSLine(name, amount, note=note))
        elif amount < 0:
            bs.assets.append(BSLine(name.replace("profit", "loss"), -amount, note=note))

    put("Profit & loss b/f (earlier years)", earlier, "")
    put(f"Net profit (from {fy_start:%d-%m-%Y})", profit, "See Profit & Loss")
    # what is left can only be opening balances that don't add up (same as the Trial Balance)
    diff = -(others + yearly_sum + bf_ledgers)
    if diff:
        line = BSLine("Difference in opening balances", abs(diff),
                      note="Ledger opening balances don't add up — check Dr / Cr of the openings")
        (bs.assets if diff > 0 else bs.liabilities).append(line)
    order = {k: i for i, k in enumerate(CLASS_ORDER)}
    bs.assets.sort(key=lambda x: (x.ledger is None, order.get(x.klass, 99), x.name.lower()))
    bs.liabilities.sort(key=lambda x: (x.ledger is None, order.get(x.klass, 99), x.name.lower()))
    return bs
