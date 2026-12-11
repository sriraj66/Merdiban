# Legacy menu → Merdiban (screen by screen)

Source: `legacy_billing/NMART/Billing.exe` (the build the client runs). The map was read from the program itself,
not from menu labels: for every menu item, its Click handler → the form it opens (REA `inspect-managed-members`,
call edges of `Billing.mdi`), then that form's captions and SQL. 126 menu items, about 150 forms.
The sibling build `IYERBilling.exe` adds a few items (listed at the end).

Status: **Have** (works the same) · **Partial** (works, something missing — noted) · **Build** (missing, being built) ·
**Ask** (needs the client's decision) · **Won't** (deletes data / breaks the audit trail / not meaningful on the web) ·
**Dead** (the legacy item opens nothing, or the wrong screen).

Where the legacy label is misleading, it says so.

**Status 2026-12-12:** the accountant-office tools are built — GST Filing, Work Schedule, GSTR 2A / 2B reconcile, Import GST
invoices (CSV). Still left out on purpose: RESET, Bill Close, Query Update, renumbering, Special entries, "Provisional %", Voucher
View delete, the Sal/Pur Audit delete — they delete records, invent entries or alter figures (reasons in the table). Not built
because the client doesn't need them: e-invoice, CAKE bill, Tally / DBF copies.

**Status 2026-12-11:** the rows that were **Build** are now **Built**. What is still open is marked *not built* (Item Group estimate account and group type, Purchase Payment planner, Close-FY wizard, supervisor role, cess on Gst Entry, the Gst Compare "reason" note). The Master menu
now uses the legacy groups (Master, Bill, Transaction, A / B / C Reports, Setting) and Ctrl+K finds each screen by its old
menu name. New: GST Entry, TCS Entry, Receipt View, bill-wise Sales / Purchase register, Purchase Analysis (party × month),
GST-rate × month, Ledgers month by month (Trial Balance grid), TB year comparison, Ledger Print, Production report.

## Master
| Legacy item | Opens | What it really does | Merdiban | Status |
|---|---|---|---|---|
| Group | `legdermaster` | add / edit / delete account heads of type Assets, Bank, Customer, Supplier, Income, Expense, Purchase, Sales, Balance sheet | Ledgers › class + group | Have |
| Ledger | `customermaster` | ledger master: opening, city, GSTIN, ship-to (F2), TCS (F4), KMS | Ledgers | Have |
| Item Group | `frmItemgroupMaster_1` | group with its Purchase A/C, Sales A/C, Sales-estimate A/C, type (raw / manufacturing / trading) | Master › Item Group (Item class accounts) | Partial — *not built*: estimate A/C, group type |
| Item (and ITEM MASTER1) | `item2` / `item3` / `itemaster` | item master, counter, opening stock | Items | Have |
| Brand, Class | — | handlers exist but open nothing | — | Dead |
| Discount | `discount` | per-customer discount rows (table `customerdisc`) and agent | Ledger › discount / agent fields | Have |
| Voucher | `VouEntry` | marks a ledger "voucher ledger" (`vexp = 'Y'`) so its entries get a separate voucher number and print | Every Day Entry already has its own gap-free number and a print (receipt / payment voucher) | Have — no second serial needed |

## Bill
| Legacy item | Opens | What it does | Merdiban | Status |
|---|---|---|---|---|
| BILL | `bill1` | credit / cash sales bill | Billing › New sales bill | Have |
| Bill View | `billview` | list + reprint of bills | Today's bills / Sales bills | Have |
| PURCHASE | `bill_purchase` | purchase bill | New purchase | Have |
| CASH BILL | `Cashbill` | counter cash bill | Counter (Biller) | Have |
| **Deposits Entry** (misnamed) | `tcsEntry` | a **TCS-only bill** (series `ST`): party, amount, no items | Bill › TCS Entry (`/tcs-entry/`) | **Built** |
| **Empty Cylinder Entry** (misnamed) | `billview3` | "TCS View": list of `ST` bills with TCS amount | TCS report | Have |
| Production/Conversion | `prodconv` | production entry | Production · **Production report** (made / used per item, litres, value) | Have |
| Conversion view | `conview` | list of productions | All vouchers › type Production | Have |
| CASH BILL VIEW / -1 / THIS SYSTEM | `cbillview` / `1` / `2` | the same bill list, for all counters or only this PC | Today's bills (counter filter) | Have |
| RECEIPT | `receipt1` | receipt voucher (cash in) with print | Day Entry + print | Have |
| RECEIPT VIEW | `recview` | list of receipts for a period with print | Reports › Receipt View (receipts and payments, from Day Entry) | **Built** |
| E-INVOICE | `einvview` | bill list + e-invoice JSON | not needed (answer R6) — build it only if the client's turnover needs e-invoicing | Not built |
| CAKE | `Cakebill` | bill screen for a cake shop (demand item, "more") | — | Won't (another business) |

## Transaction
| Legacy item | Opens | What it does | Merdiban | Status |
|---|---|---|---|---|
| DayBook Entry | `daybook` | day entry (debit / credit, narration) | Day Entry | Have |
| **Gst Entry** | `GstEntry` | a GST invoice **without items**: ledger, invoice no / date, GSTIN, taxable, CGST / SGST / IGST / cess, round off; modify (F11), cancel (F12); feeds the GST returns | Transaction › Gst Entry (`/gst-entry/`); sales or purchase side, booked to a chosen ledger, in GSTR-1 / 3B and the registers. Cess is not built | **Built** |
| Ledger Change | `ledgerChange` | move entries from one ledger to another | Merge ledgers | Have |
| Voucher View | `VouView` | ledger-wise entries with print; **delete all / delete date-wise** | Ledger Statement, Ledger Print, Receipt View | Have — delete is Won't (cancel with a reason) |
| Voucher Generate | `VouGenerate` | numbers (VNO) the entries of "voucher ledgers" for a period and prints them | Day entries are numbered when saved; Receipt View lists them, each prints | Have |
| Special entries (GST sales / expenses; weekly, monthly) | `specialentry`, `special_*` | **generates** GST sales and expense entries in bulk for a period | — | Won't (invented sales on the returns) |

## A. Reports
| Legacy item | Opens | What it does | Merdiban | Status |
|---|---|---|---|---|
| Trial Balance | `tbnew` | month-wise grid (opening, Apr…Mar, closing), group / sub-ledger, year compare | Trial Balance (period, group view) + **Ledgers month by month** (the grid) | **Built** |
| TB Provisional · BS Provisional | `tbnew` / `balancesheet` with a flag | **"Provisional %"**: scales each ledger's closing by a % and saves it (`closingp`) | — | Ask — alters the figures |
| TB Comparison | `tbnew` with a flag | compare with another year | A. Reports › TB Comparison (this year and last) | **Built** |
| TB Old | `tb` | older layout of the same | — | Dead (duplicate) |
| Balance Sheet · P&L | `balancesheet`, `profitandloss` | Have, plus month grid | Balance Sheet · P&L | Have |
| Ledger Statement | `ledgerreportNew` | ledger with running balance | Account statement | Have |
| SubLedger / SubLedger New | `subledgerreport` / `subledgerNew` | ledgers under a main account; month-wise debit / credit grid | Ledgers month by month (filter by class, group, name; net / debit / credit) | **Built** |
| Ledger Print | `ledgerReport` | print all ledgers / one ledger, by code or name | A. Reports › Ledger Print | **Built** |
| DayBook report | `daybookreport` | day book with cash opening and closing | Day Book | Have |
| Daybook Quicksearch | `daybookSearch` | search entries by ledger, Dr/Cr, amount range | Find vouchers | Have |
| GSTR 2A | `gstr2a_new1` | match the purchase register with the GSTR-2A file | A. Reports › GSTR 2A / 2B reconcile (upload the portal JSON; matched / differences / only in portal / only in books) | **Built** |
| Tax Report | `taxreportnew` | tax by rate, purchases and expenses | Tax report | Have |
| JSON Conversion | `gstcalculation` | GSTR-1 JSON | GST reports › JSON | Have |
| Sales/Purchase View | `salespurviewnew` | bill-wise register with GST columns; totals for cash / credit / estimate | A. Reports › Sales / Purchase View (`/reports/bill-register/`) | **Built** |
| Gst Compare | `Gstcompare` | month-wise sales GST vs ITC, saved with a reason | Tax report › Month-wise GST (year); the saved "reason" note is not built | Have |
| Daily Cash Balance | `dailycashbal` | opening / receipts / payments / closing per day | Cash book › day-wise | Have |
| Sal/Pur Audit | `salpurviewAudit` | marks bills "audited"; can delete | — | Won't (delete) |
| GSale Compare | `Gsalecompare` | month × GST-rate matrix of sales | A. Reports › GSale Compare (rate × month, sales or purchases) | **Built** |

## B. Reports
| Legacy item | Opens | Merdiban | Status |
|---|---|---|---|
| Purchase Report · Sales Report (bill-wise) | `rep_sales` | Sales / purchase register (bill-wise) | **Built** |
| Item Sales Report | `rep_sales_item_wise` | Analysis › Item | Have |
| ITEM SALES STATEMENT - CASH SALES | `rep_sales_item_wise1` | Analysis › Item, cash only | Have |
| Category Sales · Customer Sales | `rep_sales_cat_wise`, `rep_customer_sales` | Analysis › Class / Customer | Have |
| TCS Report | `rep_tcs` | TCS report | Have |
| Category Stock | `stockCategory` | Stock for a period › Class (no raw / manufacturing / trading type) | Partial |
| Item Stock · Stock Statement | `frmStockStmt`, `frmStockStmtPrt` | Stock for a period, Stock report | Have |
| Purchase / Sales Report | `salespurview` | same as Sales/Purchase View | **Built** |
| Receipt View | `recview` | Reports › Receipt View | **Built** |
| Bill Close | `billclose` | deletes bills and gives the stock back | Won't — Merdiban cancels with a reason |
| Ledger Index | `ledgerreportold` | ledgers with a balance (code, name, Dr, Cr, closing) | Have (Trial Balance / Outstanding) |
| Commission Report (1) | `rep_commision(1)` | Agent commission | Have |
| Stock Statement - MART / 2 / IYER | `stkstmart`, `stkst2`, `stkstiyer` | oil-shop stock statements with conversion to oil box | Partial |

## C. Reports
| Legacy item | Opens | Merdiban | Status |
|---|---|---|---|
| Purchase Composition | `purchaseCompo` | imports a purchase file, matches GSTIN, creates entries | Transaction › Import GST invoices (CSV) | **Built** |
| Purchase Payment | `salespayment` | pay-by-date planner for purchase bills (credit days, limit, pay date) | Outstanding (payable, ageing) + settle in Day Entry; the auto pay-date planner is *not built* | Partial |
| Work Status | `wsReport` | accountant's work schedule | Setting › Work Schedule (add, done, reopen, remove; by person) | **Built** |
| Outstand Report | `outstanding` | Outstanding | Have |
| SALES FOR GST RETURN | `gbillview` | bill list for the GST return, with cash denomination | Have (GST reports, Day close · cash count) |
| INTEREST STATEMENT | `Interest` | Interest statement | Have |
| PURCHASE ANALYSIS REPORT | `purcrpt` | supplier × month (Apr…Mar) matrix with Excel | C. Reports › Purchase Analysis Report (also sales by party × month) | **Built** |
| SALES STATEMENT - DAY WISE / GST WISE | `salesmart` / `salesmart1` | Analysis › Day, GST rate | Have |
| TAX REPORT - NEW · HSN WISE SALES | `taxreportnew1`, `hsnitemwise` | Tax report, Analysis › HSN | Have |
| CAKE | `Cakebill` | — | Won't |

## Conversion (all imports from other software)
`Salesconvert1/2` (sales from Excel, single / multiple GST), `b2bdataconvert` (purchases from GSTR-2A Excel) → **Built** as
Transaction › Import GST invoices (CSV) — save the Excel sheet as CSV; each invoice becomes a GST entry, every row is checked
first and a re-import makes no duplicates. `Splb2bdataconvert` (B2B vs GSTR-2A) → **Built** as the GSTR 2A / 2B reconcile.
*Not built:* `tallyconvert`, `dataconversion*`, `dataconv_*` (FoxPro / DBF / Tally copies — they only read the old program's
own formats; the MySQL import covers it) and `hsnconvert` (GSTR-3B Excel → JSON).
`dataconvOpening` (opening balances from the old DB) → **Have**: Setup › Import from old software.
`bankstmtupload` → **Have**: Bank statement upload.

## Setting
| Legacy item | Opens | Merdiban | Status |
|---|---|---|---|
| Company Detail · Change Company · Create Company | `companymaster`, `companymasterview` | Companies (F2 switch) | Have |
| User Master · Change Pwd · User Company | `usermaster`, `chgPassword`, `userCompany` | Users, change password, user ↔ company | Partial — the supervisor role (between admin and user) is *not built* |
| Transfer Data | `TransferData` | copies masters and balances to the next year | Partial — the financial year changes by itself on 1 April and balances carry forward; the Close-FY wizard is *not built* (phase 4) |
| Reprocess / reprocess1 | `reprocessnew` | recalculates balances and stock | Won't — Merdiban computes them live; `check_books` |
| check / check1 / check2 / Bill Check / numberGenerate | `check`, `chktext`, `checkBill`, `numberGenerate` | FoxPro item copy, **backup with a hard-coded root password**, GSTR text compare, bill ↔ ledger check, renumber ("REARRANGE") | Won't — `check_books` replaces the checks |
| GST Filling (Filing Entry / Report / Month. Report) | `GstFiling`… | tracker of returns filed | Setting › GST Filing (GSTR-1, GSTR-3B, TDS by month, due and late flags; one company at a time) | **Built** |
| Query Update | `qryUpdate` | runs a raw SQL update | Won't |
| RESET | `reset` | deletes ledger entries and GST sales | Won't |
| BILL POSTING | `posting` | posts cash bills to the ledger in a batch | Won't — Merdiban posts each bill at once |
| bkup · MART BACKUP | `backup` | Setup › Backup | Have |
| Windows (cascade, tile, close all) | — | not meaningful in a browser | N/A |

## IYER build only (not the client's current build)
Bill2 / Bill View2 / Bill Change (estimate bills — Have as estimates), Daybook Condensed / DayBook 2, Gst Entry With HSN
(**Built** with Gst Entry; HSN is optional there), GSTR-2A cn / supplier / 2B (Ask), multi-party ledger (`ledgerreportNewmulti`: partly covered — Ledgers month
by month filters by class, group and name, but it is not a combined statement of several parties), Provisional TB / BS / P&L (Ask), mail, credit-note conversion, flower bill, deposit
(`deposit`, `accodep` — the screen the old program never finished).
