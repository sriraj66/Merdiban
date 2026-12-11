"""GST reports for one company and a date range (usually one month).

Built from the stored bill lines (each line already carries its GST %, taxable value and tax),
so the reports always agree with the bills. Cancelled bills are left out of the values and
listed in the document summary.

Sales returns (credit notes): to a registered customer -> CDNR (table 9B); to an unregistered customer
against an inter-state bill above the B2C-large limit -> CDNUR; any other unregistered return is netted
off B2C small, as the portal expects. Returns always reduce the HSN summary and GSTR-3B 3.1(a).
Purchase returns (debit notes) reduce the input tax credit in GSTR-3B.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from decimal import Decimal

from core.calc import ZERO, state_from_gstin
from vouchers.models import Voucher, VoucherLine

Z2 = Decimal("0.00")  # shows as 0.00, not 0, when a section is empty
B2CL_LIMIT = Decimal("100000")  # inter-state B2C invoice above this goes to B2C Large (GSTR-1 table 5)

STATES = {
    "01": "Jammu & Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh", "05": "Uttarakhand",
    "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim",
    "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur", "15": "Mizoram", "16": "Tripura", "17": "Meghalaya",
    "18": "Assam", "19": "West Bengal", "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh",
    "24": "Gujarat", "26": "Dadra & Nagar Haveli and Daman & Diu", "27": "Maharashtra", "29": "Karnataka", "30": "Goa",
    "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry", "35": "Andaman & Nicobar Islands",
    "36": "Telangana", "37": "Andhra Pradesh", "38": "Ladakh", "97": "Other Territory",
}


def state_name(code: str) -> str:
    return f"{code}-{STATES.get(code, '?')}" if code else ""


@dataclass
class Tax:
    taxable: Decimal = Z2
    igst: Decimal = Z2
    cgst: Decimal = Z2
    sgst: Decimal = Z2

    def add(self, line, sign=1):
        self.taxable += sign * line.taxable
        self.igst += sign * line.igst
        self.cgst += sign * line.cgst
        self.sgst += sign * line.sgst

    @property
    def tax(self):
        return self.igst + self.cgst + self.sgst

    @property
    def total(self):
        return self.taxable + self.tax


def _vouchers(company, d_from, d_to, vtype):
    return Voucher.objects.filter(company=company, vtype=vtype, date__gte=d_from, date__lte=d_to)


def _lines(company, d_from, d_to, vtype):
    return (VoucherLine.objects.filter(voucher__in=_vouchers(company, d_from, d_to, vtype).filter(status=Voucher.ACTIVE))
            .select_related("voucher", "voucher__party", "item").order_by("voucher__date", "voucher__number", "sno"))


def _hsn_qty(l) -> tuple[Decimal, str]:
    """Quantity and unit for the HSN summary. Like the old program it is in the base unit — qty x the item's formula
    (litres) — when the item has a formula; otherwise the line's own qty and unit."""
    if l.item_id and l.item.formula:
        return l.item.litres(l.qty), "LTR"
    return l.qty, l.uom


def _hsn_add(hsn: OrderedDict, v: Voucher, l, sign: int = 1):
    """One line into the HSN summary, kept apart for registered (B2B) and unregistered (B2C) customers, as the
    portal's table 12 and the old program do."""
    qty, uqc = _hsn_qty(l)
    kind = "B2B" if v.party_gstin else "B2C"
    h = hsn.setdefault((kind, l.hsn or "-", uqc, l.gst_pct), {
        "kind": kind, "hsn": l.hsn or "-", "uqc": uqc, "rate": l.gst_pct, "desc": (l.item_name or "")[:30],
        "qty": ZERO, "tax": Tax()})
    h["qty"] += sign * qty
    h["tax"].add(l, sign)


def _pos(v: Voucher, company) -> str:
    """Place of supply as it was when the bill was made (snapshot on the bill), else our own state (walk-in).
    Intra / inter-state always comes from the bill itself (v.inter_state), never from today's data."""
    if v.party_state:
        return v.party_state
    if v.inter_state and v.party_id:  # very old bill without a snapshot
        return v.party.state_code or state_from_gstin(v.party.gstin) or company.state_code
    return company.state_code


