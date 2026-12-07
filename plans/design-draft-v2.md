# Merdiban — Design Draft v2

Status: DRAFT v2 — built from `plans/requirment.md` + answers in `plans/faq/questions.md`.
Open points: `plans/faq/questions-round2.md`.
Previous: `plans/design-draft-v1.md` (kept for history).

### What changed from v1
| Area | v1 | v2 (from your answers) |
|---|---|---|
| Counters | N counters, any company | 5+ counters; each counter is allowed specific companies, one counter bills **all** companies (Q4) |
| Low stock | open question | **Warn → user confirms → allow, stock goes negative**; override logged (Q5) |
| Edit / cancel | admin + credit note | **Any user** can edit/cancel; every change kept as a revision + audit (Q6) |
| Payment | Cash or Credit(UPI) | **Split payment** across Cash / Bank (UPI/NEFT) / Credit (pay later); tallies with Day Book and statement (Q3) |
| Day Book | CASH + CJO | **Only cash** appears in Day Book; CJO goes to bank + ledger only (Q9) |
| Debtors/Creditors | unclear | Standard meaning: debtors = customers who owe us, creditors = suppliers we owe (Q7 — *assumed, see R1*) |
| Conversion | template idea | Recipe **fixed and saved on the product** (Q8) |
| Item code | "01 auto-fill" unclear | Typing a **Part No** in the code field fetches that item (Q11) |
| Discounts | open | **Per customer and per group**, both allowed, with a fixed priority order (Q13) |
| UI | — | Django templates + HTMX, **accessible, large & clear, Ctrl+K search**, classic professional look (Q17) |
| E-invoice | optional | **Master-only job** using the Master's internet (Q15) |
| FY | — | 1 Apr – 31 Mar; reopen closed year only by admin + **master key** (Q18, Q21) |
| Bill numbers | restart all | **Sales bills restart at 1** each FY; other series configurable (Q22) |
| Stock value | open | Default **weighted average**, switchable later (Q20 — deferred) |
| Deferred | — | Inter-company auto-purchase (Q2), printer template (Q10), data import (Q16) |

---

## 1. What we are building

A billing, inventory, conversion and accounts system for one owner running N companies
(A, B produce oil; C, D sell own + traded products). It runs **only on the shop LAN**.

| Program | Runs on | Needs Master online? | Purpose |
|---|---|---|---|
| **Merdiban Biller** | each billing counter (5+) | **No** — offline, syncs later | Sales bills, purchase entry, instant print |
| **Merdiban Accounts** | hosted on the Master, opened in a browser from any LAN machine | Yes | Day Entry, Day Book, ledgers, statements, inventory master, recipes, conversion, stock reports & tally, GST, FY close, setup |

The Master is **not** a billing counter. It is the server + database + accounts.

---

## 2. Core rule: "local first, Master decides"

The Biller **always** saves to its own local DB, prints, then syncs in the background —
same path online or offline. Billing speed never depends on the LAN.

```
 Counter (Biller)                                        Master
 ┌──────────────────────────────┐                ┌─────────────────────────────┐
 │ Biller UI (browser kiosk)    │                │ Sync API (Django REST)      │
 │   │ save bill (1 transaction)│                │   │ receive doc (idempotent)│
 │   ▼                          │   LAN / HTTP   │   ▼                         │
 │ Local SQLite                 │ ─────────────► │ PostgreSQL                  │
 │   bills, revisions, outbox   │  push outbox   │   documents + revisions     │
 │   cached: items, recipes,    │ ◄───────────── │   → stock movements         │
 │   customers, price rules,    │  pull changes  │   → ledger postings         │
 │   stock snapshot, balances   │                │   → day book (cash only)    │
 │   │                          │                │ Accounts UI (HTMX)          │
 │   ▼ print (ESC/POS, raw)     │                │ E-invoice worker ──► Internet│
 └──────────────────────────────┘                └─────────────────────────────┘
```

The Biller only creates **documents**. The Master **posts** them (stock + double entry +
day book). Accounts can never be half-synced or posted twice, and a document can be
re-posted after a correction because the raw document is kept.

---

## 3. Counters, users and companies

```
Terminal (T1..Tn)  ──<  TerminalCompany  >──  Company
User               ──<  UserCompany      >──  Company      (+ role)
```
- Each counter has a fixed code (T1, T2 …) and a list of companies it may bill.
  Example: T1 → A, T2 → B, T3 → C, T4 → D, **T5 → A, B, C, D**.
