"""Tests mount both programs in one URLconf: Master at /, Biller at /biller/."""
from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

from sync.api import PingView, PullView, PushView

from .urls_common import urlpatterns as common

urlpatterns = common + [
    path("admin/", admin.site.urls),
    path("api/sync/push", PushView.as_view()),
    path("api/sync/pull", PullView.as_view()),
    path("api/sync/ping", PingView.as_view()),
    path("home/", RedirectView.as_view(pattern_name="accounts:dashboard"), name="home"),
    path("biller/", include("biller_ui.urls")),
    path("", include("accounts_ui.urls")),
]
