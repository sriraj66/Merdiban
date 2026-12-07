from decimal import Decimal

from django import forms

from core.calc import rate1_from_rate

from masters.models import Item, Ledger


class Sectioned:
    """Lay a form out in titled sections on a 12-column grid.

    ``layout = [(title, hint, [(field_name, span), ...]), ...]`` — span is 3 / 4 / 6 / 8 / 12 columns.
    Tick boxes are collected under the section's fields as option rows; multi-choice fields become a
    tidy grid of choices. Any field not listed is added in a last section, so nothing is ever hidden.
    """

    layout: list = []

    def _kind(self, bf):
        w = bf.field.widget
        if isinstance(w, forms.CheckboxSelectMultiple):
            return "multi"
        if isinstance(w, forms.CheckboxInput):
            return "check"
        return "input"

    def sections(self):
        seen, out = set(), []
        for title, hint, items in self.layout + [("More", "", [(n, 6) for n in self.fields])]:
            fields, options = [], []
            for name, span in items:
                if name in seen or name not in self.fields:
                    continue
                seen.add(name)
                bf = self[name]
                kind = self._kind(bf)
                (options if kind == "check" else fields).append(
                    {"bf": bf, "span": 12 if kind == "multi" else span, "kind": kind})
            if fields or options:
                out.append({"title": title, "hint": hint, "fields": fields, "options": options})
        return out


class ItemForm(Sectioned, forms.ModelForm):
    layout = [
        ("Item", "How the item is found and printed", [
            ("code", 3), ("part_no", 3), ("name", 6),
            ("tamil_name", 6), ("thanglish", 6),
            ("grr_name", 6), ("brand", 3), ("klass", 3),
        ]),
        ("Unit and tax", "", [
            ("uom", 3), ("decimals", 3), ("gst_pct", 3), ("hsn", 3),
            ("formula", 3), ("counter", 3),
        ]),
        ("Rates", "Rate includes GST · Rate1 (without GST) is filled in from Rate and GST % — change it if needed",
         [("rate", 4), ("rate1", 4)]),
        ("Opening stock", "Stock in hand when you start using Merdiban", [
            ("opening_stock", 4), ("opening_rate", 4), ("stock_item", 12), ("is_active", 12),
        ]),
    ]

    class Meta:
        model = Item
        fields = [
            "code", "part_no", "name", "tamil_name", "thanglish", "grr_name", "formula", "counter", "uom",
            "gst_pct", "hsn", "brand", "klass", "decimals", "rate", "rate1",
            "opening_stock", "opening_rate", "stock_item", "is_active",
        ]
        help_texts = {"rate1": "Without GST · set from Rate and GST %, you may change it", "formula": "",
                      "decimals": "0 = whole units only · 3 = loose goods by weight",
                      "part_no": "Typed in the code box to fetch the item", "thanglish": "Tamil name in English letters",
                      "grr_name": "Group used in the stock report"}
        labels = {"klass": "Class", "uom": "Unit (UOM)", "gst_pct": "GST %", "hsn": "HSN code", "rate1": "Rate1",
                  "opening_stock": "Opening stock", "opening_rate": "Opening rate",
                  "is_active": "Active", "grr_name": "GRR name", "tamil_name": "Tamil name"}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        if company is not None:
            self.instance.company = company
        self.fields["formula"].required = False  # blank = 0 = not counted in litres
        self.fields["formula"].widget.attrs["placeholder"] = "e.g. 16.5"
        own = company or (self.instance.company if self.instance.company_id else None)
        qs = Item.objects.filter(company=own, stock_item__isnull=True)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        self.fields["stock_item"].queryset = qs.order_by("code")
        self.fields["stock_item"].label = "Sold from the stock of (bulk item)"
        self.fields["stock_item"].empty_label = "— its own stock —"

    def clean_decimals(self):
        value = self.cleaned_data.get("decimals") or 0
        if value > 3:  # quantities are stored with 3 decimals (grams / millilitres)
            raise forms.ValidationError("0 to 3 only — 0 = whole units, 3 = loose goods by weight")
        return value

    def clean_formula(self):
        value = self.cleaned_data.get("formula")
        if value is not None and value < 0:
            raise forms.ValidationError("Litres can't be negative")
        return value or 0

    def clean(self):
        data = super().clean()
        rate, gst, rate1 = data.get("rate"), data.get("gst_pct"), data.get("rate1")
        if rate is not None and gst is not None and rate1 is not None:
            exact = rate1_from_rate(rate, gst)
            # the screen fills Rate1 as you type Rate; a last-digit difference from the browser's sum
            # is not a typed price — keep the exact figure the bills use
            if abs(rate1 - exact) <= Decimal("0.0001"):
                data["rate1"] = exact
        return data

    def clean_code(self):
        code = self.cleaned_data["code"].strip()
        clash = Item.objects.filter(company=self.instance.company, code__iexact=code).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError("This code is already used in this company")
        return code


