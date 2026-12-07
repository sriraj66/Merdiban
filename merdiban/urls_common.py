from django.contrib.auth import views as auth_views
from django.urls import path

from masters.views import LoginView, PasswordDone, choose_company

urlpatterns = [
    path("login/", LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(next_page="login"), name="logout"),
    path("company/", choose_company, name="choose_company"),
    path("password/", auth_views.PasswordChangeView.as_view(template_name="password_change.html",
                                                           success_url="/password/done/"), name="password_change"),
    path("password/done/", PasswordDone.as_view(), name="password_change_done"),
]
