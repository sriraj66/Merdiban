# Merdiban

Billing + inventory + accounts for N companies on a shop LAN — one **Master**, many offline-capable **Biller** counters.
Design: `plans/design-draft-v2.md` · open questions: `plans/faq/`.

Both programs are the same Django project, started with different settings:

| Program | Settings | Database | Binds to |
|---|---|---|---|
| Master (Accounts + sync API) | `merdiban.settings.master` | PostgreSQL | the Master's LAN IP |
| Biller (counter) | `merdiban.settings.biller` | SQLite on the counter | `127.0.0.1` only |

## Status — phase 1 (prototype)

Done:
- Companies, financial years (auto by date, 1 Apr–31 Mar), counters with allowed companies, users with company access
- Items (per company) with Part No lookup, Tamil name, thanglish search; ledgers common to all companies
- Price rules: customer item rate → group item rate → customer % → group % → normal rate
- **Sales bill on the counter, fully offline**: keyboard-only screen, stock shown, low-stock warning + override log,
  include-tax / round-off options, split payment (Cash / Bank / Credit), new customer offline, edit & cancel (revisions)
- Bill numbers per company + counter + FY (`C/T5/26-27/000001`), restart at 1 each FY, never reused
- Sync: outbox → Master (idempotent, totals re-checked, conflict flagging, duplicate-customer merge), pull of changes + stock + balances
- Master posting (double entry + stock), Day Book (cash only; one company or combined), account statement, stock report (value with and without GST), override / negative stock report, sales list with revision history
- Ctrl+K search, F-key shortcuts, large high-contrast UI (light + dark)

Phase 2 (done):
- **Purchase** on the counter (F7), offline like sales: supplier, supplier invoice no/date, rate defaults to cost,
  include-tax or without-tax entry, split payment, synced and posted (Dr Purchase + input GST, Cr supplier / cash / bank)
- **Day Entry** (Accounts): CASH → Day Book, CREDIT (stored as CJO) → bank; customer receipts / supplier payments set against unpaid bills (bill-wise balance, items shown); lines with account, description, narration, amount, D/C, qty
- **Production**: conversion entry (inputs worked out in litres from Formula, or filled from an optional recipe; no GST; input cost moves to the output)
- **Stock tally**: bill qty vs actual qty → one stock-adjustment voucher
- Stock valued at weighted-average cost; one voucher list for every type, with history and cancel (Accounts entries)
- Series: sales restart at 1 each FY; purchase / day entry / conversion / adjustment run on (`MERDIBAN_SERIES_RESTART`)

Also done:
- **Setup screens** for admins (no Django admin needed): companies (GSTIN, state, default bank, colour), counters
  (allowed companies, generated sync secret), users (password, admin flag, company access)
- **GST section**: GSTR-1 (B2B, B2C large, B2C small, documents issued), HSN summary, GSTR-3B (outward, inter-state
  unregistered, ITC, tax payable), sales and purchase registers — per month, each table exportable as CSV for Excel

From the shop's old software (plans/legacy-gap-list.md — done):
- **Final accounts**: Trial Balance (every ledger / by class / by group, opening–Dr–Cr–closing), Profit & Loss with
  Trading account (stock at average cost), Balance Sheet — always balance; a "Difference in opening balances" line
  shows openings that don't add up
- **Outstanding**: receivable / payable, party-wise with ageing (0–30 … over 90 days) or bill-wise
- **Sales / purchase analysis** by item, GRR name, brand, class, customer, day, month, GST rate, HSN, counter, or day-wise
  cash / bank / credit; litres, margin over cost; cash-only / credit-only bills
- **Cash & bank book** over any period (day-wise balance or every entry), **stock for a period** (opening / in / out /
  closing qty and value, by item / GRR / brand / class) with an **item bin card**, **tax report** by GST rate
  (registered / unregistered) and month-wise GST for the year, **Find vouchers** (date, text, amount range)
- **Print and Excel** on every report (Print = all rows, not just the page; Excel = CSV that opens in Excel)
- **Sales return / purchase return** (credit / debit notes) on counters and Master, optionally against the original
  bill (loads its items, never returns more than was billed); in GSTR-1 (CDNR, CDNUR, B2C small netted, HSN) and
  GSTR-3B; credit / debit note registers
- **Bill discount and freight / other charges** (after tax, own ledgers), **vehicle no and e-way bill no** with a
  warning above the e-way limit, **warning when billing below cost**
- **Bill print**: 80 mm / A5 / A4, logo, phone, FSSAI, bank details, footer, GST summary by rate, amount in words,
  1–3 copies (ORIGINAL / DUPLICATE / TRIPLICATE), customer address / GSTIN / ship-to; Day Entry receipt / payment
  voucher print
