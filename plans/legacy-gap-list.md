# What the client's current software does that Merdiban doesn't (yet)

**Status 2026-12-11:** the full legacy menu was mapped screen by screen — see `legacy-menu-map.md`. Built since: GST Entry,
TCS Entry (the TCS-only bill), Receipt View, bill-wise Sales / Purchase register, party × month and GST-rate × month
matrices, month-wise ledger grid, TB year comparison, Ledger Print, Production report; the Master menu uses the legacy groups.

**Status 2026-12-06 (round 3):** also built — M11 (import from the .sql dump), all of §3 except security deposits (never worked in the old program; asked again, L5) and the TCS-only bill.

**Status 2026-12-06:** built — M1–M10, S1 (except box conversion), S2, S3, S4 (per item class), S5, S6, S7, S8,
S9 (GSTR-1 JSON; HSN item drill-down via sales analysis by HSN), S12 (change password only), S13, S14, S16,
S17 (Find vouchers only). Not built — M11 (needs a copy of the old database), S10 distance / ship-to are stored and
printed but no e-way JSON, S11 (numbering stays company / counter / FY), S12 supervisor role, S15 (Close-FY wizard,
phase 4), TB provisional / comparison, multi-party ledger, all of §3 (waiting for answers in faq/questions-round3.md).

Source: the client's software in `legacy_billing/NMART*` (Sarveen Software, Trichy; VB.NET + MySQL 5.0 + Crystal
Reports). It was read statically with REA (`inspect-managed-members`: classes, methods, captions and SQL text; the
program was never run). Builds read: `Billing.exe` (sha256 08ee7a85…, the current one) and `IYERBilling.exe`
(cb10b278…, a sibling build). 363 classes, about 250 screens, 30 tables.
Raw extract (temporary): the session scratchpad `rea/forms/*.txt`.

"Inferred" = meaning worked out from captions, SQL and field names; the screens themselves were not seen running.
Priorities are guesses for an oil retail shop; anything marked **ask** has a question in `faq/questions-round3.md`.

Note: much of the legacy menu is **accountant-office tooling** (GST filing tracker for many clients, GSTR-2A
reconciliation, Tally/DBF/Excel import, work schedule, bulk "special" bill generation, bill renumbering, raw SQL
update, demo/licence). These are listed at the end as *not planned*.

---

## 1. Must have

| # | Feature (inferred) | Legacy evidence | Merdiban today |
|---|---|---|---|
| M1 | **Trial Balance**: Dr / Cr / closing per ledger for a period, group-wise (sub-ledger) view, detail print | `tbnew` "TRIAL BALANCE REPORT", `subledgerNew`, `rep_tbreport.rpt` | missing (only `check_books` checks Dr = Cr) |
| M2 | **P&L / Trading account** with closing-stock value; **Balance Sheet** | `profitandloss` "TRADING PROFIT", `balancesheet`, `rep_plreport` / `rep_bsreport` | missing (phase 3; Q20 stock valuation open) |
| M3 | **Outstanding report**: bill-wise dues per party, days overdue (ageing), summary / detailed | `OutstandingReport`, `outstanding` "Billno / Billdate / DAYS" | partial: balances only; bill-wise settlement data already exists |
| M4 | **Item-wise sales** (qty, litres = qty × formula, amount, GST), also cash-only | `rep_sales_item_wise`, IYER `item_salesc` | missing (dashboard top 6 only) |
| M5 | **Cash / bank book over a date range**, daily cash balance (opening, in, out, closing per day) | `dailycashbal`, `daybookreport` (bank list) | partial: Day Book = one day, cash only |
| M6 | **Full print + Excel export** of statements, Day Book, stock and sales reports | "EXPORT TO XL" on many screens, `rep_Printledger.rpt` | partial: CSV only in GST; print shows one page |
| M7 | **Bill-level discount and Others** (freight / loading), posted to their own ledgers | `bill1` "Disc Amt", "Others", ledgers GDISC / GADD | missing |
| M8 | **Sales return / credit note** | `frmPrintr` "CASH BILL RETURN" | missing (edit / cancel only) |
| M9 | **Bill print content and formats**: logo, FSSAI no., bank details, footer message, phone / email, GST % summary, HSN, copies (ORIGINAL / COPY), thermal / A4 / A5 half-page / dot-matrix, printer per company, delivery challan | `companymaster` "THERMAL / LASER / DOT MATRIX", "Fssai No.", "Logo1..3"; `frmPrint` "DELIVERY CHALLAN"; templates `salesbillFull`, `salesbillHalf` | partial: one 80 mm template (already phase 3, needs client sample Q10) |
| M10 | **Vehicle (lorry) no. + e-way bill no.** on the bill, "PLEASE RAISE WAY BILL" warning above the limit | bill columns `lorryno`, `ewaybillno`; `GlobalClass` warning | missing |
| M11 | **One-time import of the legacy MySQL data**: ledgers, items, openings, outstanding bills | tables `customer`, `item`, `groupmaster`, `trans`, `bill` / `billdet` | missing (Q16; now we know the schema, see §5) |

## 2. Should have

