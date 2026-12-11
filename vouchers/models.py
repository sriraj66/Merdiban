"""Every document is a Voucher: sales, purchase, day entry, conversion, stock adjustment."""
import uuid

from django.db import models

from masters.models import Company, FinancialYear, Item, Ledger, SyncModel


class Voucher(SyncModel):
    SALE, PURCHASE, DAY_ENTRY, CONVERSION, ADJUST = "SALE", "PURCHASE", "DAY_ENTRY", "CONVERSION", "ADJUST"
    SALE_RETURN, PURCHASE_RETURN = "SALE_RETURN", "PURCHASE_RETURN"
    OPENING_SALE, OPENING_PURCHASE = "OPENING_SALE", "OPENING_PURCHASE"  # unpaid bills brought from old software
    TCS_BILL = "TCS_BILL"  # TCS collected from a customer on its own, without items (the old "TCS Entry", series ST)
    TYPES = [
        (SALE, "Sales bill"),
        (PURCHASE, "Purchase"),
        (SALE_RETURN, "Sales return"),
        (PURCHASE_RETURN, "Purchase return"),
        (OPENING_SALE, "Opening bill (customer)"),
        (OPENING_PURCHASE, "Opening bill (supplier)"),
        (TCS_BILL, "TCS bill"),
        (DAY_ENTRY, "Day entry"),
        (CONVERSION, "Conversion"),
        (ADJUST, "Stock adjustment"),
    ]
    TRADE = (SALE, PURCHASE, SALE_RETURN, PURCHASE_RETURN)  # item vouchers with tax and payment
    ITEM_TRADE = TRADE
    COUNTER_TYPES = TRADE  # what a counter may send to the Master
    RETURNS = (SALE_RETURN, PURCHASE_RETURN)
    STOCK_IN = (PURCHASE, SALE_RETURN)  # goods come in
    SUPPLIER_SIDE = (PURCHASE, PURCHASE_RETURN)  # the party is a supplier
    RETURN_OF = {SALE_RETURN: SALE, PURCHASE_RETURN: PURCHASE}
    # bills that Day Entry can settle: the real ones and the unpaid bills brought in as openings (they post nothing —
    # the party's opening balance already carries the money)
    OPENING_OF = {SALE: OPENING_SALE, PURCHASE: OPENING_PURCHASE}
    OPENINGS = (OPENING_SALE, OPENING_PURCHASE)
    CASH, CJO = "CASH", "CJO"
    ACTIVE, CANCELLED = "ACTIVE", "CANCELLED"
    PENDING, SYNCED = "PENDING", "SYNCED"

    company = models.ForeignKey(Company, on_delete=models.PROTECT)
    fy = models.ForeignKey(FinancialYear, on_delete=models.PROTECT)
    vtype = models.CharField(max_length=16, choices=TYPES, default=SALE)
    terminal_code = models.CharField(max_length=10)
    seq = models.PositiveIntegerField()
    number = models.CharField(max_length=40, db_index=True)
    date = models.DateField()
    party = models.ForeignKey(Ledger, null=True, blank=True, on_delete=models.PROTECT)
    party_name = models.CharField(max_length=120, blank=True)
    # GST facts at the time of the bill, so later edits to the customer can't change a filed return
    party_gstin = models.CharField(max_length=15, blank=True)
    party_state = models.CharField(max_length=2, blank=True)
    narration = models.CharField(max_length=200, blank=True)
    supplier_invoice_no = models.CharField(max_length=40, blank=True)
    supplier_invoice_date = models.DateField(null=True, blank=True)
    entry_code = models.CharField(max_length=4, blank=True, help_text="Day entry: CASH (in hand) or CJO (bank)")
    cash_bank_ledger = models.ForeignKey(Ledger, null=True, blank=True, on_delete=models.PROTECT, related_name="+",
                                         help_text="Day entry CJO: bank ledger")
    header = models.JSONField(default=dict, blank=True, help_text="Day entry: name, address, city, gstin")
    include_tax = models.BooleanField(default=True)
    round_off_enabled = models.BooleanField(default=True)
    inter_state = models.BooleanField(default=False)
    taxable = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    cgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    sgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    igst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    discount = models.DecimalField(max_digits=14, decimal_places=2, default=0, help_text="Bill discount (after tax)")
    other_charges = models.DecimalField(max_digits=14, decimal_places=2, default=0,
                                        help_text="Freight / loading / other charges on the bill (after tax)")
    round_off = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    tcs_amount = models.DecimalField("TCS", max_digits=14, decimal_places=2, default=0)
    is_estimate = models.BooleanField(default=False, help_text="Estimate: own number series, printed as ESTIMATION")
    gst_entry = models.BooleanField(default=False, help_text="GST entry: an invoice without items — its one line books "
                                                           "the taxable value to the chosen ledger. Made on the Master only.")
    vehicle_no = models.CharField("Vehicle / lorry no", max_length=20, blank=True)
    eway_bill_no = models.CharField("E-way bill no", max_length=20, blank=True)
    against = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="returns",
                                help_text="Return: the original bill")
    against_number = models.CharField(max_length=40, blank=True, help_text="Return: original bill number")
    status = models.CharField(max_length=10, default=ACTIVE, choices=[(ACTIVE, "Active"), (CANCELLED, "Cancelled")])
    rev = models.PositiveIntegerField(default=1)
    conflict = models.BooleanField(default=False, help_text="Two edits from the same revision — review")
    created_by = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # Biller side only
    sync_status = models.CharField(max_length=8, default=PENDING)
    acked_version = models.BigIntegerField(null=True, blank=True)
    acked_stock = models.JSONField(default=dict, blank=True)  # {item_id: qty effect} at last ack

    class Meta:
        ordering = ["-date", "-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["company", "fy", "vtype", "is_estimate", "terminal_code", "seq"],
                                    name="uniq_voucher_no_est")
        ]

    def __str__(self):
        return self.number

    @property
    def tax_total(self):
        return self.cgst + self.sgst + self.igst

    @property
    def is_cancelled(self):
        return self.status == self.CANCELLED

    @property
    def payment_label(self):
        modes = [p.mode for p in self.payments.all() if p.amount]
        if not modes:
            return "-"
        return "+".join(dict.fromkeys(modes))

    def stock_effect(self) -> dict:
        """{item_id: signed qty} this voucher applies to stock (in = +, out = -). A pack sold from a bulk item
        moves the bulk item."""
        if self.is_cancelled:
            return {}
        eff: dict[str, float] = {}
        for line in self.lines.select_related("item__stock_item"):
            if line.item_id is None:
                continue
            target, factor = line.item.stock_unit()
            key = str(target.id)
            eff[key] = eff.get(key, 0) + float(line.qty * factor) * (1 if line.direction == VoucherLine.IN else -1)
        return eff

    # Day entry code as staff call it: CJO (UPI / NEFT / RTGS through the bank) is shown as CREDIT.
    # The stored code stays CJO so old entries and reports keep working.
    ENTRY_CODE_LABELS = {"CASH": "CASH", "CJO": "CREDIT"}

    @property
    def entry_code_label(self):
        return self.ENTRY_CODE_LABELS.get(self.entry_code, self.entry_code)

    @property
    def type_prefix(self):
        return {"SALE": "", "PURCHASE": "PUR", "DAY_ENTRY": "DE", "CONVERSION": "CO", "ADJUST": "ADJ",
                "SALE_RETURN": "SR", "PURCHASE_RETURN": "PR", "OPENING_SALE": "OB", "OPENING_PURCHASE": "OBP", "TCS_BILL": "ST"}[self.vtype]

    @property
    def is_return(self):
        return self.vtype in self.RETURNS

    @property
    def stock_in(self):
        return self.vtype in self.STOCK_IN

    @property
    def gross(self):
        """Sum of the lines (taxable + tax), before bill discount, other charges and round off."""
        return self.taxable + self.cgst + self.sgst + self.igst

    @property
    def tax(self):
        return self.cgst + self.sgst + self.igst