- **GSTR-1 JSON** for the portal's offline tool, **day-close cash count** (notes and coins vs books), **bank
  statement upload** (CSV → bank Day Entries), **sales / purchase account per item class**, **merge ledgers**,
  **backup** button (Setup › Backup), change password (click your name, Master)

Client's round-3 answers ("same as the old software", plans/faq/questions-round3.md — done):
- **Pack sold from bulk stock**: Item › "Sold from the stock of" — selling 5 × OIL 1L takes 5 litres off the bulk
  item (both items' Formula; a 15 kg tin of 16.5 L gives 16.5 pouches); counters show the pack's stock from the bulk
- **TCS on sales**: Setup › Companies (on, %, turnover limit, default ₹50 lakh); customer TCS Yes / No / by turnover;
  added to the bill after discount / charges, posted to "TCS collected"; purchases: TCS typed; **TCS report**
- **Customer discount ₹ per BOX / NOS** (taken off the normal rate, tag CUSTU) and **agent commission** per BOX /
  NOS (Ledger › Agent commission) with a **Commission report**
- **Interest statement** (old method: running balance × days × rate ÷ 36500), all customers or one; optional
  interest column on bill-wise Outstanding
- **Quantity balance** (cylinders / tins): Ledger › Keep a quantity balance; Day Entry Qty, D = given, C = taken back
- **Estimate bills**: tick Estimate (Ctrl+E) — own number series (C/E/T1/…), printed as ESTIMATION without the GST
  breakup; GST is still worked out and reported, as in the old program
- **Counter cash book**: Day Book and Cash book show one counter or all combined; **counter slips** on the bill
  print (Setup › Companies)
- **Day Entry F-keys** (old company fields F1–F10): Setup › Companies › Day Entry, e.g. `F1=SBI`
- **Import from the old software**: Setup › Import from old software (or `manage.py import_legacy dump.sql
  --company A --as-on 2027-04-01`) — ledgers, balances on a day, items + stock, unpaid bills as opening bills that
  Day Entry can settle

Legacy menu, screen by screen (`plans/legacy-menu-map.md` — every item of the old program's menu and what it opens):
- The Master menu uses the old groups — **Master, Bill, Transaction, A / B / C Reports, Setting** — with the old names;
  Ctrl+K finds each screen by its old name (e.g. "gsale compare", "deposits entry", "sales view")
- **Gst Entry** (Transaction): a sales or purchase invoice without items, booked to a chosen ledger, in GSTR-1 / 3B,
  the registers, the party's statement and Outstanding. **TCS Entry** (Bill): TCS collected on its own (series ST)
- Reports: **Sales / Purchase register** (bill-wise, cash / credit / estimate totals), **Receipts & payments**,
  **Purchase Analysis** and sales by party × month, **GST rate × month**, **Ledgers month by month** (the old Trial
  Balance grid), **Trial Balance this year and last**, **Ledger Print**, **Production report**
- Office tools: **GST Filing** (returns filed by month, with due / late flags), **Work Schedule**, **GSTR 2A / 2B reconcile**
  (upload the portal's JSON), **Import GST invoices (CSV)** (every row checked first, no duplicates on re-import)
- Left out on purpose (they delete data, bulk-create entries or alter figures): RESET, Bill Close, Query Update,
  renumbering, Special entries, "Provisional %" on the Trial Balance / Balance Sheet — see the map for the reasons

Next (phase 3+): final print template (Tamil + English, needs the client's sample), Ctrl+K polish & accessibility pass,
Close-FY wizard with master key, e-invoice, inter-company purchase, security deposits (see faq round 3, L5).

## Run it on one laptop (development)

Debug mode uses **SQLite** — nothing else to install. Production (`MERDIBAN_DEBUG=0`) uses **PostgreSQL**.

```bash
shell/start-dev.sh             # Master + counter T5 + sync worker, demo data on first start
shell/start-dev.sh --reset     # wipe var/dev and start fresh
shell/start-dev.sh --dummy     # wipe var/dev, demo data + ~6 weeks of dummy business (≈1,600 bills)
shell/start-dev.sh --flush     # wipe var/dev and start EMPTY (only login admin / admin123) — set up your own data
```

After `--flush`: create your company, then counter **T5** with secret **t5secret** (Setup › Counters, tick the
company) and users (Setup › Users), and run `shell/start-dev.sh` again — the counter starts and no demo data is added.
Other code / secret: `DEV_TERMINAL=T1 DEV_TERMINAL_SECRET=… shell/start-dev.sh`.

Dummy data only: `manage.py seed_dummy [--days 90] [--seed 7]` on the Master (refuses to run twice; `--again` adds more).
Rebuild all ledger / stock entries from the bills (after a posting-rule change): `manage.py repost_all` on the Master.

| Program | URL | Login |
|---|---|---|
| Master (Accounts) | http://127.0.0.1:8000 | admin / admin123 (Setup and GST in the left menu) |
| Counter T5 (billing, all companies) | http://127.0.0.1:8100 | biller / biller123 |

Code changes reload automatically. Logs and data: `var/dev/`. Ctrl+C stops everything.

**Mac (Intel or Apple, nothing to install first):** open Terminal in the Merdiban folder and run

```bash
bash shell/start-dev-mac.sh
```

First run downloads a private Python into `.mac-python/` if the Mac has none new enough (internet needed once),
builds `.venv`, then starts Master + counter like `start-dev.sh` (same options). Light mode for slow Macs: no
auto-reload (restart after code changes, or `--reload`), sync every 5 s, keeps the Mac awake, opens the browser.

**Try offline billing** (in a second terminal):

```bash
shell/start-dev.sh --stop-master   # counter header turns "Offline · N waiting" — keep billing
shell/start-dev.sh --master-only   # Master back -> waiting bills sync within a few seconds
```

## On the shop's machines — start scripts

| Machine | Linux | Windows |
|---|---|---|
| Master PC | `shell/start-master.sh` | double-click `start-master.bat` |
| Each counter | `shell/start-counter.sh` | double-click `start-counter.bat` |

1. Install **Python 3.11+** (Windows: tick "Add to PATH"). The Master also needs **PostgreSQL**.
2. Copy this folder to the machine and run its script once. It creates `deploy/master.conf` or `deploy/counter.conf`
   from the `.example` file and stops. Edit that file:
   - **Master**: its LAN IP in `MERDIBAN_ALLOWED_HOSTS`, a long random `MERDIBAN_SECRET_KEY`, the PostgreSQL login.
   - **Counter**: `MERDIBAN_MASTER_URL` (e.g. `http://192.168.1.10:8000`), `MERDIBAN_TERMINAL` (T1, T2 …) and
     `MERDIBAN_TERMINAL_SECRET` — set the same secret for that counter on the Master (Setup → Counters).
3. Run the script again. On each start it:
   - creates the Python environment and installs packages (first start only),
   - updates the database (`migrate`) and the CSS/JS files,
   - Master: serves Accounts + the sync API with waitress on `MERDIBAN_HOST:MERDIBAN_PORT`;
   - Counter: connects to the Master and downloads data (**first start only — the Master must be reachable once**),
     starts the sync worker, serves billing on `127.0.0.1:8100` only, and opens Chrome/Edge full screen with
     `--kiosk-printing` (bills print to the default printer with no dialog; `MERDIBAN_OPEN_BROWSER=0` to skip).
4. Stop: Ctrl+C (Linux) or close the window (Windows). The counter's sync worker stops with it.

After the first start a counter starts and bills **without** the Master; bills sync when the Master is back.
Moved the Master to a new IP? Change `MERDIBAN_MASTER_URL` and restart the counter.
Sync log: `var/sync.log` (Linux) or the minimised "Merdiban sync" window (Windows).
For a raw ESC/POS thermal printer set `MERDIBAN_PRINTER=escpos-usb` / `escpos-network` and `pip install python-escpos`.
Nightly backup of the Master: `pg_dump merdiban > merdiban-$(date +%F).sql` (cron / Task Scheduler).

## Tests and self-checks

```bash
.venv/bin/pip install -r requirements-dev.txt
DJANGO_SETTINGS_MODULE=merdiban.settings.test .venv/bin/python manage.py test     # 108 tests, ~2 min
```

- Every bug found so far has its own test (`*/test_review_*.py`), so it can't come back.
- `reports/tests.py` builds weeks of dummy business, then checks that every screen agrees with the ledger
  and that no page crashes on odd input.
- `biller_ui/tests_ui.py` drives the billing screen in headless Chrome (skipped if Chrome isn't installed) and
  opens every page of both programs, failing on any JavaScript error.

**Check any database** (dev or the shop's Master) — exit code 1 if anything disagrees:

```bash
manage.py check_books --days 45
```
It checks: every bill adds up and balances; numbers are unique, gap-free and match company/counter/year;
Day Book = Cash ledger = next day's opening; balance list = each statement; trial balance; GSTR-1 = sales
register = bills; HSN and B2B/B2C add up; stock = opening + in − out. Run it before closing a year.

## Layout

```
core/         pure Python: GST maths, rounding, price rules, FY + bill numbers (shared by both programs)
masters/      companies, FYs, counters, users, ledgers, items, price groups
vouchers/     bills, lines, payments, revisions, numbering; create / edit / cancel
posting/      Master: bill → ledger postings + stock movements
reports/      Day Book, statements, stock
sync/         Master API (push / pull) + counter outbox, worker, local stock
biller_ui/    counter screens + printing
accounts_ui/  Master screens
```
