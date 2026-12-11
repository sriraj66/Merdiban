"""Global search ("spotlight", Ctrl+K) on the Master: menus, ledgers, items, vouchers and setup records.

One function finds everything; the Ctrl+K box shows the first few of each kind and the full page
(/search/all/?q=…) shows all of them. Records of other companies are never shown (items and vouchers
belong to the current company; ledgers are common to all companies).
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django.contrib.auth import get_user_model
from django.db.models import Q
from django.urls import reverse

from masters.models import Company, Item, Ledger, Terminal
from vouchers.models import Voucher

# (label, url name, query string, words people may type for it)
SCREENS = [
    ("Dashboard", "accounts:dashboard", "", "home today"),
    ("Day Entry", "accounts:day_entry", "", "receipt payment cash credit cjo bank expense"),
    ("Day Book", "accounts:daybook", "", "cash book daybook report a.reports"),
    ("Account statement", "accounts:statement", "", "ledger balance outstanding"),
    ("Ledgers / customers", "accounts:ledgers", "", "supplier party bank expense"),
    ("New ledger", "accounts:ledger_new", "", "add customer supplier bank"),
    ("New sales bill", "biller:billing", "", "billing invoice sell f1"),
    ("New purchase", "biller:purchase", "", "buy supplier f7"),
    ("Today's bills & purchases", "biller:bills", "", "edit cancel reprint f6"),
    ("Sales bills", "accounts:vouchers", "?type=SALE", "invoice"),
    ("Purchases", "accounts:vouchers", "?type=PURCHASE", "buy"),
    ("All vouchers", "accounts:vouchers", "?type=", "entries"),
    ("Day entries list", "accounts:vouchers", "?type=DAY_ENTRY", ""),
    ("Conversions list", "accounts:vouchers", "?type=CONVERSION", "production"),
    ("Stock adjustments list", "accounts:vouchers", "?type=ADJUST", "tally"),
    ("Items / inventory", "accounts:items", "", "product"),
    ("New item", "accounts:item_new", "", "add product"),
    ("Production", "accounts:recipes", "", "recipe conversion packing"),
    ("Add conversion", "accounts:conversion", "", "production packing tin pouch"),
    ("Stock report", "accounts:stock", "", "closing stock litres grr"),
    ("Stock tally", "accounts:stock_tally", "", "count adjust"),
    ("Stock overrides & negative stock", "accounts:overrides", "", ""),
    ("GSTR-1", "accounts:gst", "?tab=gstr1", "gst return"),
    ("GSTR-3B", "accounts:gst", "?tab=gstr3b", "gst return"),
    ("HSN summary", "accounts:gst", "?tab=hsn", "gst"),
    ("Sales register", "accounts:gst", "?tab=sales", "gst"),
    ("Purchase register", "accounts:gst", "?tab=purchase", "gst"),
    ("Switch company", "choose_company", "", "change company f2"),
    # reports and screens carried over from the old software — its menu names are search words
    ("Trial Balance", "accounts:trial_balance", "", "tb tbnew a.reports final accounts"),
    ("Ledgers month by month", "accounts:ledger_months", "", "monthly grid trial balance subledger new sub ledger april"),
    ("Trial Balance — this year and last", "accounts:tb_compare", "", "tb comparison year compare previous"),
    ("Balance Sheet", "accounts:balance_sheet", "", "bs final accounts"),
    ("Profit & Loss", "accounts:profit_loss", "", "p&l trading pl report"),
    ("Ledger Statement", "accounts:statement", "", "account statement ledger report"),
    ("Ledger Print", "accounts:ledger_print", "", "print all ledgers general ledger ledger index"),
    ("Daybook Quick Search", "accounts:voucher_search", "", "find search amount narration"),
    ("Daily Cash Balance · Cash & bank book", "accounts:cash_book", "", "daily cash balance bank book cash book counter"),
    ("Sales register (bill-wise)", "accounts:bill_register", "", "sales purchase view bill wise register sales report"),
    ("Purchase register (bill-wise)", "accounts:bill_register", "?kind=purchases", "purchase report purchase view bill wise"),
    ("Tax Report", "accounts:tax_report", "", "tax report new gst compare month wise"),
    ("Sales by GST rate and month", "accounts:rate_month", "", "gsale compare gst sale compare rate month"),
    ("Item Sales Report", "accounts:sales_analysis", "", "item wise sales analysis cash sales"),
    ("Category Sales Report", "accounts:sales_analysis", "?by=klass", "category wise sales class"),
    ("Customer Sales Report", "accounts:sales_analysis", "?by=party", "customer wise sales"),
    ("Sales Statement · Day wise", "accounts:sales_analysis", "?by=day", "sales statement day wise"),
    ("Sales Statement · GST wise", "accounts:sales_analysis", "?by=rate", "gst wise sales statement"),
    ("HSN wise Sales", "accounts:sales_analysis", "?by=hsn", "hsn item wise"),
    ("Purchase Analysis Report", "accounts:party_month", "?kind=purchases", "supplier month wise purchase april"),
    ("Sales by party and month", "accounts:party_month", "", "customer month wise"),
    ("Stock for a period", "accounts:stock_period", "", "item stock bin card stock statement opening closing"),
    ("Category Stock", "accounts:stock_period", "?by=klass", "category stock statement"),
    ("Receipt View", "accounts:receipt_register", "", "receipts payments register voucher view"),
    ("TCS Entry", "accounts:tcs_entry", "", "tcs bill st deposits entry"),
    ("TCS Report", "accounts:tcs_report", "", "tcs view"),
    ("Gst Entry", "accounts:gst_entry", "", "gst invoice without items expense rent service"),
    ("Outstanding report", "accounts:outstanding", "", "outstand report ageing dues"),
    ("Interest Statement", "accounts:interest", "", "interest overdue"),
    ("Commission Report", "accounts:commission", "", "agent commission"),
    ("Production report", "accounts:production_report", "", "production conversion made used"),
    ("Cylinders / tins balance", "accounts:qty_balance", "", "empty cylinder deposits"),
    ("Cash count (day close)", "accounts:cash_count", "", "day close denomination coins notes"),
    ("Bank statement upload", "accounts:bank_upload", "", "excel"),
    ("Merge ledgers", "accounts:ledger_merge", "", "ledger change"),
    ("Item class accounts", "accounts:class_accounts", "", "item group master sales purchase account"),
    ("Backup", "accounts:backup", "", "bkup mart backup"),
    ("GST Filing", "accounts:gst_filing", "", "filing entry filing report month report gstr1 gstr3b returns filed due"),
    ("Work Schedule", "accounts:work_schedule", "", "work status work entry jobs tasks"),
    ("GSTR 2A / 2B reconcile", "accounts:gstr2_reconcile", "", "gstr2a gstr 2a gstr2b b2b comparison supplier invoices itc match"),
    ("Import GST invoices (CSV)", "accounts:gst_import", "", "sales conversion purchase conversion excel xl b2b conversion upload"),
]
ADMIN_SCREENS = [
    ("Setup: companies", "accounts:setup_companies", "", "company"),
    ("Setup: new company", "accounts:setup_company_new", "", "add company"),
    ("Setup: counters", "accounts:setup_terminals", "", "terminal biller"),
    ("Setup: new counter", "accounts:setup_terminal_new", "", "add terminal"),
    ("Setup: users", "accounts:setup_users", "", "login password"),
    ("Setup: new user", "accounts:setup_user_new", "", "add login"),
    ("Setup: import from old software", "accounts:legacy_import", "", "legacy sql dump opening balance"),
]

# order the kinds appear in
KINDS = [("screen", "Menus"), ("ledger", "Ledgers"), ("item", "Items"), ("voucher", "Bills & vouchers"),
         ("setup", "Setup")]


def _amount(q: str):
    try:
        a = Decimal(q.replace(",", "").lstrip("₹"))
    except InvalidOperation:
        return None
    return a if a.is_finite() and a > 0 else None


def _starts_first(rows, key, q):
    ql = q.lower()
    return sorted(rows, key=lambda r: (not key(r).lower().startswith(ql), key(r).lower()))


def find(request, q: str, limit: int = 8) -> dict[str, list[dict]]:
    """{kind: [{label, sub, value}]} — ``limit`` rows per kind (None = all, capped at 500)."""
    q = (q or "").strip()
    ql = q.lower()
    cap = limit or 500
    company = request.company
    admin = request.user.is_superuser
    out: dict[str, list[dict]] = {k: [] for k, _ in KINDS}

    for label, name, qs, words in SCREENS + (ADMIN_SCREENS if admin else []):
        hay = f"{label.lower()} {words}"
        several = len(ql.split()) > 1 and all(t in hay for t in ql.split())  # "sales view" finds "Sales / Purchase View"
        if not q or ql in label.lower() or any(w.startswith(ql) for w in words.split()) or (len(ql) >= 4 and ql in words) or several:
            out["screen"].append({"label": label, "sub": "menu", "value": reverse(name) + qs})
    out["screen"] = _starts_first(out["screen"], lambda r: r["label"], q)[:cap] if q else out["screen"][:cap]
    if not q:
        return out

    # ledgers (common to all companies): name, mobile, code, A. code, city, GSTIN, group
    leds = Ledger.objects.filter(
        Q(name__icontains=q) | Q(mobile__startswith=q) | Q(code__iexact=q) | Q(alias_code__iexact=q)
        | Q(city__istartswith=q) | Q(gstin__istartswith=q) | Q(group__icontains=q))
    for led in _starts_first(list(leds[:cap * 3]), lambda l: l.name, q)[:cap]:
        sub = " · ".join(x for x in [led.get_klass_display(), led.code and f"code {led.code}", led.mobile, led.city,
                                     "" if led.is_active else "inactive"] if x)
        out["ledger"].append({"label": led.name, "sub": sub,
                              "value": f"{reverse('accounts:statement')}?ledger={led.id}",
                              "edit": None if led.system_code else reverse("accounts:ledger_edit", args=[led.id])})

    # items of this company: code, part no, name, Tamil / thanglish, GRR name, HSN, brand
    items = Item.objects.filter(
        Q(code__istartswith=q) | Q(part_no__iexact=q) | Q(name__icontains=q) | Q(thanglish__icontains=q)
        | Q(tamil_name__icontains=q) | Q(grr_name__icontains=q) | Q(hsn__startswith=q) | Q(brand__icontains=q),
        company=company)
    exact = [i for i in items.filter(Q(code__iexact=q) | Q(part_no__iexact=q))]
    rest = [i for i in items.order_by("code")[:cap * 2] if i not in exact]
    for it in (exact + rest)[:cap]:
        sub = " · ".join(x for x in [it.tamil_name, it.uom, f"₹{it.rate:.2f}", "" if it.is_active else "inactive"] if x)
        out["item"].append({"label": f"{it.code} {it.name}", "sub": sub,
                            "value": reverse("accounts:item_edit", args=[it.id])})

    # vouchers of this company, every type: number, customer / supplier name, their invoice no, narration, amount
    vq = (Q(number__icontains=q) | Q(party_name__icontains=q) | Q(supplier_invoice_no__iexact=q)
          | Q(narration__icontains=q))
    amount = _amount(q)
    if amount is not None:
        vq |= Q(total=amount)
    vs = Voucher.objects.filter(vq, company=company).order_by("-date", "-created_at")[:cap]
    for v in vs:
        sub = " · ".join(x for x in [v.get_vtype_display(), v.date.strftime("%d-%m-%Y"), v.party_name or "",
                                     f"₹{v.total}", "CANCELLED" if v.is_cancelled else ""] if x)
        out["voucher"].append({"label": v.number, "sub": sub, "value": reverse("accounts:voucher", args=[v.id])})

    if admin:
        for c in Company.objects.filter(Q(code__iexact=q) | Q(name__icontains=q) | Q(gstin__istartswith=q))[:cap]:
            out["setup"].append({"label": f"Company {c.code} – {c.name}", "sub": c.city or "company",
                                 "value": reverse("accounts:setup_company_edit", args=[c.id])})
        for t in Terminal.objects.filter(Q(code__iexact=q) | Q(name__icontains=q))[:cap]:
            out["setup"].append({"label": f"Counter {t.code}", "sub": t.name or "counter",
                                 "value": reverse("accounts:setup_terminal_edit", args=[t.id])})
        for u in get_user_model().objects.filter(Q(username__icontains=q) | Q(first_name__icontains=q))[:cap]:
            out["setup"].append({"label": f"User {u.username}", "sub": u.first_name or "user",
                                 "value": reverse("accounts:setup_user_edit", args=[u.id])})
        out["setup"] = out["setup"][:cap]
    return out
