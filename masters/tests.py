from io import StringIO

from django.core.management import CommandError, call_command
from django.db.models import Sum
from django.test import TestCase

from masters.models import Company
from posting.models import LedgerPosting
from reports.services import stock_report
from vouchers.models import Voucher


class DummyDataTests(TestCase):
    def test_seed_dummy_is_consistent(self):
        call_command("seed_demo", stdout=StringIO())
        call_command("seed_dummy", "--days", "8", stdout=StringIO())
        self.assertGreater(Voucher.objects.filter(vtype="SALE").count(), 50)
        for vtype in ("PURCHASE", "DAY_ENTRY", "CONVERSION", "ADJUST"):
            self.assertTrue(Voucher.objects.filter(vtype=vtype).exists(), vtype)
        t = LedgerPosting.objects.aggregate(d=Sum("debit"), c=Sum("credit"))
        self.assertEqual(t["d"], t["c"])
        for c in Company.objects.all():
            self.assertFalse([r.item.code for r in stock_report(c) if r.closing < 0], c.code)
        with self.assertRaises(CommandError):  # second run refused
            call_command("seed_dummy", stdout=StringIO())
