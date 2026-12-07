"""Billing screen in a real (headless) Chrome — keyboard behaviour that server tests can't see.

Skipped automatically when Chrome or the websocket-client package is missing
(pip install websocket-client). Each test is one bug that must never come back.
"""
import json
import shutil
import time
import unittest
from decimal import Decimal as D

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings

from masters.models import Item, Ledger
from sync.models import StockSnapshot
from sync.tests import TODAY, world
from vouchers.models import Voucher

try:
    import websocket  # noqa: F401

    from .cdp_testing import Chrome
    HAVE_CHROME = bool(shutil.which("google-chrome"))
except ImportError:  # pragma: no cover
    HAVE_CHROME = False


@unittest.skipUnless(HAVE_CHROME, "needs google-chrome and websocket-client")
@override_settings(MERDIBAN_MODE="biller", MERDIBAN_PRINTER={"backend": "file"})
class BillingScreenTests(StaticLiveServerTestCase):
    def setUp(self):
        world(self)
        Item.objects.create(company=self.c, code="10", name="CASTOR OIL 1L", gst_pct=D("5"), rate=D("200"))
        for it in Item.objects.all():
            StockSnapshot.objects.update_or_create(item=it, defaults={"qty": D("100")})
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})
        self.ch = Chrome()
        self.ch.goto(self.live_server_url + "/static/js/biller.js")
        for name, morsel in self.client.cookies.items():
            self.ch.cmd("Network.setCookie", name=name, value=morsel.value, url=self.live_server_url)
        self.open("/biller/")

    def tearDown(self):
        self.ch.close()

    # helpers ---------------------------------------------------------------
    def open(self, path):
        self.ch.goto(self.live_server_url + path)
        time.sleep(1.2)

    def val(self, el_id, prop="value"):
        return self.ch.js(f"document.getElementById('{el_id}').{prop}")

    def rows(self):
        return self.ch.js("[...document.querySelectorAll('#lines tr')].map(r => r.innerText.replace(/\\s+/g, ' '))")

    def add(self, code, qty, wait=0.6):
        self.ch.js("document.getElementById('e-code').focus()")
        self.ch.type(code); time.sleep(0.5); self.ch.enter(); time.sleep(0.5)
        self.ch.type(qty); self.ch.enter(); time.sleep(wait)

    # tests -----------------------------------------------------------------
    def test_enter_right_after_typing_picks_what_was_typed(self):
        self.ch.js("document.getElementById('e-code').focus()")
        self.ch.type("10"); time.sleep(0.5)  # suggestions for "10" (item 10 selected)
        self.ch.type("1"); self.ch.enter(); time.sleep(0.7)  # "101" + Enter within the lookup delay
        self.assertEqual(self.val("e-code"), "101")
        self.assertIn("GINGELLY", self.val("e-name", "textContent"))

    def test_late_preview_does_not_change_total(self):
        self.ch.js("""(() => { const of = window.fetch; let n = 0; window.fetch = (u, o) => {
            if (String(u).includes('preview') && ++n === 1) return new Promise(r => setTimeout(() => r(of(u, o)), 1500));
            return of(u, o); }; })()""")
        self.add("101", "1", wait=0.1)
        self.add("104", "1", wait=0.4)
        time.sleep(2)  # the slow first answer lands now
        self.assertEqual(self.val("t-total", "textContent"), "1540.00")
        self.assertEqual(len(self.rows()), 2)

    def test_esc_in_payment_keeps_the_half_typed_line(self):
        self.add("101", "1")
        self.ch.js("document.getElementById('e-code').focus()")
        self.ch.type("104"); time.sleep(0.5); self.ch.enter(); time.sleep(0.5); self.ch.type("2")
        self.ch.fkey(8); time.sleep(0.4); self.ch.esc(); time.sleep(0.3)
        self.assertEqual((self.val("e-code"), self.val("e-qty")), ("104", "2"))

    def test_stock_maths_is_exact_and_date_resets_after_save(self):
        Item.objects.filter(code="101").update(decimals=3)
        StockSnapshot.objects.filter(item__code="101").update(qty=D("3.3"))
        self.open("/biller/")
        self.ch.js("document.getElementById('bill-date').value = '%s'" % TODAY.replace(day=1).isoformat())
        self.add("101", "1.1")
        self.ch.js("document.getElementById('e-code').focus()")
        self.ch.type("101"); time.sleep(0.5); self.ch.enter(); time.sleep(0.5); self.ch.type("2.2")
        badge = self.val("e-avail", "innerText")
        self.assertIn("2.2", badge)
        self.assertNotIn("e-16", badge)
        self.assertNotIn("9999", badge)
        self.ch.enter(); time.sleep(0.6)
        self.assertFalse(self.ch.js("document.getElementById('stock-modal').classList.contains('open')"))
        self.ch.fkey(10); time.sleep(1.2)
        v = Voucher.objects.order_by("-created_at").first()
        self.assertFalse(any(l.stock_override for l in v.lines.all()))  # exactly enough: no override
        self.assertEqual(self.val("bill-date"), TODAY.isoformat())  # next bill is not back-dated

    def test_edit_shows_customer_and_keeps_price(self):
        from vouchers.services import create_sale

        with override_settings(MERDIBAN_MODE="biller"):
            v = create_sale(self.c, {"date": TODAY.isoformat(), "party_id": str(self.selvi.id), "include_tax": True,
                                     "round_off": True, "lines": [{"item_id": str(self.gnut.id), "qty": "1"}],
                                     "payments": [{"mode": "CREDIT", "amount": "1050"}]},
                            terminal_code="T3", username="ravi")
        Item.objects.filter(pk=self.gnut.pk).update(rate=D("1500"), rate1=D("0"))  # price went up later
        self.open(f"/biller/?edit={v.id}")
        self.assertIn("9000000001", self.val("cust-info", "textContent"))  # not "walk-in"
        self.assertEqual(self.val("t-total", "textContent"), "1050.00")  # the bill's own price
        self.ch.fkey(10); time.sleep(1.5)
        v.refresh_from_db()
        self.assertEqual((v.total, v.rev), (D("1050.00"), 2))

    def test_double_enter_creates_one_customer(self):
        self.ch.fkey(3); time.sleep(0.5); self.ch.type("Murugan"); time.sleep(0.6)
        n = self.ch.js("document.querySelectorAll('.palette li[data-i]').length")
        for _ in range(n):
            self.ch.key("ArrowDown", vk=40)
        self.ch.enter(); time.sleep(0.5)
        self.ch.enter(); self.ch.enter(); time.sleep(1.5)
        self.assertEqual(Ledger.objects.filter(name="Murugan").count(), 1)

    def test_editing_a_line_keeps_its_exact_rate(self):
        self.ch.js("""(() => { const of = window.fetch; window.__b = [];
            window.fetch = (u, o) => { if (o && o.body) window.__b.push(o.body); return of(u, o); }; })()""")
        self.ch.js("document.getElementById('e-code').focus()")
        self.ch.type("101"); time.sleep(0.5); self.ch.enter(); time.sleep(0.5); self.ch.type("2")
        self.ch.js("document.getElementById('e-rate').focus(); document.getElementById('e-rate').select()")
        self.ch.type("410.125"); self.ch.enter(); time.sleep(0.6)
        self.ch.js("document.getElementById('e-code').focus()")
        self.ch.key("ArrowUp", vk=38); self.ch.enter(); time.sleep(0.6)
        self.ch.enter(); time.sleep(0.6)
        last = json.loads(self.ch.js("window.__b[window.__b.length - 1]"))["lines"][0]
        self.assertEqual(last["rate"], "410.125")


