"""Import from the shop's old software (Sarveen Billing, MySQL): one company-year database dump (.sql).

What comes in, as balances on a chosen day ("as on", normally the first day billing starts in Merdiban):
- ledgers (customer table, group heads skipped) — class, group (parent head), address, GSTIN, mobile
- each ledger's balance on that day as its opening balance in Merdiban (that day's financial year)
- items (item table) with brand / class / group names, Tamil name, GST, HSN, rates, formula, counter,
  and the stock on that day as opening stock (at cost rate)
- unpaid credit bills of customers and suppliers on that day (worked out first-in-first-out, like the old
  "Outstand Report") as opening bills: they show in Outstanding and Day Entry can set receipts against them;
  they post nothing because the opening balance already holds the money
Users are NOT imported (the old software keeps passwords as plain text): create them in Setup › Users.

How the old database works (worked out from the old program, see plans/legacy-gap-list.md):
- trans is the only journal; every row is one side: code = account, cd = 'D'/'C', amount > 0, jcode = the
  other account. Cash / bank vouchers (number 'C…') write only the party row; the cash or bank side is jcode.
  Bills (number SS… / SP…) write all their rows, with jcode = party (or CASH for a cash bill).
- Balances are stored credit-positive (+ = Cr), except CASH which is debit-positive.
  Balance of an account on day D (credit-positive):
      opening + Σ(code=acc, dt<D)(C−D) + Σ(jcode=acc, number 'C…', dt<D)(D−C)
  CASH (debit-positive): opening + Σ(jcode='CASH', dt<D)(C−D)
- Stock: item.opstock + Σ billdet.qty (sales lines are stored negative); a line whose item has a stock item
  (sitcode) moves that item instead, qty × formula.
"""
from __future__ import annotations

import datetime as dt
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.db import transaction

from core.calc import ZERO, money, state_from_gstin
from core.mysqldump import read_dump

from .models import Company, FinancialYear, Item, Ledger, LedgerOpening, system_ledger

CLASS_MAP = {"ASSETS": "ASSETS", "BANK": "BANK", "CUSTOMER": "CUSTOMERS", "CUSTOMERS": "CUSTOMERS",
             "EXPENSE": "EXPENSES", "EXPENSES": "EXPENSES", "INCOME": "INCOME", "OTHER": "OTHER",
             "PURCHASE": "PURCHASE", "SALES": "SALES", "SUPPLIER": "SUPPLIERS", "SUPPLIERS": "SUPPLIERS",
             "CAPITAL": "CAPITAL", "DUTIES": "DUTIES"}
# old fixed ledger codes -> Merdiban system ledgers
SYSTEM_MAP = {"CASH": "CASH", "GCGST": "CGST_OUT", "GSGST": "SGST_OUT", "GIGST": "IGST_OUT",
              "PCGST": "CGST_IN", "PSGST": "SGST_IN", "PIGST": "IGST_IN", "GROFF": "ROUND_OFF",
              "GDISC": "DISC_ALLOWED", "GADD": "CHARGES_COLLECTED"}
UOMS = {"NOS", "BOX", "KGS", "LTR", "TIN"}
UOM_ALIASES = {"KG": "KGS", "LITRE": "LTR", "LITRES": "LTR", "LTRS": "LTR", "L": "LTR", "NO": "NOS", "PCS": "NOS",
               "TINS": "TIN", "BOXES": "BOX"}


def D(v) -> Decimal:
    try:
        d = Decimal(str(v).strip()) if v not in (None, "") else ZERO
    except InvalidOperation:
        return ZERO
    return d if d.is_finite() else ZERO


def day(v):
    if not v:
        return None
    s = str(v).strip()[:10]
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def s(v, n=None) -> str:
    v = "" if v is None else str(v).strip()
    return v[:n] if n else v