@dataclass
class GSTR1:
    b2b: list = field(default_factory=list)  # one row per invoice + rate
    b2cl: list = field(default_factory=list)
    b2cs: list = field(default_factory=list)  # grouped by place of supply + rate
    hsn: list = field(default_factory=list)
    docs: list = field(default_factory=list)
    cdnr: list = field(default_factory=list)  # credit notes to registered customers
    cdnur: list = field(default_factory=list)  # credit notes to unregistered, against B2C-large bills
    totals: Tax = field(default_factory=Tax)


def gstr1(company, d_from, d_to) -> GSTR1:
    out = GSTR1()
    b2b: OrderedDict = OrderedDict()
    b2cl: OrderedDict = OrderedDict()
    b2cs: OrderedDict = OrderedDict()
    hsn: OrderedDict = OrderedDict()
    for l in _lines(company, d_from, d_to, Voucher.SALE):
        v = l.voucher
        gstin = v.party_gstin
        pos = _pos(v, company)
        if gstin:
            row = b2b.setdefault((v.id, l.gst_pct), {"gstin": gstin, "name": v.party_name, "number": v.number,
                                                      "date": v.date, "value": v.total, "pos": state_name(pos),
                                                      "rate": l.gst_pct, "tax": Tax()})
        elif v.inter_state and v.total > B2CL_LIMIT:
            row = b2cl.setdefault((v.id, l.gst_pct), {"number": v.number, "date": v.date, "value": v.total,
                                                       "pos": state_name(pos), "rate": l.gst_pct, "tax": Tax()})
        else:
            row = b2cs.setdefault((pos, l.gst_pct, v.inter_state), {"pos": state_name(pos), "rate": l.gst_pct,
                                                      "type": "Inter-state" if v.inter_state else "Intra-state",
                                                      "tax": Tax()})
        row["tax"].add(l)
        if l.item_id or l.hsn:  # a GST entry without an HSN / SAC code has no row in the HSN summary
            _hsn_add(hsn, v, l)
        out.totals.add(l)
    cdnr: OrderedDict = OrderedDict()
    cdnur: OrderedDict = OrderedDict()
    for l in _lines(company, d_from, d_to, Voucher.SALE_RETURN):
        v = l.voucher
        pos = _pos(v, company)
        base = {"number": v.number, "date": v.date, "value": v.total, "pos": state_name(pos), "rate": l.gst_pct,
                "against": v.against_number, "against_date": v.against.date if v.against_id else None,
                "tax": Tax()}
        if v.party_gstin:
            row = cdnr.setdefault((v.id, l.gst_pct), dict(base, gstin=v.party_gstin, name=v.party_name))
        elif v.inter_state and v.against_id and v.against.total > B2CL_LIMIT:
            row = cdnur.setdefault((v.id, l.gst_pct), dict(base, type="B2CL"))
        else:  # net off B2C small
            row = b2cs.setdefault((pos, l.gst_pct, v.inter_state), {"pos": state_name(pos), "rate": l.gst_pct,
                                                      "type": "Inter-state" if v.inter_state else "Intra-state",
                                                      "tax": Tax()})
            row["tax"].add(l, -1)
            row = None
        if row is not None:
            row["tax"].add(l)
        _hsn_add(hsn, v, l, -1)
        out.totals.add(l, -1)
    out.b2b, out.b2cl, out.b2cs, out.hsn = list(b2b.values()), list(b2cl.values()), list(b2cs.values()), list(hsn.values())
    out.cdnr, out.cdnur = list(cdnr.values()), list(cdnur.values())

    # Document summary (table 13): number range per series, how many, how many cancelled
    series: OrderedDict = OrderedDict()
    docs = Voucher.objects.filter(company=company, vtype__in=(Voucher.SALE, Voucher.SALE_RETURN), date__gte=d_from,
                                  date__lte=d_to).order_by("vtype", "is_estimate", "terminal_code", "seq")
    for v in docs:
        key = (v.vtype, v.terminal_code, v.is_estimate)
        name = f"{company.code}/{v.terminal_code}" + (" (credit notes)" if v.vtype == Voucher.SALE_RETURN else "") + (
            " (estimates)" if v.is_estimate else "")
        s = series.setdefault(key, {"series": name, "kind": "Credit notes" if v.vtype == Voucher.SALE_RETURN
                                    else "Invoices for outward supply", "from": v.number, "to": v.number,
                                    "count": 0, "cancelled": 0})
        s["to"] = v.number
        s["count"] += 1
        s["cancelled"] += 1 if v.is_cancelled else 0
    for s in series.values():
        s["net"] = s["count"] - s["cancelled"]
    out.docs = list(series.values())
    return out


