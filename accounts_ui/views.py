"""Accounts screens on the Master (opened in a browser from any LAN machine)."""
import datetime as dt
from decimal import Decimal

from django.db import transaction

from django.contrib import messages
from django.db.models import Count, Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from urllib.parse import urlencode
from django.utils import timezone

from core.paging import paginate
from core.safe import safe_date, safe_get
from masters.context import companies_for
from masters.models import Item, Ledger, Recipe, RecipeLine, Terminal
from masters.views import company_required
from reports import services as rep
from vouchers.models import PaymentSplit, Voucher, VoucherLine
from vouchers.services import (
    BillError, cancel_voucher, create_adjustment, create_conversion, create_day_entry, open_bills, settles,
)

from .forms import ItemForm, LedgerForm


def _date(value, default):
    return safe_date(value, default)


@company_required
def dashboard(request):
    from reports import dashboard as dash

    c, today = request.company, timezone.localdate()
    active = Voucher.objects.filter(company=c, date=today, status=Voucher.ACTIVE)
    bills = active.filter(vtype=Voucher.SALE)  # only sales bills count as "bills" / "sales"
    purchases = active.filter(vtype=Voucher.PURCHASE)
    pays = PaymentSplit.objects.filter(voucher__in=bills).values("mode").annotate(s=Sum("amount"))
    by_mode = {p["mode"]: p["s"] for p in pays}
    book = rep.day_book([c], today)  # cash in hand: same numbers as the Day Book
    terminals = Terminal.objects.prefetch_related("companies").all()
    counts = dict(bills.values_list("terminal_code").annotate(n=Count("id")))  # this company, active bills

    # charts: last 7 / 30 / 90 days, compared with the same length of time just before
    rng = request.GET.get("range") if request.GET.get("range") in dash.RANGES else "30"
    n = dash.RANGES[rng]
    tr = dash.trend(c, today, n)
    before = dash.trend(c, today - dt.timedelta(days=n), n)
    start = today - dt.timedelta(days=n - 1)
    split = dash.payment_split(c, start, today)
    owe_us, we_owe = dash.receivable(c, today)
    yesterday = Voucher.objects.filter(company=c, date=today - dt.timedelta(days=1), status=Voucher.ACTIVE,
                                       vtype=Voucher.SALE).aggregate(s=Sum("total"))["s"] or 0
    sales_total = bills.aggregate(s=Sum("total"))["s"] or 0
    dues, debtors, creditors = dash.top_dues(c, today)
    mtd, mtd_before = dash.month_to_date(c, today)
    chart = {"labels": tr["labels"], "sales": [str(x) for x in tr["sales"]], "purchases": [str(x) for x in tr["purchases"]],
             "cash": [str(x) for x in tr["cash"]],
             "split": {"labels": ["Cash", "Bank / UPI", "Credit (pay later)"],
                       "values": [str(split[k]) for k in ("CASH", "BANK", "CREDIT")]}}
    return render(request, "accounts/dashboard.html", {
        "today": today,
        "bill_count": bills.count(),
        "sales_total": sales_total,
        "sales_vs_yesterday": dash.pct_change(Decimal(sales_total), Decimal(yesterday)),
        "purchase_count": purchases.count(),
        "purchase_total": purchases.aggregate(s=Sum("total"))["s"] or 0,
        "day_entry_count": active.filter(vtype=Voucher.DAY_ENTRY).count(),
        "book": book,
        "by_mode": by_mode,
        "terminals": [(t, counts.get(t.code, 0)) for t in terminals],
        "conflicts": Voucher.objects.filter(company=c, conflict=True).count(),
        "overrides": VoucherLine.objects.filter(voucher__company=c, voucher__date=today, stock_override=True,
                                                voucher__status=Voucher.ACTIVE).count(),
        "range": rng, "ranges": list(dash.RANGES), "trend": tr,
        "trend_change": dash.pct_change(tr["sales_total"], before["sales_total"]),
        "split": split, "split_total": sum(split.values(), Decimal("0")),
        "top_items": dash.top_items(c, start, today), "owe_us": owe_us, "we_owe": we_owe,
        "recent": dash.recent(c), "chart": chart,
        "top_customers": dash.top_customers(c, start, today),
        "top_dues": dues, "debtors": debtors, "creditors": creditors,
        "mtd": mtd, "mtd_change": dash.pct_change(mtd, mtd_before),
        "negatives": sum(1 for r in rep.stock_report(c) if r.closing < 0),
    })


