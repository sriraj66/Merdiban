"""Client's answers (plans/faq/questions-round3.md, "same as the old software"): pack sold from bulk stock, TCS,
per-unit customer discount + agent commission, interest statement, quantity balance (cylinders / tins), estimate
bills, counter cash books and slips, Day Entry F-keys, import from the old MySQL database."""
import datetime as dt
import json
from decimal import Decimal as D

from django.test import TestCase
from django.urls import reverse

from masters.legacy_import import apply_import, plan_import
from masters.models import Item, Ledger, LedgerOpening, price_for, system_ledger
from posting.models import StockMovement
from reports import analysis as an
from reports import gst
from reports import services as rep
from reports.checks import check_vouchers
from sync.models import Outbox
from sync.tests import BILLER, MASTER, TODAY, sale_data, world
from vouchers.models import Voucher
from vouchers.services import create_day_entry, create_voucher, edit_voucher

from .test_review_legacy import bal, stock_of


@MASTER
class Base(TestCase):
    def setUp(self):
        world(self)
        self.user.is_superuser = self.user.is_staff = True
        self.user.save()
        self.client.force_login(self.user)
        self.client.post("/company/", {"company": str(self.c.id)})

    def make(self, vtype=Voucher.SALE, terminal="M", **kw):
        return create_voucher(self.c, vtype, sale_data(**kw), terminal_code=terminal, username="x")


class PackFromBulkTests(Base):
    def setUp(self):
        super().setUp()
        self.tin = Item.objects.create(company=self.c, code="900", name="GINGELLY OIL TIN 15KG", uom="TIN",
                                       formula=D("16.5"), rate=D("3300"), cost_rate=D("2800"), opening_stock=D("4"))
        self.loose = Item.objects.create(company=self.c, code="901", name="OIL LOOSE", uom="LTR", formula=D("1"),
                                         rate=D("200"), cost_rate=D("170"), opening_stock=D("100"))
        self.pack = Item.objects.create(company=self.c, code="902", name="OIL 1L POUCH", uom="NOS", formula=D("1"),
                                        rate=D("210"), stock_item=self.loose)

    def test_selling_pack_takes_bulk_stock(self):
        self.make(lines=[{"item_id": str(self.pack.id), "qty": "5"}])
        self.assertEqual(stock_of(self.loose), D("95"))  # 5 × 1 litre
        self.assertEqual(stock_of(self.pack), D("0"))
        self.assertEqual(check_vouchers(self.c), [])

    def test_bulk_in_other_units_uses_both_formulas(self):
        self.pack.stock_item = self.tin
        self.pack.save()
        self.make(lines=[{"item_id": str(self.pack.id), "qty": "33"}])
        self.assertEqual(stock_of(self.tin), D("2"))  # 33 litres = 2 tins of 16.5 L
        r = self.client.get(reverse("biller:api_item") + "?code=902").json()
        self.assertEqual(D(r["stock"]), D("33"))  # 2 tins left = 33 pouches

    def test_counter_local_stock_follows_bulk(self):
        with BILLER:
            create_voucher(self.c, Voucher.SALE, sale_data(lines=[{"item_id": str(self.pack.id), "qty": "3"}]),
                           terminal_code="T3", username="ravi")
            from sync.biller import local_stock

            self.assertEqual(local_stock([self.loose.id])[str(self.loose.id)], D("-3"))  # no snapshot yet