- The Biller only downloads data (items, recipes, rules, stock) of its allowed companies.
- Login → pick company (only allowed ones shown) → **F2 switches company** at any time.
  The selected company is shown large in the header in a distinct colour per company,
  so nobody bills under the wrong company by mistake.

---

## 4. Sync design

### 4.1 Identity
- Everything created on a Biller (bill, line, revision, customer, payment) gets a **UUID**.
- The Master stores by UUID → the same push twice is harmless (idempotent).

### 4.2 Bill numbers (confirmed Q1, Q22)
Series key = **Company + Terminal + Voucher type + FY**:
```
  A/T1/25-26/000123      sales, Company A, counter T1
  A/T5/25-26/000045      sales, Company A, counter T5
```
- Each counter numbers on its own — gap-free, no network needed.
- Sales series **restart at 1 every FY** (decided from the bill date, works offline).
- Each series has a `restart_each_fy` flag so purchase / conversion / day-entry can be
  switched to restart later once the client confirms.
- A cancelled bill **keeps its number** (marked CANCELLED, printed as such) — numbers are never reused.

### 4.3 Outbox → push / Pull ← changes
- Save = one local transaction: document + lines + payments + **outbox row**.
- Background worker pushes in order every few seconds; Master ACKs; row → `synced`.
- Pull: every Master table has a `version` number; Biller asks "changes after version X".
- Status in the Biller header: 🟢 Online / 🟠 Offline — *N bills waiting*.

### 4.4 Stock on the counter (Q5)
Shown stock = last Master snapshot − local unsynced sales + local unsynced purchases ± local conversions.

When qty > shown stock:
```
 ┌───────────────────────────────────────────────┐
 │ ⚠ Stock not enough                             │
 │ GINGELLY OIL 1L    Stock: 3   Billing: 5       │
 │ Stock will become  -2                          │
 │                                                │
 │   [Enter] Continue anyway     [Esc] Change qty │
 └───────────────────────────────────────────────┘
```
- Enter → allowed, stock goes negative. The override is stored on the line
  (user, time, stock seen) and appears in a **Negative stock / override report** on the Master.
- Offline counters see only their own snapshot; two counters can both sell the last units.
  That's accepted — the Master's negative-stock report shows it after sync.

### 4.5 New customers offline
Created with UUID and used immediately. Master checks duplicates (same mobile or GSTIN) and
merges — bills re-point to the existing customer; counters learn it on the next pull.

### 4.6 Edit / cancel by any user (Q6) — revisions
Any user may edit or cancel. To keep this safe with offline counters, a bill is never
overwritten; each change is a new **revision**:

```
Bill A/T1/25-26/000123
  rev 1  created   T1  user Ravi   10:02
  rev 2  edited    T1  user Ravi   10:15   qty 5 → 4
  rev 3  cancelled MASTER user Kumar 18:40  reason "customer returned"
```
- Each revision carries `base_rev` (the revision it was edited from).
- Master: receives rev N → **reverses** the postings of the previous revision and posts the new one.
  Stock and ledgers are always correct for the latest revision.
- **Where can a bill be edited?**
  - On the counter that created it — always, even offline.
  - On any other counter or in Accounts — only while online (it fetches the latest revision first).
- **Conflict** (rare): two edits made from the same `base_rev` → Master keeps the later one,
  marks the bill "Conflict — please review", and both versions stay visible in history.
- Every change goes into an **audit log** (who, when, which counter, before/after).
- A bill in a **closed FY** can't be edited (see §10.4).

### 4.7 Offline limits
Day Book, statements and outstanding balances need the full ledger → Master only.
The counter can show a customer's **last known balance** with "as of <time>".

---

## 5. Data model (logical)

