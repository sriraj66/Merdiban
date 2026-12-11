"""Master data: companies, financial years, counters, ledgers (common), items (per company)."""
from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.db import models, transaction

from core.calc import rate1_from_rate
from core.fy import fy_bounds, fy_label


# --------------------------------------------------------------------------- sync base
class SyncCounter(models.Model):
    """One row. Every change on the Master takes the next number, so a Biller can ask
    for "everything changed after version X"."""

    value = models.BigIntegerField(default=0)

    @classmethod
    def next(cls) -> int:
        with transaction.atomic():
            row, _ = cls.objects.select_for_update().get_or_create(pk=1)
            row.value += 1
            row.save(update_fields=["value"])
            return row.value

    @classmethod
    def current(cls) -> int:
        row = cls.objects.filter(pk=1).first()
        return row.value if row else 0


class SyncModel(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    version = models.BigIntegerField(default=0, db_index=True, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        # Only the Master stamps versions; on a Biller the version is whatever the Master sent.
        if settings.MERDIBAN_MODE == "master" and not kwargs.pop("keep_version", False):
            self.version = SyncCounter.next()
        else:
            kwargs.pop("keep_version", None)
        super().save(*args, **kwargs)


# --------------------------------------------------------------------------- company / FY
class Company(SyncModel):
    code = models.CharField(max_length=10, unique=True, help_text="Short code used in bill numbers, e.g. A")
    name = models.CharField(max_length=120)
    address = models.CharField(max_length=250, blank=True)
    city = models.CharField(max_length=60, blank=True)
    state_code = models.CharField(max_length=2, default="33", help_text="GST state code, 33 = Tamil Nadu")
    gstin = models.CharField(max_length=15, blank=True)
    color = models.CharField(max_length=7, default="#1f4e79", help_text="Header colour so staff see which company is active")
    include_tax_default = models.BooleanField(default=True)
    round_off_default = models.BooleanField(default=True)
    default_bank = models.ForeignKey("Ledger", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    is_active = models.BooleanField(default=True)
    # printed on bills
    PRINT_FORMATS = [("80MM", "80 mm thermal roll"), ("A5", "A5 (half page)"), ("A4", "A4 (full page)")]
    phone = models.CharField(max_length=40, blank=True)
    email = models.CharField(max_length=80, blank=True)
    fssai_no = models.CharField("FSSAI licence no", max_length=20, blank=True)
    bank_details = models.CharField("Bank details for the bill", max_length=250, blank=True,
                                    help_text="e.g. Indian Bank, A/c 1234567890, IFSC IDIB000T001")
    bill_footer = models.CharField("Message at the bottom of the bill", max_length=250, blank=True,
                                   default="Thank you! Visit again.")
    logo = models.TextField(blank=True, help_text="Logo picture (stored inside the database so counters get it too)")
    print_format = models.CharField(max_length=4, choices=PRINT_FORMATS, default="80MM")
    print_copies = models.PositiveSmallIntegerField("Copies of each bill", default=1,
                                                    help_text="1 = original only, 2 = original + duplicate, 3 = + triplicate")
    print_tamil = models.BooleanField("Print Tamil item names", default=True)
    eway_limit = models.DecimalField("E-way bill limit ₹", max_digits=12, decimal_places=2, default=50000,
                                     help_text="Warn on a bill above this value that has no e-way bill no")
    warn_below_cost = models.BooleanField("Warn when billing below cost", default=True)
    print_counter_slips = models.BooleanField(
        "Counter slips", default=False,
        help_text="Print the bill grouped by item counter, plus one slip per counter (like the old software)")
    # TCS on sales (old software: company TCS on/off + %, customer TCS flag, ₹50 lakh turnover)
    tcs_enabled = models.BooleanField("Collect TCS on sales", default=False)
    tcs_pct = models.DecimalField("TCS %", max_digits=5, decimal_places=3, default=Decimal("0.1"))
    tcs_turnover = models.DecimalField("TCS from turnover above ₹", max_digits=14, decimal_places=2,
                                       default=Decimal("5000000"),
                                       help_text="A customer's sales this year before the bill; above this, TCS on the "
                                                 "whole bill. Customers marked TCS = Yes always pay it, No never.")
    day_entry_keys = models.TextField(
        "Day Entry F-keys", blank=True,
        help_text="One per line, e.g. F1=SBI or F3=Electricity: pressing the key in an account box fills that "
                  "ledger (code or name). F2 is kept for switching company.")
    class Meta:
        ordering = ["code"]
        verbose_name_plural = "companies"

    def __str__(self):
        return f"{self.code} – {self.name}"


class FinancialYear(SyncModel):
    OPEN, CLOSED = "OPEN", "CLOSED"
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="years")
    label = models.CharField(max_length=5)  # 26-27
    start = models.DateField()
    end = models.DateField()
    status = models.CharField(max_length=6, choices=[(OPEN, "Open"), (CLOSED, "Closed")], default=OPEN)

    class Meta:
        ordering = ["company__code", "-start"]
        constraints = [models.UniqueConstraint(fields=["company", "label"], name="uniq_fy_per_company")]

    def __str__(self):
        return f"{self.company.code} FY {self.label}"

    @classmethod
    def for_date(cls, company: Company, day: dt.date) -> "FinancialYear":
        """Find (or on the Master, open) the FY a date falls in. Works offline on a Biller too:
        if the Biller has never seen the FY it creates a local placeholder with the same label."""
        label = fy_label(day)
        fy = cls.objects.filter(company=company, label=label).first()
        if fy:
            return fy
        start, end = fy_bounds(day)
        # Same id on every machine, so an FY opened offline on a counter matches the Master's.
        return cls.objects.create(
            id=uuid.uuid5(company.id, f"FY:{label}"), company=company, label=label, start=start, end=end
        )


# --------------------------------------------------------------------------- counters / users
class Terminal(SyncModel):
    code = models.CharField(max_length=10, unique=True, help_text="T1, T2 … printed in bill numbers")
    name = models.CharField(max_length=60, blank=True)
    companies = models.ManyToManyField(Company, blank=True, help_text="Companies this counter may bill")
    can_edit_bills = models.BooleanField("Billers may edit saved bills", default=True,
                                         help_text="Change a saved sales bill or purchase on this counter")
    can_cancel_bills = models.BooleanField("Billers may cancel bills", default=True,
                                           help_text="Cancel (delete) a saved sales bill or purchase on this counter")
    secret_hash = models.CharField(max_length=128, blank=True, editable=False)
    last_seen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return self.code

    def set_secret(self, raw: str):
        self.secret_hash = make_password(raw)

    def check_secret(self, raw: str) -> bool:
        return bool(self.secret_hash) and check_password(raw, self.secret_hash)

    def may(self, user, action: str) -> bool:
        """Can this user edit / cancel saved bills on this counter? Admin logins always can."""
        if user.is_superuser:
            return True
        return {"edit": self.can_edit_bills, "cancel": self.can_cancel_bills}[action]


class UserCompany(models.Model):
    """Which companies a user may work in. Synced to Billers by username."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="company_access")
    company = models.ForeignKey(Company, on_delete=models.CASCADE)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "company"], name="uniq_user_company")]


def allowed_companies(user):
    qs = Company.objects.filter(is_active=True)
    if user.is_superuser:
        return qs
    return qs.filter(usercompany__user=user)


# --------------------------------------------------------------------------- ledgers (common)
class PriceGroup(SyncModel):
    name = models.CharField(max_length=60, unique=True)
    discount_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Ledger(SyncModel):
    """Customers, suppliers, banks, expenses… common to all companies (balances are per company)."""

    CLASSES = [
        ("ASSETS", "Assets"),
        ("BANK", "Bank"),
        ("CUSTOMERS", "Customers (Trade debtors)"),
        ("EXPENSES", "Expenses"),
        ("INCOME", "Income"),
        ("OTHER", "Other"),
        ("PURCHASE", "Purchase"),
        ("SALES", "Sales"),
        ("SUPPLIERS", "Suppliers (Trade creditors)"),
        ("CAPITAL", "Capital"),
        ("DUTIES", "Duties & Taxes"),
        ("CASH", "Cash"),
    ]
    GST_TYPES = [("REGULAR", "Regular"), ("COMPOSITION", "Composition"), ("UNREGISTERED", "Unregistered")]

    name = models.CharField(max_length=120)
    code = models.CharField(max_length=20, blank=True, db_index=True)
    alias_code = models.CharField("A.code", max_length=20, blank=True)
    address1 = models.CharField(max_length=150, blank=True)
    address2 = models.CharField(max_length=150, blank=True)
    city = models.CharField(max_length=60, blank=True)
    pincode = models.CharField(max_length=6, blank=True)
    mobile = models.CharField(max_length=15, blank=True, db_index=True)
    gstin = models.CharField(max_length=15, blank=True, db_index=True)
    gst_type = models.CharField(max_length=12, choices=GST_TYPES, default="UNREGISTERED")
    state_code = models.CharField(max_length=2, blank=True)
    group = models.CharField(max_length=60, blank=True)
    klass = models.CharField("class", max_length=10, choices=CLASSES, default="CUSTOMERS")
    default_narration = models.CharField(max_length=150, blank=True)
    ship_to = models.CharField("Ship-to / delivery address", max_length=250, blank=True)
    distance_km = models.PositiveIntegerField("Distance (km)", null=True, blank=True,
                                              help_text="For the e-way bill")
    TCS_CHOICES = [("", "By turnover"), ("YES", "Yes — always"), ("NO", "No — never")]
    tcs = models.CharField("TCS", max_length=3, choices=TCS_CHOICES, blank=True)
    disc_box = models.DecimalField("Discount ₹ per BOX", max_digits=10, decimal_places=2, default=0,
                                   help_text="Taken off the rate (with tax) of every item sold in BOX")
    disc_nos = models.DecimalField("Discount ₹ per NOS / tin", max_digits=10, decimal_places=2, default=0,
                                   help_text="Taken off the rate (with tax) of every item sold in NOS")
    agent = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="agent_of",
                              db_constraint=False, help_text="Agent who gets commission on this customer's sales")
    comm_box = models.DecimalField("Agent commission ₹ per BOX", max_digits=10, decimal_places=2, default=0)
    comm_nos = models.DecimalField("Agent commission ₹ per NOS / tin", max_digits=10, decimal_places=2, default=0)
    track_qty = models.BooleanField("Keep a quantity balance", default=False,
                                    help_text="e.g. cylinders / tins given and taken back: Day Entry qty, D = given, "
                                              "C = taken back")
    opening_qty = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    price_group = models.ForeignKey(PriceGroup, null=True, blank=True, on_delete=models.SET_NULL)
    discount_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    system_code = models.CharField(max_length=12, blank=True, null=True, unique=True, editable=False)
    created_on = models.CharField(max_length=10, blank=True, editable=False, help_text="Terminal that created it")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    @property
    def is_party(self):
        return self.klass in ("CUSTOMERS", "SUPPLIERS")


class LedgerOpening(SyncModel):
    """Opening balance of a ledger in one company for one FY. Positive = debit."""

    ledger = models.ForeignKey(Ledger, on_delete=models.CASCADE, related_name="openings")
    company = models.ForeignKey(Company, on_delete=models.CASCADE)
    fy = models.ForeignKey(FinancialYear, on_delete=models.CASCADE)
    amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["ledger", "company", "fy"], name="uniq_opening")]


SYSTEM_LEDGERS = [
    ("CASH", "Cash in hand", "CASH"),
    ("SALES", "Sales", "SALES"),
    ("PURCHASE", "Purchase", "PURCHASE"),
    ("CGST_OUT", "Output CGST", "DUTIES"),
    ("SGST_OUT", "Output SGST", "DUTIES"),
    ("IGST_OUT", "Output IGST", "DUTIES"),
    ("CGST_IN", "Input CGST", "DUTIES"),
    ("SGST_IN", "Input SGST", "DUTIES"),
    ("IGST_IN", "Input IGST", "DUTIES"),
    ("ROUND_OFF", "Round off", "EXPENSES"),
    ("CAPITAL", "Capital account", "CAPITAL"),
    ("SALES_RETURN", "Sales returns", "SALES"),
    ("PURCHASE_RETURN", "Purchase returns", "PURCHASE"),
    ("DISC_ALLOWED", "Discount allowed (on bills)", "EXPENSES"),
    ("DISC_RECEIVED", "Discount received (on purchases)", "INCOME"),
    ("CHARGES_COLLECTED", "Freight / charges collected (on bills)", "INCOME"),
    ("CHARGES_PAID", "Freight / charges on purchases", "PURCHASE"),
    ("TCS_PAYABLE", "TCS collected on sales (payable)", "DUTIES"),
    ("TCS_PAID", "TCS paid on purchases (receivable)", "DUTIES"),
]


def system_ledger(code: str) -> Ledger:
    led = Ledger.objects.filter(system_code=code).first()
    if led:
        return led
    for c, name, klass in SYSTEM_LEDGERS:
        if c == code:
            return Ledger.objects.create(system_code=c, name=name, klass=klass)
    raise KeyError(code)


def ensure_system_ledgers():
    for code, _, _ in SYSTEM_LEDGERS:
        system_ledger(code)


# --------------------------------------------------------------------------- items (per company)
class Item(SyncModel):
    UOMS = [("NOS", "NOS"), ("BOX", "BOX"), ("KGS", "KGS"), ("LTR", "LTR"), ("TIN", "TIN")]

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="items")
    code = models.CharField(max_length=20)
    part_no = models.CharField("Part No", max_length=20, blank=True, help_text="Type this in the code field to fetch the item")
    name = models.CharField(max_length=120)
    tamil_name = models.CharField(max_length=120, blank=True)
    thanglish = models.CharField(max_length=120, blank=True, help_text="Tamil name in English letters, for search")
    grr_name = models.CharField("GRR name", max_length=120, blank=True,
                                help_text="Group name for reports, e.g. Gingelly Oil Tin, Gingelly Oil 500ML")
    formula = models.DecimalField(
        "Formula (litres per unit)", max_digits=10, decimal_places=4, default=0,
        help_text="Litres in ONE unit of this item. 15 kg tin = 16.5 · 500 ml × 20 pkt = (500×20)/1000 = 10 · "
                  "0 = not counted in litres")
    counter = models.CharField(max_length=20, blank=True)
    stock_item = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="packs", db_constraint=False,
        help_text="Sold from the stock of another item (bulk), like the old software: selling 5 × OIL 1L takes "
                  "5 litres off the tin's stock (using both items' Formula)")
    uom = models.CharField("UOM", max_length=4, choices=UOMS, default="NOS")
    gst_pct = models.DecimalField("GST %", max_digits=5, decimal_places=2, default=5)
    hsn = models.CharField("HSN", max_length=10, blank=True)
    brand = models.CharField(max_length=60, blank=True)
    klass = models.CharField("class", max_length=60, blank=True)
    decimals = models.PositiveSmallIntegerField(default=0, help_text="Decimal places allowed in qty")
    rate = models.DecimalField(max_digits=12, decimal_places=4, default=0, help_text="Selling rate with tax")
    rate1 = models.DecimalField(max_digits=12, decimal_places=4, default=0, help_text="Selling rate without tax")
    cost_rate = models.DecimalField(max_digits=12, decimal_places=4, default=0, help_text="Cost without tax")
    opening_stock = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    opening_rate = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["company__code", "code"]
        constraints = [models.UniqueConstraint(fields=["company", "code"], name="uniq_item_code")]

    def __str__(self):
        return f"{self.code} {self.name}"

    def stock_unit(self):
        """(item whose stock moves, how many of its units one of this item is). A pack sold from a bulk item:
        units of bulk = qty × this formula ÷ bulk formula (both litres per unit); bulk without formula: × formula."""
        bulk = self.stock_item if self.stock_item_id and self.stock_item_id != self.id else None
        if bulk is None:
            return self, Decimal(1)
        f = self.formula or Decimal(1)
        return bulk, (f / bulk.formula) if bulk.formula else f

    def litres(self, qty) -> Decimal:
        """Quantity in litres (0 when the item has no formula)."""
        return (Decimal(qty) * self.formula).quantize(Decimal("0.001"))

    def clean(self):
        if self.part_no:
            clash = Item.objects.filter(company_id=self.company_id, part_no=self.part_no).exclude(pk=self.pk)
            if clash.exists():
                raise ValidationError({"part_no": "Part No already used by another item in this company."})
            if Item.objects.filter(company_id=self.company_id, code=self.part_no).exclude(pk=self.pk).exists():
                raise ValidationError({"part_no": "Part No is the same as another item's code."})

    def save(self, *args, **kwargs):
        old = None if self._state.adding else Item.objects.filter(pk=self.pk).values("rate", "rate1", "gst_pct").first()
        rate_changed = old is not None and (old["rate"] != self.rate or old["gst_pct"] != self.gst_pct)
        rate1_kept = old is not None and old["rate1"] == self.rate1
        # Rate is the master figure: a new Rate (or GST %) with an untouched Rate1 recalculates Rate1
        if self.rate and (not self.rate1 or (rate_changed and rate1_kept)):
            self.rate1 = rate1_from_rate(self.rate, self.gst_pct)
        super().save(*args, **kwargs)

    @classmethod
    def lookup(cls, company, code: str):
        """Code field: exact item code first, then Part No (Q11)."""
        code = (code or "").strip()
        if not code:
            return None
        qs = cls.objects.filter(company=company, is_active=True)
        return qs.filter(code__iexact=code).first() or qs.filter(part_no__iexact=code).first()


class Recipe(SyncModel):
    """Fixed conversion saved on the product (Q8): e.g. 1 tin + 15 pouches -> 15 x 1L packets."""

    item = models.OneToOneField(Item, on_delete=models.CASCADE, related_name="recipe", help_text="Output product")
    output_qty = models.DecimalField(max_digits=12, decimal_places=3, default=1)

    def __str__(self):
        return f"Recipe for {self.item}"


class RecipeLine(SyncModel):
    recipe = models.ForeignKey(Recipe, on_delete=models.CASCADE, related_name="lines")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="+", help_text="Input item")
    qty = models.DecimalField(max_digits=12, decimal_places=3)

    class Meta:
        ordering = ["recipe", "id"]


class CustomerItemRate(SyncModel):
    ledger = models.ForeignKey(Ledger, on_delete=models.CASCADE, related_name="item_rates")
    item = models.ForeignKey(Item, on_delete=models.CASCADE)
    rate = models.DecimalField(max_digits=12, decimal_places=4, help_text="Special rate with tax")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["ledger", "item"], name="uniq_cust_item_rate")]


class GroupItemRate(SyncModel):
    group = models.ForeignKey(PriceGroup, on_delete=models.CASCADE, related_name="item_rates")
    item = models.ForeignKey(Item, on_delete=models.CASCADE)
    rate = models.DecimalField(max_digits=12, decimal_places=4, help_text="Special rate with tax")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["group", "item"], name="uniq_group_item_rate")]


def price_for(item: Item, party: Ledger | None):
    from core.pricing import resolve_rate

    kw = dict(item_rate=item.rate, gst_pct=item.gst_pct)
    if party is not None:
        cir = CustomerItemRate.objects.filter(ledger=party, item=item).first()
        kw["customer_item_rate"] = cir.rate if cir else None
        kw["customer_discount_pct"] = party.discount_pct
        kw["per_unit_discount"] = {"BOX": party.disc_box, "NOS": party.disc_nos}.get(item.uom)
        if party.price_group_id:
            gir = GroupItemRate.objects.filter(group_id=party.price_group_id, item=item).first()
            kw["group_item_rate"] = gir.rate if gir else None
            kw["group_discount_pct"] = party.price_group.discount_pct
    return resolve_rate(**kw)


ZERO = Decimal("0")


class ItemClassLedger(models.Model):
    """Sales / purchase account for the items of one class (Item > Class), like the old software's class master
    (sales a/c, purchase a/c). Bills post each line's taxable value to its class's ledger; items of a class
    with no ledger here go to the common Sales / Purchase ledger. Master only (not sent to counters)."""

    company = models.ForeignKey(Company, on_delete=models.CASCADE)
    klass = models.CharField("Item class", max_length=60)
    sales_ledger = models.ForeignKey(Ledger, null=True, blank=True, on_delete=models.PROTECT, related_name="+",
                                     limit_choices_to={"klass": "SALES"})
    purchase_ledger = models.ForeignKey(Ledger, null=True, blank=True, on_delete=models.PROTECT, related_name="+",
                                        limit_choices_to={"klass": "PURCHASE"})

    class Meta:
        ordering = ["company__code", "klass"]
        constraints = [models.UniqueConstraint(fields=["company", "klass"], name="uniq_class_ledger")]


# --------------------------------------------------------------------------- accountant's office tools (Master only)
class FilingRecord(models.Model):
    """One GST / TDS return filed for a month — the old "GST Filling" tracker. Not synced to counters."""
    GSTR1, GSTR3B, TDS, OTHER = "GSTR1", "GSTR3B", "TDS", "OTHER"
    TYPES = [(GSTR1, "GSTR-1"), (GSTR3B, "GSTR-3B"), (TDS, "TDS"), (OTHER, "Other")]
    # normal monthly due dates (day of the next month); extensions the government announces are not tracked
    DUE_DAY = {GSTR1: 11, GSTR3B: 20, TDS: 7, OTHER: 0}

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="filings")
    period = models.DateField(help_text="First day of the month the return is for")
    ftype = models.CharField("Return", max_length=8, choices=TYPES)
    filed_on = models.DateField()
    ack_no = models.CharField("ARN / acknowledgement", max_length=40, blank=True)
    amount = models.DecimalField("Tax paid", max_digits=14, decimal_places=2, default=0)
    note = models.CharField(max_length=200, blank=True)
    created_by = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["company", "period", "ftype"], name="uniq_filing_per_month")]
        ordering = ["-period", "ftype"]

    @property
    def due_date(self):
        day = self.DUE_DAY.get(self.ftype, 0)
        if not day:
            return None
        nxt = (self.period.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
        return nxt.replace(day=day)

    @property
    def late(self):
        return bool(self.due_date and self.filed_on > self.due_date)


class WorkItem(models.Model):
    """A job in the accountant's work schedule (the old "Work Status"). Not synced to counters."""
    PENDING, DONE = "PENDING", "DONE"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="work_items")
    date = models.DateField(help_text="Date given (or due)")
    work = models.CharField(max_length=200)
    assigned_to = models.CharField(max_length=150, blank=True, help_text="Username")
    status = models.CharField(max_length=8, default=PENDING, choices=[(PENDING, "Pending"), (DONE, "Done")])
    completed_on = models.DateField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True)
    created_by = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["status", "date", "created_at"]


class ClosingStockValue(models.Model):
    """Closing stock keyed in by the accountant for one financial year, as the old program's company "stkval". When
    set, the Profit & Loss and Balance Sheet use it instead of the average-cost value, and it is the next year's
    opening stock. Master only."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="closing_stock_values")
    fy_start = models.DateField(help_text="1 April of the year it is the closing stock of")
    value = models.DecimalField(max_digits=14, decimal_places=2)
    note = models.CharField(max_length=200, blank=True)
    set_by = models.CharField(max_length=150, blank=True)
    set_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["company", "fy_start"], name="uniq_closing_stock_per_year")]
