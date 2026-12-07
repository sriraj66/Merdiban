"""Master only: demo data for trying the prototype. Safe to run twice."""
import datetime as dt
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone

from masters.models import (
    Company, CustomerItemRate, FinancialYear, GroupItemRate, Item, Ledger, LedgerOpening, PriceGroup, Recipe,
    RecipeLine, Terminal, UserCompany, ensure_system_ledgers,
)

COMPANIES = [
    ("A", "Sri Murugan Oil Mills", "#1f4e79", "Production"),
    ("B", "Sri Murugan Agro Products", "#5b2c6f", "Production"),
    ("C", "Murugan Oil Stores", "#1e6b3a", "Retail"),
    ("D", "Murugan Traders", "#8a4b08", "Retail"),
]
ITEMS = [  # code, part, name, tamil, thanglish, uom, gst, rate, cost
    ("101", "01", "GINGELLY OIL 1L", "நல்லெண்ணெய் 1லி", "nallennai 1l", "NOS", 5, 420, 360),
    ("102", "02", "GINGELLY OIL 5L", "நல்லெண்ணெய் 5லி", "nallennai 5l", "NOS", 5, 2050, 1750),
    ("103", "03", "GROUNDNUT OIL 1L", "கடலை எண்ணெய் 1லி", "kadalai ennai 1l", "NOS", 5, 230, 195),
    ("104", "04", "GROUNDNUT OIL 5L", "கடலை எண்ணெய் 5லி", "kadalai ennai 5l", "NOS", 5, 1120, 950),
    ("105", "05", "COCONUT OIL 1L", "தேங்காய் எண்ணெய் 1லி", "thengai ennai 1l", "NOS", 5, 330, 280),
    ("201", "11", "GINGELLY OIL TIN 15KG", "நல்லெண்ணெய் டின் 15கி", "nallennai tin", "TIN", 5, 5900, 5100),
    ("301", "21", "PALM JAGGERY 1KG", "பனை வெல்லம் 1கி", "panai vellam", "KGS", 5, 380, 300),
    ("501", "51", "EMPTY 1L POUCH", "காலி பை 1லி", "kaali pai", "NOS", 18, 3, 2),
]


# Formula = litres in ONE unit; GRR name = group name for reports (client examples: tin 16.5, 500ML x 20 = 10)
FORMULAS = {
    "101": (1, "Gingelly Oil 1L"), "102": (5, "Gingelly Oil 5L"), "103": (1, "Groundnut Oil 1L"),
    "104": (5, "Groundnut Oil 5L"), "105": (1, "Coconut Oil 1L"), "106": (0.5, "Gingelly Oil 500ML"),
    "107": (0.5, "Groundnut Oil 500ML"), "108": (0.5, "Coconut Oil 500ML"), "109": (0.5, "Castor Oil 500ML"),
    "110": (1, "Mustard Oil 1L"), "111": (1, "Rice Bran Oil 1L"), "112": (16.5, "Groundnut Oil Tin"),
    "113": (16.5, "Coconut Oil Tin"), "114": (10, "Gingelly Oil 500ML"), "201": (16.5, "Gingelly Oil Tin"),
    "302": (0.5, "Cow Ghee 500ML"), "303": (1, "Cow Ghee 1L"),
}


def apply_formulas(company):
    """Fill formula + GRR name on demo items that don't have one yet (never overwrites what a user typed)."""
    for code, (litres, grr) in FORMULAS.items():
        item = Item.objects.filter(company=company, code=code).first()
        if item is None:
            continue
        changed = False
        if not item.formula:
            item.formula, changed = D(str(litres)), True
        if not item.grr_name:
            item.grr_name, changed = grr, True
        if changed:
            item.save()


