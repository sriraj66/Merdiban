from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from sync.biller import run_once
from sync.models import BillerState


class Command(BaseCommand):
    help = "Counter only: connect this counter to the Master and download data."

    def add_arguments(self, parser):
        parser.add_argument("--master", required=True, help="e.g. http://192.168.1.10:8000")
        parser.add_argument("--terminal", required=True, help="counter code, e.g. T1")
        parser.add_argument("--secret", required=True, help="secret set for this counter on the Master")
        parser.add_argument("--if-needed", action="store_true",
                            help="do nothing if this counter is already set up (used by the start scripts)")

    def handle(self, *args, master, terminal, secret, if_needed=False, **opts):
        if settings.MERDIBAN_MODE != "biller":
            raise CommandError("Run this with the biller settings (DJANGO_SETTINGS_MODULE=merdiban.settings.biller)")
        state = BillerState.get()
        if if_needed and state.terminal_code:
            if state.terminal_code != terminal:
                raise CommandError(f"This counter is set up as {state.terminal_code}, but the config says {terminal}")
            if state.master_url != master.rstrip("/") or state.secret != secret:
                # Master moved to a new IP or the secret was reset: just remember it
                state.master_url, state.secret = master.rstrip("/"), secret
                state.save()
            self.stdout.write(f"Counter {terminal} already set up (Master {state.master_url}).")
            return
        if state.terminal_code and state.terminal_code != terminal:
            raise CommandError(f"This counter is already set up as {state.terminal_code}")
        state.master_url = master.rstrip("/")
        state.terminal_code = terminal
        state.secret = secret
        state.save()
        res = run_once()
        if not res["ok"]:
            raise CommandError(f"Could not reach the Master: {res['error']}")
        self.stdout.write(self.style.SUCCESS(f"Counter {terminal} connected to {state.master_url}; data downloaded."))
