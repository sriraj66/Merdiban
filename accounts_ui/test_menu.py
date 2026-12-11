"""The Master menu: every legacy screen is reachable from it and from Ctrl+K."""
import re

from django.test import TestCase
from django.urls import resolve

from reports.test_review_dashboard import admin_login
from sync.tests import MASTER, world


@MASTER
class MenuTests(TestCase):
    def setUp(self):
        world(self)
        admin_login(self)

    def menu(self):
        html = self.client.get("/").content.decode()
        nav = html[html.index('<nav class="nav"'):html.index("</nav>")]
        return nav, re.findall(r'<a href="([^"]+)"', nav)

    def test_legacy_groups_in_legacy_order_and_every_link_opens(self):
        nav, links = self.menu()
        groups = re.findall(r'<summary>([^<]+)</summary>', nav)
        self.assertEqual(groups, ["Master", "Bill", "Transaction", "A. Reports", "Conversion", "Setting", "B. Reports", "C. Reports"])
        self.assertGreaterEqual(len(links), 60)
        for href in links:
            if href.startswith("/admin"):
                continue
            r = self.client.get(href)
            self.assertIn(r.status_code, (200, 302), href)
            if r.status_code == 302:
                self.assertNotIn("/login", r["Location"], href)
            resolve(href.split("?")[0])

    def test_the_current_page_is_highlighted_and_its_group_is_the_one_marked(self):
        html = self.client.get("/reports/receipts/").content.decode()
        self.assertIn('class="active"', html)
        self.assertRegex(html, r'class="active"[^>]*>(?:<svg[^>]*><use[^>]*/></svg>)Receipt view')

    def test_ctrl_k_finds_screens_by_their_old_menu_names(self):
        for text, label in [("gst entry", "Gst Entry"), ("tcs entry", "TCS Entry"), ("receipt view", "Receipt View"),
                            ("ledger print", "Ledger Print"), ("gsale compare", "Sales by GST rate and month"),
                            ("purchase analysis", "Purchase Analysis Report"), ("sales view", "Sales register (bill-wise)"),
                            ("category stock", "Category Stock"), ("deposits entry", "TCS Entry"),
                            ("trial balance", "Trial Balance"), ("daily cash", "Daily Cash Balance · Cash & bank book")]:
            page = self.client.get("/search/all/", {"q": text})
            self.assertEqual(page.status_code, 200, text)
            self.assertContains(page, label.replace("&", "&amp;"), msg_prefix=text)

    def test_conversion_group_has_all_the_old_items_and_the_info_pages_open(self):
        nav, _ = self.menu()
        block = nav[nav.index('data-group="Conversion"'):nav.index('data-group="Setting"')]
        for name in ["B2B Conversion from GSTR2A (XLS)", "Sales Conversion From XL (Single GST)",
                     "Sales Conversion from XL (Multiple GST)", "Bank Statement Upload from XL",
                     "HSN Conversion from GSTR3B XL to JSON", "B2B Vs GSTR2A Comparision &amp; Conversion", "dbf conversion",
                     "Purchase Convert from Tally", "Global Convert", "Auto DB Conversion", "DBF Convert", "Opening Conversion"]:
            self.assertIn(name, block)
        for key in ("hsn-gstr3b", "dbf", "tally", "global"):
            r = self.client.get(f"/conversion-info/{key}/")
            self.assertContains(r, "In the old program")
            self.assertContains(r, "In Merdiban")
        self.assertEqual(self.client.get("/conversion-info/nope/").status_code, 404)