# --------------------------------------------------------------------------- items
@company_required
def items(request):
    q = request.GET.get("q", "").strip()
    qs = Item.objects.filter(company=request.company)
    if q:
        qs = qs.filter(Q(code__istartswith=q) | Q(part_no__iexact=q) | Q(name__icontains=q) | Q(thanglish__icontains=q))
    return render(request, "accounts/items.html", {"page": paginate(request, qs.order_by("code")), "q": q})


@company_required
def item_edit(request, pk=None):
    obj = get_object_or_404(Item, pk=pk, company=request.company) if pk else None
    form = ItemForm(request.POST or None, instance=obj, company=request.company)
    if request.method == "POST" and form.is_valid():
        item = form.save()
        messages.success(request, f"Saved item {item.code} {item.name}")
        return redirect("accounts:items")
    return render(request, "accounts/item_form.html", {"form": form,
                                                       "title": f"Item {obj.code}" if obj else "New item",
                                                       "back": reverse("accounts:items")})


# --------------------------------------------------------------------------- ledgers
@company_required
def ledgers(request):
    q = request.GET.get("q", "").strip()
    klass = request.GET.get("klass", "")
    qs = Ledger.objects.filter(system_code__isnull=True)
    if klass:
        qs = qs.filter(klass=klass)
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(mobile__startswith=q) | Q(code__iexact=q) | Q(city__istartswith=q))
    page = paginate(request, qs.select_related("price_group").order_by("name"))
    return render(request, "accounts/ledgers.html", {"page": page, "q": q, "klass": klass, "classes": Ledger.CLASSES})


@company_required
def ledger_edit(request, pk=None):
    obj = get_object_or_404(Ledger, pk=pk, system_code__isnull=True) if pk else None
    form = LedgerForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        led = form.save()
        messages.success(request, f"Saved {led.name}")
        return redirect("accounts:ledgers")
    return render(request, "accounts/form.html", {"form": form, "title": obj.name if obj else "New ledger",
                                                  "back": reverse("accounts:ledgers")})


# --------------------------------------------------------------------------- vouchers (all types)
MASTER_TERMINAL = "M"  # vouchers entered in Accounts on the Master


@company_required
def vouchers(request):
    today = timezone.localdate()
    d_from, d_to = _date(request.GET.get("from"), today), _date(request.GET.get("to"), today)
    vtype = request.GET.get("type", Voucher.SALE)
    qs = (Voucher.objects.filter(company=request.company, date__gte=d_from, date__lte=d_to)
          .prefetch_related("payments").order_by("-date", "-created_at"))
    if vtype:
        qs = qs.filter(vtype=vtype)
    term = request.GET.get("terminal", "")
    if term:
        qs = qs.filter(terminal_code=term)
    if request.GET.get("conflict"):
        qs = qs.filter(conflict=True)
    active = qs.filter(status=Voucher.ACTIVE)
    by_type = []  # one total per kind — sales and money paid out must never be added together
    names = dict(Voucher.TYPES)
    for r in active.values("vtype").annotate(n=Count("id"), s=Sum("total")).order_by("vtype"):
        row = {"type": names.get(r["vtype"], r["vtype"]), "count": r["n"], "total": r["s"] or 0}
        if r["vtype"] == Voucher.DAY_ENTRY:
            dc = dict(VoucherLine.objects.filter(voucher__in=active.filter(vtype=Voucher.DAY_ENTRY))
                      .values_list("dc").annotate(s=Sum("amount")))
            row.update(received=dc.get("C", 0), paid=dc.get("D", 0))
        by_type.append(row)
    return render(request, "accounts/vouchers.html", {
        "by_type": by_type,
        "page": paginate(request, qs), "from": d_from, "to": d_to, "terminal": term, "vtype": vtype, "types": Voucher.TYPES,
        "terminals": [MASTER_TERMINAL] + list(Terminal.objects.values_list("code", flat=True)),
        "total": active.aggregate(s=Sum("total"))["s"] or 0,
    })


