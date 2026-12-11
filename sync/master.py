"""Master side of sync: receive documents from counters (idempotent) and hand out changes."""
from __future__ import annotations

import datetime as dt
import logging
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Max, Q, Sum
from django.utils import timezone

from core.calc import LineInput, calc_bill, d
from masters.models import (
    Company,
    CustomerItemRate,
    FinancialYear,
    GroupItemRate,
    Item,
    Ledger,
    LedgerOpening,
    PriceGroup,
    Recipe,
    RecipeLine,
    SyncCounter,
    Terminal,
    UserCompany,
)
from posting.models import LedgerPosting, StockMovement
from posting.services import post_voucher
from vouchers.models import PaymentSplit, Voucher, VoucherLine, VoucherRevision

from .models import LedgerMerge, Tombstone
from .serial import row

log = logging.getLogger(__name__)

PARTY_FIELDS = [
    "name", "code", "alias_code", "address1", "address2", "city", "pincode", "mobile", "gstin",
    "gst_type", "state_code", "group", "klass", "default_narration",
]


class Reject(Exception):
    pass


def authenticate(code: str, secret: str) -> Terminal | None:
    term = Terminal.objects.filter(code=code).first()
    if term and term.check_secret(secret or ""):
        Terminal.objects.filter(pk=term.pk).update(last_seen_at=timezone.now())  # no version bump
        return term
    return None


def resolve_ledger_id(ledger_id):
    if not ledger_id:
        return None
    merge = LedgerMerge.objects.filter(from_id=ledger_id).first()
    return merge.into_id if merge else ledger_id


# --------------------------------------------------------------------------- push
def apply_docs(term: Terminal, docs: list[dict]) -> list[dict]:
    results = []
    for doc in docs:
        try:
            if doc["type"] == "party":
                res = apply_party(term, doc["payload"])
            elif doc["type"] == "voucher":
                res = apply_voucher(term, doc["payload"])
            else:
                raise Reject(f"unknown doc type {doc['type']}")
            results.append({"id": doc["id"], "rev": doc.get("rev", 1), **res})
        except Reject as e:
            results.append({"id": doc["id"], "rev": doc.get("rev", 1), "status": "error", "message": str(e)})
        except Exception as e:  # noqa: BLE001 — report, don't drop the whole batch
            log.exception("sync apply failed")
            results.append({"id": doc["id"], "rev": doc.get("rev", 1), "status": "error", "message": f"server: {e}"})
    return results


@transaction.atomic
def apply_party(term: Terminal, p: dict) -> dict:
    existing = Ledger.objects.filter(pk=p["id"]).first()
    if existing or LedgerMerge.objects.filter(from_id=p["id"]).exists():
        return {"status": "ok", "duplicate": True}
    # Duplicate check: same mobile or same GSTIN as an existing party -> merge (design §4.5)
    q = Q()
    if p.get("mobile"):
        q |= Q(mobile=p["mobile"])
    if p.get("gstin"):
        q |= Q(gstin__iexact=p["gstin"])
    if q:
        dup = Ledger.objects.filter(q, klass__in=["CUSTOMERS", "SUPPLIERS"], is_active=True).first()
        if dup:
            LedgerMerge.objects.create(from_id=p["id"], into=dup, version=SyncCounter.next())
            return {"status": "ok", "merged_into": str(dup.id)}
    led = Ledger(id=p["id"], created_on=term.code, **{k: p.get(k) or "" for k in PARTY_FIELDS})
    led.klass = p.get("klass") or "CUSTOMERS"
    led.gst_type = p.get("gst_type") or "UNREGISTERED"
    led.save()
    return {"status": "ok"}


def _verify_totals(p: dict):
    inputs = [LineInput(d(l["qty"]), d(l["rate"]), d(l["rate1"]), d(l["gst_pct"])) for l in p["lines"]]
    bill = calc_bill(inputs, p["include_tax"], p["inter_state"], p["round_off_enabled"],
                     d(p.get("discount") or 0), d(p.get("other_charges") or 0), d(p.get("tcs_amount") or 0))
    if bill.total != d(p["total"]) or bill.taxable != d(p["taxable"]):
        raise Reject(f"totals mismatch for {p['number']}: counter {p['total']} vs master {bill.total}")


