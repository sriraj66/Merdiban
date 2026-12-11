"""GST Entry — a sales or purchase invoice entered without items (rent, repairs, services, a supplier invoice for
goods that are not stocked). Its taxable value is booked to a chosen account; the GST goes to the output / input GST
ledgers, so it shows in GSTR-1, GSTR-3B, the registers, the party's statement and Outstanding like any bill."""
from __future__ import annotations

from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from core.paging import paginate
from core.safe import safe_get
from masters.models import Ledger
from masters.views import company_required
from vouchers.models import Voucher
from vouchers.services import (GST_ENTRY_BAD_LEDGERS, GST_RATES, BillError, create_gst_entry, edit_gst_entry,
                               gst_entry_form_data, party_state)

from .views import MASTER_TERMINAL, _ledger_choices

FIELDS = ("date", "party_id", "party_name", "gstin", "ledger_id", "taxable", "gst_pct", "cgst", "sgst", "igst", "hsn",
          "supplier_invoice_no", "supplier_invoice_date", "narration", "mode", "bank_id")


def _accounts():
    """Accounts the value can be booked to: sales / income and purchase / expense heads, not cash, bank or GST."""
    qs = Ledger.objects.filter(is_active=True).exclude(klass__in=GST_ENTRY_BAD_LEDGERS + ("CUSTOMERS", "SUPPLIERS"))
    return [l for l in qs.order_by("klass", "name") if not l.system_code or l.system_code in ("SALES", "PURCHASE")]


@company_required
def gst_entry(request):
    c = request.company
    edit = safe_get(Voucher, request.GET.get("edit"), company=c, gst_entry=True, terminal_code=MASTER_TERMINAL)
    if edit is not None and edit.is_cancelled:
        edit = None
    if request.method == "POST":
        P = request.POST
        data = {k: P.get(k, "") for k in FIELDS}
        data["round_off"] = "1" if P.get("round_off") else "0"
        data["inter_state"] = "1" if P.get("inter_state") else ""
        side = P.get("side") if P.get("side") in (Voucher.SALE, Voucher.PURCHASE) else Voucher.SALE
        try:
            if edit is not None:
                v = edit_gst_entry(edit, data, terminal_code=MASTER_TERMINAL, username=request.user.username)
            else:
                v = create_gst_entry(c, side, data, terminal_code=MASTER_TERMINAL, username=request.user.username)
            messages.success(request, f"Saved {v.number} · ₹{v.total}")
            return redirect(reverse("accounts:gst_entry"))
        except BillError as e:
            messages.error(request, e.message)
        form = {**data, "side": edit.vtype if edit else side, "round_off": bool(P.get("round_off")),
                "inter_state": bool(P.get("inter_state"))}
    elif edit is not None:
        form = gst_entry_form_data(edit)
    else:
        form = {"side": Voucher.SALE if request.GET.get("side") != "PURCHASE" else Voucher.PURCHASE,
                "date": timezone.localdate().isoformat(), "mode": "CASH", "round_off": True, "gst_pct": "5"}
    banks = Ledger.objects.filter(klass="BANK", is_active=True).order_by("name")
    form.setdefault("bank_id", str(c.default_bank_id or ""))
    recent = (Voucher.objects.filter(company=c, gst_entry=True).select_related("party")
              .prefetch_related("lines__ledger").order_by("-date", "-created_at"))
    ledgers = _ledger_choices()
    party_label = next((l["label"] for l in ledgers if l["id"] == str(form.get("party_id") or "")), "")
    states = {str(l.id): party_state(l) for l in Ledger.objects.filter(is_active=True, klass__in=("CUSTOMERS", "SUPPLIERS"))
              if party_state(l)}
    return render(request, "accounts/gst_entry.html", {
        "form": form, "edit": edit, "accounts": _accounts(), "banks": banks, "ledgers": ledgers, "party_label": party_label,
        "states": states, "rates": [r.normalize() for r in GST_RATES], "recent": paginate(request, recent)})


# --------------------------------------------------------------------------- TCS entry (TCS only, no items)
@company_required
def tcs_entry(request):
    """TCS collected from a customer as a bill of its own — the old software's "TCS Entry" (series ST)."""
    from vouchers.services import create_tcs_bill, edit_tcs_bill, tcs_bill_form_data

    c = request.company
    edit = safe_get(Voucher, request.GET.get("edit"), company=c, vtype=Voucher.TCS_BILL, terminal_code=MASTER_TERMINAL)
    if edit is not None and edit.is_cancelled:
        edit = None
    if request.method == "POST":
        data = {k: request.POST.get(k, "") for k in ("date", "party_id", "amount", "mode", "bank_id", "narration")}
        try:
            if edit is not None:
                v = edit_tcs_bill(edit, data, terminal_code=MASTER_TERMINAL, username=request.user.username)
            else:
                v = create_tcs_bill(c, data, terminal_code=MASTER_TERMINAL, username=request.user.username)
            messages.success(request, f"Saved {v.number} · TCS ₹{v.total}")
            return redirect(reverse("accounts:tcs_entry"))
        except BillError as e:
            messages.error(request, e.message)
        form = data
    elif edit is not None:
        form = tcs_bill_form_data(edit)
    else:
        form = {"date": timezone.localdate().isoformat(), "mode": "CASH"}
    form.setdefault("bank_id", str(c.default_bank_id or ""))
    ledgers = [l for l in _ledger_choices() if l["klass"] == "CUSTOMERS"]
    party_label = next((l["label"] for l in ledgers if l["id"] == str(form.get("party_id") or "")), "")
    recent = Voucher.objects.filter(company=c, vtype=Voucher.TCS_BILL).select_related("party").order_by("-date", "-created_at")
    return render(request, "accounts/tcs_entry.html", {
        "form": form, "edit": edit, "ledgers": ledgers, "party_label": party_label,
        "banks": Ledger.objects.filter(klass="BANK", is_active=True).order_by("name"),
        "recent": paginate(request, recent)})