```
Company ─┬─ FinancialYear (from, to, status: OPEN | CLOSED)
         ├─ Item (company-specific) ─┬─ Recipe (fixed conversion, saved on product)
         │                           └─ GroupItemRate / CustomerItemRate
         ├─ Series (company + terminal + voucher type + FY, restart_each_fy)
         └─ Voucher ─┬─ VoucherRevision ─┬─ VoucherLine
                     │                   └─ PaymentSplit (CASH / BANK / CREDIT)
                     ├─ StockMovement  (+/- qty, value)
                     └─ LedgerPosting  (Dr/Cr per ledger)

Ledger / Party  (COMMON across companies)
   name, address1, address2, city, pincode, mobile, gstin, gst type, state,
   group, class (Assets, Bank, Customers, Expenses, Income, Other, Purchase, Sales, Suppliers),
   code, a.code, default narration, price_group, discount_pct
   └─ LedgerOpening (per company, per FY — derived at FY close)

PriceGroup (e.g. "Wholesale A", "Gold customers") — discount_pct + item rates

Terminal, TerminalCompany, User, UserCompany, Role, AuditLog
```

### 5.1 Everything is a Voucher
Sale, Purchase, Conversion (CO), Day Entry (CASH / CJO), Receipt, Stock adjustment,
Credit note. Same shape, different `voucher_type`. All reports read just two tables:
`StockMovement` and `LedgerPosting`.

### 5.2 Item
`code, name, tamil_name, thanglish, part_no, counter, uom (NOS/BOX/KGS), grr_name, formula,
gst_pct, hsn, brand, class, decimals, rate (incl. tax), rate1 (excl. tax), cost_rate,
opening_stock, opening_rate`
- **Part No shortcut (Q11):** in any code field, typing a Part No (e.g. `01`) fetches that item
  and fills name, GST, rate, UOM. Part No is unique within a company.
- Search (code field / Ctrl+K) matches code, part no, name **and thanglish**.
- `rate1 = rate / (1 + gst%/100)` — editing one updates the other.

### 5.3 Money
Integer paise; CGST+SGST (same state) or IGST (other state) from customer's state/GSTIN.
One shared Python calc package used by Biller and Master → totals always match.

---

## 6. Sales bill

### 6.1 Flow (keyboard only, target: bill + print in seconds)
1. **Customer** — type name / mobile / code (Enter on blank = walk-in "Cash Customer").
   Shows: customer's price group, last known balance.
2. **Include tax** toggle (Ctrl+T), default from settings.
3. **Lines** — `s/no, code, item name, gst%, qty, rate, rate1, amount`
   - Code / part no → item fills, **stock shown**, rate fetched by the price rule (§6.2).
   - Amount = `qty × rate` if include-tax, else `qty × rate1` (+ GST added).
   - Low stock → warning dialog (§4.4).
4. **Payment** (F8) — split screen (§6.3).
5. **Save & Print** (F10). No other confirmation.

### 6.2 Price / discount rule (Q13) — first match wins
```
 1. Customer special rate for this item       (CustomerItemRate)
 2. Customer's group special rate for item    (GroupItemRate)
 3. Item rate − customer discount %           (Ledger.discount_pct)
 4. Item rate − group discount %              (PriceGroup.discount_pct)
 5. Item standard rate
```
The line shows a small tag of which rule applied (e.g. `GRP`, `CUST`) so the biller can
explain the price. User can still type a different rate. (Order to confirm — R4.)

### 6.3 Split payment (Q3)
```
 Bill total                 ₹ 2,450.00
 ─────────────────────────────────────
 Cash (in hand)             ₹ 1,000.00
 Bank (UPI / NEFT)          ₹ 1,000.00   ref: UPI 4521…
 Credit (pay later)         ₹   450.00   ← balance goes to customer ledger
 ─────────────────────────────────────
 Balance to allocate        ₹     0.00   (must be 0 to save)
```
- Shortcuts: F8 → `C` all cash, `B` all bank, `R` all credit, or type amounts.
- **Credit needs a named customer** (not walk-in).
- Bill type printed: CASH / CREDIT / CASH+CREDIT etc. from the split.

### 6.4 How it posts — so Day Book and statement always tally
The full bill always goes to the customer's ledger, then each paid part is settled:

| Entry | Debit | Credit |
|---|---|---|
| Bill | Customer ₹2,450 | Sales ₹(taxable), Output CGST/SGST or IGST |
| Cash part | **Cash in hand** ₹1,000 | Customer ₹1,000 |
| Bank part | Bank ₹1,000 | Customer ₹1,000 |
| Credit part | — (nothing; ₹450 stays on customer) | — |

Result:
- **Day Book** gets only the ₹1,000 cash line (cash-only rule, Q9).
- **Customer statement**: Dr 2,450 · Cr 1,000 · Cr 1,000 → **balance ₹450 due**.
- **Bank statement**: ₹1,000.
- Stock − qty per item.

