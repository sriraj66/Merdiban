"""Import ledgers, balances, items, stock and unpaid bills from the old software's MySQL dump.

    manage.py import_legacy dump.sql --company A [--as-on 2027-04-01] [--dry-run]
"""
import datetime as dt

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from masters.legacy_import import apply_import, plan_import
from masters.models import Company


class Command(BaseCommand):
    help = "Import from the old billing software's MySQL dump (.sql) into one company"

    def add_arguments(self, parser):
        parser.add_argument("dump")
        parser.add_argument("--company", required=True, help="Merdiban company code, e.g. A")
        parser.add_argument("--as-on", help="Balances on this day (YYYY-MM-DD); default: day after the last entry")
        parser.add_argument("--dry-run", action="store_true", help="Only show what would be imported")

    def handle(self, *args, dump, company, as_on=None, dry_run=False, **opts):
        if settings.MERDIBAN_MODE != "master":
            raise CommandError("Run this on the Master")
        c = Company.objects.filter(code__iexact=company).first()
        if c is None:
            raise CommandError(f"No company {company} — create it in Setup › Companies first")
        try:
            plan = plan_import(dump, dt.date.fromisoformat(as_on) if as_on else None)
        except (ValueError, OSError) as e:
            raise CommandError(str(e))
        self.stdout.write(f"Balances as on {plan.as_on:%d-%m-%Y} (last entry in the file: {plan.last_date})")
        self.stdout.write(f"{len(plan.ledgers)} ledgers, {len(plan.balances)} balances (Dr {plan.total_dr} / "
                          f"Cr {plan.total_cr}), {len(plan.items)} items, {len(plan.bills)} unpaid bills")
        for w in plan.warnings[:20]:
            self.stdout.write(self.style.WARNING(w))
        if dry_run:
            return
        made = apply_import(plan, c)
        self.stdout.write(self.style.SUCCESS(f"Imported into {c.code}: {made}"))
