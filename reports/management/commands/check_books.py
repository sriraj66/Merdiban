"""Run the book-keeping self-checks on this database (Master).

  manage.py check_books              # all companies, today
  manage.py check_books --days 45    # also walk the last 45 days (Day Book chain, daily sales)
Exit code 1 when anything disagrees, so it can run from cron / before closing the year.
"""
import sys

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from reports.checks import check_all


class Command(BaseCommand):
    help = "Check that bills, ledgers, Day Book, statements, stock and GST all agree."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=0, help="also check each of the last N days")

    def handle(self, *args, days=0, **opts):
        if settings.MERDIBAN_MODE != "master":
            raise CommandError("Run this on the Master")
        problems = check_all(days=days)
        if not problems:
            self.stdout.write(self.style.SUCCESS("Books are consistent: every check passed."))
            return
        for p in problems[:200]:
            self.stdout.write(self.style.ERROR(p))
        self.stdout.write(self.style.ERROR(f"{len(problems)} problem(s) found."))
        sys.exit(1)
