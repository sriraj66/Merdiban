from django.urls import include, path
from django.views.generic import RedirectView

from .urls_common import urlpatterns as common

urlpatterns = common + [
    path("home/", RedirectView.as_view(pattern_name="biller:billing"), name="home"),
    path("", include("biller_ui.urls")),
]