@company_required
def voucher_detail(request, pk):
    v = get_object_or_404(
        Voucher.objects.prefetch_related("lines__ledger", "lines__allocations__bill", "payments", "revisions",
                                         "postings__ledger", "stock_moves__item", "settlements__line__voucher"),
        pk=pk, company=request.company)
    litres = litres_balance(list(v.lines.all())) if v.vtype == Voucher.CONVERSION else None
    return render(request, "accounts/voucher_detail.html", {"v": v, "can_cancel": v.terminal_code == MASTER_TERMINAL,
                                                            "litres": litres})


@company_required
def voucher_cancel(request, pk):
    """Accounts can cancel what Accounts entered. Counter bills are cancelled on their counter (design §4.6)."""
    v = get_object_or_404(Voucher, pk=pk, company=request.company, terminal_code=MASTER_TERMINAL)
    if request.method == "POST":
        try:
            cancel_voucher(v, terminal_code=MASTER_TERMINAL, username=request.user.username,
                           reason=request.POST.get("reason", "")[:200])
            messages.success(request, f"{v.number} cancelled")
        except BillError as e:
            messages.error(request, e.message)
    return redirect("accounts:voucher", pk=v.pk)


@company_required
def resolve_conflict(request, pk):
    v = get_object_or_404(Voucher, pk=pk, company=request.company)
    if request.method == "POST":
        Voucher.objects.filter(pk=v.pk).update(conflict=False)
        messages.success(request, f"{v.number}: conflict marked as reviewed")
    return redirect("accounts:voucher", pk=v.pk)


# --------------------------------------------------------------------------- day entry
def _ledger_choices():
    out = []
    # Banks are allowed: CASH entry + bank line = cash deposited (D) or withdrawn (C).
    # Cash in hand is never a line — it is the other side of every CASH entry.
    for led in Ledger.objects.filter(is_active=True).exclude(system_code="CASH").order_by("name"):
        label = led.name + (f" – {led.city}" if led.city else "") + (f" [{led.code}]" if led.code else "")
        out.append({"id": str(led.id), "label": label, "klass": led.klass})
    return out


def day_entry_keys(company, ledgers) -> dict:
    """Company's Day Entry F-keys ("F1=SBI" per line, code or name) -> the ledger's label in the account list,
    like the old Day Book's F1, F3–F9 shortcuts. F2 stays "switch company"."""
    by_id = {l["id"]: l["label"] for l in ledgers}
    out = {}
    for line in (company.day_entry_keys or "").splitlines():
        key, _, target = line.partition("=")
        key, target = key.strip().upper(), target.strip()
        if not target or key not in {f"F{n}" for n in (1, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12)}:
            continue
        led = (Ledger.objects.filter(code__iexact=target, is_active=True).first()
               or Ledger.objects.filter(name__iexact=target, is_active=True).first()
               or Ledger.objects.filter(name__istartswith=target, is_active=True).order_by("name").first())
        if led and str(led.id) in by_id:
            out[key] = by_id[str(led.id)]
    return out


def _allocs(raw):
    import json

    try:
        data = json.loads(raw or "[]")
    except ValueError:
        return []
    return [a for a in data if isinstance(a, dict)] if isinstance(data, list) else []