class Command(BaseCommand):
    help = "Create demo companies, items, customers, counters T1..T5 and users (admin/admin123, biller/biller123)."

    def handle(self, *args, **opts):
        ensure_system_ledgers()
        today = timezone.localdate()
        companies = {}
        for code, name, color, _ in COMPANIES:
            c, _ = Company.objects.get_or_create(code=code, defaults={"name": name, "color": color, "city": "Erode",
                                                                       "state_code": "33"})
            FinancialYear.for_date(c, today)
            bank, _ = Ledger.objects.get_or_create(name=f"SBI Current A/c – {code}", defaults={"klass": "BANK"})
            if not c.default_bank_id:
                c.default_bank = bank
                c.save()
            companies[code] = c
            for icode, part, iname, tamil, thang, uom, gst, rate, cost in ITEMS:
                Item.objects.get_or_create(company=c, code=icode, defaults=dict(
                    part_no=part, name=iname, tamil_name=tamil, thanglish=thang, uom=uom, gst_pct=D(gst),
                    rate=D(rate), cost_rate=D(cost), opening_stock=D(50), opening_rate=D(cost), hsn="1515",
                    decimals=3 if uom == "KGS" else 0))  # loose goods by weight allow 1.250 kg

            # recipe saved on the product: 1 tin (15 kg = 16.5 L) + 16 pouches -> 16 x 1L packets (0.5 L packing loss)
            recipe, made = Recipe.objects.get_or_create(item=Item.objects.get(company=c, code="101"),
                                                        defaults={"output_qty": D(16)})
            if made or not recipe.lines.exists():
                RecipeLine.objects.create(recipe=recipe, item=Item.objects.get(company=c, code="201"), qty=D(1))
                RecipeLine.objects.create(recipe=recipe, item=Item.objects.get(company=c, code="501"), qty=D(16))
            Ledger.objects.get_or_create(name="Electricity charges", defaults={"klass": "EXPENSES"})
            Ledger.objects.get_or_create(name="Kangeyam Oil Mill", defaults={"klass": "SUPPLIERS", "state_code": "33",
                                                                             "mobile": "9876500001"})

            apply_formulas(c)

        gold, _ = PriceGroup.objects.get_or_create(name="Gold customers", defaults={"discount_pct": D("3")})
        wholesale, _ = PriceGroup.objects.get_or_create(name="Wholesale", defaults={"discount_pct": D("0")})
        parties = [
            ("Murugan Stores", "9842000001", "", "33", gold, D("0")),
            ("Lakshmi Traders", "9842000002", "33AAACL1234F1Z5", "33", wholesale, D("0")),
            ("Bangalore Foods", "9842000003", "29AAACB9876K1Z2", "29", None, D("2")),
            ("Selvi", "9842000004", "", "33", None, D("0")),
        ]
        for name, mobile, gstin, st, grp, disc in parties:
            led, _ = Ledger.objects.get_or_create(name=name, defaults=dict(
                mobile=mobile, gstin=gstin, state_code=st, price_group=grp, discount_pct=disc, klass="CUSTOMERS",
                gst_type="REGULAR" if gstin else "UNREGISTERED", city="Erode" if st == "33" else "Bengaluru"))
            if name == "Selvi":
                fy = FinancialYear.for_date(companies["C"], today)
                LedgerOpening.objects.get_or_create(ledger=led, company=companies["C"], fy=fy,
                                                    defaults={"amount": D("1500")})
        lak = Ledger.objects.get(name="Lakshmi Traders")
        for c in companies.values():
            item = Item.objects.get(company=c, code="104")
            GroupItemRate.objects.get_or_create(group=wholesale, item=item, defaults={"rate": D("1050")})
            CustomerItemRate.objects.get_or_create(ledger=lak, item=Item.objects.get(company=c, code="102"),
                                                   defaults={"rate": D("1950")})

        layout = {"T1": ["A"], "T2": ["B"], "T3": ["C"], "T4": ["D"], "T5": ["A", "B", "C", "D"]}
        for tcode, codes in layout.items():
            t, created = Terminal.objects.get_or_create(code=tcode, defaults={"name": f"Counter {tcode[1:]}"})
            if created or not t.secret_hash:
                t.set_secret(f"{tcode.lower()}secret")
                t.save()
            t.companies.set([companies[c] for c in codes])

        User = get_user_model()
        if not User.objects.filter(username="admin").exists():
            User.objects.create_superuser("admin", "", "admin123", first_name="Admin")
        biller, created = User.objects.get_or_create(username="biller", defaults={"first_name": "Ravi"})
        if created:
            biller.set_password("biller123")
            biller.save()
        for c in companies.values():
            UserCompany.objects.get_or_create(user=biller, company=c)
        self.stdout.write(self.style.SUCCESS(
            "Demo data ready. Users: admin/admin123, biller/biller123. Counters T1..T5, secret = t1secret … t5secret"))