class VoucherLine(models.Model):
    """An item line (sale, purchase, conversion, adjustment) or a ledger line (day entry)."""

    IN, OUT = "IN", "OUT"
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    voucher = models.ForeignKey(Voucher, on_delete=models.CASCADE, related_name="lines")
    sno = models.PositiveIntegerField()
    direction = models.CharField(max_length=3, default=OUT, help_text="Stock in or out")
    item = models.ForeignKey(Item, null=True, blank=True, on_delete=models.PROTECT)
    item_code = models.CharField(max_length=20, blank=True)
    item_name = models.CharField(max_length=120, blank=True)
    ledger = models.ForeignKey(Ledger, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    dc = models.CharField(max_length=1, blank=True, help_text="Day entry: D or C")
    description = models.CharField(max_length=150, blank=True)
    line_narration = models.CharField(max_length=200, blank=True)
    cost_value = models.DecimalField(max_digits=14, decimal_places=2, default=0, help_text="Stock value at cost (no GST)")
    tamil_name = models.CharField(max_length=120, blank=True)
    uom = models.CharField(max_length=4, blank=True)
    hsn = models.CharField(max_length=10, blank=True)
    gst_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    qty = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    rate = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    rate1 = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    rule = models.CharField(max_length=6, blank=True, help_text="Which price rule gave the rate")
    taxable = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    cgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    sgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    igst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    stock_seen = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    stock_override = models.BooleanField(default=False, help_text="Billed although stock was not enough")

    class Meta:
        ordering = ["sno"]


class PaymentSplit(models.Model):
    CASH, BANK, CREDIT = "CASH", "BANK", "CREDIT"
    MODES = [(CASH, "Cash (in hand)"), (BANK, "Bank (UPI/NEFT/RTGS)"), (CREDIT, "Credit (pay later)")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    voucher = models.ForeignKey(Voucher, on_delete=models.CASCADE, related_name="payments")
    mode = models.CharField(max_length=6, choices=MODES)
    ledger = models.ForeignKey(Ledger, null=True, blank=True, on_delete=models.PROTECT, help_text="Bank ledger for BANK")
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    reference = models.CharField(max_length=60, blank=True)


class VoucherRevision(models.Model):
    """Every create / edit / cancel is kept (audit trail + conflict review)."""

    CREATE, EDIT, CANCEL = "CREATE", "EDIT", "CANCEL"
    voucher = models.ForeignKey(Voucher, on_delete=models.CASCADE, related_name="revisions")
    rev = models.PositiveIntegerField()
    base_rev = models.PositiveIntegerField(default=0)
    action = models.CharField(max_length=6)
    terminal_code = models.CharField(max_length=10)
    username = models.CharField(max_length=150, blank=True)
    at = models.DateTimeField()
    reason = models.CharField(max_length=200, blank=True)
    payload = models.JSONField()

    class Meta:
        ordering = ["voucher", "rev", "at"]


class Series(models.Model):
    """Running number per company + FY + voucher type + counter (Biller side)."""

    company = models.ForeignKey(Company, on_delete=models.CASCADE)
    fy_label = models.CharField(max_length=5)
    vtype = models.CharField(max_length=16)
    terminal_code = models.CharField(max_length=10)
    last = models.PositiveIntegerField(default=0)
    restart_each_fy = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "fy_label", "vtype", "terminal_code"], name="uniq_series")
        ]


