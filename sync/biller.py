"""Counter side of sync: outbox, push, pull, local stock.

The counter never waits for this. Bills are saved locally; this runs in the background
(``manage.py sync_worker``) and simply catches up whenever the Master is reachable.
"""
from __future__ import annotations

import datetime as dt
import logging
from decimal import Decimal

import requests
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from masters.models import (
    Company,
    CustomerItemRate,
    FinancialYear,
    GroupItemRate,
    Item,
    Ledger,
    PriceGroup,
    Recipe,
    RecipeLine,
    Terminal,
    UserCompany,
)
from vouchers.models import Series, Voucher, VoucherLine, VoucherRevision

from .models import BalanceSnapshot, BillerState, Outbox, StockSnapshot
from .serial import upsert

log = logging.getLogger(__name__)

PULL_MODELS = [
    ("company", Company),
    ("pricegroup", PriceGroup),
    ("ledger", Ledger),
    ("financialyear", FinancialYear),
    ("item", Item),
    ("customeritemrate", CustomerItemRate),
    ("groupitemrate", GroupItemRate),
    ("recipe", Recipe),
    ("recipeline", RecipeLine),
]


# --------------------------------------------------------------------------- outbox
def enqueue_revision(v: Voucher, revision: VoucherRevision):
    payload = dict(revision.payload)
    payload["revision"] = {
        "rev": revision.rev, "base_rev": revision.base_rev, "action": revision.action,
        "username": revision.username, "at": revision.at.isoformat(), "reason": revision.reason,
    }
    Outbox.objects.create(doc_type="voucher", doc_id=v.id, rev=revision.rev, payload=payload)


def enqueue_party(led: Ledger):
    from .master import PARTY_FIELDS

    payload = {"id": str(led.id), **{k: getattr(led, k) for k in PARTY_FIELDS}}
    Outbox.objects.create(doc_type="party", doc_id=led.id, rev=1, payload=payload)


# --------------------------------------------------------------------------- local stock
def _effect_from_payload(payload: dict) -> dict:
    if payload.get("status") == Voucher.CANCELLED:
        return {}
    eff: dict[str, float] = {}
    items = {str(i.id): i for i in Item.objects.filter(pk__in=[l["item_id"] for l in payload.get("lines", [])
                                                                if l.get("item_id")]).select_related("stock_item")}
    for l in payload.get("lines", []):
        if not l.get("item_id"):
            continue
        sign = 1 if l.get("direction") == VoucherLine.IN else -1
        target, factor = items[l["item_id"]].stock_unit() if l["item_id"] in items else (None, 1)
        key = str(target.id) if target else l["item_id"]
        eff[key] = eff.get(key, 0) + sign * float(l["qty"]) * float(factor)
    return eff


def local_stock(item_ids) -> dict[str, Decimal]:
    """stock = Master snapshot + what this counter did that the snapshot doesn't include yet."""
    ids = [str(i) for i in item_ids]
    state = BillerState.get()
    stock = {i: Decimal("0") for i in ids}
    for s in StockSnapshot.objects.filter(item_id__in=ids):
        stock[str(s.item_id)] = s.qty
    not_in_snapshot = Voucher.objects.exclude(
        sync_status=Voucher.SYNCED, acked_version__lte=state.snapshot_version
    ).filter(Q(lines__item_id__in=ids) | Q(lines__item__stock_item_id__in=ids)).distinct().prefetch_related("lines")
    for v in not_in_snapshot:
        current = v.stock_effect()
        already = v.acked_stock if (v.acked_version and v.acked_version <= state.snapshot_version) else {}
        for item_id in set(current) | set(already):
            if item_id in stock:
                stock[item_id] += Decimal(str(current.get(item_id, 0) - already.get(item_id, 0)))
    return stock


# --------------------------------------------------------------------------- transport
def _session(state: BillerState) -> requests.Session:
    s = requests.Session()
    s.headers.update({"X-Terminal-Code": state.terminal_code, "X-Terminal-Secret": state.secret})
    return s


# Master answers that will never succeed by retrying: a person must look (shown in red on the counter).
PERMANENT_ERRORS = ("is closed", "not allowed", "belongs to another counter", "totals mismatch", "can't send",
                    "unknown on master", "unknown doc type")
MAX_WAIT = 300  # seconds between retries at most


def _is_permanent(message: str) -> bool:
    return any(p in message for p in PERMANENT_ERRORS)


