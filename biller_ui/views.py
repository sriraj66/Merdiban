"""Counter billing screens. Everything reads/writes the local SQLite DB — no network needed."""
import json
from uuid import UUID
from decimal import Decimal as D

from django.conf import settings
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.calc import d
from masters.models import Item, Ledger, price_for
from masters.views import company_required
from core.paging import paginate
from core.safe import safe_date, safe_get
from sync.biller import enqueue_party, local_stock, retry_failed
from sync.models import BalanceSnapshot, BillerState, Outbox
from vouchers.models import Voucher, VoucherLine
from vouchers.services import (
    BillError, bill_to_form_data, cancel_voucher, compute, create_voucher, edit_voucher, purchase_price,
)

from . import printing


MASTER_TERMINAL = "M"  # bills entered in Accounts on the Master (admins)


def _on_master() -> bool:
    return settings.MERDIBAN_MODE == "master"


def _terminal_code():
    if _on_master():
        return MASTER_TERMINAL
    return BillerState.get().terminal_code or "T0"


def _may(request, action: str) -> bool:
    """Admin (Setup > Counters) decides whether billers may edit / cancel saved bills on this counter.
    On the Master only admins get in at all, and they may always."""
    if _on_master():
        return request.user.is_superuser
    term = BillerState.get().terminal
    return term.may(request.user, action) if term else True


def _own(v: Voucher) -> bool:
    """A bill can be changed only where it was made: counter bills on their counter, Accounts bills
    (M) on the Master — the Master never sends bills back to a counter."""
    return v.terminal_code == _terminal_code()


def _not_here(v: Voucher) -> str:
    return f"{v.number} was made on counter {v.terminal_code} — edit or cancel it there."


def _stock(item_ids) -> dict:
    """Stock as this program knows it, in each item's own unit. A pack sold from a bulk item (old software's
    stock item) shows the bulk stock turned into packs."""
    ids = [str(i) for i in item_ids]
    packs = {str(i.id): i for i in Item.objects.filter(pk__in=ids, stock_item__isnull=False).select_related("stock_item")}
    units = {k: it.stock_unit() for k, it in packs.items()}
    raw = _raw_stock(set(ids) | {str(t.id) for t, _ in units.values()})
    out = {i: raw.get(i, D("0")) for i in ids}
    for k, (target, factor) in units.items():
        out[k] = (raw.get(str(target.id), D("0")) / factor).quantize(D("0.001")) if factor else D("0")
    return out


def _raw_stock(item_ids) -> dict:
    """Stock as this program knows it: the counter's snapshot + its own bills, or the Master's ledger."""
    if not _on_master():
        return local_stock(item_ids)
    from django.db.models import Sum

    from posting.models import StockMovement

    ids = [str(i) for i in item_ids]
    stock = {str(i.id): i.opening_stock for i in Item.objects.filter(pk__in=ids)}
    for r in StockMovement.objects.filter(item_id__in=ids).values("item_id").annotate(q=Sum("qty")):
        stock[str(r["item_id"])] = stock.get(str(r["item_id"]), D("0")) + r["q"]
    return {i: stock.get(i, D("0")) for i in ids}


def _balances(company, ledgers) -> dict:
    """{ledger_id: obj with .balance and .as_of} — the Master's own books, or the counter's last snapshot."""
    if not _on_master():
        return {b.ledger_id: b for b in BalanceSnapshot.objects.filter(company=company, ledger__in=ledgers)}
    from types import SimpleNamespace

    from reports.services import ledger_balances

    now, ids = timezone.now(), {getattr(l, "id", l) for l in ledgers}
    return {k: SimpleNamespace(balance=v, as_of=now)
            for k, v in ledger_balances(company, timezone.localdate()).items() if k in ids}


NOT_ALLOWED = {"edit": "Editing saved bills is turned off for this counter — ask the admin.",
               "cancel": "Cancelling bills is turned off for this counter — ask the admin."}


def _vtype(value):
    return value if value in Voucher.TRADE else Voucher.SALE


TITLES = {Voucher.SALE: ("Bill", "New bill"), Voucher.PURCHASE: ("Purchase", "New purchase"),
          Voucher.SALE_RETURN: ("Sales return", "New sales return"),
          Voucher.PURCHASE_RETURN: ("Purchase return", "New purchase return")}