### 6.5 Customer pays the credit later
Entered in **Day Entry**:
- Paid in cash → code **CASH** → Dr Cash, Cr Customer → shows in Day Book + statement.
- Paid by UPI/NEFT → code **CJO** → Dr Bank, Cr Customer → statement + bank only, **not** Day Book.

---

## 7. Purchase
Header: date, our bill no, supplier invoice no, invoice date, supplier.
Lines: `s/no, code, item name, gst%, qty, rate, rate1, amount` — include-tax toggle as in sales.
Payment split: Cash / Bank / Credit (owed to supplier).
Postings: Dr Purchase (taxable) + Input GST · Cr Supplier; then settle paid parts
(Dr Supplier · Cr Cash / Bank). Stock + qty, value = taxable cost (see R3).
Purchases can be entered on a Biller offline (same outbox) or in Accounts.

---

## 8. Conversion (type CO) — recipe saved on the product (Q8)

### 8.1 Recipe (set once in Inventory)
```
 Product: GINGELLY OIL 1L PKT            Recipe output: 15 pkts
   Input  GINGELLY OIL TIN 15KG   1 tin
   Input  EMPTY 1L POUCH          15 nos
```
A product can have one recipe; inputs can be any items of the same company.

### 8.2 Conversion entry
1. Pick the output product + how many batches / qty to produce.
2. Inputs are filled from the recipe × qty (editable for actual wastage).
3. Save → Stock: inputs −, output +. **Cost of inputs moves to the output**, so stock value
   stays right. No ledger posting (no money moves).