@dataclass
class Plan:
    """Everything the import would do — shown before anything is saved."""
    as_on: dt.date
    ledgers: list = field(default_factory=list)        # dicts
    balances: dict = field(default_factory=dict)       # legacy code -> Merdiban signed balance (+ = Dr)
    items: list = field(default_factory=list)
    bills: list = field(default_factory=list)          # open bills
    warnings: list = field(default_factory=list)
    last_date: dt.date | None = None

    @property
    def total_dr(self):
        return sum((v for v in self.balances.values() if v > 0), ZERO)

    @property
    def total_cr(self):
        return -sum((v for v in self.balances.values() if v < 0), ZERO)


def plan_import(source, as_on: dt.date | None = None) -> Plan:
    t = read_dump(source, tables={"customer", "trans", "item", "billdet", "bill", "brandmaster", "classmaster",
                                  "groupmaster"})
    customers = t.get("customer", [])
    trans = t.get("trans", [])
    if not customers:
        raise ValueError("No ledger (customer) table found in this file — is it a dump of the old billing database?")
    dates = [d for d in (day(r.get("dt")) for r in trans) if d]
    last = max(dates) if dates else None
    as_on = as_on or ((last + dt.timedelta(days=1)) if last else dt.date.today())
    plan = Plan(as_on=as_on, last_date=last)

    heads = {s(c.get("code")): s(c.get("name")) for c in customers if s(c.get("main")).upper() == "YES"}
    opening = {}
    for c in customers:
        code = s(c.get("code"))
        if not code or s(c.get("main")).upper() == "YES":
            continue
        opening[code] = D(c.get("opening"))
        klass = CLASS_MAP.get(s(c.get("lclass")).upper().split("-")[0].strip(), "OTHER")
        if code.upper() == "CASH":
            klass = "CASH"
        plan.ledgers.append({
            "code": code, "name": s(c.get("name"), 120) or code, "klass": klass,
            "group": heads.get(s(c.get("subacc")), "")[:60],
            "address1": s(c.get("add1"), 150), "address2": " ".join(x for x in (s(c.get("add2")), s(c.get("add3"))) if x)[:150],
            "city": s(c.get("city"), 60), "pincode": s(c.get("pincode"), 6),
            "mobile": s(c.get("mobile") or c.get("phone"), 15), "gstin": s(c.get("gstin"), 15).upper(),
            "active": s(c.get("deactivate")).upper() not in ("Y", "YES", "1"),
            "system": SYSTEM_MAP.get(code.upper()),
        })

    # balances on as_on (credit-positive in the old data)
    bal = dict(opening)
    moves = defaultdict(list)  # code -> [(date, ref, signed_cr)]  for first-in-first-out of bills
    for r in trans:
        d = day(r.get("dt"))
        if d is None or d >= as_on:
            continue
        amt, cd = D(r.get("amount")), s(r.get("cd")).upper()
        cr = amt if cd == "C" else -amt if cd == "D" else ZERO
        code, jcode, number = s(r.get("code")), s(r.get("jcode")), s(r.get("number"))
        ref = s(r.get("refno")) or number
        if code and code.upper() != "CASH":
            bal[code] = bal.get(code, ZERO) + cr
            moves[code].append((d, ref, cr, number))
        if jcode and number.upper().startswith("C") and jcode.upper() != "CASH":
            bal[jcode] = bal.get(jcode, ZERO) - cr  # the bank / contra side of a cash-bank voucher
            moves[jcode].append((d, ref, -cr, number))
        if jcode.upper() == "CASH":
            bal["CASH"] = bal.get("CASH", ZERO) + cr  # cash is debit-positive in the old data
    codes = {l["code"] for l in plan.ledgers}
    for code, v in bal.items():
        if code not in codes:
            if v:
                plan.warnings.append(f"Entries for account {code} which is not in the ledger list (₹{v}) — left out")
            continue
        merdiban = v if code.upper() == "CASH" else -v  # Merdiban: + = Dr
        if merdiban:
            plan.balances[code] = money(merdiban)

    # unpaid bills, first-in-first-out (customers: debits are bills; suppliers: credits are bills)
    klass_of = {l["code"]: l["klass"] for l in plan.ledgers}
    for code, rows in moves.items():
        k = klass_of.get(code)
        if k not in ("CUSTOMERS", "SUPPLIERS"):
            continue
        sign = 1 if k == "CUSTOMERS" else -1  # customer bills are debits (negative credit-positive)
        op = opening.get(code, ZERO) * -sign  # opening on the bill side (+ = owed)
        bills, paid = [], ZERO
        if op > 0:
            bills.append([plan.as_on.replace(month=4, day=1) if plan.as_on.month >= 4
                          else plan.as_on.replace(year=plan.as_on.year - 1, month=4, day=1), "OPENING", op])
        elif op < 0:
            paid += -op
        for d, ref, cr, number in sorted(rows):
            owed = -cr * sign
            if owed > 0 and not number.upper().startswith("C"):
                bills.append([d, ref, owed])
            else:
                paid += -owed
        for b in bills:  # oldest bill paid first
            take = min(b[2], paid)
            b[2] -= take
            paid -= take
        for d, ref, due in bills:
            if due > 0:
                plan.bills.append({"code": code, "date": d, "number": ref[:40], "due": money(due),
                                   "kind": "SALE" if k == "CUSTOMERS" else "PURCHASE"})

    # items and stock on as_on
    names = {
        "brand": {s(r.get("brandcode")): s(r.get("brandname")) for r in t.get("brandmaster", [])},
        "klass": {s(r.get("classcode")): s(r.get("classname")) for r in t.get("classmaster", [])},
        "group": {s(r.get("groupcode")): s(r.get("groupname")) for r in t.get("groupmaster", [])},
    }
    items = {s(r.get("itcode")): r for r in t.get("item", []) if s(r.get("itcode"))}
    stock = {k: D(r.get("opstock")) for k, r in items.items()}
    bill_dates = {s(b.get("bno")): day(b.get("dt")) for b in t.get("bill", [])}
    for l in t.get("billdet", []):
        d = day(l.get("dt")) or bill_dates.get(s(l.get("bno")))
        if d is None or d >= as_on:
            continue
        code, qty = s(l.get("itcode")), D(l.get("qty"))
        it = items.get(code)
        target = s(it.get("sitcode")) if it else ""
        if target and target in items and target != code:
            f = D(l.get("formula")) or D(it.get("formula")) or Decimal(1)
            stock[target] = stock.get(target, ZERO) + qty * f
        elif code in stock:
            stock[code] += qty
    for code, r in items.items():
        uom = s(r.get("ums")).upper().rstrip(".")
        uom = UOM_ALIASES.get(uom, uom)
        plan.items.append({
            "code": code[:20], "name": s(r.get("name"), 120) or code, "tamil_name": s(r.get("tname1") or r.get("tname"), 120),
            "part_no": s(r.get("partno"), 20), "uom": uom if uom in UOMS else "NOS",
            "gst_pct": D(r.get("gst")), "hsn": s(r.get("hsn"), 10), "rate": D(r.get("rate")),
            "cost_rate": D(r.get("costrate")), "formula": D(r.get("formula")), "counter": s(r.get("counter"), 20),
            "brand": names["brand"].get(s(r.get("brandcode")), "")[:60],
            "klass": names["klass"].get(s(r.get("classcode")), "")[:60],
            "grr_name": names["group"].get(s(r.get("groupcode")), "")[:120],
            "stock_item": s(r.get("sitcode")) if s(r.get("sitcode")) != code else "",
            "opening_stock": stock.get(code, ZERO).quantize(Decimal("0.001")),
            "decimals": int(D(r.get("deci"))) if D(r.get("deci")) <= 3 else 3,
        })
    return plan


