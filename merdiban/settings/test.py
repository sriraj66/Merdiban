"""Test settings: SQLite in memory. Mode is switched per test with override_settings."""
from .base import *  # noqa: F401,F403

MERDIBAN_MODE = "master"
ROOT_URLCONF = "merdiban.urls_test"
ALLOWED_HOSTS = ["*"]
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
MERDIBAN_PRINTER = {"backend": "file"}
