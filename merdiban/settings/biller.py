"""Biller: runs on each counter with its own SQLite DB. Bind to 127.0.0.1 only."""
import os

from .base import *  # noqa: F401,F403
from .base import VAR_DIR

MERDIBAN_MODE = "biller"
ROOT_URLCONF = "merdiban.urls_biller"
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get("MERDIBAN_BILLER_DB", VAR_DIR / "biller.sqlite3"),
        "OPTIONS": {
            # WAL keeps billing fast while the sync worker writes in the background.
            "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
            "transaction_mode": "IMMEDIATE",
            "timeout": 20,
        },
    }
}

# Printing: "browser" (Chrome --kiosk-printing, silent), "escpos-usb", "escpos-network", "file"
MERDIBAN_PRINTER = {
    "backend": os.environ.get("MERDIBAN_PRINTER", "browser"),
    "host": os.environ.get("MERDIBAN_PRINTER_HOST", ""),
    "usb_vendor": os.environ.get("MERDIBAN_PRINTER_USB_VENDOR", ""),
    "usb_product": os.environ.get("MERDIBAN_PRINTER_USB_PRODUCT", ""),
}