class TcsTests(Base):
    def setUp(self):
        super().setUp()
        self.c.tcs_enabled, self.c.tcs_pct, self.c.tcs_turnover = True, D("0.1"), D("1000")
        self.c.save()

    def test_turnover_limit_then_whole_bill(self):
        line = [{"item_id": str(self.oil.id), "qty": "2"}]
        credit = lambda amt: [{"mode": "CREDIT", "amount": amt}]  # noqa: E731
        b1 = self.make(party_id=str(self.selvi.id), lines=line, payments=credit("840"))
        self.assertEqual(b1.tcs_amount, D("0"))  # nothing sold before
        b2 = self.make(party_id=str(self.selvi.id), lines=line, payments=credit("840"))
        self.assertEqual(b2.tcs_amount, D("0"))  # 840 before: not above 1000
        b3 = self.make(party_id=str(self.selvi.id), lines=line, round_off=False, payments=credit("840.84"))
        self.assertEqual((b3.tcs_amount, b3.total), (D("0.84"), D("840.84")))  # 1680 before: 0.1 % of 840
        self.assertEqual(bal(system_ledger("TCS_PAYABLE")), D("-0.84"))
        self.assertEqual(check_vouchers(self.c), [])
        edit_voucher(b3, sale_data(party_id=str(self.selvi.id), lines=line, round_off=False,
                                   payments=credit("840.84")), terminal_code="M", username="x")  # itself not counted

    def test_customer_yes_always_no_never_cash_never(self):
        line = [{"item_id": str(self.oil.id), "qty": "10"}]
        self.selvi.tcs = "YES"
        self.selvi.save()
        v = self.make(party_id=str(self.selvi.id), lines=line, round_off=False,
                      payments=[{"mode": "CREDIT", "amount": "4204.20"}])
        self.assertEqual(v.tcs_amount, D("4.20"))
        self.assertEqual(self.make(lines=line).tcs_amount, D("0"))  # cash bill
        self.selvi.tcs = "NO"
        self.selvi.save()
        self.assertEqual(self.make(party_id=str(self.selvi.id), lines=[{"item_id": str(self.oil.id), "qty": "1"}],
                                   payments=[{"mode": "CREDIT", "amount": "420"}]).tcs_amount, D("0"))

    def test_purchase_tcs_typed_and_reaches_master(self):
        mill = Ledger.objects.create(name="Mill", klass="SUPPLIERS")
        v = self.make(Voucher.PURCHASE, party_id=str(mill.id), include_tax=False, round_off=False, tcs_amount="3.99",
                      lines=[{"item_id": str(self.oil.id), "qty": "10", "rate1": "380"}],
                      payments=[{"mode": "CREDIT", "amount": "3993.99"}])
        self.assertEqual(bal(system_ledger("TCS_PAID")), D("3.99"))
        self.assertEqual(v.total, D("3993.99"))
        self.selvi.tcs = "YES"
        self.selvi.save()
        with BILLER:
            create_voucher(self.c, Voucher.SALE, sale_data(party_id=str(self.selvi.id), round_off=False,
                                                           lines=[{"item_id": str(self.oil.id), "qty": "1"}],
                                                           payments=[{"mode": "CREDIT", "amount": "420.42"}]),
                           terminal_code="T3", username="ravi")
        docs = [{"type": r.doc_type, "id": str(r.doc_id), "rev": r.rev, "payload": r.payload} for r in Outbox.objects.all()]
        Voucher.objects.filter(terminal_code="T3").delete()
        res = self.client.post("/api/sync/push", json.dumps({"docs": docs}), content_type="application/json",
                               HTTP_X_TERMINAL_CODE="T3", HTTP_X_TERMINAL_SECRET="s3").json()["results"]
        self.assertEqual(res[0]["status"], "ok", res)
        self.assertEqual(Voucher.objects.get(terminal_code="T3").tcs_amount, D("0.42"))


class DiscountCommissionTests(Base):
    def test_per_unit_discount_and_commission(self):
        agent = Ledger.objects.create(name="Agent Kumar", klass="EXPENSES")
        box = Item.objects.create(company=self.c, code="300", name="SOAP BOX", uom="BOX", rate=D("500"), gst_pct=D("18"))
        self.selvi.disc_box, self.selvi.agent, self.selvi.comm_box, self.selvi.comm_nos = D("20"), agent, D("5"), D("2")
        self.selvi.price_group = None
        self.selvi.save()
        p = price_for(box, self.selvi)
        self.assertEqual((p.rate, p.rule), (D("480.0000"), "CUSTU"))
        self.assertEqual(price_for(self.oil, self.selvi).rule, "STD")  # NOS discount not set
        self.make(party_id=str(self.selvi.id), lines=[{"item_id": str(box.id), "qty": "3"},
                                                      {"item_id": str(self.oil.id), "qty": "4"}],
                  payments=[{"mode": "CREDIT", "amount": "3120"}])
        g = an.commission(self.c, TODAY, TODAY)
        self.assertEqual((g[0]["agent"], g[0]["total"]), (agent, D("23.00")))  # 3×5 + 4×2