ERRORS_JS = """window.__errs = []; window.addEventListener('error', e => window.__errs.push(String(e.message)));
window.addEventListener('unhandledrejection', e => window.__errs.push('promise: ' + String(e.reason)));"""


@unittest.skipUnless(HAVE_CHROME, "needs google-chrome and websocket-client")
class NoScriptErrorsTests(StaticLiveServerTestCase):
    """Open every page of both programs in Chrome: none may throw a JavaScript error."""

    def setUp(self):
        from io import StringIO

        from django.contrib.auth import get_user_model
        from django.core.management import call_command

        with override_settings(MERDIBAN_MODE="master"):
            call_command("seed_demo", stdout=StringIO())
            call_command("seed_dummy", "--days", "3", stdout=StringIO())
        self.admin = get_user_model().objects.get(username="admin")
        self.client.force_login(self.admin)
        from masters.models import Company

        self.c = Company.objects.get(code="C")
        self.client.post("/company/", {"company": str(self.c.id)})
        self.ch = Chrome(port=9352)
        self.ch.cmd("Page.enable")
        self.ch.cmd("Page.addScriptToEvaluateOnNewDocument", source=ERRORS_JS)
        self.ch.goto(self.live_server_url + "/static/js/merdiban.js")
        for name, morsel in self.client.cookies.items():
            self.ch.cmd("Network.setCookie", name=name, value=morsel.value, url=self.live_server_url)

    def tearDown(self):
        self.ch.close()

    def crawl(self, paths):
        bad = {}
        for p in paths:
            self.ch.goto(self.live_server_url + p)
            time.sleep(0.3)
            errs = self.ch.js("window.__errs || []")
            if errs:
                bad[p] = errs
        self.assertEqual(bad, {})

    def test_accounts_pages(self):
        with override_settings(MERDIBAN_MODE="master"):
            v = {t: Voucher.objects.filter(company=self.c, vtype=t).first() for t, _ in Voucher.TYPES}
            item = Item.objects.filter(company=self.c, code="101").first()
            self.crawl(["/", "/items/", "/items/new/", f"/items/{item.id}/", "/ledgers/", "/ledgers/new/",
                        "/vouchers/?type=", "/day-entry/", "/recipes/", f"/recipes/{item.id}/",
                        f"/conversion/?item={item.id}&qty=16", "/stock-tally/", "/reports/daybook/",
                        "/reports/statement/", "/reports/stock/", "/reports/overrides/", "/gst/", "/gst/?tab=gstr3b",
                        "/setup/companies/", "/setup/counters/new/", "/setup/users/",
                        "/biller/", "/biller/purchase/", "/biller/bills/"]
                       + [f"/vouchers/{x.id}/" for x in v.values() if x])

    def test_counter_pages(self):
        from sync.models import BillerState

        with override_settings(MERDIBAN_MODE="biller"):
            from masters.models import Terminal

            st = BillerState.get()
            st.terminal, st.terminal_code = Terminal.objects.get(code="T5"), "T5"
            st.save()
            bill = Voucher.objects.filter(company=self.c, vtype="SALE", status="ACTIVE").first()
            self.crawl(["/biller/", "/biller/purchase/", "/biller/bills/", f"/biller/?edit={bill.id}",
                        f"/biller/bills/{bill.id}/print/"])


