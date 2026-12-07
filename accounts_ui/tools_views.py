"""Accounts tools: Day Entry receipt / payment print, backup, ledger merge, item class accounts,
bank statement upload."""
from __future__ import annotations

import csv
import datetime as dt
import io
import shutil
import subprocess
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.db import connection, transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from core.calc import ZERO
from core.safe import safe_get
from core.words import rupees_in_words
from masters.models import (
    Company, CustomerItemRate, Item, ItemClassLedger, Ledger, LedgerOpening, SyncCounter,
)
from masters.views import company_required
from posting.models import LedgerPosting
from vouchers.models import PaymentSplit, Voucher, VoucherLine
from vouchers.services import BillError, create_day_entry

from .setup_views import admin_required

MASTER_TERMINAL = "M"


# --------------------------------------------------------------------------- receipt / payment print
@company_required
def entry_print(request, pk):
    """Day Entry printed as a receipt (money received) or payment voucher (money paid), amount in words."""
    v = get_object_or_404(Voucher.objects.prefetch_related("lines__ledger", "lines__allocations__bill")
                          .select_related("company", "cash_bank_ledger"),
                          pk=pk, company=request.company, vtype=Voucher.DAY_ENTRY)
    lines = list(v.lines.all())
    received = sum((l.amount for l in lines if l.dc == "C"), ZERO)
    paid = sum((l.amount for l in lines if l.dc == "D"), ZERO)
    kind = "RECEIPT" if received >= paid else "PAYMENT VOUCHER"
    net = abs(received - paid) or v.total
    return render(request, "accounts/entry_print.html", {
        "v": v, "c": v.company, "lines": lines, "kind": kind, "net": net, "words": rupees_in_words(net),
        "via": "Cash" if v.entry_code == Voucher.CASH else (v.cash_bank_ledger.name if v.cash_bank_ledger else "Bank"),
        "auto": request.GET.get("auto") == "1",
    })


# --------------------------------------------------------------------------- backup
def backup_dir() -> Path:
    d = Path(settings.VAR_DIR) / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def make_backup() -> Path:
    """A full copy of the Master database in var/backups/. SQLite: an online copy of the file.
    PostgreSQL: pg_dump if it is installed, else Django's own JSON dump of every table."""
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M%S")
    db = settings.DATABASES["default"]
    out_dir = backup_dir()
    if db["ENGINE"].endswith("sqlite3"):
        import sqlite3

        target = out_dir / f"merdiban-{stamp}.sqlite3"
        connection.ensure_connection()  # copy through Django's own connection: no second lock on a busy database
        dst = sqlite3.connect(str(target))
        with dst:
            connection.connection.backup(dst)
        dst.close()
        return target
    pg_dump = shutil.which("pg_dump")
    if pg_dump:
        target = out_dir / f"merdiban-{stamp}.sql"
        env = {"PGPASSWORD": str(db.get("PASSWORD") or "")}
        import os

        env = {**os.environ, **env}
        cmd = [pg_dump, "-h", str(db.get("HOST") or "localhost"), "-p", str(db.get("PORT") or 5432),
               "-U", str(db.get("USER") or "postgres"), "-f", str(target), str(db["NAME"])]
        subprocess.run(cmd, check=True, env=env, timeout=900, capture_output=True)
        return target
    from django.core.management import call_command

    target = out_dir / f"merdiban-{stamp}.json"
    with open(target, "w", encoding="utf-8") as fh:
        call_command("dumpdata", "--natural-foreign", "--exclude=contenttypes", "--exclude=auth.permission",
                     "--exclude=sessions", stdout=fh)
    return target


@admin_required
def backup(request):
    if request.method == "POST":
        try:
            path = make_backup()
            messages.success(request, f"Backup made: {path.name} ({path.stat().st_size / 1024 / 1024:.1f} MB). "
                                      f"Copy it to a pen drive or another computer too.")
        except Exception as e:  # noqa: BLE001 — show the reason instead of a server error
            messages.error(request, f"Backup failed: {e}")
        return redirect("accounts:backup")
    files = sorted(backup_dir().glob("merdiban-*"), reverse=True)
    rows = [{"name": f.name, "size": f.stat().st_size / 1024 / 1024,
             "at": dt.datetime.fromtimestamp(f.stat().st_mtime)} for f in files[:60]]
    return render(request, "accounts/backup.html", {"rows": rows, "folder": backup_dir(),
                                                    "engine": settings.DATABASES["default"]["ENGINE"].rsplit(".", 1)[-1]})


@admin_required
def backup_download(request, name):
    path = backup_dir() / Path(name).name  # never outside the backups folder
    if not path.is_file() or not path.name.startswith("merdiban-"):
        raise Http404
    return FileResponse(open(path, "rb"), as_attachment=True, filename=path.name)