def _item_json(item: Item, party, stock, vtype=Voucher.SALE):
    if vtype in Voucher.SUPPLIER_SIDE:
        rate, rate1, rule = purchase_price(item)
    else:
        p = price_for(item, party)
        rate, rate1, rule = p.rate, p.rate1, p.rule
    return {
        "id": str(item.id), "code": item.code, "part_no": item.part_no, "name": item.name,
        "tamil_name": item.tamil_name, "uom": item.uom, "gst_pct": str(item.gst_pct), "decimals": item.decimals,
        "rate": str(rate), "rate1": str(rate1), "rule": rule, "stock": str(stock),
        "cost": str(item.cost_rate) if vtype == Voucher.SALE else "0",  # below-cost warning (without tax)
    }


def _stock_excluding(company, item_ids, edit_id=None):
    """Stock on this counter. While editing a bill, its own saved quantities are given back,
    because the screen is about to replace them (otherwise editing double-counts and goes minus)."""
    stock = _stock(item_ids)
    if edit_id:
        v = Voucher.objects.filter(pk=edit_id, company=company).prefetch_related("lines").first()
        if v and not v.is_cancelled:
            mapped = v.stock_effect()  # in the units of the item whose stock moves
            packs = set(Item.objects.filter(pk__in=list(stock), stock_item__isnull=False).values_list("id", flat=True))
            for item_id in stock:
                if UUID(item_id) in packs:  # a pack: give back its own lines, in packs
                    q = sum((l.qty * (1 if l.direction == VoucherLine.IN else -1)
                             for l in v.lines.all() if str(l.item_id) == item_id), D("0"))
                    stock[item_id] -= q
                elif item_id in mapped:
                    stock[item_id] -= d(mapped[item_id])
    return stock


def _party(request_or_id):
    return safe_get(Ledger, request_or_id)


def _body(request):
    try:
        return json.loads(request.body or b"{}")
    except ValueError:
        return {}


@company_required
def billing(request, vtype=Voucher.SALE):
    company = request.company
    edit = None
    if request.GET.get("edit"):
        v = safe_get(Voucher, request.GET["edit"], company=company, vtype__in=Voucher.TRADE, gst_entry=False)
        if v is None or v.is_cancelled:  # (a GST entry has no items: it is edited on the GST Entry screen)
            return redirect("biller:bills")
        if not _may(request, "edit") or not _own(v):
            from django.contrib import messages

            messages.error(request, NOT_ALLOWED["edit"] if _own(v) else _not_here(v))
            return redirect("biller:bills")
        edit = bill_to_form_data(v)
        if v.party_id:  # full customer details for the header (mobile, city, group, balance)
            edit["party"] = _party_json(v.party, _balances(company, [v.party_id]).get(v.party_id))
        vtype = v.vtype
    banks = Ledger.objects.filter(klass="BANK", is_active=True).order_by("name")
    return render(request, "biller/billing.html", {
        "today": timezone.localdate().isoformat(),
        "banks": banks,
        "default_bank": company.default_bank_id,
        "edit": edit,
        "include_tax_default": company.include_tax_default if vtype in (Voucher.SALE, Voucher.SALE_RETURN) else False,
        "round_off_default": company.round_off_default,
        "vtype": vtype,
        "is_purchase": vtype in Voucher.SUPPLIER_SIDE,  # supplier screens: supplier invoice fields
        "is_return": vtype in Voucher.RETURNS,
        "title": TITLES[vtype][0], "new_title": TITLES[vtype][1],
        "prints": vtype in (Voucher.SALE, Voucher.SALE_RETURN),
        "eway_limit": company.eway_limit, "warn_below_cost": company.warn_below_cost,
    })


def purchase(request):
    return billing(request, Voucher.PURCHASE)  # billing() already checks login + company


def sales_return(request):
    return billing(request, Voucher.SALE_RETURN)


def purchase_return(request):
    return billing(request, Voucher.PURCHASE_RETURN)