@unittest.skipUnless(HAVE_CHROME, "needs google-chrome and websocket-client")
@override_settings(MERDIBAN_MODE="master")
class AccountsScreenJsTests(StaticLiveServerTestCase):
    """notes.txt 2026-11-20: what the Accounts screens fill in as you type."""

    def setUp(self):
        world(self)
        self.user.is_superuser = True
        self.user.save()
        self.tin = Item.objects.create(company=self.c, code="300", name="TIN OIL", uom="LTR", gst_pct=D("5"),
                                       formula=D("10"), rate=D("1000"), opening_stock=D("3"))
        self.pouch = Item.objects.create(company=self.c, code="301", name="OIL 1LTR", uom="LTR", gst_pct=D("5"),
                                         formula=D("1"), rate=D("110"))
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})
        self.ch = Chrome(port=9353)
        self.ch.cmd("Page.enable")
        self.ch.cmd("Page.addScriptToEvaluateOnNewDocument", source=ERRORS_JS)
        self.ch.goto(self.live_server_url + "/static/js/merdiban.js")
        for name, morsel in self.client.cookies.items():
            self.ch.cmd("Network.setCookie", name=name, value=morsel.value, url=self.live_server_url)

    def tearDown(self):
        self.assertEqual(self.ch.js("window.__errs || []"), [])
        self.ch.close()

    def open(self, path):
        self.ch.goto(self.live_server_url + path)
        time.sleep(0.8)

    def set(self, selector, value, event="input"):
        self.ch.js(f"""(() => {{ const e = document.querySelector({json.dumps(selector)}); e.value = {json.dumps(value)};
            e.dispatchEvent(new Event({json.dumps(event)}, {{bubbles: true}})); }})()""")
        time.sleep(0.3)

    def get(self, selector, prop="value"):
        return self.ch.js(f"document.querySelector({json.dumps(selector)}).{prop}")

    def test_item_rate_fills_rate1(self):
        self.open("/items/new/")
        self.set("#id_gst_pct", "5")
        self.set("#id_rate", "100")
        self.assertEqual(self.get("#id_rate1"), "95.2381")
        self.set("#id_rate1", "90")  # editable: typing keeps it
        self.assertEqual(self.get("#id_rate1"), "90")

    def test_conversion_qty_from_litres(self):
        self.open(f"/conversion/?item={self.pouch.id}&qty=5")
        self.set('#cl tbody tr [name="item_label"]', "300 TIN OIL", "change")
        self.assertEqual(self.get('#cl tbody tr [name="qty"]'), "0.5")  # 5 x 1 L from a 10 L tin
        self.assertEqual(self.get("#l-used", "textContent"), "5 L")
        self.set("#oq", "20")
        self.assertEqual(self.get('#cl tbody tr [name="qty"]'), "2")

    def test_day_entry_spreads_receipt_over_bills(self):
        from vouchers.services import create_sale

        for q in ("1", "2"):
            create_sale(self.c, {"date": TODAY.isoformat(), "party_id": str(self.selvi.id), "include_tax": True,
                                 "round_off": True, "lines": [{"item_id": str(self.oil.id), "qty": q}],
                                 "payments": [{"mode": "CREDIT", "amount": str(420 * int(q))}]},
                        terminal_code="M", username="x")
        self.open("/day-entry/")
        label = self.ch.js("[...document.querySelectorAll('#ledger-list option')].map(o => o.value).find(v => v.startsWith('Selvi'))")
        self.set('#de-lines tbody tr [name="ledger_label"]', label, "change")
        time.sleep(0.5)
        self.set('#de-lines tbody tr [name="amount"]', "600")
        time.sleep(0.5)
        self.assertFalse(self.get("#bills-box", "hidden"))
        self.assertEqual(self.ch.js("[...document.querySelectorAll('#bills tbody input')].map(i => i.value)"),
                         ["420.00", "180.00"])
        self.assertIn("GINGELLY OIL 1L", self.get("#bills tbody tr .items", "textContent"))
        alloc = json.loads(self.get('#de-lines tbody tr [name="alloc"]'))
        self.assertEqual([a["amount"] for a in alloc], ["420.00", "180.00"])