class BillAllocation(models.Model):
    """Day entry: how much of a line's money was received (customer) / paid (supplier) against which bill.
    What is not allocated stays "on account". Only the credit (pay later) part of a bill can be settled."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    line = models.ForeignKey(VoucherLine, on_delete=models.CASCADE, related_name="allocations")
    bill = models.ForeignKey(Voucher, on_delete=models.PROTECT, related_name="settlements")
    amount = models.DecimalField(max_digits=14, decimal_places=2)

    class Meta:
        ordering = ["bill__date", "bill__number"]


class CashCount(models.Model):
    """Day close: notes and coins counted in the drawer, compared with the books' cash in hand."""

    DENOMINATIONS = [500, 200, 100, 50, 20, 10, 5, 2, 1]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(Company, on_delete=models.CASCADE)
    date = models.DateField()
    counts = models.JSONField(default=dict, help_text="{denomination: number of notes / coins}")
    coins = models.DecimalField(max_digits=12, decimal_places=2, default=0, help_text="Loose coins / paise total")
    counted = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    book_cash = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    note = models.CharField(max_length=200, blank=True)
    username = models.CharField(max_length=150, blank=True)
    at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date"]
        constraints = [models.UniqueConstraint(fields=["company", "date"], name="uniq_cash_count")]

    @property
    def difference(self):
        return self.counted - self.book_cash
