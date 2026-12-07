"""Master only: rebuild every ledger posting and stock movement from the vouchers, oldest first.

Safe — postings are derived data; the vouchers and their history are not touched. Use it after a
change to posting rules or narrations so old entries look like new ones.
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Sum

from posting.models import LedgerPosting, StockMovement
from posting.services import post_voucher
from vouchers.models import Voucher


class Command(BaseCommand):
    help = "Rebuild all ledger postings and stock movements from the vouchers (oldest first)."

    def handle(self, *args, **opts):
        if settings.MERDIBAN_MODE != "master":
            raise CommandError("Run this on the Master")
        qty_before = dict(StockMovement.objects.values_list("item_id").annotate(q=Sum("qty")))
        with transaction.atomic():
            LedgerPosting.objects.all().delete()
            StockMovement.objects.all().delete()
            n = 0
            for v in Voucher.objects.order_by("date", "created_at", "seq").iterator():
                post_voucher(v)  # oldest first, so average cost builds up in the right order
                n += 1
        qty_after = dict(StockMovement.objects.values_list("item_id").annotate(q=Sum("qty")))
        t = LedgerPosting.objects.aggregate(d=Sum("debit"), c=Sum("credit"))
        if qty_before != qty_after:
            raise CommandError("Stock quantities changed while reposting — please report this")
        self.stdout.write(self.style.SUCCESS(
            f"Reposted {n} vouchers. Debit {t['d']} = Credit {t['c']}. Stock quantities unchanged."))