| # | Feature (inferred) | Legacy evidence | Merdiban today |
|---|---|---|---|
| S1 | Category / brand stock, item **bin card** (movement list), opening / purchase / sales / closing value for a period, box conversion | `stkstmart` "BINCARD for", "CATEGORY STOCK STATEMENT"; `stkst2` "CONVERSION TO OIL BOX" | partial: stock as of a date + GRR summary |
| S2 | Category-wise and customer-wise sales | `rep_sales_cat_wise`, `rep_customer_sales` | missing |
| S3 | Sales statement day-wise (cash / credit / total) and GST-rate-wise per day | `salesmart`, `salesmart1` | partial (dashboard trend) |
| S4 | **Item group master** with its own sales / purchase ledger, group type (raw material / manufacture / trading) | `ItemGroupMaster` "SALES A/C", "PURC.A/C" | partial: everything posts to one SALES / PURCHASE ledger |
| S5 | Receipt voucher print ("Received with thanks … Rupees … only") + receipt view | `receipt`, `recprint` | partial: receipts in Day Entry, no print |
| S6 | Cash denomination count at day close | `billview` "Denomination", "2000 X" | missing |
| S7 | Below-cost / margin check while billing | `Cashbill` "CHK RATE" | missing (only stock warning) |
| S8 | Rate-wise tax report for purchases + expenses, registered vs unregistered; 12-month GST compare | `taxreport*`, `Gstcompare` | partial (GSTR-3B one month) |
| S9 | HSN item-wise drill-down; **GSTR-1 JSON** for the portal | `hsnitemwise`, `gstcalculation` "Generate JSON" | partial: CSV only |
| S10 | Ledger master extras: ship-to address, distance (KMS), auto code | `customermaster` "F2-SHIP TO", "KMS" | partial |
| S11 | Company options: separate sales / purchase prefixes, one series vs separate cash / credit series, default cash party | `companymaster` "Sales Prefix", "CR/CS Unique", `cashbillparty` | partial (fixed numbering) |
| S12 | Supervisor role between admin and user; change-own-password screen | `usermaster` "SUPERVISOR", `chgPassword` | partial |
| S13 | Ledger change / merge (move entries to another ledger) | `ledgerChange` | missing |
| S14 | In-app backup button + restore check | `dbbackup`, `check` "mysqldump" | partial: README cron only |
| S15 | Year transfer with balances | `TransferData` "Including Balance" | partial: auto FY; Close-FY wizard phase 4 |
| S16 | Bank statement upload from Excel | `bankstmtupload` | missing |
| S17 | TB provisional / comparison with previous year, multi-party ledger, Day Book search by amount range | `tbnewprovision`, `ledgerreportNewmulti`, `daybookSearch` | missing / partial |

## 3. Ask the client first

| # | Feature (inferred) | Legacy evidence |
|---|---|---|
| A1 | **Selling a pack takes stock off a bulk item** (`sitcode` × formula on bill lines), or packs are made by conversion first? | `billdet.sitcode`, `formula`, `gformula`; `reprocessnew` |
| A2 | **TCS** on sales (customer flag, company %, TCS amount on bill, TCS reports, TCS bill templates) | `tcsEntry`, `rep_tcs*`, `salesbillFull_tcs*`. TCS u/s 206C(1H) is believed withdrawn from 1 Apr 2025; confirm with their auditor |
| A3 | **Per-unit discount + agent commission** (Disc / Comm per BOX / TIN, commission report) | `discount`, table `customerdisc`, `rep_commision` |
| A4 | **Interest statement** on overdue credit | `Interest` "INTEREST PENCENTAGE" |
| A5 | **Empty cylinder / tin returns** and **security deposits** per customer | `emptyCylinEnt`, IYER `deposit`, table `accodep` |
| A6 | **Estimate (non-GST) bills** with separate estimate accounts | `bill2` "ESTIMATE CASH / CREDIT" |
| A7 | Counter-wise cash bills and slips grouped by item counter | `Cashbill` "counter = '1'", `frmPrint` "COUNTER :" |
| A8 | E-invoice JSON / ACK no. (earlier answer R6 = not applicable; still true?) | `einvview` |
| A9 | Company fields F1–F10: what are they for? | `companymaster` |

## 4. Not planned (accountant-office or unsafe)

GST filing status tracker for many companies (`GstFiling`, `gststatus`), GST portal browser (`gstweb`), GSTR-2A / 2B
reconciliation and B2B import from Excel, sales / purchase import from Excel / JSON, Tally and DBF conversions, work
schedule, sales / purchase "audit" marking, bulk "special" bill and expense generation, bill renumber
("REARRANGE"), "Bill Close" (deletes bills), RESET, raw SQL "Query Update", WhatsApp / e-mail stub, demo / licence.
Several of these would break gap-free numbering or the audit trail.

## 5. Legacy database (for the import, M11)

MySQL 5.0, one database per company-year (`companymaster.dbname`). Main tables (columns recovered from SQL):
- `customer`: ledger master (code, name, add1–3, city, pincode, mobile, gstin, groupcode, class / lclass,
  opening, closing, monthly jan..dec totals, opqty / clqty, stockyn, tcs, deactivate, aliascode, vexp)
- `trans`: journal lines (date, code, cd = Dr / Cr, amount, narration, jcode / jou, refno, bill, qty, vno)
- `bill` / `billdet`: bill header (bno, btype, dt, code, gstin, amount / cgst / sgst / igst per rate, discamt,
  other, roff, tcsamt, lorryno, ewaybillno, ackno) and lines (itcode, qty, rate, rate1, gst, hsn, formula, sitcode, counter)
- `item`: item master (itcode, name, tname (Tamil), partno, groupcode, brandcode, classcode, ums, formula, gst, hsn,
  rate, costrate, dealerprice, listprice, opstock, oprate, rol, counter, binno)
- `groupmaster`, `brandmaster` (purdisc, saldisc), `classmaster`, `customerdisc`, `receipt`, `user` (plaintext
  passwords), `usercompany`, `companymaster` (print / settings), `gsales` (GST sales register), `gststatus`

Security: the legacy config files and code contain plaintext MySQL root, SMTP and FTP passwords. Never copy them
into Merdiban, its docs or any zip.