@company_required
def day_entry(request):
    c = request.company
    banks = Ledger.objects.filter(klass="BANK", is_active=True).order_by("name")
    form = {"date": timezone.localdate().isoformat(), "entry_code": "CASH", "bank_ledger_id": str(c.default_bank_id or ""),
            "header": {}, "narration": "", "lines": []}
    if request.method == "POST":
        P = request.POST
        n = len(P.getlist("ledger_id"))
        allocs = P.getlist("alloc") + [""] * n  # older forms have no "alloc" column
        rows = zip(P.getlist("ledger_id"), P.getlist("ledger_label"), P.getlist("line_narration"),
                   P.getlist("amount"), P.getlist("dc"), P.getlist("qty"), allocs)
        lines = [{"ledger_id": lid, "label": lab, "narration": na, "amount": am, "dc": dc, "qty": q,
                  "allocations": _allocs(al), "alloc": al}
                 for lid, lab, na, am, dc, q, al in rows if (lid or am.strip())]
        form = {"date": P.get("date"), "entry_code": P.get("entry_code"), "bank_ledger_id": P.get("bank_ledger_id"),
                "header": {k: P.get(k, "") for k in ("name", "address", "city", "gstin")},
                "narration": P.get("narration", ""), "lines": lines}
        try:
            v = create_day_entry(c, form, terminal_code=MASTER_TERMINAL, username=request.user.username)
            messages.success(request, f"Saved {v.number} · ₹{v.total}")
            return redirect(f"{reverse('accounts:day_entry')}?date={v.date.isoformat()}")
        except BillError as e:
            messages.error(request, e.message)
    else:
        form["date"] = request.GET.get("date") or form["date"]
    rows = form["lines"] + [{}] * max(0, 6 - len(form["lines"]))
    day = _date(form["date"], timezone.localdate())
    recent = Voucher.objects.filter(company=c, vtype=Voucher.DAY_ENTRY, date=day).order_by("-created_at")
    ledgers = _ledger_choices()
    return render(request, "accounts/day_entry.html", {"form": form, "rows": rows, "banks": banks,
                                                       "ledgers": ledgers, "fkeys": day_entry_keys(c, ledgers),
                                                       "recent": paginate(request, recent, param="recent_page")})


@company_required
def day_entry_bills(request):
    """Day Entry: unpaid bills of the customer (money received, C) or supplier (money paid, D) on a line,
    oldest first, with what is still due on each and the items on the bill."""
    led = safe_get(Ledger, request.GET.get("ledger"))
    vtype = settles(led, request.GET.get("dc", "")) if led else None
    if vtype is None:
        return JsonResponse({"bills": [], "balance": None})
    bills = open_bills(request.company, led, vtype)
    bal = rep.ledger_balances(request.company, timezone.localdate()).get(led.id, 0)
    return JsonResponse({
        "kind": "sale" if vtype == Voucher.SALE else "purchase",
        "balance": f"₹{abs(bal):,.2f} {'Dr' if bal > 0 else 'Cr'}" if bal else "₹0.00",
        "bills": [{"id": b["id"], "number": b["number"], "date": b["date"].strftime("%d-%m-%Y"),
                   "total": str(b["total"]), "credit": str(b["credit"]), "settled": str(b["settled"]),
                   "due": str(b["due"]),
                   "items": [{"name": i["name"], "qty": f"{i['qty']:f}".rstrip("0").rstrip("."), "uom": i["uom"],
                              "amount": str(i["amount"])} for i in b["items"]]}
                  for b in bills],
    })


# --------------------------------------------------------------------------- recipes & conversion
def _item_choices(company, stock=None):
    stock = stock or {}
    return [{"id": str(i.id), "label": f"{i.code} {i.name}", "code": i.code, "formula": str(i.formula),
             "uom": i.uom, "stock": f"{stock[str(i.id)]:f}" if str(i.id) in stock else "",
             "recipe": hasattr(i, "recipe")}
            for i in Item.objects.filter(company=company, is_active=True).select_related("recipe").order_by("code")]



def litres_balance(lines):
    """Conversion check: litres used (OUT lines) vs litres made (IN lines), using each item's formula."""
    used = sum((l.item.litres(l.qty) for l in lines if l.direction == "OUT" and l.item_id), Decimal("0"))
    made = sum((l.item.litres(l.qty) for l in lines if l.direction == "IN" and l.item_id), Decimal("0"))
    loss = used - made
    pct = (loss / used * 100).quantize(Decimal("0.1")) if used else None
    return {"used": used, "made": made, "loss": loss, "pct": pct}


@company_required
def recipes(request):
    items = Item.objects.filter(company=request.company, is_active=True).select_related("recipe").order_by("code")
    return render(request, "accounts/recipes.html", {"items": paginate(request, items)})