class InterestQtyTests(Base):
    def test_interest_on_running_balance(self):
        start = TODAY - dt.timedelta(days=30)
        self.make(party_id=str(self.selvi.id), date=start.isoformat(), lines=[{"item_id": str(self.oil.id), "qty": "10"}],
                  payments=[{"mode": "CREDIT", "amount": "4200"}])
        st = an.interest_statement(self.c, self.selvi, start, TODAY, D("18"))
        # opening 0 for 0 days, then 4200 Dr for 30 days at 18 %: 4200 × 30 × 18 / 36500
        self.assertEqual(st["interest"], D("62.14"))

    def test_quantity_balance(self):
        self.selvi.track_qty, self.selvi.opening_qty = True, D("2")
        self.selvi.save()
        create_day_entry(self.c, {"date": TODAY.isoformat(), "entry_code": "CASH", "lines": [
            {"ledger_id": str(self.selvi.id), "amount": "1", "dc": "D", "qty": "5"},
            {"ledger_id": str(self.selvi.id), "amount": "1", "dc": "C", "qty": "3"}]}, terminal_code="M", username="x")
        row = an.qty_balances(self.c, TODAY, TODAY)[0]
        self.assertEqual((row["opening"], row["given"], row["back"], row["balance"]), (D("2"), D("5"), D("3"), D("4")))


