"""Settings shared by both programs (Master and Biller).

Both programs install the same apps so the models are identical on both sides
(that is what makes UUID-based sync simple). What differs is the database,
the URLs exposed and ``MERDIBAN_MODE``.
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent
VAR_DIR = Path(os.environ.get("MERDIBAN_VAR_DIR", BASE_DIR / "var"))
VAR_DIR.mkdir(parents=True, exist_ok=True)

SECRET_KEY = os.environ.get("MERDIBAN_SECRET_KEY", "dev-only-change-me")
DEBUG = os.environ.get("MERDIBAN_DEBUG", "1") == "1"
if not DEBUG and SECRET_KEY == "dev-only-change-me":
    raise RuntimeError("Set MERDIBAN_SECRET_KEY in the config file before running with MERDIBAN_DEBUG=0")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "masters",
    "vouchers",
    "posting",
    "reports",
    "sync",
    "biller_ui",
    "accounts_ui",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "masters.middleware.MasterAdminOnlyMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "masters.context.merdiban",
            ],
        },
    },
]

WSGI_APPLICATION = "merdiban.wsgi.application"

AUTH_PASSWORD_VALIDATORS = []  # small LAN shop; set real validators before go-live

LANGUAGE_CODE = "en-in"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = False
USE_TZ = True

STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = VAR_DIR / "staticfiles"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "choose_company"  # after login without ?next= (Django's default /accounts/profile/ doesn't exist)

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": [],
    "UNAUTHENTICATED_USER": None,
}

# "master" or "biller" — set by the specific settings module.
MERDIBAN_MODE = "master"

# Which series restart at 1 every financial year (Q22: sales bills for now; client to confirm the rest).
MERDIBAN_SERIES_RESTART = {"SALE": True, "PURCHASE": False, "DAY_ENTRY": False, "CONVERSION": False, "ADJUST": False,
                           "SALE_RETURN": True, "PURCHASE_RETURN": False, "TCS_BILL": True}
