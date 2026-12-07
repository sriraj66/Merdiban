"""Master: accounts UI + sync API. Debug -> SQLite, production -> PostgreSQL. Bind it to the LAN IP only."""
import os

from .base import *  # noqa: F401,F403
from .base import DEBUG, VAR_DIR

MERDIBAN_MODE = "master"
ROOT_URLCONF = "merdiban.urls_master"
ALLOWED_HOSTS = os.environ.get("MERDIBAN_ALLOWED_HOSTS", "*").split(",")

# Debug -> SQLite (nothing to install). Production -> PostgreSQL. MERDIBAN_DB=sqlite|postgres overrides.
MERDIBAN_DB = os.environ.get("MERDIBAN_DB") or ("sqlite" if DEBUG else "postgres")

if MERDIBAN_DB == "postgres":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("PGDATABASE", "merdiban"),
            "USER": os.environ.get("PGUSER", "merdiban"),
            "PASSWORD": os.environ.get("PGPASSWORD", "merdiban"),
            "HOST": os.environ.get("PGHOST", "127.0.0.1"),
            "PORT": os.environ.get("PGPORT", "5432"),
            "ATOMIC_REQUESTS": False,
        }
    }
else:  # development / trying out
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": VAR_DIR / "master.sqlite3",
            "OPTIONS": {"init_command": "PRAGMA journal_mode=WAL;", "transaction_mode": "IMMEDIATE", "timeout": 20},
        }
    }