@dataclass
class GSTR3B:
    outward: Tax = field(default_factory=Tax)  # 3.1(a) taxable outward supplies
    nil_rated: Decimal = Z2  # 3.1(c) 0 % lines
    inter_unreg: list = field(default_factory=list)  # 3.2 inter-state to unregistered, by state
    itc: Tax = field(default_factory=Tax)  # 4(A)(5) all other ITC (from purchases)

    @property
    def payable(self) -> dict:
        return {"igst": self.outward.igst - self.itc.igst, "cgst": self.outward.cgst - self.itc.cgst,
                "sgst": self.outward.sgst - self.itc.sgst}


def gstr3b(company, d_from, d_to) -> GSTR3B:
    out = GSTR3B()
    inter: OrderedDict = OrderedDict()
    for l in _lines(company, d_from, d_to, Voucher.SALE):
        if l.gst_pct == 0:
            out.nil_rated += l.taxable
            continue
        out.outward.add(l)
        v = l.voucher
        pos = _pos(v, company)
        if v.inter_state and not v.party_gstin:
            inter.setdefault(pos, Tax()).add(l)
    for l in _lines(company, d_from, d_to, Voucher.SALE_RETURN):  # credit notes reduce outward supplies
        if l.gst_pct == 0:
            out.nil_rated -= l.taxable
            continue
        out.outward.add(l, -1)
        v = l.voucher
        if v.inter_state and not v.party_gstin:
            inter.setdefault(_pos(v, company), Tax()).add(l, -1)
    out.inter_unreg = [{"pos": state_name(k), "tax": t} for k, t in inter.items()]
    for l in _lines(company, d_from, d_to, Voucher.PURCHASE):
        out.itc.add(l)
    for l in _lines(company, d_from, d_to, Voucher.PURCHASE_RETURN):  # debit notes reverse the credit taken
        out.itc.add(l, -1)
    return out


def register(company, d_from, d_to, vtype) -> tuple[list, Tax]:
    """Sales or purchase register: one row per bill (cancelled shown, with zero values)."""
    rows, total = [], Tax()
    qs = _vouchers(company, d_from, d_to, vtype).select_related("party").order_by("date", "number")
    for v in qs:
        t = Tax(v.taxable, v.igst, v.cgst, v.sgst) if not v.is_cancelled else Tax()
        rows.append({"v": v, "gstin": v.party_gstin, "tax": t,
                     "total": ZERO if v.is_cancelled else v.total})
        total.taxable += t.taxable
        total.igst += t.igst
        total.cgst += t.cgst
        total.sgst += t.sgst
    return rows, total


# --------------------------------------------------------------------------- GSTR-1 JSON (portal offline tool)
UQC = {"NOS": "NOS", "BOX": "BOX", "KGS": "KGS", "LTR": "LTR", "TIN": "OTH"}


def _r2(x) -> float:
    return float(Decimal(x).quantize(Decimal("0.01")))


def _itm(n, rate, t: Tax, inter: bool, b2cl=False) -> dict:
    det = {"txval": _r2(t.taxable), "rt": _r2(rate), "iamt": _r2(t.igst), "csamt": 0.0}
    if not b2cl and not inter:
        det.update(camt=_r2(t.cgst), samt=_r2(t.sgst))
    return {"num": n, "itm_det": det}


