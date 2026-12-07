"""Master only: realistic dummy business activity for testing.

Day by day for the last N days, for every company:
  purchases when stock runs low, weekly production (conversion) in A and B, 5-14 sales bills a day
  (walk-in cash / UPI, regular customers on cash / bank / credit / split), a few cancelled bills,
  customers paying their credit (CASH or CJO), daily and monthly expenses, and a stock tally at the end.
Everything goes through the normal voucher services, so Day Book, statements, stock and GST all agree.

  manage.py seed_dummy               # 45 days, same data every time (seed 42)
  manage.py seed_dummy --days 90 --seed 7
Run seed_demo first (shell/start-dev.sh does). Counters get the new items / customers / stock on their next sync.
"""
import datetime as dt
import random
from decimal import Decimal as D

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from masters.models import (
    Company, FinancialYear, Item, Ledger, LedgerOpening, PriceGroup, Recipe, RecipeLine, UserCompany,
)
from reports.services import stock_report
from vouchers.models import Voucher
from vouchers.services import (
    BillError, cancel_voucher, compute, create_adjustment, create_conversion, create_day_entry, create_purchase, create_sale,
)

MARK = "dummy"  # created_by on every dummy voucher

# code, part, name, tamil, thanglish, uom, gst, rate (with tax), cost (no tax), hsn, opening, reorder-supplier
EXTRA_ITEMS = [
    ("106", "06", "GINGELLY OIL 500ML", "நல்லெண்ணெய் 500மிலி", "nallennai 500ml", "NOS", 5, 215, 185, "1515", 60, "Kangeyam Oil Mill"),
    ("107", "07", "GROUNDNUT OIL 500ML", "கடலை எண்ணெய் 500மிலி", "kadalai ennai 500ml", "NOS", 5, 120, 100, "1508", 60, "Erode Seeds Traders"),
    ("108", "08", "COCONUT OIL 500ML", "தேங்காய் எண்ணெய் 500மிலி", "thengai ennai 500ml", "NOS", 5, 170, 145, "1513", 40, "Pollachi Coconut Co"),
    ("109", "09", "CASTOR OIL 500ML", "விளக்கெண்ணெய் 500மிலி", "vilakkennai", "NOS", 5, 140, 115, "1515", 30, "Kangeyam Oil Mill"),
    ("110", "10", "MUSTARD OIL 1L", "கடுகு எண்ணெய் 1லி", "kadugu ennai", "NOS", 5, 210, 180, "1514", 25, "Erode Seeds Traders"),
    ("111", "12", "RICE BRAN OIL 1L", "தவிட்டு எண்ணெய் 1லி", "thavidu ennai", "NOS", 5, 180, 155, "1515", 30, "Erode Seeds Traders"),
    ("112", "13", "GROUNDNUT OIL TIN 15KG", "கடலை எண்ணெய் டின் 15கி", "kadalai tin", "TIN", 5, 2950, 2600, "1508", 6, "Erode Seeds Traders"),
    ("113", "14", "COCONUT OIL TIN 15KG", "தேங்காய் எண்ணெய் டின் 15கி", "thengai tin", "TIN", 5, 4300, 3800, "1513", 4, "Pollachi Coconut Co"),
    ("302", "22", "COW GHEE 500ML", "பசு நெய் 500மிலி", "pasu nei 500", "NOS", 12, 380, 320, "0405", 30, "Tiruppur Ghee Farms"),
    ("303", "23", "COW GHEE 1L", "பசு நெய் 1லி", "pasu nei 1l", "NOS", 12, 740, 630, "0405", 20, "Tiruppur Ghee Farms"),
    ("304", "24", "GINGELLY OIL CAKE 1KG", "எள்ளு புண்ணாக்கு 1கி", "ellu punnakku", "KGS", 0, 60, 40, "2306", 80, "Kangeyam Oil Mill"),
    ("305", "25", "COUNTRY SUGAR 1KG", "நாட்டுச் சர்க்கரை 1கி", "naattu sarkarai", "KGS", 5, 90, 70, "1701", 40, "Erode Seeds Traders"),
    ("114", "16", "GINGELLY OIL 500ML (20PKT)", "நல்லெண்ணெய் 500மிலி (20 பாக்கெட்)", "nallennai box", "BOX", 5, 4150, 3600, "1515", 6, "Kangeyam Oil Mill"),
]
HSN_FIX = {"101": "1515", "102": "1515", "103": "1508", "104": "1508", "105": "1513", "201": "1515", "301": "1701",
           "501": "3923"}