# --------------------------------------------------------------------------- ledger merge
MERGE_CLASSES = ("CUSTOMERS", "SUPPLIERS", "EXPENSES", "INCOME", "ASSETS", "OTHER", "CAPITAL")


@transaction.atomic
def merge_ledgers(src: Ledger, dst: Ledger) -> dict:
    """Move everything of ``src`` into ``dst`` and switch ``src`` off. Bills keep the name printed on them;
    their account becomes ``dst``. Counters move their copies on the next sync."""
    from sync.models import LedgerMerge

    if src.pk == dst.pk:
        raise BillError("Choose two different ledgers")
    if src.system_code or dst.system_code:
        raise BillError("System ledgers (Cash, Sales, GST …) can't be merged")
    if src.klass not in MERGE_CLASSES or dst.klass not in MERGE_CLASSES:
        raise BillError("Bank and cash ledgers can't be merged")
    if (src.klass in ("CUSTOMERS", "SUPPLIERS")) != (dst.klass in ("CUSTOMERS", "SUPPLIERS")):
        raise BillError("A customer / supplier can only be merged into another customer / supplier")
    n = {
        "bills": Voucher.objects.filter(party=src).update(party=dst),
        "lines": VoucherLine.objects.filter(ledger=src).update(ledger=dst),
        "payments": PaymentSplit.objects.filter(ledger=src).update(ledger=dst),
        "postings": LedgerPosting.objects.filter(ledger=src).update(ledger=dst),
    }
    Voucher.objects.filter(cash_bank_ledger=src).update(cash_bank_ledger=dst)
    for o in LedgerOpening.objects.filter(ledger=src):
        target = LedgerOpening.objects.filter(ledger=dst, company=o.company, fy=o.fy).first()
        if target:
            target.amount += o.amount
            target.save()
            o.delete()
        else:
            o.ledger = dst
            o.save()
    for r in CustomerItemRate.objects.filter(ledger=src):
        if CustomerItemRate.objects.filter(ledger=dst, item=r.item).exists():
            r.delete()
        else:
            r.ledger = dst
            r.save()
    for f in ("mobile", "gstin", "address1", "city", "pincode"):
        if not getattr(dst, f) and getattr(src, f):
            setattr(dst, f, getattr(src, f))
    dst.save()
    LedgerMerge.objects.update_or_create(from_id=src.id, defaults={"into": dst, "version": SyncCounter.next()})
    src.is_active = False
    src.name = f"{src.name} (merged into {dst.name})"[:120]
    src.save()
    return n


@admin_required
def ledger_merge(request):
    src = safe_get(Ledger, request.POST.get("src") or request.GET.get("src"))
    dst = safe_get(Ledger, request.POST.get("dst") or request.GET.get("dst"))
    if request.method == "POST" and src and dst and request.POST.get("confirm") == "1":
        try:
            n = merge_ledgers(src, dst)
            messages.success(request, f"Merged into {dst.name}: {n['bills']} bill(s), {n['lines']} entry line(s), "
                                      f"{n['postings']} ledger posting(s) moved.")
            return redirect(f"{reverse('accounts:statement')}?ledger={dst.id}")
        except BillError as e:
            messages.error(request, e.message)
    preview = None
    if src and dst:
        preview = {"bills": Voucher.objects.filter(party=src).count(),
                   "lines": VoucherLine.objects.filter(ledger=src).count(),
                   "postings": LedgerPosting.objects.filter(ledger=src).count()}
    ledgers = Ledger.objects.filter(system_code__isnull=True, is_active=True, klass__in=MERGE_CLASSES).order_by("name")
    return render(request, "accounts/ledger_merge.html", {"ledgers": ledgers, "src": src, "dst": dst,
                                                          "preview": preview})


