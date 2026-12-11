"""GSTR-2A / 2B reconciliation: match what suppliers filed (the portal's JSON) with the purchases in the books.

Reads the portal's JSON in either layout:
  GSTR-2A   {"b2b": [{"ctin", "trdnm", "inv": [{"inum", "idt", "val", "itms": [{"itm_det": {"txval", "iamt", "camt", "samt", "csamt"}}]}]}]}
  GSTR-2B   {"data": {"docdata": {"b2b": [{"ctin", "trdnm", "inv": [{"inum", "dt", "val", "items": [{"txval", "igst", ...}]}]}]}}}
Invoices are matched on supplier GSTIN + invoice number (case, spaces, dashes and leading zeros ignored).
Credit / debit notes in the file are listed in ``notes`` but not matched.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from core.calc import ZERO
from vouchers.models import Voucher

TOLERANCE = Decimal("1.00")  # rupees: invoice value and tax may differ by this much (rounding)


class ReconcileError(Exception):
    pass


def _dec(x) -> Decimal:
    try:
        return Decimal(str(x if x not in (None, "") else 0)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return ZERO


def _date(s) -> dt.date | None:
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return dt.datetime.strptime(str(s).strip(), fmt).date()
        except (ValueError, TypeError):
            continue
    return None


def norm_invoice(no: str) -> str:
    """'INV-0012', 'inv 12', 'INV/012' -> 'INV12'."""
    s = re.sub(r"[^A-Z0-9]", "", (no or "").upper())
    return re.sub(r"(?<![0-9])0+(?=[0-9])", "", s)


@dataclass
class PortalInvoice:
    gstin: str
    name: str
    number: str
    date: dt.date | None
    value: Decimal
    taxable: Decimal
    igst: Decimal
    cgst: Decimal
    sgst: Decimal
    cess: Decimal

    @property
    def key(self):
        return (self.gstin, norm_invoice(self.number))

    @property
    def tax(self):
        return self.igst + self.cgst + self.sgst


def parse_portal(raw: bytes | str) -> tuple[list[PortalInvoice], int]:
    """Invoices of the b2b section, and the number of credit / debit notes found (not matched)."""
    try:
        doc = json.loads(raw if isinstance(raw, str) else raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        raise ReconcileError("This is not a JSON file. Download the JSON from the GST portal (GSTR-2A or GSTR-2B).")
    if not isinstance(doc, dict):
        raise ReconcileError("This JSON file isn't a GSTR-2A / 2B download.")
    node = doc
    for key in ("data", "docdata"):
        if isinstance(node.get(key), dict):
            node = node[key]
    b2b = node.get("b2b")
    if not isinstance(b2b, list):
        raise ReconcileError("No supplier invoices (b2b) found in this file.")
    out = []
    for sup in b2b:
        if not isinstance(sup, dict):
            continue
        gstin = (sup.get("ctin") or "").strip().upper()
        for inv in sup.get("inv") or []:
            if not isinstance(inv, dict):
                continue
            taxable = igst = cgst = sgst = cess = ZERO
            for it in inv.get("itms") or inv.get("items") or []:
                d = it.get("itm_det", it) if isinstance(it, dict) else {}
                taxable += _dec(d.get("txval"))
                igst += _dec(d.get("iamt", d.get("igst")))
                cgst += _dec(d.get("camt", d.get("cgst")))
                sgst += _dec(d.get("samt", d.get("sgst")))
                cess += _dec(d.get("csamt", d.get("cess")))
            out.append(PortalInvoice(gstin, sup.get("trdnm") or sup.get("tradeName") or "", str(inv.get("inum") or inv.get("inv_no") or ""),
                                     _date(inv.get("idt") or inv.get("dt")), _dec(inv.get("val")), taxable, igst, cgst, sgst, cess))
    notes = sum(len(s.get("nt") or []) for s in (node.get("cdnr") or []) if isinstance(s, dict))
    return out, notes


@dataclass
class Match:
    portal: PortalInvoice | None
    book: Voucher | None
    diff_value: Decimal = ZERO
    diff_tax: Decimal = ZERO


@dataclass
class Result:
    matched: list = field(default_factory=list)
    differs: list = field(default_factory=list)
    only_portal: list = field(default_factory=list)
    only_books: list = field(default_factory=list)
    notes: int = 0
    d_from: dt.date | None = None
    d_to: dt.date | None = None

    @property
    def itc_portal_only(self):
        return sum((m.portal.tax for m in self.only_portal), ZERO)

    @property
    def itc_books_only(self):
        return sum((m.book.tax_total for m in self.only_books), ZERO)


def reconcile(company, invoices: list[PortalInvoice], d_from=None, d_to=None) -> Result:
    """Match the portal's invoices with the company's purchases between two dates (default: the file's own range)."""
    dates = [i.date for i in invoices if i.date]
    d_from = d_from or (min(dates) if dates else None)
    d_to = d_to or (max(dates) if dates else None)
    res = Result(d_from=d_from, d_to=d_to)
    books = {}
    if d_from and d_to:
        qs = Voucher.objects.filter(company=company, vtype=Voucher.PURCHASE, status=Voucher.ACTIVE,
                                    date__gte=d_from, date__lte=d_to).exclude(party_gstin="")
        for v in qs:
            books.setdefault((v.party_gstin.upper(), norm_invoice(v.supplier_invoice_no)), []).append(v)
    used = set()
    for inv in sorted(invoices, key=lambda i: (i.gstin, i.date or dt.date.min, i.number)):
        cands = [v for v in books.get(inv.key, []) if v.id not in used]
        if not cands:
            res.only_portal.append(Match(inv, None))
            continue
        v = min(cands, key=lambda x: abs(x.total - inv.value))
        used.add(v.id)
        m = Match(inv, v, v.total - inv.value, v.tax_total - inv.tax)
        (res.matched if abs(m.diff_value) <= TOLERANCE and abs(m.diff_tax) <= TOLERANCE else res.differs).append(m)
    for vs in books.values():
        for v in vs:
            if v.id not in used:
                res.only_books.append(Match(None, v))
    res.only_books.sort(key=lambda m: (m.book.party_gstin, m.book.date))
    return res