@company_required
def recipe_edit(request, item_pk):
    item = get_object_or_404(Item, pk=item_pk, company=request.company)
    recipe = Recipe.objects.filter(item=item).first()
    error = None
    if request.method == "POST":
        P = request.POST
        rows = [(i, q) for i, q in zip(P.getlist("item_id"), P.getlist("qty")) if i and q.strip()]
        try:
            out_qty = Decimal(P.get("output_qty") or "0")
            parsed = [(safe_get(Item, i, company=request.company), Decimal(q)) for i, q in rows]
            if any(it is None for it, _ in parsed) or any(not q.is_finite() for _, q in parsed):
                raise ValueError
            if out_qty <= 0 or not parsed or any(q <= 0 for _, q in parsed):
                raise ValueError
            if any(it.pk == item.pk for it, _ in parsed):
                error = "A product can't be an input of its own recipe."
        except (ValueError, ArithmeticError, Item.DoesNotExist):
            error = "Enter the output quantity and at least one input with a quantity above 0."
        if not error:
            with transaction.atomic():
                recipe = recipe or Recipe(item=item)
                recipe.output_qty = out_qty
                recipe.save()
                RecipeLine.objects.filter(recipe=recipe).delete()
                for it, q in parsed:
                    RecipeLine.objects.create(recipe=recipe, item=it, qty=q)
            messages.success(request, f"Recipe saved for {item.code} {item.name}")
            return redirect("accounts:recipes")
        messages.error(request, error)
    lines = [{"item_id": str(l.item_id), "label": f"{l.item.code} {l.item.name}", "qty": l.qty}
             for l in (recipe.lines.select_related("item") if recipe else [])]
    return render(request, "accounts/recipe_edit.html", {
        "item": item, "recipe": recipe, "rows": lines + [{}] * max(0, 4 - len(lines)),
        "items": _item_choices(request.company),
    })


def _qty_or_zero(raw) -> Decimal:
    try:
        q = Decimal((raw or "").strip() or "0")
    except ArithmeticError:
        return Decimal("0")
    return q if q.is_finite() and Decimal("0") < q <= Decimal("1000000") else Decimal("0")


@company_required
def conversion(request):
    """Production: make one product from others, e.g. 5 × OIL 1L from a 10 L tin. Inputs come from the
    product's recipe when it has one; otherwise pick them — the qty used is worked out in litres from
    each item's Formula (litres per unit) and can be changed to what was really used."""
    c = request.company
    out_item = safe_get(Item, request.GET.get("item"), company=c)
    produce = _qty_or_zero(request.GET.get("qty"))
    inputs = []
    if out_item and produce > 0 and hasattr(out_item, "recipe"):
        r = out_item.recipe
        factor = produce / r.output_qty
        inputs = [{"item_id": str(l.item_id), "label": f"{l.item.code} {l.item.name}",
                   "qty": (l.qty * factor).quantize(Decimal("0.001")), "from_recipe": True}
                  for l in r.lines.select_related("item")]
    if request.method == "POST":
        P = request.POST
        lines = [{"item_id": P.get("out_item_id"), "qty": P.get("out_qty"), "direction": "IN"}]
        lines += [{"item_id": i, "qty": q, "direction": "OUT"}
                  for i, q in zip(P.getlist("item_id"), P.getlist("qty")) if i and q.strip()]
        try:
            # no GST on a conversion: stock moves between items, the tax is on the items' sale / purchase
            v = create_conversion(c, {"date": P.get("date"), "narration": P.get("narration", ""), "lines": lines},
                                  terminal_code=MASTER_TERMINAL, username=request.user.username)
            messages.success(request, f"Saved {v.number}")
            return redirect("accounts:voucher", pk=v.pk)
        except BillError as e:
            messages.error(request, e.message)
        # show what was typed again
        out_item = safe_get(Item, P.get("out_item_id"), company=c) or out_item
        produce = _qty_or_zero(P.get("out_qty")) or produce
        inputs = []
        for i, q in zip(P.getlist("item_id"), P.getlist("qty")):
            it = safe_get(Item, i, company=c)
            if it:
                inputs.append({"item_id": str(it.id), "label": f"{it.code} {it.name}", "qty": q})
    stock = rep_stock_map(c)
    for r in inputs:
        r["stock"] = stock.get(r["item_id"])
    return render(request, "accounts/conversion.html", {
        "out_item": out_item, "produce": produce, "inputs": inputs + [{}] * max(0, 3 - len(inputs)),
        "items": _item_choices(c, stock), "today": timezone.localdate().isoformat(),
        "out_stock": stock.get(str(out_item.id)) if out_item else None,
        "no_recipe": bool(out_item and not hasattr(out_item, "recipe")),
    })


