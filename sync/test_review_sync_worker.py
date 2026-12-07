"""sync_worker --noreload (used by shell/start-dev-mac.sh --light on slow machines)."""
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase, override_settings

from sync.management.commands.sync_worker import Command


@override_settings(DEBUG=True, MERDIBAN_MODE="biller")
class SyncWorkerReloadTests(SimpleTestCase):
    def test_debug_uses_autoreloader_by_default(self):
        with mock.patch("django.utils.autoreload.run_with_reloader") as reloader, \
                mock.patch.object(Command, "_loop") as loop:
            call_command("sync_worker", interval=5)
        reloader.assert_called_once()
        loop.assert_not_called()

    def test_noreload_runs_loop_directly(self):
        with mock.patch("django.utils.autoreload.run_with_reloader") as reloader, \
                mock.patch.object(Command, "_loop") as loop:
            call_command("sync_worker", "--noreload", interval=5)
        reloader.assert_not_called()
        loop.assert_called_once_with(5.0, False)
