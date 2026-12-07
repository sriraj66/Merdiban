"""Derived tables. Every report (Day Book, statements, stock, P&L, GST) reads from these two."""
from django.db import models

from masters.models import Company, FinancialYear, Item, Ledger
from vouchers.models import Voucher


class StockMovement(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE)
    fy = models.ForeignKey(FinancialYear, on_delete=models.CASCADE)
    item = models.ForeignKey(Item, on_delete=models.PROTECT)
    voucher = models.ForeignKey(Voucher, on_delete=models.CASCADE, related_name="stock_moves")
    date = models.DateField(db_index=True)
    qty = models.DecimalField(max_digits=12, decimal_places=3)  # + in, - out
    value = models.DecimalField(max_digits=14, decimal_places=2, default=0)  # at cost, without GST

    class Meta:
        indexes = [models.Index(fields=["company", "item", "date"])]


class LedgerPosting(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE)
    fy = models.ForeignKey(FinancialYear, on_delete=models.CASCADE)
    ledger = models.ForeignKey(Ledger, on_delete=models.PROTECT)
    voucher = models.ForeignKey(Voucher, on_delete=models.CASCADE, related_name="postings")
    date = models.DateField(db_index=True)
    sno = models.PositiveSmallIntegerField(default=0)
    debit = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    credit = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    narration = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["date", "id"]
        indexes = [models.Index(fields=["company", "ledger", "date"])]