def _due_rows(batch: int):
    """Oldest pending rows whose retry time has come — but never a later revision of a document while an
    earlier one of the same document is still unsent (revisions must reach the Master in order)."""
    now = timezone.now()
    blocked: set = set()
    rows = []
    for r in Outbox.objects.exclude(status=Outbox.SENT).order_by("id").iterator():
        key = (r.doc_type, r.doc_id)
        if key in blocked:
            continue
        if r.status == Outbox.FAILED or (r.next_try_at and r.next_try_at > now):
            blocked.add(key)  # this one waits (or needs a person); its later revisions wait behind it
            continue
        rows.append(r)
        blocked.add(key)  # one revision per document per round
        if len(rows) >= batch:
            break
    return rows


def push(state: BillerState, http=None, batch: int = 50) -> int:
    """Send due outbox rows in order. Returns number accepted. A row that fails is retried later with a
    growing wait, so one stuck bill never blocks the bills behind it."""
    http = http or _session(state)
    rows = _due_rows(batch)
    if not rows:
        return 0
    body = {"docs": [{"type": r.doc_type, "id": str(r.doc_id), "rev": r.rev, "payload": r.payload} for r in rows]}
    resp = http.post(f"{state.master_url}/api/sync/push", json=body, timeout=15)
    resp.raise_for_status()
    results = {(r["id"], r["rev"]): r for r in resp.json()["results"]}
    accepted = 0
    for r in rows:
        res = results.get((str(r.doc_id), r.rev))
        if res is None:
            continue
        with transaction.atomic():
            if res["status"] == "ok":
                accepted += 1
                r.status, r.sent_at, r.last_error = Outbox.SENT, timezone.now(), ""
                if r.doc_type == "voucher":
                    v = Voucher.objects.filter(pk=r.doc_id).first()
                    # a "duplicate" answer for an older revision must not overwrite what we know the Master has
                    if v and not (res.get("duplicate") and v.acked_version is not None):
                        v.acked_version = res.get("version")
                        v.acked_stock = _effect_from_payload(r.payload)
                        if v.rev == r.rev:
                            v.sync_status = Voucher.SYNCED
                        v.save(update_fields=["acked_version", "acked_stock", "sync_status"])
                if res.get("merged_into"):
                    _apply_merge(str(r.doc_id), res["merged_into"])
            else:
                r.attempts += 1
                r.last_error = (res.get("message") or "")[:300]
                if _is_permanent(r.last_error):
                    r.status = Outbox.FAILED  # shown in red on the counter with a Retry button
                else:  # e.g. customer not received yet, database busy: try again, waiting longer each time
                    r.next_try_at = timezone.now() + dt.timedelta(seconds=min(MAX_WAIT, 3 * 2 ** min(r.attempts, 7)))
            r.save()
    return accepted


def _apply_merge(from_id: str, into_id: str):
    if not Ledger.objects.filter(pk=into_id).exists():
        return  # will arrive with the ledger changes; merge re-applied on next pull
    Voucher.objects.filter(party_id=from_id).update(party_id=into_id)
    Ledger.objects.filter(pk=from_id).delete()


@transaction.atomic
def apply_pull(state: BillerState, data: dict):
    for key, model in PULL_MODELS:
        for r in data["changes"].get(key, []):
            upsert(model, r)
    t = data["terminal"]
    term = upsert(Terminal, {k: v for k, v in t.items() if k != "companies"})
    term.companies.set(t["companies"])
    state.terminal = term

    for m in data.get("merges", []):
        _apply_merge(m["from_id"], m["into_id"])

    models_by_name = {name: model for name, model in PULL_MODELS}
    for d in data.get("deleted", []):  # rows deleted on the Master (e.g. a special rate removed)
        model = models_by_name.get(d["model"])
        if model is not None:
            try:
                with transaction.atomic():  # savepoint: a blocked delete must not break the whole pull
                    model.objects.filter(pk=d["id"]).delete()
            except Exception:  # noqa: BLE001 — still used by a local bill (protected): keep it
                log.warning("could not delete %s %s on the counter", d["model"], d["id"])

    User = get_user_model()
    listed = {u["username"] for u in data.get("users", [])}
    if "users" in data:  # a user deleted on the Master can't log in here any more
        User.objects.exclude(username__in=listed).update(is_active=False)
    for u in data.get("users", []):
        user, _ = User.objects.get_or_create(username=u["username"])
        user.password, user.first_name = u["password"], u["first_name"]
        user.is_active, user.is_superuser = u["is_active"], u["is_superuser"]
        user.save()
        UserCompany.objects.filter(user=user).exclude(company_id__in=u["companies"]).delete()
        for cid in u["companies"]:
            if Company.objects.filter(pk=cid).exists():
                UserCompany.objects.get_or_create(user=user, company_id=cid)

    for s in data.get("series", []):  # never reuse a number, even after reinstalling a counter
        if not Company.objects.filter(pk=s["company_id"]).exists():
            continue
        ser, _ = Series.objects.get_or_create(company_id=s["company_id"], fy_label=s["fy_label"], vtype=s["vtype"],
                                              terminal_code=state.terminal_code)
        if ser.last < s["last"]:
            ser.last = s["last"]
            ser.save(update_fields=["last"])

    StockSnapshot.objects.all().delete()
    StockSnapshot.objects.bulk_create(
        [StockSnapshot(item_id=k, qty=Decimal(v)) for k, v in data.get("stock", {}).items()]
    )
    now = timezone.now()
    BalanceSnapshot.objects.all().delete()
    BalanceSnapshot.objects.bulk_create([
        BalanceSnapshot(ledger_id=b["ledger_id"], company_id=b["company_id"], balance=Decimal(b["balance"]), as_of=now)
        for b in data.get("balances", [])
    ])
    state.last_pull_version = data["version"]
    state.snapshot_version = data["version"]
    state.synced_companies = sorted(str(c) for c in t["companies"])
    state.save()