@transaction.atomic
def apply_voucher(term: Terminal, p: dict) -> dict:
    rev_info = p.get("revision") or {}
    existing = Voucher.objects.select_for_update().filter(pk=p["id"]).first()
    if existing and p["rev"] <= existing.rev:
        return {"status": "ok", "duplicate": True, "version": existing.version}  # retry of something we have

    if p["terminal_code"] != term.code:
        raise Reject("voucher belongs to another counter")
    if p["vtype"] not in Voucher.COUNTER_TYPES:
        raise Reject(f"counters can't send {p['vtype']}")
    company = Company.objects.filter(pk=p["company_id"]).first()
    if company is None or not term.companies.filter(pk=company.pk).exists():
        raise Reject("counter is not allowed to bill this company")
    day = dt.date.fromisoformat(p["date"])
    fy = FinancialYear.objects.filter(pk=p["fy_id"]).first() or FinancialYear.for_date(company, day)
    if fy.status == FinancialYear.CLOSED:
        raise Reject(f"financial year {fy.label} is closed")
    party_id = resolve_ledger_id(p.get("party_id"))
    if party_id and not Ledger.objects.filter(pk=party_id).exists():
        raise Reject("customer not received yet")
    _verify_totals(p)

    conflict = bool(existing) and rev_info.get("base_rev", existing.rev if existing else 0) != existing.rev
    v = existing or Voucher(id=p["id"])
    v.company, v.fy, v.vtype = company, fy, p["vtype"]
    v.terminal_code, v.seq, v.number, v.date = p["terminal_code"], p["seq"], p["number"], day
    v.party_id, v.party_name, v.narration = party_id, p.get("party_name", ""), p.get("narration", "")
    v.party_gstin, v.party_state = p.get("party_gstin") or "", p.get("party_state") or ""
    v.supplier_invoice_no = p.get("supplier_invoice_no") or ""
    sid = p.get("supplier_invoice_date")
    v.supplier_invoice_date = dt.date.fromisoformat(sid) if sid else None
    v.include_tax, v.round_off_enabled, v.inter_state = p["include_tax"], p["round_off_enabled"], p["inter_state"]
    for k in ("taxable", "cgst", "sgst", "igst", "round_off", "total"):
        setattr(v, k, Decimal(p[k]))
    v.discount, v.other_charges = d(p.get("discount") or 0), d(p.get("other_charges") or 0)
    v.vehicle_no, v.eway_bill_no = (p.get("vehicle_no") or "")[:20], (p.get("eway_bill_no") or "")[:20]
    v.tcs_amount, v.is_estimate = d(p.get("tcs_amount") or 0), bool(p.get("is_estimate"))
    v.gst_entry = False  # GST entries are made on the Master only; never accepted from a counter
    against = p.get("against_id")  # the original bill reached the Master first (outbox keeps the order)
    v.against = Voucher.objects.filter(pk=against, company=company).first() if against else None
    v.against_number = p.get("against_number") or ""
    v.status, v.rev, v.created_by = p["status"], p["rev"], p.get("created_by", "")
    v.conflict = v.conflict or conflict
    v.sync_status = Voucher.SYNCED
    v.save()

    v.lines.all().delete()
    v.payments.all().delete()
    items = {str(i.id) for i in Item.objects.filter(pk__in=[l["item_id"] for l in p["lines"]], company=company)}
    lines = []
    for l in p["lines"]:
        if l["item_id"] not in items:
            raise Reject(f"item {l['item_code']} unknown on master")
        lines.append(VoucherLine(
            id=l["id"], voucher=v, sno=l["sno"], direction=l.get("direction", VoucherLine.OUT), item_id=l["item_id"],
            item_code=l["item_code"], item_name=l["item_name"], tamil_name=l.get("tamil_name", ""),
            uom=l.get("uom", ""), hsn=l.get("hsn", ""), gst_pct=d(l["gst_pct"]), qty=d(l["qty"]), rate=d(l["rate"]),
            rate1=d(l["rate1"]), rule=l.get("rule", ""), taxable=d(l["taxable"]), cgst=d(l["cgst"]),
            sgst=d(l["sgst"]), igst=d(l["igst"]), amount=d(l["amount"]), cost_value=d(l.get("cost_value", 0)),
            stock_seen=None if l.get("stock_seen") is None else d(l["stock_seen"]),
            stock_override=bool(l.get("stock_override")),
        ))
    VoucherLine.objects.bulk_create(lines)
    PaymentSplit.objects.bulk_create([
        PaymentSplit(id=x["id"], voucher=v, mode=x["mode"], ledger_id=resolve_ledger_id(x.get("ledger_id")),
                     amount=d(x["amount"]), reference=x.get("reference", ""))
        for x in p["payments"]
    ])
    VoucherRevision.objects.create(
        voucher=v, rev=p["rev"], base_rev=rev_info.get("base_rev", 0), action=rev_info.get("action", "CREATE"),
        terminal_code=term.code, username=rev_info.get("username", ""),
        at=dt.datetime.fromisoformat(rev_info["at"]) if rev_info.get("at") else timezone.now(),
        reason=rev_info.get("reason", ""), payload={k: val for k, val in p.items() if k != "revision"},
    )
    post_voucher(v)
    return {"status": "ok", "version": v.version, "conflict": conflict}


