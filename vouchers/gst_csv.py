"""Import GST invoices from a CSV (Excel: File > Save as > CSV) as GST entries — the old "Sales / Purchase conversion from XL".

One row = one invoice, without items. Columns (header row required, any order, extra columns ignored):

  type          SALE or PURCHASE (S / P also fine)
  date          DD-MM-YYYY, YYYY-MM-DD or DD/MM/YYYY
  invoice_no    their invoice number (purchases) / our own invoice number (sales)
  party_gstin   looked up in the ledgers; if not found the invoice is kept with this GSTIN and name
  party_name    ledger name (when there is no GSTIN) or the name to keep
  account       the ledger the taxable value is booked to; blank = the Sales / Purchase ledger
  taxable       taxable value
  gst_pct       GST rate; or give cgst / sgst / igst amounts instead
  cgst, sgst, igst, hsn, mode (CASH / BANK / CREDIT), narration   — optional

Every row is checked first and nothing is saved unless all rows are fine. Importing the same file again makes no
duplicates: an invoice already entered is reported, not entered twice.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
from dataclasses import dataclass, field
from decimal import Decimal

from django.db import transaction

from masters.models import Ledger, system_ledger
from vouchers.models import Voucher
from vouchers.services import BillError, _gst_entry_parts, create_gst_entry

MAX_ROWS = 2000
COLUMNS = ["type", "date", "invoice_no", "party_gstin", "party_name", "account", "taxable", "gst_pct", "cgst", "sgst",
           "igst", "hsn", "mode", "narration"]
SAMPLE = [["PURCHASE", "05-12-2026", "R-114", "33AAAPK1234A1Z5", "Kumar Estates", "Shop rent", "25000", "18", "", "", "", "997212", "CREDIT", "December rent"],
          ["SALE", "06-12-2026", "C-21", "", "Walk-in customer", "Commission received", "8000", "12", "", "", "", "9983", "CASH", ""]]


@dataclass
class Row:
    n: int
    side: str = ""
    data: dict = field(default_factory=dict)
    error: str = ""
    total: Decimal = Decimal("0")
    label: str = ""


def _date(s: str) -> dt.date:
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return dt.datetime.strptime(s.strip(), fmt).date()
        except ValueError:
            continue
    raise BillError(f"Date “{s}” should be DD-MM-YYYY")


def _side(s: str) -> str:
    s = (s or "").strip().upper()
    if s in ("SALE", "S", "SALES"):
        return Voucher.SALE
    if s in ("PURCHASE", "P", "PURCHASES"):
        return Voucher.PURCHASE
    raise BillError("type must be SALE or PURCHASE")


def read_rows(raw: bytes | str) -> list[dict]:
    text = raw if isinstance(raw, str) else raw.decode("utf-8-sig", errors="replace")
    sample = text[:2000]
    delim = ";" if sample.count(";") > sample.count(",") else ("\t" if sample.count("\t") > sample.count(",") else ",")
    rdr = csv.DictReader(io.StringIO(text), delimiter=delim)
    if not rdr.fieldnames:
        raise BillError("The file is empty")
    rdr.fieldnames = [(f or "").strip().lower().replace(" ", "_") for f in rdr.fieldnames]
    missing = [c for c in ("type", "date", "taxable") if c not in rdr.fieldnames]
    if missing:
        raise BillError("Missing column(s): " + ", ".join(missing) + ". Download the template for the layout.")
    rows = [{k: (v or "").strip() for k, v in r.items() if k} for r in rdr if any((v or "").strip() for v in r.values())]
    if len(rows) > MAX_ROWS:
        raise BillError(f"More than {MAX_ROWS} rows — split the file")
    return rows


def _party(gstin: str, name: str):
    led = None
    if gstin:
        led = Ledger.objects.filter(gstin__iexact=gstin, klass__in=("CUSTOMERS", "SUPPLIERS"), is_active=True).first()
    if led is None and name:
        led = Ledger.objects.filter(name__iexact=name, klass__in=("CUSTOMERS", "SUPPLIERS"), is_active=True).first()
    return led


def _prepare(company, side: str, r: dict) -> dict:
    day = _date(r.get("date", ""))
    party = _party(r.get("party_gstin", ""), r.get("party_name", ""))
    acct_name = r.get("account", "")
    if acct_name:
        account = Ledger.objects.filter(name__iexact=acct_name, is_active=True).first()
        if account is None:
            raise BillError(f"No ledger named “{acct_name}” — create it first (Ledgers) or leave the account blank")
    else:
        account = system_ledger("SALES" if side == Voucher.SALE else "PURCHASE")
    invoice = r.get("invoice_no", "")
    narration = r.get("narration", "")
    data = {"date": day.isoformat(), "party_id": str(party.id) if party else "", "ledger_id": str(account.id),
            "taxable": r.get("taxable", ""), "gst_pct": r.get("gst_pct", ""), "cgst": r.get("cgst", ""),
            "sgst": r.get("sgst", ""), "igst": r.get("igst", ""), "hsn": r.get("hsn", ""),
            "mode": (r.get("mode") or ("CREDIT" if party else "CASH")).upper(), "round_off": "1",
            "narration": (f"Inv {invoice}" + (f" · {narration}" if narration else "")) if (invoice and side == Voucher.SALE) else narration}
    if not party:
        data["party_name"], data["gstin"] = r.get("party_name", ""), r.get("party_gstin", "")
    if side == Voucher.PURCHASE:
        data["supplier_invoice_no"] = invoice
        data["supplier_invoice_date"] = day.isoformat()
    return data


def _duplicate(company, side: str, data: dict, r: dict) -> str | None:
    """The voucher number if this invoice was entered before."""
    qs = Voucher.objects.filter(company=company, vtype=side, gst_entry=True, status=Voucher.ACTIVE)
    inv = r.get("invoice_no", "")
    if not inv:
        return None
    gstin = (r.get("party_gstin") or "").upper()
    if side == Voucher.PURCHASE:
        qs = qs.filter(supplier_invoice_no__iexact=inv)
    else:
        qs = qs.filter(narration__istartswith=f"Inv {inv}")
    if gstin:
        qs = qs.filter(party_gstin__iexact=gstin)
    elif r.get("party_name"):
        qs = qs.filter(party_name__iexact=r["party_name"])
    v = qs.first()
    return v.number if v else None


def check(company, raw) -> list[Row]:
    """Check every row without saving anything."""
    rows, seen = [], set()
    for n, r in enumerate(read_rows(raw), start=2):  # row 1 is the header
        row = Row(n)
        try:
            row.side = _side(r.get("type", ""))
            row.data = _prepare(company, row.side, r)
            key = (row.side, r.get("invoice_no", "").upper(), (r.get("party_gstin") or r.get("party_name") or "").upper())
            if r.get("invoice_no") and key in seen:
                raise BillError(f"Invoice {r['invoice_no']} appears twice in this file")
            seen.add(key)
            old = _duplicate(company, row.side, row.data, r)
            if old:
                raise BillError(f"Already entered as {old} — skipped")
            p = _gst_entry_parts(company, row.side, row.data)
            row.total = p.total
            row.label = f"{r.get('invoice_no', '')} · {r.get('party_name') or r.get('party_gstin') or 'cash'}"
        except BillError as e:
            row.error = e.message
        rows.append(row)
    return rows


@transaction.atomic
def apply(company, raw, username: str, terminal_code: str = "M") -> list[Voucher]:
    """Enter every row, or none: the first bad row stops the import and nothing is kept."""
    made = []
    for row in check(company, raw):
        if row.error:
            raise BillError(f"Row {row.n}: {row.error}")
        made.append(create_gst_entry(company, row.side, row.data, terminal_code=terminal_code, username=username))
    return made