class EstimateCounterTests(Base):
    def test_estimate_own_series_and_print(self):
        v1 = self.make(lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        e1 = self.make(lines=[{"item_id": str(self.oil.id), "qty": "1"}], is_estimate=True)
        e2 = self.make(lines=[{"item_id": str(self.oil.id), "qty": "1"}], is_estimate=True)
        self.assertTrue(v1.number.endswith("/000001"))
        self.assertEqual((e1.number, e2.number), (f"C/E/M/{e1.fy.label}/000001", f"C/E/M/{e1.fy.label}/000002"))
        self.assertEqual(e1.cgst, D("10.00"))  # GST still charged, as in the old software
        html = self.client.get(reverse("biller:print", args=[e1.id]) + "?format=A4").content.decode()
        self.assertIn("ESTIMATION", html)
        self.assertNotIn("CGST", html)
        docs = gst.gstr1(self.c, TODAY.replace(day=1), TODAY).docs
        self.assertEqual(sorted(d["count"] for d in docs), [1, 2])

    def test_counter_cash_book_and_slips(self):
        self.oil.counter, self.gnut.counter = "1", "2"
        self.oil.save()
        self.gnut.save()
        self.make(lines=[{"item_id": str(self.oil.id), "qty": "1"}])
        with BILLER:
            create_voucher(self.c, Voucher.SALE, sale_data(lines=[{"item_id": str(self.gnut.id), "qty": "1"}]),
                           terminal_code="T3", username="ravi")
        self.assertEqual(rep.day_book([self.c], TODAY, "M").total_debit, D("420.00"))
        self.assertEqual(rep.day_book([self.c], TODAY).total_debit, D("420.00"))  # T3 not synced to Master here
        self.c.print_counter_slips = True
        self.c.save()
        v = Voucher.objects.filter(terminal_code="M").first()
        html = self.client.get(reverse("biller:print", args=[v.id])).content.decode()
        self.assertIn("COUNTER : 1", html)

    def test_day_entry_fkeys(self):
        from accounts_ui.views import _ledger_choices, day_entry_keys

        self.c.day_entry_keys = "F1=Selvi\nF2=SBI – C\nF4=nobody"
        self.c.save()
        keys = day_entry_keys(self.c, _ledger_choices())
        self.assertEqual(list(keys), ["F1"])
        self.assertIn("Selvi", keys["F1"])
        self.assertContains(self.client.get(reverse("accounts:day_entry")), "fkeys-data")

    def test_new_report_screens(self):
        for u in ("/reports/interest/", f"/reports/interest/?ledger={self.selvi.id}&rate=12", "/reports/commission/",
                  "/reports/tcs/", "/reports/tcs/?view=party&kind=purchases", "/reports/qty-balance/",
                  "/reports/outstanding/?view=bills&rate=18", "/reports/daybook/?terminal=M",
                  "/reports/cash-book/?terminal=T3", "/setup/import/"):
            for extra in ("", "print=1", "export=csv"):
                if extra and ("daybook" in u or "import" in u):
                    continue
                full = u + (("&" if "?" in u else "?") + extra if extra else "")
                self.assertEqual(self.client.get(full).status_code, 200, full)


DUMP = """-- MySqlBackup dump
USE `nm2526`;
CREATE TABLE `customer` (
  `code` varchar(10), `name` varchar(50), `main` varchar(3), `subacc` varchar(10), `lclass` varchar(20),
  `ltype` varchar(1), `opening` double, `closing` double, `add1` varchar(50), `city` varchar(30), `gstin` varchar(15),
  `mobile` varchar(15)
);
INSERT INTO `customer` VALUES
 ('SD','SUNDRY DEBTORS','YES','','CUSTOMER','B',0,0,'','','',''),
 ('CASH','CASH','','','ASSETS','B',1000,0,'','','',''),
 ('BK01','INDIAN BANK','','','BANK','B',-5000,0,'','','',''),
 ('CU01','Ramesh Stores','','SD','CUSTOMER','B',-300,0,'12, Main Rd','Erode','33AAAAA1111A1Z1','9876500000'),
 ('SU01','Kangeyam Mill','','','SUPPLIER','B',2000,0,'','Kangeyam','',''),
 ('SA01','Oil Sales','','','SALES','R',0,0,'','','',''),
 ('GCGST','Output CGST','','','OTHER','B',0,0,'','','',''),
 ('GSGST','Output SGST','','','OTHER','B',0,0,'','','',''),
 ('CP01','Capital','','','OTHER','B',4300,0,'','','','');
CREATE TABLE `trans` (`number` varchar(10),`dt` date,`code` varchar(10),`jcode` varchar(10),`cd` char(1),
  `amount` double,`narration` varchar(80),`refno` varchar(15),`qty` double);
INSERT INTO `trans` VALUES
 ('SS00001','2025-04-05','CU01','CU01','D',1050,'Bill','CR00001',0),
 ('SS00001','2025-04-05','SA01','CU01','C',1000,'Bill','CR00001',10),
 ('SS00001','2025-04-05','GCGST','CU01','C',25,'Bill','CR00001',0),
 ('SS00001','2025-04-05','GSGST','CU01','C',25,'Bill','CR00001',0),
 ('SS00002','2025-04-20','CU01','CU01','D',525,'Bill','CR00002',0),
 ('SS00002','2025-04-20','SA01','CU01','C',500,'Bill','CR00002',5),
 ('SS00002','2025-04-20','GCGST','CU01','C',12.5,'Bill','CR00002',0),
 ('SS00002','2025-04-20','GSGST','CU01','C',12.5,'Bill','CR00002',0),
 ('C000001','2025-04-25','CU01','CASH','C',800,'Received','',0),
 ('SS00003','2025-04-26','SA01','CASH','C',200,'Cash bill','CS00001',2),
 ('C000002','2025-04-27','SU01','BK01','D',1500,'Paid by bank','',0),
 ('C000009','2025-06-01','CU01','CASH','C',99,'After the import day','',0);
CREATE TABLE `item` (`itcode` varchar(10),`name` varchar(50),`tname1` varchar(50),`ums` varchar(5),`gst` double,
  `hsn` varchar(8),`rate` double,`costrate` double,`formula` double,`opstock` double,`sitcode` varchar(10),
  `groupcode` varchar(5),`brandcode` varchar(5),`classcode` varchar(5),`counter` varchar(3));
INSERT INTO `item` VALUES ('101','OIL LOOSE','எண்ணெய்','LTR',5,'1515',200,170,1,100,'','G1','B1','K1','1'),
 ('102','OIL 1L POUCH','','NOS',5,'1515',210,0,1,0,'101','G1','B1','K1','1');
CREATE TABLE `billdet` (`bno` varchar(10),`dt` date,`itcode` varchar(10),`qty` double,`formula` double);
INSERT INTO `billdet` VALUES ('CR00001','2025-04-05','101',-10,1),('CR00002','2025-04-20','102',-5,1),
 ('CS00001','2025-04-26','101',-2,1),('CR00009','2025-06-01','101',-50,1);
CREATE TABLE `brandmaster` (`brandcode` varchar(5),`brandname` varchar(30));
INSERT INTO `brandmaster` VALUES ('B1','Murugan');
CREATE TABLE `classmaster` (`classcode` varchar(5),`classname` varchar(30));
INSERT INTO `classmaster` VALUES ('K1','OIL');
CREATE TABLE `groupmaster` (`groupcode` varchar(5),`groupname` varchar(30));
INSERT INTO `groupmaster` VALUES ('G1','Gingelly Oil');
"""


class LegacyImportTests(Base):
    def test_plan_balances_bills_stock(self):
        plan = plan_import(DUMP, dt.date(2025, 5, 1))
        b = plan.balances  # Merdiban sign: + = Dr
        self.assertEqual(b["CASH"], D("2000.00"))  # 1000 + 800 received + 200 cash bill
        self.assertEqual(b["BK01"], D("3500.00"))  # 5000 Dr - 1500 paid
        self.assertEqual(b["CU01"], D("1075.00"))  # 300 + 1050 + 525 - 800
        self.assertEqual(b["SU01"], D("-500.00"))  # 2000 Cr - 1500 paid
        self.assertEqual(b["SA01"], D("-1700.00"))
        self.assertNotIn("SD", {l["code"] for l in plan.ledgers})  # group head skipped
        self.assertEqual({l["code"]: l["group"] for l in plan.ledgers}["CU01"], "SUNDRY DEBTORS")
        bills = [(x["number"], x["due"]) for x in plan.bills if x["code"] == "CU01"]
        # opening 300 + 1050 paid first by the 800 receipt -> 550 left of CR00001, CR00002 525 unpaid
        self.assertEqual(bills, [("CR00001", D("550.00")), ("CR00002", D("525.00"))])
        stock = {i["code"]: i["opening_stock"] for i in plan.items}
        self.assertEqual(stock, {"101": D("83.000"), "102": D("0.000")})  # 100-10-5 (pouches from bulk)-2

    def test_apply_import_and_repeat(self):
        plan = plan_import(DUMP, dt.date(2025, 5, 1))
        made = apply_import(plan, self.c)
        # Ramesh's two bills + the supplier's opening 2000 Cr less 1500 paid; item 101 already existed in C
        self.assertEqual((made["bills"], made["items"], made["items_updated"]), (3, 1, 1))
        sup = Voucher.objects.get(vtype=Voucher.OPENING_PURCHASE)
        self.assertEqual((sup.number, sup.total, sup.date), ("OPENING", D("500.00"), dt.date(2025, 4, 1)))
        cu = Ledger.objects.get(code="CU01")
        self.assertEqual((cu.klass, cu.city, cu.state_code), ("CUSTOMERS", "Erode", "33"))
        self.assertEqual(LedgerOpening.objects.get(ledger=system_ledger("CASH"), company=self.c).amount, D("2000.00"))
        self.assertEqual(LedgerOpening.objects.get(ledger=system_ledger("CGST_OUT"), company=self.c).amount, D("-37.50"))
        pouch = Item.objects.get(company=self.c, code="102")
        self.assertEqual((pouch.stock_item.code, pouch.brand, pouch.klass, pouch.grr_name), ("101", "Murugan", "OIL",
                                                                                            "Gingelly Oil"))
        out = an.outstanding(self.c, dt.date(2025, 5, 1), "receivable")
        ramesh = next(p for p in out if p.ledger == cu)
        self.assertEqual((ramesh.bills_due, ramesh.balance, ramesh.on_account), (D("1075.00"), D("1075.00"), D("0")))
        # a receipt in Day Entry settles an opening bill like any bill
        create_day_entry(self.c, {"date": "2025-05-02", "entry_code": "CASH", "lines": [
            {"ledger_id": str(cu.id), "amount": "550", "dc": "C",
             "allocations": [{"bill_id": str(Voucher.objects.get(number="CR00001").id), "amount": "550"}]}]},
            terminal_code="M", username="x")
        self.assertEqual(an.outstanding(self.c, dt.date(2025, 5, 3), "receivable", cu)[0].bills_due, D("525.00"))
        self.assertEqual(check_vouchers(self.c), [])
        again = apply_import(plan_import(DUMP, dt.date(2025, 5, 1)), self.c)  # same import again: nothing doubles
        self.assertEqual((again["ledgers"], again["items"]), (0, 0))
        self.assertEqual(LedgerOpening.objects.filter(ledger=cu, company=self.c).count(), 1)

    def test_upload_screen(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        r = self.client.post(reverse("accounts:legacy_import"),
                             {"file": SimpleUploadedFile("old.sql", DUMP.encode()), "as_on": "2025-05-01"})
        self.assertContains(r, "Ramesh Stores")
        token = r.context["token"]
        r = self.client.post(reverse("accounts:legacy_import"), {"token": token, "as_on": "2025-05-01", "confirm": "1"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Ledger.objects.filter(code="CU01").exists())