def rep_stock_map(company):
    return {str(r.item.id): r.closing for r in rep.stock_report(company)}


# --------------------------------------------------------------------------- stock tally
@company_required
def stock_tally(request):
    c = request.company
    day = safe_date(request.POST.get("date") or request.GET.get("date"), timezone.localdate())
    if day > timezone.localdate():
        day = timezone.localdate()
    rows = rep.stock_report(c, upto=day)  # compare with the stock ON the tally date, not today
    if request.method == "POST":
        lines, bad = [], []
        for r in rows:
            raw = (request.POST.get(f"actual_{r.item.id}") or "").strip()
            if raw == "":
                continue
            try:
                actual = Decimal(raw)
                if not actual.is_finite() or actual < 0:
                    raise ArithmeticError
            except ArithmeticError:
                bad.append(r.item.code)
                continue
            diff = actual - r.closing
            if diff:
                lines.append({"item_id": str(r.item.id), "qty": abs(diff), "direction": "IN" if diff > 0 else "OUT"})
        if bad:
            messages.error(request, "Not a number for: " + ", ".join(bad))
        elif not lines:
            messages.success(request, "Stock matches — nothing to adjust.")
        else:
            try:
                v = create_adjustment(c, {"date": day.isoformat(), "narration": request.POST.get("narration", ""),
                                          "lines": lines}, terminal_code=MASTER_TERMINAL, username=request.user.username)
                messages.success(request, f"Stock adjusted: {v.number} ({len(lines)} item(s))")
                return redirect("accounts:voucher", pk=v.pk)
            except BillError as e:
                messages.error(request, e.message)
    return render(request, "accounts/stock_tally.html", {"rows": rows, "today": day.isoformat()})


# --------------------------------------------------------------------------- reports
@company_required
def day_book(request):
    day = _date(request.GET.get("date"), timezone.localdate())
    scope = request.GET.get("scope", "one")
    companies = list(companies_for(request)) if scope == "all" else [request.company]
    terminal = request.GET.get("terminal", "")
    terminals = [MASTER_TERMINAL] + list(Terminal.objects.values_list("code", flat=True))
    terminal = terminal if terminal in terminals else ""
    book = rep.day_book(companies, day, terminal)  # totals always from the whole day; only the rows are paged
    return render(request, "accounts/daybook.html", {"book": book, "rows": paginate(request, book.rows), "scope": scope,
                                                     "terminal": terminal, "terminals": terminals,
                                                     "prev": day - dt.timedelta(days=1), "next": day + dt.timedelta(days=1)})


@company_required
def statement(request):
    today = timezone.localdate()
    start = dt.date(today.year if today.month >= 4 else today.year - 1, 4, 1)
    d_from, d_to = _date(request.GET.get("from"), start), _date(request.GET.get("to"), today)
    ledger = safe_get(Ledger, request.GET.get("ledger"))
    st = rep.statement(ledger, request.company, d_from, d_to) if ledger else None
    all_ledgers = None
    if ledger is None:  # nothing chosen yet: list every ledger with its balance
        bal = rep.ledger_balances(request.company, d_to)
        all_ledgers = []
        order = ["CUSTOMERS", "SUPPLIERS", "CASH", "BANK", "EXPENSES", "INCOME", "SALES", "PURCHASE", "DUTIES",
                 "CAPITAL", "ASSETS", "OTHER"]  # most-used first
        lq = request.GET.get("q", "").strip()
        qs = Ledger.objects.filter(is_active=True)
        if lq:  # filtered on the server, so it searches every page, not only the one on screen
            qs = qs.filter(Q(name__icontains=lq) | Q(mobile__startswith=lq) | Q(city__istartswith=lq) | Q(code__iexact=lq))
        ledgers = sorted(qs, key=lambda l: (order.index(l.klass) if l.klass in order else 99, l.name.lower()))
        for l in ledgers:
            b = bal.get(l.id, 0)
            all_ledgers.append((l, abs(b), "Dr" if b > 0 else "Cr" if b < 0 else ""))
    rows = paginate(request, st.rows) if st else None
    brought_forward = None
    if rows is not None and rows.number > 1:  # later pages start from the balance carried from the page before
        first = rows.object_list[0]
        brought_forward = first.balance - first.debit + first.credit
    return render(request, "accounts/statement.html", {
        "st": st, "ledger": ledger, "from": d_from, "to": d_to, "q": request.GET.get("q", "").strip(),
        # each row carries its own running balance, so a page of a statement still reads correctly
        "rows": rows, "brought_forward": brought_forward,
        "all_ledgers": paginate(request, all_ledgers) if all_ledgers is not None else None,
    })