Lines shown: `s/no, code, item name, gst%, rate, rate1, amount` with the include-tax mode
on top, as in your spec. (What the item's `Formula` field means is still open — R2.)

---

## 9. Day Entry, Day Book, statements, stock

### 9.1 Day Entry
Header: Name, Address, City, GSTIN, Code [CASH / CJO]
Lines: `s/no, code, description, narration, amount, D/C, qty`
- CASH → posts with Cash-in-hand → **Day Book** + party statement.
- CJO  → posts with Bank → party statement + bank only.

### 9.2 Day Book (cash only)
```
 Date: 14-11-2026          Company: C
 S.No  Ref.No            Name / Description          Debit      Credit
       Opening cash                                  12,500.00
   1   C/T3/26-27/0451   Cash sale – Murugan          1,000.00
   2   DE/26-27/0088     Electricity bill                           2,300.00
   ...
       Closing cash                                  11,200.00
```
Sources: cash part of sales, cash part of purchases, CASH day entries, cash receipts.
Closing carries to the next day's opening.

### 9.3 Account statement (any ledger)
`date, narration, qty, debit, credit, balance` from the FY opening balance.

### 9.4 Stock report & tally
- Stock: item code, name, closing qty (+ value).
- Tally: code, name, bill qty, actual qty, bill amt, actual amt, difference →
  confirm creates a **stock-adjustment voucher**.
- Negative stock / override report (from §4.4).

---

## 10. Financial Year rotation

FY = 1 April – 31 March for all companies (Q18). Every voucher's FY comes from its date.

### 10.1 Bill numbers
Sales series restart at 1 on 1 April, decided on the counter from the bill date (works offline):
```
  31-Mar-2027  A/T1/26-27/004512
  01-Apr-2027  A/T1/27-28/000001
```

### 10.2 New year opens automatically; old year stays open for late entries
Late offline bills, late supplier bills and corrections still go into the old year.
New-year opening balances are **provisional** until the old year is closed.

### 10.3 Close-FY wizard (admin, per company, in Accounts)
1. **Checks:** every counter synced for that FY, no unresolved conflicts, stock tally done,
   negative stock reviewed, trial balance Dr = Cr.
2. **Generate & freeze reports** (stored snapshot + PDF + Excel) — all of these (Q19):
   - Profit & Loss, Balance Sheet, Trial Balance
   - GSTR-1 (B2B, B2C large/small, HSN summary, credit/debit notes, document summary)
   - GSTR-3B summary
   - Sales register, Purchase register (for GSTR-2B matching)
   - Stock summary with closing value, ledger closing balances, Day Book closing cash
   - More can be added later — reports are pluggable.
3. **Carry forward:** asset/liability/party/bank/cash balances → new opening; income &
   expense reset; net profit/loss → Capital account; item closing qty + value → opening stock.
4. **Lock** the year (status CLOSED).

### 10.4 Reopening a closed year (Q21)
- Only an **admin**, and only after entering the **Master Key** (a separate secret, not the
  login password, set at install and stored hashed).
- Reopen opens a time-limited edit window (e.g. 30 min) → fix → re-close; next year's
  openings are recomputed automatically.
- Every reopen, edit and re-close is in the audit log with the reason typed by the admin.
- Billers never accept edits to a bill dated in a closed year.

### 10.5 Closing stock value (Q20 — deferred)
Default **weighted average cost** (each purchase/conversion updates the item's average cost).
Stored as a company setting so it can be changed (cost rate / last purchase) once the
client's auditor confirms.

---

## 11. GST e-invoice / e-way bill (Q15)

- Runs **only on the Master**, which has internet. Counters never touch the internet.
- The Master makes outbound calls only; nothing from the internet can reach the Master or counters.
- Flow:
  1. A B2B sale (customer has GSTIN) syncs to the Master → queued for e-invoice.
  2. Worker calls the IRP (through a GSP/API provider) → gets **IRN + signed QR**.
  3. IRN/QR stored on the bill; counters get it on the next pull; bill can be **reprinted with QR**.
  4. Failures (internet down, validation error) shown in an "E-invoice pending/failed" list with retry.
- E-way bill created from the same bill when needed (value / distance rules).
- ⚠ Compliance note: an e-invoice-liable company must have the IRN on the B2B invoice.
  A bill printed offline first won't have the QR — see R6.

---

## 12. UI & accessibility (Q17)

Users are 30+; the goal is **clear, calm, professional** — not trendy.

- **Large type:** base 18px, bill grid 20px, totals 28px+. Fonts that render Tamil well (Noto Sans / Noto Sans Tamil).
- **High contrast:** dark text on white/very light grey; colour is never the only signal
  (warnings use icon + text + colour).
- **Keyboard first:** Enter moves to the next field, Esc goes back, function keys for every
  main action, shortcut legend always visible at the bottom of the screen.
  ```
  F2 Company  F3 Customer  F4 Item search  F8 Payment  F10 Save & Print  Ctrl+K Search  Esc Back
  ```
- **Ctrl+K command palette** (both apps): type anything — a screen ("day book"), a customer,
  an item (code / name / thanglish), a bill number — and jump there.
- Visible focus outline (thick), big click targets, no tiny icons without labels.
- Zoom (Ctrl + / Ctrl −) remembered per user.
- Classic layout: left menu grouped (Billing, Accounts, Inventory, Reports, GST, Settings),
  plain tables, consistent column order matching the paper formats in the requirement.
- Server-rendered pages + HTMX partials → fast on old PCs, no heavy JS.

---

## 13. LAN-only & safety
- Master binds to its LAN IP only (fixed IP); Billers bind to `127.0.0.1` only.
- Each counter has a per-terminal secret for sync (random devices on the Wi-Fi can't post bills).
- Master's internet is used **outbound only** for e-invoice (and optionally updates).
- Nightly Master DB backup (pg_dump) to a second disk/USB; keep 30 days.
  Every bill also lives on its counter until the counter's own retention window passes.
- Master down → counters keep billing; Accounts unavailable until it's back.

---

## 14. Tech stack — PostgreSQL + Django

| Part | Choice |
|---|---|
| Master DB | PostgreSQL |
| Master server | Django + Django REST Framework (sync API) |
| Accounts UI | Django templates + HTMX (+ small vanilla JS for the grids & Ctrl+K) |
| Background jobs | django-q2 (or RQ): posting, e-invoice queue, FY close, backups |
| Reports | ORM + SQL views; Excel via openpyxl, PDF via WeasyPrint |
| Biller | Same Django project in **biller mode**, SQLite (WAL), opened in a Chrome/Edge kiosk window or pywebview |
| Printing | python-escpos (raw, no dialog); template to be designed from the client's sample (Q10) |
| Shared logic | `core/` pure-Python package: GST, rounding, numbering, price rules, validation |

```
merdiban/
  core/          # pure Python: tax, rounding, numbering, price rule, validation
  masters/       # company, FY, terminal, ledger, item, recipe, price groups
  vouchers/      # sale, purchase, conversion, day entry, receipt, adjustment, revisions
  posting/       # Master only: revision → stock movements + ledger postings (reverse & repost)
  reports/       # Master only: day book, statements, stock, P&L, BS, GST, FY close
  einvoice/      # Master only: IRN / e-way bill queue
  sync/          # Master: push/pull API · Biller: outbox worker
  biller_ui/     # keyboard billing screens
  accounts_ui/   # accounts screens, Ctrl+K palette
settings/master.py   → PostgreSQL, all apps, LAN IP
settings/biller.py   → SQLite, core/masters(cache)/vouchers/sync/biller_ui, 127.0.0.1
```

---

## 15. Build plan (prototype first)

| Phase | Scope | Proves |
|---|---|---|
| **1. Prototype** | Company/FY/terminal setup, items, customers, Biller sales bill with split payment, offline outbox + sync, Master posting, Day Book, customer statement, stock report | The hard part: offline billing that tallies |
| 2 | Purchase, recipes + conversion, price groups/discounts, stock-warning overrides, edit/cancel revisions + audit, Day Entry (CASH/CJO), stock tally | Daily operations complete |
| 3 | Print template (Tamil + English), Ctrl+K everywhere, accessibility pass | Ready for counter staff |
| 4 | P&L, Balance Sheet, Trial Balance, GST reports, Close-FY wizard, Master-key reopen | Year-end |
| 5 | E-invoice / e-way bill, data import (Q16), inter-company auto-purchase (Q2) | Deferred items |

---

## 16. Round-2 answers applied & implementation notes (phase 1 built, 15-11-2026)

| Topic | Decision in code |
|---|---|
| R1 Debtors / creditors | Standard meaning; ledger classes show "Customers (Trade debtors)", "Suppliers (Trade creditors)" |
| R2 Formula field | Litres in one unit (tin = 16.5; 500 ml × 20 pkt = 10). Used for litres in the stock report (and per GRR name) and the litres-used vs litres-made check on conversions |
| R3 Stock value | Stock report shows **both** value without GST and with GST |
| R4 Discount priority | Implemented exactly in that order (`core/pricing.py`), tag shown per line |
| R5 Bank accounts | Users add any number of bank ledgers (class Bank); each company has a default bank; the biller picks one in the payment window |
| R6 E-invoice | Not applicable now — nothing built |
| R7 Edits | Offline edit on the counter that made the bill; Master flags conflicts |
| R8 Day Book | Separate per company **and** combined option |
| R9 Walk-in | "Cash bill" with no customer; credit part needs a customer |
| R10 Round off | Company default + per-bill toggle (Ctrl+R) |
| Money | `Decimal` fixed-point (2 places for money, 4 for rates) instead of integer paise — same exactness, simpler code |
| Re-posting | On edit/cancel the Master deletes that bill's postings and posts the latest revision in one transaction; full history kept in revisions |
| Totals check | Master recomputes every bill from its lines and rejects a mismatch |
| FY id | Same FY id on every machine (derived from company + label), so an FY opened offline matches the Master's |
| Printing | Default: browser silent printing (`--kiosk-printing`); raw ESC/POS optional; layout waits for the client's sample |

## 17. Phase 2 built (15-11-2026)

| Topic | Decision in code |
|---|---|
| Purchase | Made on counters (offline, F7) or Master. Rate defaults to item cost (without tax); include-tax toggle decides whether the typed rate is with or without tax (Q12) |
| Voucher numbers | `C/PUR/T5/26-27/000001`, `C/DE/M/…`, `C/CO/M/…`, `C/ADJ/M/…`; sales keep `C/T5/26-27/000001`. `M` = entered in Accounts |
| Series restart | Sales restart each FY; others continue (setting `MERDIBAN_SERIES_RESTART`) until the client confirms Q22 |
| Day Entry | Accounts only. Each line posts to its account; the other side is Cash in hand (CASH) or the chosen bank (CJO). Only CASH reaches the Day Book (Q9) |
| Conversion | Accounts only. Inputs filled from the product's recipe × qty made, editable; stock only, no ledger entry; input cost moves to outputs (split by each output's normal cost when several) |
| Stock tally | Accounts only. Blank actual = skip; differences become one ADJUST voucher at average cost |
| Stock value | Weighted average = (opening value + value of all stock in) / (opening qty + qty in) |
| Cancel in Accounts | Only vouchers entered in Accounts; counter bills are cancelled on their counter (keeps the counter's copy in step) |