# --------------------------------------------------------------------------- item class accounts
@company_required
def class_accounts(request):
    c = request.company
    classes = sorted({(k or "").strip() for k in Item.objects.filter(company=c).values_list("klass", flat=True)} - {""},
                     key=str.lower)
    current = {m.klass.lower(): m for m in ItemClassLedger.objects.filter(company=c)}
    sales = Ledger.objects.filter(klass="SALES", is_active=True).order_by("name")
    purchases = Ledger.objects.filter(klass="PURCHASE", is_active=True).order_by("name")
    if request.method == "POST":
        if not request.user.is_superuser:
            messages.error(request, "Only an admin can change accounts")
            return redirect("accounts:class_accounts")
        changed = 0
        for k in classes:
            s_id, p_id = request.POST.get(f"s_{k}") or None, request.POST.get(f"p_{k}") or None
            s_led = safe_get(Ledger, s_id, klass="SALES") if s_id else None
            p_led = safe_get(Ledger, p_id, klass="PURCHASE") if p_id else None
            m = current.get(k.lower())
            if not s_led and not p_led:
                if m:
                    m.delete()
                    changed += 1
                continue
            if m is None:
                m = ItemClassLedger(company=c, klass=k)
            if (m.sales_ledger_id, m.purchase_ledger_id) != (getattr(s_led, "id", None), getattr(p_led, "id", None)):
                m.sales_ledger, m.purchase_ledger = s_led, p_led
                m.save()
                changed += 1
        if request.POST.get("repost") == "1":
            from posting.services import post_voucher

            with transaction.atomic():
                for v in Voucher.objects.filter(company=c, vtype__in=(Voucher.SALE, Voucher.PURCHASE)).order_by(
                        "date", "created_at", "seq"):
                    post_voucher(v)
            messages.success(request, f"Saved ({changed} change(s)); all old bills of {c.code} posted again.")
        else:
            messages.success(request, f"Saved ({changed} change(s)). New bills use these accounts.")
        return redirect("accounts:class_accounts")
    rows = [{"klass": k, "m": current.get(k.lower()),
             "items": Item.objects.filter(company=c, klass__iexact=k).count()} for k in classes]
    return render(request, "accounts/class_accounts.html", {"rows": rows, "sales": sales, "purchases": purchases})


# --------------------------------------------------------------------------- bank statement upload
def _amount(raw) -> Decimal:
    s = (raw or "").replace(",", "").replace("₹", "").strip()
    if s.endswith(("Cr", "CR", "Dr", "DR")):
        s = s[:-2].strip()
    try:
        d = Decimal(s) if s else ZERO
    except InvalidOperation:
        return ZERO
    return abs(d) if d.is_finite() else ZERO


def _parse_date(raw):
    raw = (raw or "").strip()
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%y", "%d/%m/%y", "%d %b %Y", "%d-%b-%Y", "%d-%b-%y",
                "%d.%m.%Y"):
        try:
            return dt.datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def parse_statement(text: str) -> list[dict]:
    """Rows of a bank statement saved as CSV: finds the header row with a date column, a description column and
    withdrawal / deposit (or debit / credit) columns, whatever the bank calls them."""
    rows = list(csv.reader(io.StringIO(text)))
    names = {"date": ("date", "txn date", "transaction date", "value date", "tran date"),
             "desc": ("description", "narration", "particulars", "remarks", "details", "transaction details"),
             "out": ("withdrawal", "withdrawals", "debit", "dr", "withdrawal amt", "withdrawal amount", "debit amount"),
             "in": ("deposit", "deposits", "credit", "cr", "deposit amt", "deposit amount", "credit amount"),
             "ref": ("ref", "ref no", "chq no", "cheque no", "reference", "chq./ref.no.", "utr")}
    for hi, header in enumerate(rows):
        low = [h.strip().lower().rstrip(".") for h in header]
        col = {}
        for key, opts in names.items():
            for i, h in enumerate(low):
                if h in opts or any(h.startswith(o + " ") for o in opts):
                    col.setdefault(key, i)
        if {"date", "desc"} <= set(col) and ("out" in col or "in" in col):
            out = []
            for r in rows[hi + 1:]:
                get = lambda k: r[col[k]] if k in col and col[k] < len(r) else ""  # noqa: E731
                day = _parse_date(get("date"))
                wd, dep = _amount(get("out")), _amount(get("in"))
                if day and (wd or dep):
                    out.append({"date": day, "desc": get("desc").strip()[:150], "ref": get("ref").strip()[:40],
                                "out": wd, "in": dep})
            return out
    return []