@company_required
def api_bill_lookup(request):
    """Return screen: load the original bill by its number (this program's own bills), with what is left to
    return on each line."""
    vtype = _vtype(request.GET.get("vtype"))
    original = Voucher.RETURN_OF.get(vtype)
    number = request.GET.get("number", "").strip()
    if not original or not number:
        return JsonResponse({"error": "Type the original bill number"}, status=400)
    qs = Voucher.objects.filter(company=request.company, vtype=original, status=Voucher.ACTIVE, gst_entry=False)
    v = (qs.filter(number__iexact=number).first() or qs.filter(number__iendswith="/" + number.lstrip("0").zfill(6))
         .order_by("-date").first() or qs.filter(supplier_invoice_no__iexact=number).order_by("-date").first())
    if v is None:
        return JsonResponse({"error": f"No active {'purchase' if original == Voucher.PURCHASE else 'bill'} "
                                      f"“{number}” in {request.company.code} on this computer"}, status=404)
    returned = {}
    for l in VoucherLine.objects.filter(voucher__against=v, voucher__status=Voucher.ACTIVE):
        returned[l.item_id] = returned.get(l.item_id, D("0")) + l.qty
    lines = []
    for l in v.lines.select_related("item"):
        left = l.qty - returned.get(l.item_id, D("0"))
        returned[l.item_id] = max(D("0"), returned.get(l.item_id, D("0")) - l.qty)
        if left > 0:
            lines.append({"item_id": str(l.item_id), "code": l.item_code, "name": l.item_name, "qty": str(left),
                          "sold": str(l.qty), "rate": str(l.rate), "rate1": str(l.rate1), "rule": l.rule})
    party = None
    if v.party_id:
        party = _party_json(v.party, _balances(request.company, [v.party_id]).get(v.party_id))
    return JsonResponse({"id": str(v.id), "number": v.number, "date": v.date.strftime("%d-%m-%Y"),
                         "total": str(v.total), "include_tax": v.include_tax, "party": party, "lines": lines,
                         "on_credit": any(p.mode == "CREDIT" and p.amount for p in v.payments.all())})


@company_required
def api_item(request):
    item = Item.lookup(request.company, request.GET.get("code", ""))
    if item is None:
        return JsonResponse({"error": "Item not found"}, status=404)
    edit = safe_get(Voucher, request.GET.get("edit"), company=request.company)
    stock = _stock_excluding(request.company, [item.id], edit.id if edit else None)[str(item.id)]
    return JsonResponse(_item_json(item, _party(request.GET.get("party")), stock, _vtype(request.GET.get("vtype"))))


@company_required
def api_items_search(request):
    q = request.GET.get("q", "").strip()
    qs = Item.objects.filter(company=request.company, is_active=True)
    if q:
        qs = qs.filter(Q(code__istartswith=q) | Q(part_no__iexact=q) | Q(name__icontains=q) |
                       Q(thanglish__icontains=q) | Q(tamil_name__icontains=q))
    try:
        limit = max(1, min(int(request.GET.get("limit", 30)), 50))
    except ValueError:
        limit = 30
    exact = [i for i in qs if q and (i.code.lower() == q.lower() or i.part_no.lower() == q.lower())]
    items = exact + [i for i in qs.order_by("code")[:limit] if i not in exact]
    edit = safe_get(Voucher, request.GET.get("edit"), company=request.company)
    stock = _stock_excluding(request.company, [i.id for i in items], edit.id if edit else None)
    party, vtype = _party(request.GET.get("party")), _vtype(request.GET.get("vtype"))
    rates = {i.id: _item_json(i, party, 0, vtype)["rate"] for i in items}  # the price this bill would get
    return JsonResponse({"results": [
        {"label": f"{i.code}  {i.name}",
         "sub": f"{i.tamil_name}  ·  available {stock[str(i.id)].normalize():f} {i.uom}  ·  ₹{D(rates[i.id]):.2f}",
         "rate": rates[i.id],
         "value": i.code,
         # for the live suggestions under the code box
         "id": str(i.id), "code": i.code, "part_no": i.part_no, "name": i.name, "uom": i.uom,
         "stock": str(stock[str(i.id)]), "exact": i in exact}
        for i in items]})


@company_required
def api_parties_search(request):
    q = request.GET.get("q", "").strip()
    qs = Ledger.objects.filter(is_active=True, klass__in=["CUSTOMERS", "SUPPLIERS"])
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(mobile__startswith=q) | Q(code__iexact=q) | Q(city__istartswith=q))
    parties = list(qs.order_by("name")[:30])
    bals = _balances(request.company, parties)
    results = [{"label": "Cash bill (no customer)", "sub": "walk-in", "value": None}] if not q else []
    for p in parties:
        b = bals.get(p.id)
        sub = " · ".join(x for x in [p.mobile, p.city, f"bal ₹{b.balance}" if b else ""] if x)
        results.append({"label": p.name, "sub": sub, "value": _party_json(p, b)})
    return JsonResponse({"results": results})


