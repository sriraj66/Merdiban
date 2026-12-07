"""Setup screens for admins: companies, counters, users (instead of the Django admin)."""
from functools import wraps

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Max
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from core.paging import paginate
from masters.models import Company, FinancialYear, Terminal, ensure_system_ledgers
from vouchers.models import Voucher

from .forms import CompanyForm, TerminalForm, UserForm


def admin_required(view):
    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_superuser:
            return HttpResponseForbidden("Only an admin can open Setup.")
        return view(request, *args, **kwargs)

    return wrapper


def _form_page(request, form, title, back, note=""):
    return render(request, "accounts/setup_form.html", {"form": form, "title": title, "back": back, "note": note})


@admin_required
def companies(request):
    rows = Company.objects.annotate(bills=Count("voucher")).select_related("default_bank").order_by("code")
    return render(request, "accounts/setup_companies.html", {"rows": paginate(request, rows)})


@admin_required
def company_edit(request, pk=None):
    obj = get_object_or_404(Company, pk=pk) if pk else None
    form = CompanyForm(request.POST or None, request.FILES or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        c = form.save()
        ensure_system_ledgers()
        FinancialYear.for_date(c, timezone.localdate())  # open the current financial year
        messages.success(request, f"Saved company {c.code} – {c.name}")
        if not request.session.get("company_id"):
            request.session["company_id"] = str(c.id)
        return redirect("accounts:setup_companies")
    return _form_page(request, form, f"Company {obj.code}" if obj else "New company", reverse("accounts:setup_companies"),
                      "The code is printed in every bill number (e.g. C/T1/26-27/000001) and can't change once bills exist.")


@admin_required
def terminals(request):
    last = dict(Voucher.objects.values_list("terminal_code").annotate(m=Max("created_at")))
    rows = [(t, last.get(t.code)) for t in Terminal.objects.prefetch_related("companies").order_by("code")]
    return render(request, "accounts/setup_terminals.html", {"rows": paginate(request, rows)})


@admin_required
def terminal_edit(request, pk=None):
    obj = get_object_or_404(Terminal, pk=pk) if pk else None
    form = TerminalForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        t = form.save()
        secret = form.cleaned_data.get("new_secret")
        if secret:
            messages.success(request, f"Saved counter {t.code}. Put these in that PC's deploy/counter.conf: "
                                      f"MERDIBAN_TERMINAL={t.code}  MERDIBAN_TERMINAL_SECRET={secret}")
        else:
            messages.success(request, f"Saved counter {t.code}")
        return redirect("accounts:setup_terminals")
    return _form_page(request, form, f"Counter {obj.code}" if obj else "New counter", reverse("accounts:setup_terminals"),
                      "A counter only downloads and bills the companies ticked here. The secret proves to the Master "
                      "that bills really come from this counter.")


@admin_required
def users(request):
    User = get_user_model()
    rows = User.objects.prefetch_related("company_access__company").order_by("-is_superuser", "username")
    return render(request, "accounts/setup_users.html", {"rows": paginate(request, rows)})


@admin_required
def user_edit(request, pk=None):
    User = get_user_model()
    obj = get_object_or_404(User, pk=pk) if pk else None
    form = UserForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        User = get_user_model()
        stays_admin = form.cleaned_data.get("is_admin") and form.cleaned_data.get("is_active")
        other_admins = User.objects.filter(is_superuser=True, is_active=True).exclude(pk=obj.pk if obj else None)
        if obj and obj.pk == request.user.pk and not form.cleaned_data.get("is_admin"):
            form.add_error("is_admin", "You can't remove your own admin right.")
        elif obj and obj.pk == request.user.pk and not form.cleaned_data.get("is_active"):
            form.add_error("is_active", "You can't disable your own login.")
        elif obj and obj.is_superuser and not stays_admin and not other_admins.exists():
            form.add_error(None, "This is the only active admin — make another admin first.")
        else:
            u = form.save()
            messages.success(request, f"Saved user {u.username}. Counters get the change on their next sync.")
            return redirect("accounts:setup_users")
    return _form_page(request, form, f"User {obj.username}" if obj else "New user", reverse("accounts:setup_users"),
                      "Billers log in on counters with the same username and password.")
