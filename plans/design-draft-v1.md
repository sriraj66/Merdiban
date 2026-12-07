# Merdiban — Design Draft v1

Status: DRAFT, waiting for answers in `plans/faq/questions.md`.
Source: `plans/requirment.md` + the brief given in chat (LAN only, 1 Master + N Slaves, offline billing).

---

## 1. What we are building (in one paragraph)

A billing, inventory, conversion and accounts system for one business owner who runs
N companies (e.g. A and B produce oil, C and D sell). It runs **only on the shop's LAN**.
One machine is the **Master**: it holds the main database and is the only source of truth
for accounts. Every other machine is a **Slave**. There are **two programs**:

| Program | Runs on | Needs Master online? | Purpose |
|---|---|---|---|
| **Merdiban Biller** | every billing counter (Slave) | **No** — works offline, syncs later | Sales bills, purchase entry, instant printing |
| **Merdiban Accounts** (Master console) | hosted on Master, opened from any LAN node in a browser | Yes | Day Book, Day Entry, ledgers, statements, inventory master, conversion, stock reports, stock tally, company setup |

---

## 2. The core rule: "local first, Master decides"

The Biller **always** writes a bill to its own local database first, prints it, and only
then sends it to the Master in the background. This is the same path whether the LAN is up
or down, so:

- Billing speed never depends on the network (no waiting on the Master before printing).
- An outage is not a special mode — the outbox just grows until the link comes back.
- There is only one code path to test.

```
 Counter (Slave)                                         Master
 ┌──────────────────────────────┐                ┌─────────────────────────────┐
 │ Biller UI                    │                │ Sync API                    │
 │   │ save bill (1 transaction)│                │   │ receive doc (idempotent)│
 │   ▼                          │   LAN / HTTP   │   ▼                         │
 │ Local SQLite                 │ ─────────────► │ PostgreSQL                  │
 │   bills, lines, outbox       │  push outbox   │   documents (raw)           │
 │   cached: items, customers,  │ ◄───────────── │   → stock movements         │
 │   price lists, stock snapshot│  pull changes  │   → ledger postings         │
 │   │                          │                │   → day book                │
 │   ▼ print (ESC/POS, raw)     │                │ Accounts web UI (browser)   │
 └──────────────────────────────┘                └─────────────────────────────┘
```

### Why the Master, not the Biller, does the accounting
The Biller only produces **documents** (sale bill, purchase bill). It never writes ledger
or day-book entries. When the Master receives a document it **posts** it:
stock movements + double-entry ledger postings + day-book line. Benefits:

- Accounts can never be half-synced or posted twice.
- Posting rules live in one place; changing a rule doesn't need every counter updated.
- Re-posting (e.g. after correcting a ledger) is possible because the raw document is kept.

---

## 3. Sync design (the most important logic)

### 3.1 Identity — no clashes without asking the Master
- Every record created on a Biller gets a **UUID** generated locally (bill, bill line, new customer).
- Every Biller has a fixed **Terminal Code** (T1, T2 …) assigned once by the Master at install.
- The Master stores documents keyed by UUID → **receiving the same bill twice is harmless**
  (idempotent upsert). Network retries can never create duplicate bills.

### 3.2 Bill numbers offline
Bill numbers must be unique and sequential for GST, but an offline counter can't ask the
Master for the next number. Proposal: **one invoice series per Company + Terminal + Financial Year**.

```
  A/T1/25-26/000123      (Company A, Terminal 1, FY 2025-26, running number)
  A/T2/25-26/000045
```
GST allows multiple invoice series, and each counter's numbering is gap-free and needs
no network. (Question Q1 — confirm the format the client wants.)

### 3.3 Outbox → push
- Saving a bill = one local transaction: bill + lines + **outbox row** (`doc_uuid, type, payload, status`).
- A background worker pushes pending outbox rows in order every few seconds; on success
  the Master returns ACK and the row is marked `synced`.
- Biller shows a clear status light: 🟢 online / 🟠 offline, N bills pending.