def _party_json(p: Ledger, bal=None):
    return {"id": str(p.id), "name": p.name, "mobile": p.mobile, "city": p.city, "gstin": p.gstin,
            "group": p.price_group.name if p.price_group_id else "",
            "balance": str(bal.balance) if bal else None,
            "balance_as_of": timezone.localtime(bal.as_of).strftime("%d-%m %H:%M") if bal else None}


@company_required
@require_POST
def api_party_create(request):
    data = _body(request)
    name = (data.get("name") or "").strip()
    if not name:
        return JsonResponse({"error": "Name is required"}, status=400)
    mobile = (data.get("mobile") or "").strip()
    if mobile:
        existing = Ledger.objects.filter(mobile=mobile, klass__in=["CUSTOMERS", "SUPPLIERS"]).first()
        if existing:
            return JsonResponse({"party": _party_json(existing), "existing": True})
    led = Ledger(name=name[:120], mobile=mobile[:15], city=(data.get("city") or "")[:60],
                 gstin=(data.get("gstin") or "").strip().upper()[:15], address1=(data.get("address1") or "")[:150],
                 klass="SUPPLIERS" if data.get("supplier") else "CUSTOMERS", created_on=_terminal_code())
    if led.gstin:
        led.gst_type, led.state_code = "REGULAR", led.gstin[:2]
    led.save()
    if not _on_master():  # a new customer made on the Master reaches counters with the next pull
        enqueue_party(led)
    return JsonResponse({"party": _party_json(led)})


@company_required
@require_POST
def api_preview(request):
    data = _body(request)
    edit = safe_get(Voucher, data.get("edit_id"), company=request.company)
    keep = ([l.item_id for l in edit.lines.all()] + ([edit.party_id] if edit.party_id else [])) if edit else []
    try:
        comp = compute(request.company, data, _vtype(data.get("vtype")), keep)
    except BillError as e:
        return JsonResponse({"error": e.message, "field": e.field}, status=400)
    stock = _stock_excluding(request.company, [l["item"].id for l in comp.lines], edit.id if edit else None)
    return JsonResponse({
        "lines": [{
            "item_id": str(l["item"].id), "code": l["item"].code, "name": l["item"].name, "gst_pct": str(l["item"].gst_pct),
            "qty": str(l["qty"]), "rate": str(l["rate"]), "rate1": str(l["rate1"]), "rule": l["rule"],
            "amount": str(l["amount"]), "taxable": str(l["taxable"]), "stock": str(stock[str(l["item"].id)]),
            "stock_override": l["stock_override"],
        } for l in comp.lines],
        "totals": comp.totals,
        "inter_state": comp.inter_state,
    })


@company_required
@require_POST
def api_save(request):
    data = _body(request)
    try:
        if data.get("edit_id"):
            if not _may(request, "edit"):
                return JsonResponse({"error": NOT_ALLOWED["edit"]}, status=403)
            v = safe_get(Voucher, data["edit_id"], company=request.company, vtype__in=Voucher.TRADE, gst_entry=False)
            if v is None:  # counters edit sales and purchases only
                return JsonResponse({"error": "This bill was not found on this counter"}, status=400)
            if not _own(v):
                return JsonResponse({"error": _not_here(v)}, status=403)
            v = edit_voucher(v, data, terminal_code=_terminal_code(), username=request.user.username,
                             reason=data.get("reason", ""))
        else:
            v = create_voucher(request.company, _vtype(data.get("vtype")), data, terminal_code=_terminal_code(),
                               username=request.user.username)
    except BillError as e:
        return JsonResponse({"error": e.message, "field": e.field}, status=400)
    # Sales bills and credit notes print at once (raw ESC/POS here, or by the page for "browser");
    # purchases and purchase returns don't print.
    printed = printing.print_bill(v) if v.vtype in (Voucher.SALE, Voucher.SALE_RETURN) else True
    return JsonResponse({"id": str(v.id), "number": v.number, "total": str(v.total), "printed": printed,
                         "print_url": reverse("biller:print", args=[v.id])})