@company_required
def ledger_search(request):
    """Ledger picker: every ledger when the box is empty, filtered as you type. Shows class and balance."""
    q = request.GET.get("q", "").strip()
    qs = Ledger.objects.filter(is_active=True)
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(mobile__startswith=q) | Q(code__iexact=q) | Q(city__istartswith=q))
    bal = rep.ledger_balances(request.company, timezone.localdate())
    results = []
    for l in qs.order_by("name")[:1000]:
        b = bal.get(l.id, 0)
        money = f"₹{abs(b):,.2f} {'Dr' if b > 0 else 'Cr'}" if b else "₹0.00"
        sub = " · ".join(x for x in [l.get_klass_display(), l.mobile, l.city, money] if x)
        results.append({"label": l.name, "sub": sub, "value": str(l.id)})
    return JsonResponse({"results": results})


@company_required
def stock(request):
    upto = _date(request.GET.get("upto"), timezone.localdate())
    rows = rep.stock_report(request.company, upto)
    return render(request, "accounts/stock.html", {
        "rows": paginate(request, rows), "upto": upto,
        "groups": paginate(request, rep.grr_summary(rows), param="grr_page"),
        "value_ex": sum(r.value_ex for r in rows), "value_inc": sum(r.value_inc for r in rows),
        "value_sell": sum(r.value_sell for r in rows), "litres": sum(r.litres for r in rows),
    })


@company_required
def overrides(request):
    today = timezone.localdate()
    d_from, d_to = _date(request.GET.get("from"), today - dt.timedelta(days=7)), _date(request.GET.get("to"), today)
    lines = (VoucherLine.objects.filter(voucher__company=request.company, stock_override=True,
                                        voucher__status=Voucher.ACTIVE,
                                        voucher__date__gte=d_from, voucher__date__lte=d_to)
             .select_related("voucher").order_by("-voucher__date"))
    negatives = [r for r in rep.stock_report(request.company) if r.closing < 0]
    return render(request, "accounts/overrides.html", {"lines": paginate(request, lines), "negatives": negatives,
                                                       "from": d_from, "to": d_to})


# --------------------------------------------------------------------------- Ctrl+K / global search
@company_required
def search(request):
    """Ctrl+K box: a few of each kind (menus, ledgers, items, vouchers, setup), then "see all"."""
    from .search import KINDS, find

    q = request.GET.get("q", "").strip()
    found = find(request, q, limit=6 if q else None)
    names = dict(KINDS)
    results = [dict(r, group=names[k]) for k, _ in KINDS for r in found[k]]
    if q:
        results.append({"label": f"See all results for “{q}”", "sub": "Enter", "group": "",
                        "value": f"{reverse('accounts:search_all')}?{urlencode({'q': q})}", "all": True})
    return JsonResponse({"results": results})


@company_required
def search_all(request):
    """Every match for one search, grouped by kind."""
    from .search import KINDS, find

    q = request.GET.get("q", "").strip()
    found = find(request, q, limit=None) if q else {}
    groups = [(label, found.get(k, [])) for k, label in KINDS if found.get(k)]
    return render(request, "accounts/search_all.html", {"q": q, "groups": groups,
                                                        "count": sum(len(g) for _, g in groups)})