### 3.4 Pull ← changes from Master
The Biller keeps a local cached copy of what it needs to bill: items (per company),
customers, customer discount rates, GST rates, and a **stock snapshot**.
- Every Master table carries a `version` (increasing number). The Biller asks
  "give me everything changed after version X" → cheap incremental pull.

### 3.5 Stock while offline
- Biller shows: `stock = last Master snapshot − sales made locally not yet synced + local purchases`.
- Two counters offline can both sell the last 5 tins. **Billing must never be blocked**, so:
  stock is allowed to go negative, and the Master flags negative-stock items in a report
  after sync. (Q5 — confirm allow / warn / block.)

### 3.6 New customers created offline
- Created with a UUID, used immediately on the bill, synced like a bill.
- Master checks for duplicates (same mobile or same GSTIN). If found, it **merges** —
  all bills re-point to the existing customer and the Biller is told on next pull.

### 3.7 Editing / cancelling bills
- Unsynced bill on the same counter → can be edited freely (it's still only local).
- Synced bill → edits/cancellations only through a **credit note / cancel document**
  (never a silent overwrite), with an audit trail. (Q6.)

### 3.8 What the Biller cannot do offline
Anything that needs the full ledger: day book, account statement, outstanding balance of a
credit customer (it can show *last known* balance with a "as of <time>" label).

---

## 4. Data model (logical)

```
Company ─┬─ FinancialYear (from_date, to_date)
         ├─ Item (company-specific)  ─── ItemPrice / CustomerItemRate
         ├─ InvoiceSeries (company + terminal + FY)
         └─ Voucher (every document) ─┬─ VoucherLine (items)
                                      ├─ StockMovement  (+/- qty per item)
                                      └─ LedgerPosting  (Dr/Cr per ledger)

Ledger / Party (COMMON across companies)
   name, address1, address2, city, pincode, mobile, gstin, gst type,
   group, class (Assets, Bank, Customers, Expenses, Income, Other, Purchase, Sales, Suppliers),
   code, a.code, default narration, discount category
   └─ LedgerOpening (per company)       ← opening balance differs per company

Terminal (T1..Tn), User, Role
```

### 4.1 Everything is a Voucher
Sale (cash / credit), Purchase, Conversion (CO), Day Entry (CASH / CJO), Stock adjustment
(from tally), Credit note. Same header + lines shape, different `voucher_type`. This keeps
Day Book, statements and stock reports as simple queries over two tables:
`StockMovement` and `LedgerPosting`.

### 4.2 Item
`code, name, tamil_name, thanglish, part_no, counter, uom (NOS/BOX/KGS), formula,
gst_pct, hsn, brand, class, decimals, rate (incl. tax), rate1 (excl. tax), cost_rate,
opening_stock, opening_rate, grr_name`
- Search on code, name **and thanglish** (so typing "nallennai" finds the item).
- `rate` and `rate1` are kept consistent: `rate1 = rate / (1 + gst%/100)`.

### 4.3 Money
Stored as integer paise (no floating-point errors). GST split CGST+SGST (same state) or
IGST (other state) decided from the customer's GSTIN/state. The **same calculation
library** is used by Biller and Master so totals always match.

---

## 5. Business flows

### 5.1 Login & company switch
Login → pick Company (name, city, code, FY from/to) → work. A company switcher is always
visible (one key, e.g. F2). Biller only shows items of the selected company; customers are shared.

### 5.2 Sales bill (target: bill + print in seconds, keyboard only)
1. Choose bill type: **Cash** (in hand) or **Credit** (UPI/NEFT). (see Q3)
2. Select customer (type name/mobile/code; Enter on blank = walk-in Cash customer).
3. Lines: type item code → name, GST%, rate auto-filled, **current stock shown**.
   If the customer has a special rate for this item, that rate is fetched instead.
4. Qty → Enter → next line. Include-tax toggle decides `amount = qty × rate` or `qty × rate1` (+tax).
5. Save = print immediately (single key, e.g. F10/Ctrl+S). No confirmation dialogs.

Postings the Master makes on receipt:
| Bill type | Debit | Credit |
|---|---|---|
| Cash | Cash in hand | Sales, Output CGST/SGST/IGST |
| Credit (UPI/NEFT) | Bank | Sales, Output GST |
| On account (if exists, Q3) | Customer ledger | Sales, Output GST |
Stock: − qty per item.

### 5.3 Purchase
Header: date, bill no, supplier invoice no, invoice date, supplier. Lines same as sales.
Postings: Dr Purchase + Input GST, Cr Supplier (or Cash). Stock: + qty.

### 5.4 Conversion (type CO) — e.g. 5 tins → 1L and 5L packs
A conversion voucher has **two sides**: *consumed* items (stock −) and *produced* items
(stock +). Pre-entered conversion templates (recipes) fill the lines; user corrects actual qty.
The cost of consumed stock is moved to the produced items (so the stock value stays right).
No ledger posting (no money moves), only stock. (Q8 — how the "Formula" field relates.)

### 5.5 Day Entry → Day Book
Day Entry form: Name, Address, City, GSTIN, Code [CASH / CJO], then lines
`s/no, code, description, narration, amount, D/C, qty`.
- CASH → posts against Cash-in-hand ledger → appears in Day Book.
- CJO  → journal (NEFT/UPI) → posts against Bank, **not** cash in hand.
Day Book for a date = opening cash + all cash postings of that day (date, ref no,
name/description, debit, credit) = closing cash, carried to next day.

### 5.6 Account statement / customer ledger
For any ledger and date range: `date, narration, qty, debit, credit, running balance`,
starting from the company's opening balance for that ledger.

### 5.7 Stock report & stock tally
- Stock report: item code, name, closing qty (= opening + Σ movements).
- Tally: item code, name, bill qty, actual qty, bill amt, actual amt, difference.
  Confirming the tally creates a **stock-adjustment voucher** for the difference.

---

## 6. Multi-company specifics
- Products are per company; a company only sees its own items.
- Customers/ledgers are common; opening balances and statements are per company.
- Inter-company trade (A produces → C sells) — see Q2; proposal: when A bills to C, the
  Master auto-creates the matching **purchase in C** so both books agree.

---

## 7. LAN-only guarantees
- Master binds only to the LAN interface (private IP); no cloud, no internet dependency.
- Bills sync over the LAN with a per-terminal secret key (stops random devices on the Wi-Fi posting bills).
- Master gets a fixed IP (or found automatically via mDNS on the LAN).
- Nightly automatic backup of the Master DB to a second disk / USB; each Biller also keeps
  its local copy, so a bill exists in ≥ 2 places once synced.
- If the Master itself is down, Billers keep billing; Accounts UI is unavailable until it's back.

---

## 8. Fast billing & printing
- Keyboard-only flow, no mouse needed; item lookup from local DB (< 50 ms).
- Printing goes **raw ESC/POS** straight to the thermal printer (USB/LAN), no print dialog,
  no PDF generation → paper starts immediately after Save. A4/A5 layout as an option.
- Tamil item names printed if the printer supports it (Tamil on thermal printers usually
  needs image-mode printing — Q10).

---

## 9. Financial Year rotation (year-end closing)

Every voucher belongs to a Company + Financial Year (FY), decided by the **voucher date**.

### 9.1 Bill numbers restart at 1
The FY is part of the series key: `(company, terminal, voucher_type, FY) → last_number`.
On 1 April the Biller sees a new FY from the bill date and starts a new series at 1
**by itself, without the Master** — so even an offline counter rolls over correctly.

```
  31-Mar-2026  A/T1/25-26/004512
  01-Apr-2026  A/T1/26-27/000001
```

### 9.2 New FY opens automatically, old FY stays "open for late entries"
- On 1 April the new FY is created (from the template: same companies, same items, same ledgers).
- The old FY stays **open** for a while: late-synced offline bills, supplier bills that arrive
  late, adjustments. Its balances carried into the new year are **provisional**.

### 9.3 Year-end closing (done by admin from the Accounts app, per company)
A "Close FY" wizard:
1. **Check** — all counters synced (no pending outbox for that FY), no negative stock,
   stock tally done, trial balance tallies (total Dr = total Cr).
2. **Generate & freeze reports** for the old FY (stored as snapshots + PDF/Excel):
   - Profit & Loss account, Balance Sheet, Trial Balance
   - GST: GSTR-1 data (B2B, B2C, HSN summary, credit notes), GSTR-3B summary,
     sales register, purchase register (for GSTR-2B matching)
   - Stock summary with closing value, ledger-wise closing balances, Day Book closing cash
3. **Carry forward** into the new FY:
   - Assets / liabilities / customer / supplier / bank / cash ledgers → closing balance becomes opening balance.
   - Income & expense ledgers → reset to zero; net profit/loss moves to the Capital (or P&L) account.
   - Each item's closing qty + value → opening stock of the new FY.
4. **Lock** the old FY — no new or edited vouchers with dates in that year.

If a correction is needed after closing, an admin **reopens** the year (logged), fixes, and
re-closes; the opening balances of the next year are recomputed automatically. (Q21.)

### 9.4 Why opening balances are computed, not typed
Opening balance of FY(n+1) = closing balance of FY(n). Storing it as a derived value
(recomputed on close / re-close) means the two years can never disagree.

---

## 10. Tech stack — PostgreSQL + Django (your preference)

Yes, this fits well. Everything in Python, one codebase.

| Part | Choice | Notes |
|---|---|---|
| Master DB | **PostgreSQL** | Transactions, row locks for numbering, good reports |
| Master server | **Django + Django REST Framework** | Sync API for billers + Accounts app + admin |
| Accounts UI | **Django templates + HTMX** (or React — Q17) | Served by Master, opened in any LAN browser, nothing to install |
| Background jobs | **Django management commands / Celery-lite (django-q or RQ)** | Posting received bills, FY closing, nightly backup |
| Reports | Django ORM + raw SQL views; export via **openpyxl** (Excel) and **WeasyPrint** (PDF) | P&L, GST, stock |
| Biller | **Same Django project in "biller mode" running locally on each counter with SQLite**, opened in a Chrome/Edge kiosk window (or wrapped with pywebview as a desktop app) | Works fully offline; no network needed to bill |
| Printing | **python-escpos** — raw ESC/POS to USB/LAN thermal printer | No print dialog, paper starts instantly |
| Sync | Biller worker pushes outbox to Master `/api/sync/push`, pulls `/api/sync/pull?since=<version>` | Idempotent by UUID |
| Shared logic | A Python package `merdiban_core` (GST calc, rounding, numbering, voucher validation) used by both modes | Biller and Master always compute the same totals |

### How one Django codebase runs as two programs
```
merdiban/
  core/          # pure Python: tax, rounding, numbering, validation (no DB)
  masters/       # company, FY, ledger, item, price lists
  vouchers/      # sale, purchase, conversion, day entry, adjustment
  posting/       # Master only: voucher → stock movements + ledger postings
  reports/       # Master only: day book, statements, stock, P&L, GST, FY close
  sync/          # push/pull API (Master) + outbox worker (Biller)
  biller_ui/     # fast keyboard billing screens
  accounts_ui/   # accounts screens

settings/master.py   → PostgreSQL, all apps, binds to LAN IP
settings/biller.py   → SQLite, only core/masters(cache)/vouchers/sync/biller_ui, binds to 127.0.0.1
```
The Biller binds only to `127.0.0.1` (nothing else on the LAN can reach it); the Master binds
only to the LAN IP. Installers: Windows service (waitress / uvicorn) for both.

Things to watch with Django on the Biller:
- Use UUID primary keys for anything created on a Biller (bills, lines, customers).
- SQLite in WAL mode; one save = one `transaction.atomic()` (bill + lines + outbox).
- Keep the billing page light (HTMX partials or a little vanilla JS) so item lookup feels instant.

---

## 11. Questions for you

Moved to `plans/faq/questions.md` — answer there under each question.
