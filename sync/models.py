"""Sync tables. BillerState / Outbox / StockSnapshot / BalanceSnapshot live on counters;
LedgerMerge lives on the Master (and is copied to counters)."""
import uuid

from django.db import models

from masters.models import Company, Item, Ledger, Terminal


class BillerState(models.Model):
    """One row on each counter: who am I, where is the Master, how far have I synced."""

    terminal = models.ForeignKey(Terminal, null=True, blank=True, on_delete=models.SET_NULL, db_constraint=False)
    terminal_code = models.CharField(max_length=10, blank=True)
    master_url = models.CharField(max_length=200, blank=True)
    secret = models.CharField(max_length=128, blank=True)
    last_pull_version = models.BigIntegerField(default=0)
    snapshot_version = models.BigIntegerField(default=0)
    last_ok_at = models.DateTimeField(null=True, blank=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)
    synced_companies = models.JSONField(default=list, blank=True,
                                        help_text="Company ids this counter had at its last successful pull")

    @classmethod
    def get(cls) -> "BillerState":
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def online(self) -> bool:
        from django.utils import timezone

        # Online = the latest attempt worked, and recently (worker stopped -> offline after 30 s).
        recent = bool(self.last_ok_at) and (timezone.now() - self.last_ok_at).total_seconds() < 30
        return recent and not self.last_error

    @property
    def sync_state(self) -> str:
        """online · offline (Master not reachable — normal, billing goes on) · error (Master answered but
        the sync failed — a person must look; never shown as a plain "Offline")."""
        if self.online:
            return "online"
        from .biller import NOT_REACHABLE

        if self.last_error and self.last_error != NOT_REACHABLE:
            return "error"
        return "offline"

    @property
    def pending_count(self) -> int:
        return Outbox.objects.filter(status=Outbox.PENDING).count()

    @property
    def failed_count(self) -> int:
        """Bills the Master refused for good — must be shown to a person, never hidden."""
        return Outbox.objects.filter(status=Outbox.FAILED).count()


class Outbox(models.Model):
    PENDING, SENT, FAILED = "PENDING", "SENT", "FAILED"
    doc_type = models.CharField(max_length=12)  # "voucher" | "party"
    doc_id = models.UUIDField()
    rev = models.PositiveIntegerField(default=1)
    payload = models.JSONField()
    status = models.CharField(max_length=8, default=PENDING, db_index=True)
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.CharField(max_length=300, blank=True)
    next_try_at = models.DateTimeField(null=True, blank=True, help_text="Retry waits longer after each failure")
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]


class StockSnapshot(models.Model):
    """Stock per item as last reported by the Master."""

    item = models.OneToOneField(Item, primary_key=True, on_delete=models.CASCADE, db_constraint=False)
    qty = models.DecimalField(max_digits=12, decimal_places=3, default=0)


class BalanceSnapshot(models.Model):
    """Customer balance per company as last reported by the Master ("as of" shown on screen)."""

    ledger = models.ForeignKey(Ledger, on_delete=models.CASCADE, db_constraint=False)
    company = models.ForeignKey(Company, on_delete=models.CASCADE, db_constraint=False)
    balance = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    as_of = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["ledger", "company"], name="uniq_balance_snap")]


class Tombstone(models.Model):
    """A synced row was deleted on the Master; counters delete their copy on the next pull."""

    model = models.CharField(max_length=40)  # e.g. "customeritemrate"
    obj_id = models.UUIDField()
    version = models.BigIntegerField(db_index=True)
    at = models.DateTimeField(auto_now_add=True)


class LedgerMerge(models.Model):
    """A customer created offline turned out to be a duplicate; bills were moved to ``into``."""

    from_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    into = models.ForeignKey(Ledger, on_delete=models.CASCADE, related_name="+")
    version = models.BigIntegerField(default=0, db_index=True)
    at = models.DateTimeField(auto_now_add=True)