# --------------------------------------------------------------------------- pull
def stock_for(companies) -> dict[str, Decimal]:
    stock = {str(i.id): i.opening_stock for i in Item.objects.filter(company__in=companies)}
    for r in StockMovement.objects.filter(company__in=companies).values("item_id").annotate(q=Sum("qty")):
        key = str(r["item_id"])
        stock[key] = stock.get(key, Decimal("0")) + r["q"]
    return stock


def balances_for(companies) -> list[dict]:
    out: dict[tuple, Decimal] = {}
    for o in LedgerOpening.objects.filter(company__in=companies, ledger__klass__in=["CUSTOMERS", "SUPPLIERS"]):
        out[(str(o.ledger_id), str(o.company_id))] = out.get((str(o.ledger_id), str(o.company_id)), 0) + o.amount
    qs = (LedgerPosting.objects.filter(company__in=companies, ledger__klass__in=["CUSTOMERS", "SUPPLIERS"])
          .values("ledger_id", "company_id").annotate(dr=Sum("debit"), cr=Sum("credit")))
    for r in qs:
        key = (str(r["ledger_id"]), str(r["company_id"]))
        out[key] = out.get(key, 0) + r["dr"] - r["cr"]
    return [{"ledger_id": k[0], "company_id": k[1], "balance": str(v)} for k, v in out.items()]


def build_pull(term: Terminal, since: int) -> dict:
    version = SyncCounter.current()  # read first: anything newer comes again next time
    companies = list(term.companies.all())
    cids = [c.id for c in companies]

    def changed(qs):
        return [row(o) for o in qs.filter(version__gt=since)]

    users = []
    User = get_user_model()
    access = {}
    for uc in UserCompany.objects.filter(company__in=cids).select_related("user"):
        access.setdefault(uc.user_id, []).append(str(uc.company_id))
    # Every user, every time (a small list): someone removed from this counter's companies, demoted or
    # disabled must lose access on the counter too — leaving them out would keep their old rights there.
    for u in User.objects.all():
        may_use = u.is_active and (u.is_superuser or u.pk in access)
        users.append({
            "username": u.username, "password": u.password, "first_name": u.first_name,
            "is_active": may_use, "is_superuser": u.is_superuser and u.is_active, "companies": access.get(u.pk, []),
        })

    series = []
    for vtype, restart in settings.MERDIBAN_SERIES_RESTART.items():
        for est in (False, True):
            qs = Voucher.objects.filter(terminal_code=term.code, vtype=vtype, is_estimate=est)
            key = f"{vtype}_EST" if est else vtype
            if restart:
                series += [dict(r, vtype=key) for r in
                           qs.values("company_id", "fy__label", "vtype").annotate(last=Max("seq"))]
            else:
                series += [dict(r, fy__label="ALL", vtype=key)
                           for r in qs.values("company_id", "vtype").annotate(last=Max("seq"))]
    return {
        "version": version,
        "terminal": row(term, {"companies": [str(c) for c in cids]}),
        "changes": {
            "company": changed(Company.objects.filter(pk__in=cids)),
            "financialyear": changed(FinancialYear.objects.filter(company__in=cids)),
            "pricegroup": changed(PriceGroup.objects.all()),
            "ledger": changed(Ledger.objects.all()),
            "item": changed(Item.objects.filter(company__in=cids)),
            "customeritemrate": changed(CustomerItemRate.objects.filter(item__company__in=cids)),
            "groupitemrate": changed(GroupItemRate.objects.filter(item__company__in=cids)),
            "recipe": changed(Recipe.objects.filter(item__company__in=cids)),
            "recipeline": changed(RecipeLine.objects.filter(recipe__item__company__in=cids)),
        },
        "merges": [{"from_id": str(m.from_id), "into_id": str(m.into_id)}
                   for m in LedgerMerge.objects.filter(version__gt=since)],
        "deleted": [{"model": t.model, "id": str(t.obj_id)} for t in Tombstone.objects.filter(version__gt=since)],
        "users": users,
        "series": [{"company_id": str(s["company_id"]), "fy_label": s["fy__label"], "vtype": s["vtype"],
                    "last": s["last"]} for s in series],
        "stock": {k: str(v) for k, v in stock_for(cids).items()},
        "balances": balances_for(cids),
    }
