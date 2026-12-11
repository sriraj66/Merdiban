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

    # the old program's menu, read from its own menu-building code (Billing.exe, mdi form), in its order
    LEGACY = [
        ("Master", ["Group", "Ledger", "Voucher", "Item Group", "Item", "Brand", "Class", "Discount", "ITEM MASTER1"]),
        ("Bill", ["BILL", "Bill View", "PURCHASE", "CASH BILL", "TCS Entry", "TCS View", "Production/Conversion",
                  "Conversion View", "CASH BILL VIEW", "RECEIPT", "RECEIPT VIEW", "CASH BILL VIEW - 1", "E-INVOICE",
                  "CASH BILL VIEW - THIS SYSTEM"]),
        ("Transaction", ["DayBook Entry", "Gst Entry", "Ledger Change", "Voucher View", "Voucher Generate"]),
        ("A.Reports", ["Trial Balance", "Balance sheet", "P&amp;L Report", "Account Statement", "Ledger Statement", "SubLedger",
                       "Ledger Print", "Day Book Report", "Daybook Quicksearch", "GSTR 2A", "Tax Report", "JSON Conversion",
                       "Sales/Purchase View", "Gst Compare", "Daily Cash Balance", "Sal/Pur Audit", "GSale Compare",
                       "SubLedger New"]),
        ("B.Reports", ["Purchase Report", "Sales Report", "Item Sales Report", "Category Sales Report", "Customer Sales Report",
                       "TCS Report", "Category Stock", "Item Stock", "Stock Statement", "Purchase / Sales Report",
                       "Receipt View", "Bill Close", "Ledger Index", "Commission Report", "Commission Report1",
                       "Stock Statement - MART", "ITEM SALES STATEMENT - CASH SALES"]),
        ("C.Reports", ["Purchase Composition", "Purchase Payment", "BS Provisional", "TB Old", "Work Status", "TB Provisional",
                       "TB Comparison", "Outstand Report", "Stock Statement - 2", "SALES FOR GST RETURN",
                       "STOCK STATEMENT - MART", "INTEREST STATEMENT", "PURCHASE ANALYSIS REPORT",
                       "SALES STATEMENT - DAY WISE", "SALES STATEMENT - GST WISE", "TAX REPORT - NEW", "HSN WISE SALES"]),
        ("Conversion", ["B2B Conversion from GSTR2A (XLS)", "Sales Conversion From XL (Single GST)",
                        "Sales Conversion from XL (Multiple GST)", "Bank Statement Upload from XL",
                        "HSN Conversion from GSTR3B XL to JSON", "B2B Vs GSTR2A Comparision &amp; Conversion",
                        "dbf conversion", "Purchase Convert from Tally", "Global Convert", "Auto DB Conversion",
                        "DBF Convert", "Opening Conversion", "MART BACKUP"]),
        ("Setting", ["Company Detail", "Change Company", "Reprocess", "Transfer Data", "Create Company(G)", "User Master",
                     "Change Pwd", "Filing Entry", "Filing Report", "Month. Report", "check1", "check", "reprocess1", "check2",
                     "Bill Check", "Query Update", "User Company", "RESET (DONOT USE)", "BILL POSTING"]),
        ("Win", ["Cascade", "Vertical", "Horizondal", "Close all", "bkup"]),
    ]

    def groups(self):
        nav, _ = self.menu()
        out = {}
        for m in re.finditer(r'<details class="nav-group" data-group="([^"]+)">(.*?)</details>', nav, re.S):
            out[m.group(1)] = [re.sub(r"<[^>]+>", "", re.sub(r"<kbd>.*?</kbd>", "", x)).strip()
                               for x in re.findall(r"<a [^>]*>(.*?)</a>", m.group(2), re.S)]
        return nav, out

    def test_menu_is_the_old_menu_in_the_old_order(self):
        nav, got = self.groups()
        # top level: Master, Bill, Transaction, A.Reports, B.Reports, C.Reports, Conversion, CAKE, Setting, Win, EXIT
        top = re.findall(r'data-group="([^"]+)"|class="nav-top"|class="nav-exit"', nav)
        order = [g or ("CAKE" if "nav-top" in m else "EXIT") for g, m in
                 zip(top, re.findall(r'data-group="[^"]+"|class="nav-top"|class="nav-exit"', nav))]
        self.assertEqual(order, ["Master", "Bill", "Transaction", "A.Reports", "B.Reports", "C.Reports", "Conversion", "CAKE",
                                 "Setting", "Win", "EXIT", "More"])
        for name, items in self.LEGACY:
            self.assertEqual(got[name], items, name)          # every item, same names, same order
        self.assertIn("Dashboard", got["More"])               # Merdiban-only screens stay reachable
        self.assertGreater(len(got["More"]), 8)

    def test_every_menu_link_opens(self):
        _, links = self.menu()
        self.assertGreaterEqual(len(links), 100)
        for href in sorted(set(links)):
            if href.startswith("/admin"):
                continue
            r = self.client.get(href)
            self.assertIn(r.status_code, (200, 302), href)
            if r.status_code == 302:
                self.assertNotIn("/login", r["Location"], href)
            resolve(href.split("?")[0])

    def test_the_current_page_is_highlighted(self):
        html = self.client.get("/reports/receipts/").content.decode()
        self.assertRegex(html, r'class="active"[^>]*>(?:<svg[^>]*><use[^>]*/></svg>)RECEIPT VIEW')

    def test_ctrl_k_finds_screens_by_their_old_menu_names(self):
        for text, label in [("gst entry", "Gst Entry"), ("tcs entry", "TCS Entry"), ("receipt view", "Receipt View"),
                            ("ledger print", "Ledger Print"), ("gsale compare", "Sales by GST rate and month"),
                            ("purchase analysis", "Purchase Analysis Report"), ("sales view", "Sales register (bill-wise)"),
                            ("category stock", "Category Stock"), ("deposits entry", "TCS Entry"),
                            ("trial balance", "Trial Balance"), ("daily cash", "Daily Cash Balance · Cash & bank book")]:
            page = self.client.get("/search/all/", {"q": text})
            self.assertEqual(page.status_code, 200, text)
            self.assertContains(page, label.replace("&", "&amp;"), msg_prefix=text)

    def test_info_pages_for_the_old_items_that_are_not_screens_open(self):
        from accounts_ui.office_views import CONVERSION_INFO
        for key in CONVERSION_INFO:
            r = self.client.get(f"/conversion-info/{key}/")
            self.assertContains(r, "In the old program")
            self.assertContains(r, "In Merdiban")
        self.assertEqual(self.client.get("/conversion-info/nope/").status_code, 404)