def gstr1_json(company, r: GSTR1, d_from) -> dict:
    """GSTR-1 in the GST portal's JSON layout, to load into the offline tool and check before filing.
    Covers B2B, B2C large, B2C small, credit notes (CDNR / CDNUR), HSN summary and documents issued."""
    code = lambda pos: pos.split("-")[0]  # noqa: E731  ("33-Tamil Nadu" -> "33")
    out = {"gstin": company.gstin, "fp": d_from.strftime("%m%Y"), "version": "GST3.1.6", "hash": "hash"}

    def invoices(rows, key):
        groups: OrderedDict = OrderedDict()
        for x in rows:
            inv = groups.setdefault(x["number"], {"x": x, "items": []})
            inv["items"].append(x)
        out_rows: OrderedDict = OrderedDict()
        for num, g in groups.items():
            x = g["x"]
            inter = code(x["pos"]) != company.state_code
            doc = {key[0]: num, key[1]: x["date"].strftime("%d-%m-%Y"), "val": _r2(x["value"]), "pos": code(x["pos"]),
                   "itms": [_itm(i + 1, it["rate"], it["tax"], inter, key == ("inum", "idt", "b2cl"))
                            for i, it in enumerate(g["items"])]}
            yield x, doc

    b2b: OrderedDict = OrderedDict()
    for x, doc in invoices(r.b2b, ("inum", "idt")):
        doc.update(rchrg="N", inv_typ="R")
        b2b.setdefault(x["gstin"], []).append(doc)
    out["b2b"] = [{"ctin": k, "inv": v} for k, v in b2b.items()]
    b2cl: OrderedDict = OrderedDict()
    for x, doc in invoices(r.b2cl, ("inum", "idt", "b2cl")):
        b2cl.setdefault(doc.pop("pos"), []).append(doc)
    out["b2cl"] = [{"pos": k, "inv": v} for k, v in b2cl.items()]
    out["b2cs"] = [{"sply_ty": "INTER" if x["type"] == "Inter-state" else "INTRA", "pos": code(x["pos"]), "typ": "OE",
                    "rt": _r2(x["rate"]), "txval": _r2(x["tax"].taxable), "iamt": _r2(x["tax"].igst),
                    "camt": _r2(x["tax"].cgst), "samt": _r2(x["tax"].sgst), "csamt": 0.0}
                   for x in r.b2cs if x["tax"].taxable]
    cdnr: OrderedDict = OrderedDict()
    for x, doc in invoices(r.cdnr, ("nt_num", "nt_dt")):
        doc.update(ntty="C", rchrg="N", inv_typ="R")
        cdnr.setdefault(x["gstin"], []).append(doc)
    out["cdnr"] = [{"ctin": k, "nt": v} for k, v in cdnr.items()]
    out["cdnur"] = []
    for x, doc in invoices(r.cdnur, ("nt_num", "nt_dt")):
        doc.update(typ="B2CL", ntty="C")
        out["cdnur"].append(doc)
    def hsn_rows(kind):
        rows = [x for x in r.hsn if x["kind"] == kind]
        return [{"num": i + 1, "hsn_sc": x["hsn"], "user_desc": x["desc"], "uqc": UQC.get(x["uqc"], "OTH"),
                 "qty": float(x["qty"]), "rt": _r2(x["rate"]), "txval": _r2(x["tax"].taxable),
                 "iamt": _r2(x["tax"].igst), "camt": _r2(x["tax"].cgst), "samt": _r2(x["tax"].sgst), "csamt": 0.0}
                for i, x in enumerate(rows)]
    out["hsn"] = {"hsn_b2b": hsn_rows("B2B"), "hsn_b2c": hsn_rows("B2C")}  # table 12 is split by customer type
    by_kind: OrderedDict = OrderedDict()
    for x in r.docs:
        by_kind.setdefault(5 if x.get("kind") == "Credit notes" else 1, []).append(x)
    out["doc_issue"] = {"doc_det": [{"doc_num": k, "docs": [
        {"num": i + 1, "from": x["from"], "to": x["to"], "totnum": x["count"], "cancel": x["cancelled"],
         "net_issue": x["net"]} for i, x in enumerate(v)]} for k, v in by_kind.items()]}
    for k in ("b2b", "b2cl", "b2cs", "cdnr", "cdnur"):
        if not out[k]:
            del out[k]
    return out
