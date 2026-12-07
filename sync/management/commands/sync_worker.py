import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from sync.biller import NOT_REACHABLE, run_once


class Command(BaseCommand):
    help = "Counter only: push pending bills to the Master and pull changes, forever (or --once)."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")
        parser.add_argument("--interval", type=float, default=3.0, help="seconds between rounds")
        parser.add_argument("--noreload", action="store_true",
                            help="debug mode: don't restart on code changes (saves CPU on slow machines)")

    def handle(self, *args, once=False, interval=3.0, noreload=False, **opts):
        if settings.MERDIBAN_MODE != "biller":
            raise CommandError("Run this with the biller settings (DJANGO_SETTINGS_MODULE=merdiban.settings.biller)")
        if settings.DEBUG and not once and not noreload:
            # Development: restart on code changes like runserver does. Without this a worker started before
            # a fix keeps running the old code (it kept showing a fixed sync error as "Offline").
            from django.utils import autoreload

            autoreload.run_with_reloader(self._loop, interval)
            return
        self._loop(interval, once)

    def _loop(self, interval=3.0, once=False):
        last_ok = last_error = None
        while True:
            res = run_once()
            if res["ok"] != last_ok or res.get("sent") or (not res["ok"] and res["error"] != last_error):
                msg = f"online, sent {res.get('sent', 0)}" if res["ok"] else (
                    f"offline: {res['error']}" if res["error"] == NOT_REACHABLE else f"SYNC ERROR: {res['error']}")
                self.stdout.write(time.strftime("%H:%M:%S ") + msg)
                last_ok = res["ok"]
            last_error = res.get("error")
            if once:
                return
            time.sleep(interval)