@company_required
def bank_upload(request):
    c = request.company
    banks = Ledger.objects.filter(klass="BANK", is_active=True).order_by("name")
    ledgers = Ledger.objects.filter(is_active=True).exclude(klass__in=("BANK",)).exclude(system_code="CASH")
    if request.method == "POST" and request.POST.get("step") == "save":
        bank = safe_get(Ledger, request.POST.get("bank"), klass="BANK")
        if bank is None:
            messages.error(request, "Choose the bank account")
            return redirect("accounts:bank_upload")
        made, skipped, errors = 0, 0, []
        cash = Ledger.objects.filter(system_code="CASH").first()
        n = int(request.POST.get("count") or 0)
        for i in range(min(n, 2000)):
            lid = request.POST.get(f"l{i}")
            if not lid:
                skipped += 1
                continue
            led = safe_get(Ledger, lid) if lid != "CASH" else cash
            amt = _amount(request.POST.get(f"a{i}"))
            dc = request.POST.get(f"dc{i}")
            if led is None or not amt or dc not in ("D", "C"):
                skipped += 1
                continue
            if lid == "CASH":  # money moved between this bank and cash in hand: a CASH entry on the bank line
                data = {"date": request.POST.get(f"d{i}"), "entry_code": "CASH",
                        "narration": request.POST.get(f"n{i}", "")[:200],
                        "lines": [{"ledger_id": str(bank.id), "amount": str(amt), "dc": "C" if dc == "D" else "D",
                                   "narration": request.POST.get(f"n{i}", "")[:200]}]}
            else:
                data = {"date": request.POST.get(f"d{i}"), "entry_code": "CJO", "bank_ledger_id": str(bank.id),
                        "narration": request.POST.get(f"n{i}", "")[:200],
                        "lines": [{"ledger_id": str(led.id), "amount": str(amt), "dc": dc,
                                   "narration": request.POST.get(f"n{i}", "")[:200]}]}
            try:
                create_day_entry(c, data, terminal_code=MASTER_TERMINAL, username=request.user.username)
                made += 1
            except BillError as e:
                errors.append(f"Row {i + 1}: {e.message}")
        if errors:
            messages.error(request, "Not saved — " + "; ".join(errors[:5]))
        messages.success(request, f"{made} bank entr{'y' if made == 1 else 'ies'} saved, {skipped} row(s) left out.")
        return redirect("accounts:bank_upload")
    rows, bank = [], None
    if request.method == "POST" and request.FILES.get("file"):
        bank = safe_get(Ledger, request.POST.get("bank"), klass="BANK")
        raw = request.FILES["file"].read(2 * 1024 * 1024)
        for enc in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        rows = parse_statement(text)
        if not rows:
            messages.error(request, "No rows found. Save the bank statement as CSV with columns like Date, "
                                    "Description / Narration, Withdrawal and Deposit (or Debit and Credit).")
        # guess the ledger from earlier entries with the same first words in the narration
        known = {}
        for led in ledgers.filter(klass__in=("CUSTOMERS", "SUPPLIERS", "EXPENSES", "INCOME")):
            known[led.name.lower()] = led
        for r in rows:
            d = r["desc"].lower()
            r["guess"] = next((str(l.id) for name, l in known.items() if len(name) > 3 and name in d), "")
            r["dc"] = "D" if r["out"] else "C"
            r["amount"] = r["out"] or r["in"]
    return render(request, "accounts/bank_upload.html", {
        "banks": banks, "bank": bank or c.default_bank, "rows": rows,
        "ledgers": ledgers.order_by("name"),
    })


# --------------------------------------------------------------------------- import from the old software
def import_dir() -> Path:
    d = Path(settings.VAR_DIR) / "imports"
    d.mkdir(parents=True, exist_ok=True)
    return d


@admin_required
@company_required
def legacy_import(request):
    """Upload the old software's MySQL dump, see what would come in, then import it into this company."""
    import uuid as _uuid

    from core.safe import safe_date
    from masters.legacy_import import apply_import, plan_import

    c = request.company
    token = request.POST.get("token") or ""
    as_on = safe_date(request.POST.get("as_on"), None)
    path = None
    if request.method == "POST" and request.FILES.get("file"):
        token = _uuid.uuid4().hex
        path = import_dir() / f"{token}.sql"
        with open(path, "wb") as fh:
            for chunk in request.FILES["file"].chunks():
                fh.write(chunk)
    elif token and token.isalnum():
        path = import_dir() / f"{token}.sql"
        if not path.exists():
            path = None
    plan, error = None, None
    if path:
        try:
            plan = plan_import(path, as_on)
        except Exception as e:  # noqa: BLE001 — a bad file must show a message, not a server error
            error = f"Could not read this file: {e}"
    if plan and request.POST.get("confirm") == "1":
        made = apply_import(plan, c, request.user.username)
        path.unlink(missing_ok=True)
        messages.success(request, f"Imported into {c.code}: {made['ledgers']} new ledgers ({made['ledgers_updated']} "
                                  f"already there), {made['openings']} opening balances, {made['items']} new items "
                                  f"({made['items_updated']} updated), {made['bills']} unpaid bills.")
        return redirect(f"{reverse('accounts:trial_balance')}?from={plan.as_on.isoformat()}&to={plan.as_on.isoformat()}")
    if error:
        messages.error(request, error)
    ledgers = {l["code"]: l for l in plan.ledgers} if plan else {}
    sample = sorted(plan.balances.items(), key=lambda kv: -abs(kv[1]))[:25] if plan else []
    return render(request, "accounts/legacy_import.html", {
        "plan": plan, "token": token if plan else "", "sample": [(ledgers.get(k, {"name": k}), v) for k, v in sample],
        "bills": plan.bills[:25] if plan else [], "items": plan.items[:15] if plan else [],
        "diff": (plan.total_dr - plan.total_cr) if plan else 0,
    })