SUPPLIER_OF = {"101": "Kangeyam Oil Mill", "102": "Kangeyam Oil Mill", "103": "Erode Seeds Traders",
               "104": "Erode Seeds Traders", "105": "Pollachi Coconut Co", "201": "Kangeyam Oil Mill",
               "301": "Erode Seeds Traders", "501": "Salem Packaging"}
CUSTOMERS = [  # name, mobile, gstin, state, city, group, disc %
    ("Annai Stores", "9443100001", "33AAKFA1111B1Z1", "33", "Erode", "Wholesale", 0),
    ("Sri Balaji Provisions", "9443100002", "33ABCFB2222C1Z2", "33", "Perundurai", "Wholesale", 0),
    ("Kumaran Supermarket", "9443100003", "33AACFK3333D1Z3", "33", "Bhavani", "Gold customers", 0),
    ("Velavan Traders", "9443100004", "33AADFV4444E1Z4", "33", "Gobi", "", 2),
    ("Saravana Bhavan Hotel", "9443100005", "33AAEFS5555F1Z5", "33", "Erode", "Gold customers", 0),
    ("Ganesh Mess", "9443100006", "", "33", "Erode", "", 1),
    ("Arul Oil Depot", "9443100007", "33AAGFA7777H1Z7", "33", "Chennimalai", "Wholesale", 0),
    ("Mahalakshmi Stores", "9443100008", "", "33", "Kodumudi", "", 0),
    ("Thangam Provision", "9443100009", "", "33", "Erode", "Gold customers", 0),
    ("Pandian Hotel", "9443100010", "33AAJFP1010K1Z0", "33", "Erode", "", 0),
    ("Amman Bakery", "9443100011", "", "33", "Erode", "", 0),
    ("Kerala Spice Traders", "9447100012", "32AAKFK1212L1Z2", "32", "Palakkad", "", 0),
    ("Mysore Oil Agency", "9448100013", "29AALFM1313M1Z3", "29", "Mysuru", "Wholesale", 0),
    ("Kannan", "9894200014", "", "33", "Erode", "", 0),
    ("Ramesh", "9894200015", "", "33", "Erode", "", 0),
    ("Priya", "9894200016", "", "33", "Erode", "", 0),
    ("Senthil", "9894200017", "", "33", "Bhavani", "", 0),
    ("Muthu", "9894200018", "", "33", "Erode", "", 0),
    ("Revathi", "9894200019", "", "33", "Erode", "", 0),
    ("Vasanthi", "9894200020", "", "33", "Perundurai", "", 0),
]
SUPPLIERS = [
    ("Kangeyam Oil Mill", "9876500001", "33AAAFK0001A1Z1"),
    ("Erode Seeds Traders", "9876500002", "33AAAFE0002B1Z2"),
    ("Pollachi Coconut Co", "9876500003", "33AAAFP0003C1Z3"),
    ("Salem Packaging", "9876500004", "33AAAFS0004D1Z4"),
    ("Tiruppur Ghee Farms", "9876500005", "33AAAFT0005E1Z5"),
]
EXPENSES = ["Electricity charges", "Salary", "Transport & freight", "Shop rent", "Tea & snacks", "Packing materials"]
TERMINAL_OF = {"A": "T1", "B": "T2", "C": "T3", "D": "T4"}
PRODUCERS = ("A", "B")


