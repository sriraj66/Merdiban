"""Bill printing.

Backends (settings.MERDIBAN_PRINTER["backend"]):
- "browser"        : the billing page prints the receipt page; run Chrome/Edge with --kiosk-printing
                     and it prints silently to the default printer (no dialog). Default.
- "escpos-network" : raw ESC/POS over TCP 9100 (python-escpos needed).
- "escpos-usb"     : raw ESC/POS over USB (python-escpos needed).
- "file"           : writes the text receipt to var/print/ (testing).

Layouts (Setup > Companies > Print): 80 mm thermal, A5 half page, A4 full page — with logo, address, phone,
GSTIN, FSSAI, the customer's address / GSTIN / ship-to, vehicle and e-way bill no, HSN, a GST summary by rate,
discount and other charges, amount in words, bank details, footer message and 1–3 copies
(ORIGINAL / DUPLICATE / TRIPLICATE). The client's own sample (Q10) can still change the details.
"""
from __future__ import annotations

import logging

from django.conf import settings

log = logging.getLogger(__name__)
WIDTH = 42  # characters on 80 mm paper, font A


def doc_title(v) -> str:
    if v.is_estimate:
        return "ESTIMATION"
    if v.vtype == "SALE_RETURN":
        return "CREDIT NOTE"
    return "TAX INVOICE"


def gst_summary(v) -> list[dict]:
    """Taxable value and tax per GST rate on one bill (printed under the lines)."""
    rows: dict = {}
    for l in v.lines.all():
        r = rows.setdefault(l.gst_pct, {"rate": l.gst_pct, "taxable": 0, "cgst": 0, "sgst": 0, "igst": 0})
        for k in ("taxable", "cgst", "sgst", "igst"):
            r[k] += getattr(l, k)
    out = [rows[k] for k in sorted(rows)]
    for r in out:
        r["tax"] = r["cgst"] + r["sgst"] + r["igst"]
    return out


def bill_context(v, auto=False, fmt=None) -> dict:
    from core.words import rupees_in_words

    c = v.company
    fmt = fmt if fmt in ("80MM", "A5", "A4") else c.print_format
    copies = ["ORIGINAL", "DUPLICATE", "TRIPLICATE"][:max(1, min(c.print_copies or 1, 3))]
    if fmt == "80MM":
        copies = copies[:1] if len(copies) == 1 else copies  # each copy on its own cut
    lines = list(v.lines.select_related("item"))
    slips = []
    if c.print_counter_slips:  # old software: bill sorted by item counter with "COUNTER :" headers + a slip each
        lines.sort(key=lambda l: ((l.item.counter if l.item_id else "") or "", l.sno))
        groups: dict = {}
        for l in lines:
            groups.setdefault((l.item.counter if l.item_id else "") or "", []).append(l)
        slips = [{"counter": k or "—", "lines": g} for k, g in groups.items()]
    return {"v": v, "c": c, "auto": auto, "fmt": fmt, "copies": copies, "title": doc_title(v),
            "summary": gst_summary(v), "words": rupees_in_words(v.total), "party": v.party,
            "tamil": c.print_tamil, "lines": lines, "slips": slips if len(slips) > 1 or (slips and slips[0]["counter"] != "—") else [],
            "estimate": v.is_estimate}


def text_receipt(v) -> str:
    c = v.company
    out = [c.name.center(WIDTH), (c.address or c.city).center(WIDTH)]
    if c.phone:
        out.append(f"Ph: {c.phone}".center(WIDTH))
    if c.gstin:
        out.append(f"GSTIN: {c.gstin}".center(WIDTH))
    if c.fssai_no:
        out.append(f"FSSAI: {c.fssai_no}".center(WIDTH))
    out += ["-" * WIDTH, ("CANCELLED" if v.is_cancelled else doc_title(v)).center(WIDTH)]
    out.append(f"No: {v.number}"[:WIDTH])
    out.append(f"Date: {v.date:%d-%m-%Y}   {v.payment_label}")
    out.append(f"To: {v.party_name or 'Cash bill'}"[:WIDTH])
    out.append("-" * WIDTH)
    out.append(f"{'Item':<20}{'Qty':>6}{'Rate':>8}{'Amt':>8}")
    for l in v.lines.all():
        out.append(l.item_name[:WIDTH])
        out.append(f"{'':<20}{l.qty.normalize():>6f}{l.rate:>8.2f}{l.amount:>8.2f}")
    out.append("-" * WIDTH)
    out.append(f"{'Taxable':<30}{v.taxable:>12.2f}")
    if v.igst:
        out.append(f"{'IGST':<30}{v.igst:>12.2f}")
    else:
        out.append(f"{'CGST':<30}{v.cgst:>12.2f}")
        out.append(f"{'SGST':<30}{v.sgst:>12.2f}")
    if v.discount:
        out.append(f"{'Discount':<30}{-v.discount:>12.2f}")
    if v.other_charges:
        out.append(f"{'Other charges':<30}{v.other_charges:>12.2f}")
    if v.tcs_amount:
        out.append(f"{'TCS':<30}{v.tcs_amount:>12.2f}")
    if v.round_off:
        out.append(f"{'Round off':<30}{v.round_off:>12.2f}")
    out.append(f"{'TOTAL':<30}{v.total:>12.2f}")
    for p in v.payments.all():
        out.append(f"  {p.get_mode_display():<28}{p.amount:>12.2f}")
    if v.vehicle_no:
        out.append(f"Vehicle: {v.vehicle_no}")
    out += ["-" * WIDTH, (c.bill_footer or "Thank you").center(WIDTH), ""]
    return "\n".join(out)


def print_bill(v) -> bool:
    """Returns True when the server printed it (raw backends). False = the page should print."""
    cfg = getattr(settings, "MERDIBAN_PRINTER", {"backend": "browser"})
    backend = cfg.get("backend", "browser")
    if backend == "browser":
        return False
    text = text_receipt(v)
    try:
        if backend == "file":
            folder = settings.VAR_DIR / "print"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{v.number.replace('/', '_')}.txt").write_text(text, encoding="utf-8")
            return True
        from escpos import printer  # optional dependency

        if backend == "escpos-network":
            p = printer.Network(cfg["host"])
        elif backend == "escpos-usb":
            p = printer.Usb(int(cfg["usb_vendor"], 16), int(cfg["usb_product"], 16))
        else:
            raise ValueError(f"unknown printer backend {backend}")
        p.text(text)
        p.cut()
        p.close()
        return True
    except Exception:  # noqa: BLE001 — a printer problem must never lose the bill; reprint from Bills
        log.exception("printing %s failed", v.number)
        return False