@company_required
def bills(request):
    day = safe_date(request.GET.get("date"), timezone.localdate())
    vtype = request.GET.get("type", "")
    qs = (Voucher.objects.filter(company=request.company, date=day).select_related("party")
          .exclude(gst_entry=True).exclude(vtype=Voucher.TCS_BILL)  # those have their own screens (Transaction / Bill menus)
          .prefetch_related("payments").order_by("-created_at"))
    if vtype in Voucher.TRADE:
        qs = qs.filter(vtype=vtype)
    page = paginate(request, qs)
    # why a bill hasn't reached the Master yet (latest outbox row per bill) — only for the bills on this page
    refused, waiting = {}, {}
    on_page = [b.id for b in page]
    for o in Outbox.objects.filter(doc_type="voucher", doc_id__in=on_page).exclude(status=Outbox.SENT):
        (refused if o.status == Outbox.FAILED else waiting)[o.doc_id] = o.last_error
    page.object_list = [(b, refused.get(b.id), waiting.get(b.id)) for b in page.object_list]
    return render(request, "biller/bills.html", {"page": page, "day": day.isoformat(), "vtype": vtype,
                                                 "may_edit": _may(request, "edit"), "may_cancel": _may(request, "cancel"),
                                                 "here": _terminal_code(), "on_master": _on_master(),
                                                 "failed_total": Outbox.objects.filter(status=Outbox.FAILED).count()})


@company_required
@require_POST
def retry(request):
    from django.contrib import messages

    n = retry_failed()
    messages.success(request, f"{n} bill(s) will be sent to the Master again.")
    return redirect("biller:bills")


@company_required
@require_POST
def cancel(request, pk):
    v = get_object_or_404(Voucher, pk=pk, company=request.company, vtype__in=Voucher.TRADE)
    if not _may(request, "cancel") or not _own(v):
        from django.contrib import messages

        messages.error(request, NOT_ALLOWED["cancel"] if _own(v) else _not_here(v))
        return redirect("biller:bills")
    try:
        cancel_voucher(v, terminal_code=_terminal_code(), username=request.user.username,
                    reason=request.POST.get("reason", "")[:200])
    except BillError as e:
        from django.contrib import messages

        messages.error(request, e.message)
    return redirect("biller:bills")


@company_required
def print_bill(request, pk):
    v = get_object_or_404(Voucher.objects.prefetch_related("lines", "payments").select_related("company", "party"),
                          pk=pk, company=request.company, vtype__in=(Voucher.SALE, Voucher.SALE_RETURN), gst_entry=False)
    return render(request, "biller/receipt.html", printing.bill_context(v, request.GET.get("auto") == "1",
                                                                        request.GET.get("format")))


def status(request):
    s = BillerState.get()
    refused = Outbox.objects.filter(status=Outbox.FAILED).order_by("id").first()
    return JsonResponse({"online": s.online, "state": s.sync_state, "pending": s.pending_count, "error": s.last_error,
                         "failed": s.failed_count, "failed_reason": refused.last_error if refused else "",
                         "last_ok": timezone.localtime(s.last_ok_at).strftime("%H:%M:%S") if s.last_ok_at else None})


@company_required
def search(request):
    """Ctrl+K on the counter: menus, then this company's bills and purchases (number, customer, amount)."""
    q = request.GET.get("q", "").strip()
    ql = q.lower()
    screens = [("New bill", reverse("biller:billing"), "F1", "sale invoice"),
               ("New purchase", reverse("biller:purchase"), "F7", "buy supplier"),
               ("Today's bills & purchases", reverse("biller:bills"), "F6", "list edit cancel reprint"),
               ("Switch company", reverse("choose_company"), "F2", "change")]
    results = [{"label": n, "sub": k, "value": u, "group": "Menus"} for n, u, k, w in screens
               if not q or ql in n.lower() or any(x.startswith(ql) for x in w.split())]
    if q:
        vq = Q(number__icontains=q) | Q(party_name__icontains=q) | Q(supplier_invoice_no__iexact=q)
        try:
            amount = D(q.replace(",", "").lstrip("₹"))
            if amount.is_finite() and amount > 0:
                vq |= Q(total=amount)
        except ArithmeticError:
            pass
        for v in Voucher.objects.filter(vq, company=request.company, vtype__in=Voucher.TRADE).order_by(
                "-date", "-created_at")[:15]:
            sub = " · ".join(x for x in [v.get_vtype_display(), v.date.strftime("%d-%m-%Y"),
                                         v.party_name or ("Cash bill" if v.vtype == Voucher.SALE else "Cash purchase"),
                                         f"₹{v.total}", "CANCELLED" if v.is_cancelled else ""] if x)
            url = (reverse("biller:print", args=[v.id]) if v.vtype in (Voucher.SALE, Voucher.SALE_RETURN)
                   else f"{reverse('biller:bills')}?date={v.date.isoformat()}")
            results.append({"label": v.number, "sub": sub, "value": url, "group": "Bills & purchases"})
    return JsonResponse({"results": results})
