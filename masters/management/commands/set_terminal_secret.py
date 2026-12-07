from django.core.management.base import BaseCommand, CommandError

from masters.models import Terminal


class Command(BaseCommand):
    help = "Master only: set (or reset) the sync secret of a counter."

    def add_arguments(self, parser):
        parser.add_argument("terminal")
        parser.add_argument("secret")

    def handle(self, *args, terminal, secret, **opts):
        t = Terminal.objects.filter(code=terminal).first()
        if not t:
            raise CommandError(f"No counter {terminal}")
        t.set_secret(secret)
        t.save()
        self.stdout.write(self.style.SUCCESS(f"Secret set for {terminal}"))