@unittest.skipUnless(HAVE_CHROME, "needs google-chrome and websocket-client")
@override_settings(MERDIBAN_MODE="master")
class SpotlightTests(StaticLiveServerTestCase):
    def setUp(self):
        world(self)
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})
        self.ch = Chrome(port=9354)
        self.ch.cmd("Page.enable")
        self.ch.cmd("Page.addScriptToEvaluateOnNewDocument", source=ERRORS_JS)
        self.ch.goto(self.live_server_url + "/static/js/merdiban.js")
        for name, morsel in self.client.cookies.items():
            self.ch.cmd("Network.setCookie", name=name, value=morsel.value, url=self.live_server_url)

    def tearDown(self):
        self.assertEqual(self.ch.js("window.__errs || []"), [])
        self.ch.close()

    def test_button_opens_grouped_results_and_enter_goes(self):
        self.ch.goto(self.live_server_url + "/items/")
        time.sleep(0.8)
        self.ch.js("document.querySelector('[data-open-search]').click()")
        time.sleep(0.3)
        self.ch.type("selvi"); time.sleep(0.8)
        groups = self.ch.js("[...document.querySelectorAll('.results li.group')].map(l => l.textContent)")
        self.assertIn("Ledgers", groups)
        self.ch.enter(); time.sleep(1)
        self.assertIn("/reports/statement/?ledger=", self.ch.js("location.href"))

    def test_slash_opens_search_but_not_while_typing(self):
        self.ch.goto(self.live_server_url + "/items/")
        time.sleep(0.8)
        self.ch.js("document.activeElement.blur()")
        self.ch.key("/", text="/"); time.sleep(0.3)
        self.assertTrue(self.ch.js("!!document.querySelector('.modal.palette')"))
        self.ch.esc(); time.sleep(0.2)
        self.ch.js("document.getElementById('q').focus()")
        self.ch.key("/", text="/"); time.sleep(0.3)
        self.assertFalse(self.ch.js("!!document.querySelector('.modal.palette')"))