class Command(BaseCommand):
    help = "Create realistic dummy purchases, production, sales, receipts and expenses for the last N days."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=45)
        parser.add_argument("--seed", type=int, default=42)
        parser.add_argument("--again", action="store_true", help="add more even if dummy data already exists")

    def handle(self, *args, days, seed, again, **opts):
        if settings.MERDIBAN_MODE != "master":
            raise CommandError("Run this on the Master (merdiban.settings.master)")
        if not Company.objects.exists():
            raise CommandError("No companies — run seed_demo first")
        if Voucher.objects.filter(created_by=MARK).exists() and not again:
            raise CommandError("Dummy data already exists. Use --again to add more, or shell/start-dev.sh --reset to start clean.")
        self.rng = random.Random(seed)
        today = timezone.localdate()
        start = max(today - dt.timedelta(days=days), FinancialYear.for_date(Company.objects.first(), today).start)

        self.stdout.write("Masters: items, customers, suppliers, expenses…")
        with transaction.atomic():
            self.masters()
        self.companies = list(Company.objects.filter(code__in=TERMINAL_OF.keys(), is_active=True))
        self.stock = {}
        for c in self.companies:
            for r in stock_report(c):
                self.stock[r.item.id] = r.closing
        self.items = {c.id: {i.code: i for i in Item.objects.filter(company=c, is_active=True)} for c in self.companies}
        self.counts = {k: 0 for k in ("sale", "purchase", "conversion", "receipt", "expense", "deposit", "cancel", "skipped")}

        day = start
        while day <= today:
            with transaction.atomic():  # one day at a time: short locks for anything else using the DB
                for c in self.companies:
                    self.simulate_day(c, day)
            if day.day == 1 or day == today:
                self.stdout.write(f"  {day:%d-%m-%Y}  {self.counts}")
            day += dt.timedelta(days=1)

        with transaction.atomic():
            self.tally(next(c for c in self.companies if c.code == "C"), today)
        self.stdout.write(self.style.SUCCESS(
            f"Dummy data from {start:%d-%m-%Y} to {today:%d-%m-%Y}: {self.counts['sale']} sales bills, "
            f"{self.counts['purchase']} purchases, {self.counts['conversion']} conversions, "
            f"{self.counts['receipt']} receipts, {self.counts['expense']} expense entries, "
            f"{self.counts['deposit']} cash deposits, "
            f"{self.counts['cancel']} cancelled bills."))

    # ------------------------------------------------------------------ masters
    def masters(self):
        groups = {g.name: g for g in PriceGroup.objects.all()}
        for c in Company.objects.all():
            for code, hsn in HSN_FIX.items():
                Item.objects.filter(company=c, code=code, hsn__in=["", "1515"]).exclude(hsn=hsn).update(hsn=hsn)
            for code, part, name, tamil, thang, uom, gst, rate, cost, hsn, opening, _ in EXTRA_ITEMS:
                Item.objects.get_or_create(company=c, code=code, defaults=dict(
                    part_no=part, name=name, tamil_name=tamil, thanglish=thang, uom=uom, gst_pct=D(gst), rate=D(rate),
                    cost_rate=D(cost), opening_stock=D(opening), opening_rate=D(cost), hsn=hsn,
                    decimals=3 if uom == "KGS" else 0))
            from masters.management.commands.seed_demo import apply_formulas

            apply_formulas(c)
            if not c.gstin:
                c.gstin = f"33AAACM{1000 + ord(c.code):04d}{c.code}1Z{c.code}"
                c.save()
            Ledger.objects.get_or_create(name=f"Indian Bank – {c.code}", defaults={"klass": "BANK"})
            # recipes for the other 1L packets
            for out_code, tin_code in (("103", "112"), ("105", "113")):
                out, tin = Item.objects.get(company=c, code=out_code), Item.objects.get(company=c, code=tin_code)
                pouch = Item.objects.get(company=c, code="501")
                r, made = Recipe.objects.get_or_create(item=out, defaults={"output_qty": D(16)})
                if made:
                    RecipeLine.objects.create(recipe=r, item=tin, qty=D(1))
                    RecipeLine.objects.create(recipe=r, item=pouch, qty=D(16))
        for name, mobile, gstin, state, city, group, disc in CUSTOMERS:
            Ledger.objects.get_or_create(name=name, defaults=dict(
                mobile=mobile, gstin=gstin, state_code=state, city=city, klass="CUSTOMERS",
                gst_type="REGULAR" if gstin else "UNREGISTERED", price_group=groups.get(group), discount_pct=D(disc)))
        for name, mobile, gstin in SUPPLIERS:
            led, _ = Ledger.objects.get_or_create(name=name, defaults={"klass": "SUPPLIERS"})
            led.mobile, led.gstin, led.state_code, led.klass, led.gst_type = mobile, gstin, "33", "SUPPLIERS", "REGULAR"
            led.save()
        for name in EXPENSES:
            Ledger.objects.get_or_create(name=name, defaults={"klass": "EXPENSES"})
        # old credit some customers carried into this year
        for c in Company.objects.all():
            fy = FinancialYear.for_date(c, timezone.localdate())
            for name, amount in (("Annai Stores", 12500), ("Ganesh Mess", 3200), ("Pandian Hotel", 7800)):
                LedgerOpening.objects.get_or_create(ledger=Ledger.objects.get(name=name), company=c, fy=fy,
                                                    defaults={"amount": D(amount)})
        biller = get_user_model().objects.filter(username="biller").first()
        if biller:
            for c in Company.objects.all():
                UserCompany.objects.get_or_create(user=biller, company=c)
        self.customers = {n: Ledger.objects.get(name=n) for n, *_ in CUSTOMERS}
        self.business = [self.customers[n] for n, _, g, *_ in CUSTOMERS if g]
        self.regular = list(self.customers.values())
        self.suppliers = {n: Ledger.objects.get(name=n) for n, *_ in SUPPLIERS}
        self.expenses = {n: Ledger.objects.get(name=n) for n in EXPENSES}

    # ------------------------------------------------------------------ helpers
    def apply(self, v):
        """Keep the in-memory stock (keyed by item UUID) in step with what the voucher posted."""
        if v.is_cancelled:
            return
        for l in v.lines.all():
            if l.item_id:
                key = l.item_id
                self.stock[key] = self.stock.get(key, D(0)) + (l.qty if l.direction == "IN" else -l.qty)

    def bank(self, c):
        return c.default_bank_id

    def purchase(self, c, day, code, qty):
        item = self.items[c.id][code]
        supplier = self.suppliers.get(SUPPLIER_OF.get(code) or next((e[11] for e in EXTRA_ITEMS if e[0] == code),
                                                                      "Kangeyam Oil Mill"))
        lines = [{"item_id": str(item.id), "qty": str(qty)}]
        roll = self.rng.random()
        data = {"date": day.isoformat(), "party_id": str(supplier.id), "include_tax": False, "round_off": True,
                "supplier_invoice_no": f"{supplier.name[:3].upper()}/{self.rng.randint(1000, 9999)}",
                "supplier_invoice_date": day.isoformat(), "lines": lines, "payments": []}
        total = D(compute(c, data, Voucher.PURCHASE).totals["total"])
        if roll < 0.65:
            data["payments"] = [{"mode": "CREDIT", "amount": str(total)}]
        elif roll < 0.9:
            data["payments"] = [{"mode": "BANK", "amount": str(total), "ledger_id": str(self.bank(c)),
                                 "reference": f"NEFT{self.rng.randint(100000, 999999)}"}]
        else:
            data["payments"] = []  # cash
        v = create_purchase(c, data, terminal_code="M", username=MARK)
        self._mark(v)
        self.counts["purchase"] += 1
        self.apply(v)

    def _mark(self, v):
        Voucher.objects.filter(pk=v.pk).update(created_by=MARK)

    def ensure(self, c, day, code, need):
        item = self.items[c.id][code]
        if self.stock.get(item.id, D(0)) >= need:
            return
        base = {"TIN": (4, 10), "KGS": (40, 100)}.get(item.uom, (40, 120))
        self.purchase(c, day, code, max(need * 2, self.rng.randint(*base)))

    # ------------------------------------------------------------------ one day
    def simulate_day(self, c, day):
        rng = self.rng
        sunday = day.weekday() == 6

        # weekly production in the producing companies
        if c.code in PRODUCERS and day.weekday() == 0:
            for out_code, tin_code in (("101", "201"), ("103", "112")):
                tins = rng.randint(2, 4)
                self.ensure(c, day, tin_code, tins)
                self.ensure(c, day, "501", tins * 16 + 2)  # + up to 2 pouches wasted
                out, tin, pouch = (self.items[c.id][x] for x in (out_code, tin_code, "501"))
                made = tins * 16  # 1 tin = 16.5 L -> 16 x 1L
                v = create_conversion(c, {"date": day.isoformat(), "narration": f"Packing {tins} tins", "include_tax": True,
                                          "lines": [{"item_id": str(out.id), "qty": str(made), "direction": "IN"},
                                                    {"item_id": str(tin.id), "qty": str(tins), "direction": "OUT"},
                                                    {"item_id": str(pouch.id), "qty": str(made + rng.randint(0, 2)),
                                                     "direction": "OUT"}]},
                                      terminal_code="M", username=MARK)
                self._mark(v)
                self.apply(v)
                self.counts["conversion"] += 1

        # sales
        n = rng.randint(2, 5) if sunday else rng.randint(5, 14)
        codes = list(self.items[c.id].keys())
        weights = [6 if k in ("101", "103", "105", "106", "107") else 3 if k.startswith("1") else 1 for k in codes]
        for _ in range(n):
            walk_in = rng.random() < 0.55
            party = None if walk_in else rng.choice(self.business if rng.random() < 0.5 else self.regular)
            lines = []
            for code in set(rng.choices(codes, weights=weights, k=rng.randint(1, 4))):
                if code in ("501",):
                    continue
                item = self.items[c.id][code]
                if item.uom == "TIN":
                    qty = 1 if walk_in else rng.randint(1, 2)
                elif party and party.gstin:
                    qty = rng.choice([5, 10, 12, 15, 20])
                else:
                    qty = rng.randint(1, 3)
                self.ensure(c, day, code, qty)
                lines.append({"item_id": str(item.id), "qty": str(qty)})
            if not lines:
                continue
            data = {"date": day.isoformat(), "party_id": str(party.id) if party else None,
                    "include_tax": True, "round_off": True, "lines": lines, "payments": []}
            try:
                total = D(compute(c, data).totals["total"])
            except BillError:
                self.counts["skipped"] += 1
                continue
            roll = rng.random()
            upi = {"ledger_id": str(self.bank(c)), "reference": f"UPI{rng.randint(10**9, 10**10 - 1)}"}
            if walk_in:
                data["payments"] = [{"mode": "BANK", "amount": str(total), **upi}] if roll < 0.35 else []
            elif roll < 0.3:
                data["payments"] = []
            elif roll < 0.55:
                data["payments"] = [{"mode": "BANK", "amount": str(total), **upi}]
            elif roll < 0.85:
                data["payments"] = [{"mode": "CREDIT", "amount": str(total)}]
            else:
                cash = (total * D(rng.choice(["0.3", "0.5", "0.6"]))).quantize(D("1"))
                data["payments"] = [{"mode": "CASH", "amount": str(cash)},
                                    {"mode": "CREDIT", "amount": str(total - cash)}]
            v = create_sale(c, data, terminal_code=TERMINAL_OF[c.code], username=MARK)
            self._mark(v)
            self.counts["sale"] += 1
            if rng.random() < 0.02:  # wrong bill, cancelled the same day
                cancel_voucher(v, terminal_code=TERMINAL_OF[c.code], username=MARK, reason="Wrong item billed")
                self.counts["cancel"] += 1
            else:
                self.apply(v)

        # customers paying their credit
        if rng.random() < 0.45:
            from reports.services import statement

            for _ in range(rng.randint(1, 2)):
                cust = rng.choice(self.business + [self.customers["Ganesh Mess"], self.customers["Pandian Hotel"]])
                due = statement(cust, c, day, day).opening
                if due <= 500:
                    continue
                amount = (due * D(rng.choice(["0.25", "0.4", "0.5", "1"]))).quantize(D("1"))
                cjo = rng.random() < 0.6
                v = create_day_entry(c, {"date": day.isoformat(), "entry_code": "CJO" if cjo else "CASH",
                                         "bank_ledger_id": str(self.bank(c)), "header": {"name": cust.name, "city": cust.city},
                                         "lines": [{"ledger_id": str(cust.id), "amount": str(amount), "dc": "C",
                                                    "narration": "Received against bills"}]},
                                     terminal_code="M", username=MARK)
                self._mark(v)
                self.counts["receipt"] += 1

        # expenses (cash, except rent / electricity by bank)
        exp = [("Tea & snacks", rng.randint(60, 180), "CASH")]
        if day.weekday() == 5:
            exp.append(("Salary", rng.choice([6000, 6500, 7000]), "CASH"))
        if day.weekday() in (1, 4):
            exp.append(("Transport & freight", rng.randint(400, 1500), "CASH"))
        if day.day == 5:
            exp += [("Shop rent", 15000, "CJO"), ("Electricity charges", rng.randint(2500, 6000), "CJO")]
        if day.day == 20:
            exp.append(("Packing materials", rng.randint(800, 2500), "CASH"))
        if sunday:
            exp = exp[:1]
        for name, amount, code in exp:
            v = create_day_entry(c, {"date": day.isoformat(), "entry_code": code, "bank_ledger_id": str(self.bank(c)),
                                     "lines": [{"ledger_id": str(self.expenses[name].id), "amount": str(amount), "dc": "D",
                                                "narration": day.strftime("%b %Y") if code == "CJO" else ""}]},
                                 terminal_code="M", username=MARK)
            self._mark(v)
            self.counts["expense"] += 1

        # Saturday: cash in hand goes to the bank, keep a float in the drawer
        if day.weekday() == 5:
            from reports.services import day_book

            cash = day_book([c], day).closing
            keep = D(rng.choice([5000, 8000, 10000]))
            if cash > keep + 1000:
                deposit = ((cash - keep) / 100).quantize(D("1")) * 100
                v = create_day_entry(c, {"date": day.isoformat(), "entry_code": "CASH",
                                         "header": {"name": "Cash deposit"},
                                         "lines": [{"ledger_id": str(c.default_bank_id), "amount": str(deposit), "dc": "D",
                                                    "narration": "Cash deposited to bank"}]},
                                     terminal_code="M", username=MARK)
                self._mark(v)
                self.counts["deposit"] += 1

    def tally(self, c, day):
        rows = [r for r in stock_report(c) if r.closing > 5][:4]
        lines = []
        for r, diff in zip(rows, (D(-1), D(-2), D(1), D(-1))):
            lines.append({"item_id": str(r.item.id), "qty": str(abs(diff)), "direction": "IN" if diff > 0 else "OUT"})
        if lines:
            v = create_adjustment(c, {"date": day.isoformat(), "narration": "Month-end shelf count", "lines": lines},
                                  terminal_code="M", username=MARK)
            self._mark(v)