def _fetch_pull(state: BillerState, http, since: int) -> dict:
    resp = http.get(f"{state.master_url}/api/sync/pull", params={"since": since}, timeout=30)
    resp.raise_for_status()
    return resp.json()


def needs_full_pull(data: dict, state: BillerState | None = None) -> bool:
    """True when the Master now lets this counter bill a company it has not fully downloaded.

    A pull only sends rows changed since the last pull. A company that already existed (with its items,
    rates, recipes) and was ticked for this counter later has no new changes, so its rows would never
    arrive and saving them fails with "FOREIGN KEY constraint failed". The same happens when a company
    was un-ticked for a while (its changes were not sent then) and ticked again, or when the company row
    itself changed at the same time (the company arrives, its items don't). So compare with the companies
    the counter had at its last successful pull, not with what happens to be in the local database."""
    state = state or BillerState.get()
    wanted = {str(c) for c in data.get("terminal", {}).get("companies", [])}
    return bool(wanted - {str(c) for c in (state.synced_companies or [])})


def pull(state: BillerState, http=None):
    http = http or _session(state)
    data = _fetch_pull(state, http, state.last_pull_version)
    if state.last_pull_version and needs_full_pull(data, state):
        log.info("new company for this counter: downloading everything again")
        data = _fetch_pull(state, http, 0)  # full download; upserts make this safe to repeat
        apply_pull(state, data)
        return
    try:
        apply_pull(state, data)
    except IntegrityError:
        if not state.last_pull_version:
            raise
        # Something the counter should have is missing (a row it never got). Never stay stuck on it:
        # download everything once — the failed attempt was rolled back, so nothing is half-applied.
        log.warning("incremental pull did not fit the local data: downloading everything again")
        state.refresh_from_db()
        apply_pull(state, _fetch_pull(state, http, 0))


NOT_REACHABLE = "Master not reachable (LAN cable / Wi-Fi, or the Master PC is off). Billing continues."


def run_once(http=None) -> dict:
    state = BillerState.get()
    if not state.master_url:
        return {"ok": False, "error": "counter not set up (run biller_setup)"}
    state.last_attempt_at = timezone.now()
    try:
        sent = 0
        while True:  # drain the outbox, then pull fresh data + stock
            n = push(state, http)
            sent += n
            if n == 0 or not _due_rows(1):
                break
        pull(state, http)
        state.refresh_from_db()
        state.last_ok_at, state.last_error = timezone.now(), ""
        state.last_attempt_at = state.last_ok_at
        state.save()
        return {"ok": True, "sent": sent}
    except (requests.ConnectionError, requests.Timeout):
        state.last_error = NOT_REACHABLE
        state.save(update_fields=["last_error", "last_attempt_at"])
        return {"ok": False, "error": state.last_error}
    except requests.HTTPError as e:
        code = e.response.status_code if e.response is not None else "?"
        state.last_error = ("Master refused this counter — check the counter code and secret"
                            if code == 401 else f"Master error {code}")
        state.save(update_fields=["last_error", "last_attempt_at"])
        return {"ok": False, "error": state.last_error}
    except Exception as e:  # noqa: BLE001 — offline is normal, just remember why
        state.last_error = str(e)[:300]
        state.save(update_fields=["last_error", "last_attempt_at"])
        return {"ok": False, "error": state.last_error}


def retry_failed() -> int:
    """A person fixed the cause (e.g. reopened the year): send the refused bills again."""
    return Outbox.objects.filter(status=Outbox.FAILED).update(status=Outbox.PENDING, next_try_at=None, attempts=0)