class LedgerForm(Sectioned, forms.ModelForm):
    layout = [
        ("Ledger", "", [("name", 6), ("code", 3), ("alias_code", 3), ("klass", 6), ("group", 6)]),
        ("Contact", "", [("mobile", 4), ("city", 4), ("pincode", 4), ("address1", 6), ("address2", 6),
                         ("ship_to", 9), ("distance_km", 3)]),
        ("GST", "State code decides IGST or CGST + SGST", [("gstin", 6), ("gst_type", 3), ("state_code", 3)]),
        ("Pricing and narration", "", [
            ("price_group", 4), ("discount_pct", 4), ("default_narration", 4),
            ("disc_box", 4), ("disc_nos", 4), ("tcs", 4), ("is_active", 12),
        ]),
        ("Agent commission", "The agent gets ₹ per box / tin on this customer's sales (Commission report)", [
            ("agent", 6), ("comm_box", 3), ("comm_nos", 3),
        ]),
        ("Quantity balance", "Cylinders / tins given and taken back, from the Qty column of Day Entry", [
            ("track_qty", 6), ("opening_qty", 6),
        ]),
    ]

    class Meta:
        model = Ledger
        fields = [
            "name", "code", "alias_code", "klass", "group", "mobile", "address1", "address2", "city", "pincode",
            "gstin", "gst_type", "state_code", "price_group", "discount_pct", "default_narration", "is_active",
            "ship_to", "distance_km", "disc_box", "disc_nos", "tcs", "agent", "comm_box", "comm_nos", "track_qty",
            "opening_qty",
        ]
        labels = {"alias_code": "A. code", "klass": "Class", "address1": "Address line 1", "address2": "Address line 2",
                  "gstin": "GSTIN", "gst_type": "GST type", "state_code": "State code", "discount_pct": "Discount %",
                  "is_active": "Active"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        qs = Ledger.objects.filter(system_code__isnull=True, is_active=True)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        self.fields["agent"].queryset = qs.order_by("name")
        for name in ("disc_box", "disc_nos", "comm_box", "comm_nos", "opening_qty"):
            self.fields[name].required = False

    def clean(self):
        data = super().clean()
        for name in ("disc_box", "disc_nos", "comm_box", "comm_nos", "opening_qty"):
            if data.get(name) is None:
                data[name] = Decimal("0")
        return data

    def clean_gstin(self):
        g = (self.cleaned_data.get("gstin") or "").strip().upper()
        if g and len(g) != 15:
            raise forms.ValidationError("GSTIN must be 15 characters")
        return g

    def clean(self):
        data = super().clean()
        g, st = data.get("gstin") or "", (data.get("state_code") or "").strip()
        if g and st and g[:2] != st:
            self.add_error("state_code", f"State code must match the GSTIN ({g[:2]}) — it decides IGST or CGST+SGST")
        return data

    def save(self, commit=True):
        obj = super().save(commit=False)
        if obj.gstin:
            obj.state_code = obj.gstin[:2]
        if commit:
            obj.save()
        return obj


# --------------------------------------------------------------------------- setup (admin only)
import secrets  # noqa: E402

from django.contrib.auth import get_user_model  # noqa: E402

from masters.models import Company, Terminal, UserCompany  # noqa: E402


class CompanyForm(Sectioned, forms.ModelForm):
    layout = [
        ("Company", "", [("code", 3), ("name", 9), ("address", 8), ("city", 4)]),
        ("GST", "", [("state_code", 3), ("gstin", 5)]),
        ("Billing", "", [
            ("default_bank", 8), ("color", 4),
            ("include_tax_default", 12), ("round_off_default", 12), ("warn_below_cost", 12), ("eway_limit", 4),
            ("is_active", 12),
        ]),
        ("Printed on the bill", "", [
            ("phone", 4), ("email", 4), ("fssai_no", 4), ("bank_details", 12), ("bill_footer", 12),
            ("print_format", 4), ("print_copies", 4), ("print_tamil", 4), ("print_counter_slips", 12),
            ("logo_file", 6), ("remove_logo", 6),
        ]),
        ("TCS on sales", "", [("tcs_enabled", 4), ("tcs_pct", 4), ("tcs_turnover", 4)]),
        ("Day Entry", "", [("day_entry_keys", 12)]),
    ]
    logo_file = forms.FileField(label="Logo picture", required=False,
                                help_text="PNG or JPG, under 200 KB. Counters get it with the next sync.")
    remove_logo = forms.BooleanField(label="Remove the logo", required=False)

    class Meta:
        model = Company
        fields = ["code", "name", "address", "city", "state_code", "gstin", "default_bank", "color",
                  "include_tax_default", "round_off_default", "warn_below_cost", "eway_limit", "is_active",
                  "phone", "email", "fssai_no", "bank_details", "bill_footer", "print_format", "print_copies",
                  "print_tamil", "print_counter_slips", "tcs_enabled", "tcs_pct", "tcs_turnover", "day_entry_keys"]
        labels = {"state_code": "GST state code", "gstin": "GSTIN", "include_tax_default": "Bills include tax by default",
                  "round_off_default": "Round off bills by default", "color": "Header colour", "is_active": "Active"}
        help_texts = {"code": "Printed in every bill number", "state_code": "2 digits · 33 = Tamil Nadu",
                      "color": "Shown in the top bar so staff see which company is open",
                      "include_tax_default": "Starting tick on the billing screen",
                      "round_off_default": "Total rounded to the nearest rupee"}
        widgets = {"color": forms.TextInput(attrs={"type": "color"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["default_bank"].queryset = Ledger.objects.filter(klass="BANK", is_active=True)
        self.fields["default_bank"].help_text = "Used for UPI / NEFT when the biller doesn't pick one. Add banks under Ledgers (class Bank)."
        for name in ("print_format", "print_copies", "eway_limit", "tcs_pct", "tcs_turnover"):  # blank = usual value
            self.fields[name].required = False
        self.fields["day_entry_keys"].widget.attrs["rows"] = 3

    def clean_tcs_pct(self):
        v = self.cleaned_data.get("tcs_pct")
        return Decimal("0.1") if v is None else v

    def clean_tcs_turnover(self):
        v = self.cleaned_data.get("tcs_turnover")
        return Decimal("5000000") if v is None else v

    def clean_print_format(self):
        return self.cleaned_data.get("print_format") or "80MM"

    def clean_eway_limit(self):
        v = self.cleaned_data.get("eway_limit")
        return Decimal("50000") if v is None else v

    def clean_print_copies(self):
        n = self.cleaned_data.get("print_copies") or 1
        if not 1 <= n <= 3:
            raise forms.ValidationError("1, 2 or 3 copies")
        return n

    def clean_logo_file(self):
        f = self.cleaned_data.get("logo_file")
        if not f:
            return None
        if f.size > 200 * 1024:
            raise forms.ValidationError("Logo is too big — use a picture under 200 KB")
        head = f.read(12)
        f.seek(0)
        if head.startswith(b"\x89PNG"):
            kind = "png"
        elif head.startswith(b"\xff\xd8"):
            kind = "jpeg"
        elif head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            kind = "webp"
        else:
            raise forms.ValidationError("Use a PNG, JPG or WEBP picture")
        import base64

        return f"data:image/{kind};base64," + base64.b64encode(f.read()).decode()

    def save(self, commit=True):
        obj = super().save(commit=False)
        if self.cleaned_data.get("remove_logo"):
            obj.logo = ""
        elif self.cleaned_data.get("logo_file"):
            obj.logo = self.cleaned_data["logo_file"]
        if commit:
            obj.save()
        return obj

    def clean_code(self):
        code = self.cleaned_data["code"].strip().upper()
        if not code.isalnum():
            raise forms.ValidationError("Letters and numbers only (it is printed in every bill number)")
        if not self.instance._state.adding and code != self.instance.code and self.instance.voucher_set.exists():
            raise forms.ValidationError("This company already has bills; its code can't change any more")
        return code

    def clean_gstin(self):
        g = (self.cleaned_data.get("gstin") or "").strip().upper()
        if g and len(g) != 15:
            raise forms.ValidationError("GSTIN must be 15 characters")
        if g and self.cleaned_data.get("state_code") and g[:2] != self.cleaned_data["state_code"]:
            raise forms.ValidationError("The first 2 digits of the GSTIN must match the state code")
        return g

    def clean_state_code(self):
        s = (self.cleaned_data.get("state_code") or "").strip()
        if not (len(s) == 2 and s.isdigit()):
            raise forms.ValidationError("2-digit GST state code, e.g. 33 for Tamil Nadu")
        if (not self.instance._state.adding and s != self.instance.state_code
                and self.instance.voucher_set.exists()):
            raise forms.ValidationError("This company already has bills; its GST state can't change any more")
        return s


class TerminalForm(Sectioned, forms.ModelForm):
    new_secret = forms.CharField(required=False, label="Sync secret",
                                 help_text="Goes into that PC's deploy/counter.conf (MERDIBAN_TERMINAL_SECRET)")
    layout = [
        ("Counter", "", [("code", 3), ("name", 9)]),
        ("Companies", "A counter only downloads and bills the companies ticked here", [("companies", 12)]),
        ("Saved bills", "What billers may do with a bill after saving it. Admin logins can always edit and cancel.",
         [("can_edit_bills", 12), ("can_cancel_bills", 12)]),
        ("Sync", "", [("new_secret", 6)]),
    ]

    class Meta:
        model = Terminal
        fields = ["code", "name", "companies", "can_edit_bills", "can_cancel_bills"]
        labels = {"code": "Counter code", "companies": "Companies this counter may bill"}
        help_texts = {"code": "e.g. T1 · printed in bill numbers"}
        widgets = {"companies": forms.CheckboxSelectMultiple}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        keep = self.instance.companies.all() if not self.instance._state.adding else Company.objects.none()
        self.fields["companies"].queryset = (Company.objects.filter(is_active=True) | keep).distinct()
        # UUID ids exist before saving, so "new" is _state.adding, not "no pk"
        if self.instance._state.adding:
            self.fields["new_secret"].required = True
            self.initial.setdefault("new_secret", secrets.token_urlsafe(9))
        else:
            self.fields["new_secret"].help_text = "Leave empty to keep the current secret. " + self.fields["new_secret"].help_text

    def clean_code(self):
        code = self.cleaned_data["code"].strip().upper()
        if not code.isalnum():
            raise forms.ValidationError("Letters and numbers only, e.g. T1")
        if code == "M":
            raise forms.ValidationError("M is reserved for entries made in Accounts")
        if not self.instance._state.adding and code != self.instance.code:
            from vouchers.models import Voucher

            if Voucher.objects.filter(terminal_code=self.instance.code).exists():
                raise forms.ValidationError("This counter already has bills; its code can't change any more")
        return code

    def save(self, commit=True):
        obj = super().save(commit=False)
        if self.cleaned_data.get("new_secret"):
            obj.set_secret(self.cleaned_data["new_secret"])
        if commit:
            obj.save()
            self.save_m2m()
        return obj


class UserForm(Sectioned, forms.ModelForm):
    password = forms.CharField(required=False, widget=forms.PasswordInput(render_value=False),
                               help_text="Leave empty to keep the current password")
    is_admin = forms.BooleanField(required=False, label="Admin",
                                  help_text="Can open Setup and use every company")
    companies = forms.ModelMultipleChoiceField(queryset=Company.objects.filter(is_active=True), required=False,
                                               widget=forms.CheckboxSelectMultiple, label="Companies this user may use")
    layout = [
        ("Login", "Same username and password on Accounts and on every counter", [
            ("username", 4), ("first_name", 4), ("password", 4),
        ]),
        ("Access", "", [("companies", 12), ("is_active", 12), ("is_admin", 12)]),
    ]

    class Meta:
        model = get_user_model()
        fields = ["username", "first_name", "is_active"]
        labels = {"first_name": "Name shown on screen", "is_active": "Active"}
        help_texts = {"username": "", "is_active": "Can log in"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["is_admin"] = self.instance.is_superuser
            current = Company.objects.filter(usercompany__user=self.instance)
            self.initial["companies"] = current
            self.fields["companies"].queryset = (Company.objects.filter(is_active=True) | current).distinct()
        else:
            self.fields["password"].required = True
            self.fields["password"].help_text = ""

    def save(self, commit=True):
        user = super().save(commit=False)
        if self.cleaned_data.get("password"):
            user.set_password(self.cleaned_data["password"])
        user.is_superuser = user.is_staff = self.cleaned_data.get("is_admin", False)
        user.save()
        UserCompany.objects.filter(user=user).exclude(company__in=self.cleaned_data["companies"]).delete()
        for c in self.cleaned_data["companies"]:
            UserCompany.objects.get_or_create(user=user, company=c)
        return user
