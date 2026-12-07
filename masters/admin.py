from django import forms
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin

from .models import (
    Company, CustomerItemRate, FinancialYear, GroupItemRate, Item, Ledger, LedgerOpening, PriceGroup, Terminal,
    UserCompany,
)


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ["code", "name", "city", "state_code", "gstin", "default_bank", "is_active"]


@admin.register(FinancialYear)
class FinancialYearAdmin(admin.ModelAdmin):
    list_display = ["company", "label", "start", "end", "status"]
    list_filter = ["company", "status"]
    readonly_fields = ["status"]  # closing/reopening comes with the Close-FY wizard (phase 4)


class TerminalForm(forms.ModelForm):
    new_secret = forms.CharField(required=False, help_text="Set or change the sync secret for this counter")

    class Meta:
        model = Terminal
        fields = ["code", "name", "companies"]

    def save(self, commit=True):
        obj = super().save(commit=False)
        if self.cleaned_data.get("new_secret"):
            obj.set_secret(self.cleaned_data["new_secret"])
        if commit:
            obj.save()
            self.save_m2m()
        return obj


@admin.register(Terminal)
class TerminalAdmin(admin.ModelAdmin):
    form = TerminalForm
    list_display = ["code", "name", "last_seen_at"]
    filter_horizontal = ["companies"]


class OpeningInline(admin.TabularInline):
    model = LedgerOpening
    extra = 0


@admin.register(Ledger)
class LedgerAdmin(admin.ModelAdmin):
    list_display = ["name", "klass", "mobile", "city", "gstin", "price_group", "system_code"]
    list_filter = ["klass"]
    search_fields = ["name", "mobile", "gstin", "code"]
    inlines = [OpeningInline]


@admin.register(Item)
class ItemAdmin(admin.ModelAdmin):
    list_display = ["company", "code", "part_no", "name", "gst_pct", "rate", "rate1", "cost_rate"]
    list_filter = ["company"]
    search_fields = ["code", "name", "part_no", "thanglish"]


class GroupRateInline(admin.TabularInline):
    model = GroupItemRate
    extra = 0
    autocomplete_fields = ["item"]


@admin.register(PriceGroup)
class PriceGroupAdmin(admin.ModelAdmin):
    list_display = ["name", "discount_pct"]
    inlines = [GroupRateInline]


@admin.register(CustomerItemRate)
class CustomerItemRateAdmin(admin.ModelAdmin):
    list_display = ["ledger", "item", "rate"]
    autocomplete_fields = ["ledger", "item"]


class UserCompanyInline(admin.TabularInline):
    model = UserCompany
    extra = 0
    verbose_name_plural = "Companies this user may use"


User = get_user_model()
admin.site.unregister(User)


@admin.register(User)
class MerdibanUserAdmin(UserAdmin):
    inlines = [UserCompanyInline]


admin.site.site_header = "Merdiban setup"