@transaction.atomic
def apply_import(plan: Plan, company: Company, username: str = "import") -> dict:
    """Save the plan into ``company``. Safe to repeat: ledgers and items are matched by their old code
    (Ledger.code / Item.code), openings and opening bills of the same day are replaced."""
    from vouchers.models import PaymentSplit, Voucher

    fy = FinancialYear.for_date(company, plan.as_on)
    led_by_code = {}
    made = {"ledgers": 0, "ledgers_updated": 0, "openings": 0, "items": 0, "items_updated": 0, "bills": 0}
    for l in plan.ledgers:
        if l["system"]:
            led_by_code[l["code"]] = system_ledger(l["system"])
            continue
        obj = Ledger.objects.filter(code=l["code"], system_code__isnull=True).first()
        fields = {k: l[k] for k in ("name", "klass", "group", "address1", "address2", "city", "pincode", "mobile",
                                    "gstin")}
        if obj is None:
            obj = Ledger(code=l["code"], alias_code=l["code"][:20], created_on="IMPORT", **fields)
            made["ledgers"] += 1
        else:
            for k, v in fields.items():
                if v and not getattr(obj, k):
                    setattr(obj, k, v)
            made["ledgers_updated"] += 1
        obj.is_active = l["active"]
        if obj.gstin:
            obj.gst_type = "REGULAR"
            obj.state_code = obj.state_code or state_from_gstin(obj.gstin)
        obj.save()
        led_by_code[l["code"]] = obj
    for code, amount in plan.balances.items():
        led = led_by_code.get(code)
        if led is None:
            continue
        LedgerOpening.objects.update_or_create(ledger=led, company=company, fy=fy, defaults={"amount": amount})
        made["openings"] += 1
    for it in plan.items:
        obj = Item.objects.filter(company=company, code=it["code"]).first()
        fields = {k: it[k] for k in ("name", "tamil_name", "uom", "gst_pct", "hsn", "rate", "cost_rate", "formula",
                                     "counter", "brand", "klass", "grr_name", "decimals")}
        if obj is None:
            obj = Item(company=company, code=it["code"], **fields)
            made["items"] += 1
        else:
            for k, v in fields.items():
                setattr(obj, k, v)
            made["items_updated"] += 1
        if it["part_no"] and not Item.objects.filter(company=company, part_no=it["part_no"]).exclude(pk=obj.pk).exists():
            obj.part_no = it["part_no"]
        obj.opening_stock, obj.opening_rate = it["opening_stock"], it["cost_rate"]
        obj.rate1 = Decimal("0")  # worked out from Rate + GST on save
        obj.save()
    # stock items (sitcode) after every item exists
    by_code = {i.code: i for i in Item.objects.filter(company=company)}
    for it in plan.items:
        if it["stock_item"] and it["stock_item"] in by_code and it["code"] in by_code:
            pack = by_code[it["code"]]
            pack.stock_item = by_code[it["stock_item"]]
            pack.save()  # a normal save: counters get the change with the next sync
    # opening bills: replace those of an earlier run of the same import — except bills that Day Entry has
    # already settled against; those stay as they are and are not made again
    earlier = Voucher.objects.filter(company=company, vtype__in=Voucher.OPENINGS, terminal_code="OB")
    kept = {(v.party_id, v.number) for v in earlier.filter(settlements__isnull=False).distinct()}
    earlier.filter(settlements__isnull=True).delete()
    seq = max(earlier.values_list("seq", flat=True), default=0)
    made["bills_kept"] = len(kept)
    for b in plan.bills:
        led = led_by_code.get(b["code"])
        if led is None or (led.id, b["number"]) in kept:
            continue
        seq += 1
        vtype = Voucher.OPENING_SALE if b["kind"] == "SALE" else Voucher.OPENING_PURCHASE
        v = Voucher.objects.create(
            id=uuid.uuid4(), company=company, fy=FinancialYear.for_date(company, b["date"]), vtype=vtype,
            terminal_code="OB", seq=seq, number=b["number"] or f"OB{seq:05d}", date=b["date"], party=led,
            party_name=led.name, party_gstin=led.gstin, narration="Unpaid bill brought from the old software",
            total=b["due"], created_by=username, sync_status=Voucher.SYNCED)
        PaymentSplit.objects.create(voucher=v, mode=PaymentSplit.CREDIT, amount=b["due"])
        made["bills"] += 1
    return made
