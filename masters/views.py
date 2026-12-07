"""Login, logout, company selection — shared by both programs."""
from django import forms
from django.conf import settings
from django.contrib.auth import views as auth_views
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from .context import merdiban
from .models import FinancialYear


class LoginForm(AuthenticationForm):
    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if settings.MERDIBAN_MODE == "master" and not user.is_superuser:
            from .middleware import MASTER_ONLY_MESSAGE

            raise forms.ValidationError(MASTER_ONLY_MESSAGE, code="counter_only")


class LoginView(auth_views.LoginView):
    template_name = "login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True


@login_required
def choose_company(request):
    companies = merdiban(request)["companies"]
    if request.method == "POST":
        c = companies.filter(pk=request.POST.get("company")).first()
        if c:
            request.session["company_id"] = str(c.id)
            nxt = request.GET.get("next")
            if nxt and url_has_allowed_host_and_scheme(nxt, {request.get_host()}, request.is_secure()):
                return redirect(nxt)
            return redirect("home")
    today = timezone.localdate()
    rows = [{"company": c, "fy": FinancialYear.objects.filter(company=c, start__lte=today, end__gte=today).first()}
            for c in companies]
    return render(request, "choose_company.html", {"rows": rows})


def company_required(view):
    """Send the user to the company chooser until a company is selected."""

    @login_required
    def wrapper(request, *args, **kwargs):
        from .context import current_company

        company = current_company(request)
        if company is None:
            return redirect("choose_company")
        request.company = company
        return view(request, *args, **kwargs)

    wrapper.__name__ = view.__name__
    wrapper.__doc__ = view.__doc__
    return wrapper


class PasswordDone(auth_views.PasswordChangeDoneView):
    """After a password change: back to work with a message (counters get the new password on the next sync)."""

    def get(self, request, *args, **kwargs):
        from django.contrib import messages

        messages.success(request, "Password changed.")
        return redirect("home")
