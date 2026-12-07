# Merdiban — How to set up and use each section

Two programs:
- **Accounts** (the Master) — opened in a browser: setup, day entry, reports, GST. Address: `http://<master-ip>:8000`
- **Biller** (each counter) — billing and purchase, works even when the LAN is down. Address on that PC: `http://127.0.0.1:8100`

Everywhere: **F2** switch company · **Ctrl+K** (or **/**, or the 🔍 button at the top) searches everything — menus, customers / suppliers / banks (name, mobile, code, A. code, city, GSTIN, group), items (code, part no, name, Tamil, HSN, brand), bills of every type (number, name, their invoice no, narration, amount) and, for admins, companies / counters / users. Enter opens the result; the last row "See all results" opens a full page · **Ctrl + / −** bigger / smaller text.
Pick the company first (F2) — items, bills and reports are always for the company shown in the coloured header.

---

## Part 1 — One-time setup (in Accounts, logged in as admin)

Do these in this order. Each step needs the one before it.

### 1. Company — Setup › Companies › **+ New company**
| Field | What to type |
|---|---|
| Code | Short letters, e.g. `A`. Printed in every bill number (`A/T1/26-27/000001`). Can't change once bills exist. |
| Name, Address, City | As printed on the bill |
| GST state code | 2 digits, Tamil Nadu = `33` |
| GSTIN | 15 characters; first 2 must equal the state code (leave empty if not registered) |
| Default bank | Leave empty for now — set it in step 3 |
| Header colour | A different colour per company, so staff see which company is open |
| Bills include tax by default / Round off by default | Starting ticks on the billing screen |

Repeat for every company. The current financial year (1 April – 31 March) opens by itself.

### 2. Bank accounts — Accounts › Ledgers / customers › **+ New ledger**
Add **one ledger for each real bank / UPI account**:
| Field | What to type |
|---|---|
| Name | Bank + account + company, e.g. `SBI Current A/c – A`, `Indian Bank UPI – C` |
| Class | **Bank** |
| Code | Optional short code, e.g. `SBIA` |
| Everything else | Optional |

You can add as many as you need. A bank account belongs to one company in real life, so give each company its own bank ledgers and keep the company in the name.

### 3. Default bank for each company — Setup › Companies › click the company
Choose **Default bank** = that company's main bank ledger → Save.
Used when a biller takes UPI/NEFT and doesn't pick a bank, and for CREDIT (bank) day entries.

### 4. Counters (billing PCs) — Setup › Counters › **+ New counter**
| Field | What to type |
|---|---|
| Counter code | `T1`, `T2` … (printed in bill numbers; `M` is reserved for Accounts) |
| Name | e.g. `Front counter` |
| Companies this counter may bill | Tick them (one counter can bill all companies) |
| Sync secret | A secret is suggested — keep it, you need it on the counter PC |

After saving, the green message shows the two lines to put in that PC's `deploy/counter.conf`.

### 5. Users — Setup › Users › **+ New user**
Username, name, password, the **companies** the user may use; tick **Admin** only for the owner / accountant.
Billers log in on the counters with the same username and password (counters get changes within seconds).

### 6. Items — switch to the company (F2), then Inventory › Items › **+ New item**
| Field | Notes |
|---|---|
| Code | Item code typed while billing, e.g. `101` |
| Part No | Short shortcut, e.g. `01` — typing it in the code box fetches the item |
| Name, Tamil name, Thanglish | Thanglish = Tamil in English letters, for search (`nallennai`) |
| GRR name | Group for reports, e.g. `Gingelly Oil Tin` |
| Formula (litres per unit) | Tin 15 kg = `16.5`; 500 ml × 20 pkt = `10` (use the Calculate helper). 0 = not oil |
| UOM, GST %, HSN | HSN is needed for the GST HSN summary |
| Rate / Rate1 | Selling rate with tax / without tax — type Rate and Rate1 fills itself from GST % (you can still change it) |
| Opening stock / Opening rate | Stock in hand when you start, and its cost |

Items belong to one company — add them in each company that sells them.

### 7. Recipes (optional) — Inventory › Production › **Add recipe**
Example for `GINGELLY OIL 1L`: makes `16`, inputs `1` × oil tin and `16` × empty 1 L pouch.
Without a recipe, a conversion still works: pick the input and the qty is worked out from litres (Formula).

### 8. Customers and suppliers — Accounts › Ledgers / customers › **+ New ledger**
| Field | Notes |
|---|---|
| Class | **Customers (Trade debtors)** — they buy from us · **Suppliers (Trade creditors)** — we buy from them |
| Mobile | Used to find them while billing and to stop duplicates |
| GSTIN, GST type, State code | GSTIN customers go to B2B in GSTR-1; another state = IGST |
| Price group / Discount % | Special prices (see step 10) |

Customers are shared by all companies; their balance is kept per company. Billers can also add a new customer
on the counter (F3 → `+`), even offline.

### 9. Expense and income accounts — Ledgers / customers › **+ New ledger**
Class **Expenses** (Electricity, Salary, Rent, Transport, Tea …) or **Income**. Used in Day Entry.

### 10. Opening balances, price groups, special rates — Setup › **Advanced (Django admin)**
(Not on the normal screens yet.)
- **Opening balance** of a customer / supplier / bank: Masters › Ledgers › open the ledger › *Ledger openings* →
  company, financial year, amount (**+ = they owe us / money in bank**, **− = we owe them**).
- **Price groups** (e.g. *Gold customers* 3 %): Masters › Price groups → name, discount %, and special item rates.
- **One customer's special rate for one item**: Masters › Customer item rates.

Price used on a bill (first match wins): customer item rate → group item rate → customer % → group % → normal rate.

### 11. Each counter PC (once)
Copy the Merdiban folder, run `shell/start-counter.sh` / `start-counter.bat` once (it creates `deploy/counter.conf`),
fill in Master address, counter code and secret from step 4, run it again. The first start needs the Master
reachable; after that it bills with or without the LAN.

---

## Part 2 — Daily work

### Sales bill — counter, **F1**
1. **F3** customer (type name / mobile; blank = cash bill; `+` = new customer).
2. Code box: type code, part no or name — the list shows **available stock**. ↓ / Enter to pick.
3. Qty → Enter. Change **Rate** (with tax) or **Rate1** (without tax) if needed — the other one follows.
   Not enough stock → warning; Enter continues (stock goes minus, recorded), Esc changes qty.
4. **F8** payment: Cash / Bank (UPI/NEFT — pick the bank account) / Credit (pay later, needs a customer).
   Keys `C` `B` `R` put the whole amount in one box. Split as you like; it must add up.
5. **F10** save & print. Header shows Online / Offline · N waiting.

### Purchase — counter, **F7**
Supplier (F3), supplier invoice no and date, items (rate starts at cost), F8 payment (credit = we owe them), F10.

### Edit / cancel a bill — counter, **F6** Today's bills & purchases
Edit or Cancel (cancel asks a reason). Every change is kept in the bill's history.
The admin can turn editing and / or cancelling off per counter in **Setup › Counters › Saved bills**; the
buttons then disappear on that counter after its next sync (admin logins can still edit and cancel).

### Day Entry — Accounts › Day Entry
| You want to record | Code | Account line | D/C |
|---|---|---|---|
| Customer paid credit in **cash** | CASH | the customer | **C** |
| Customer paid by **UPI / NEFT** | CREDIT (choose bank) | the customer | **C** |
| Paid an expense in cash (tea, salary) | CASH | the expense | **D** |
| Paid rent / electricity from the bank | CREDIT (choose bank) | the expense | **D** |
| Paid a supplier from the bank | CREDIT (choose bank) | the supplier | **D** |
| **Cash deposited into the bank** | CASH | the bank | **D** |
| **Cash withdrawn from the bank** | CASH | the bank | **C** |

Only **CASH** entries appear in the Day Book. Enter moves to the next box; Ctrl+S saves.

**Bill-wise:** when a line is money received from a customer (C) — or paid to a supplier (D) — their unpaid
credit bills appear under the lines, oldest first, with the items on each bill, what is due, and the
**balance after** this payment. The amount is spread over the oldest bills; change the split if the customer
says which bill they are paying. Anything not set against a bill stays on account.

### Conversion (packing) — Inventory › Production › **+ Add conversion**
Product made + qty, then the input (e.g. the tin). The qty used comes from litres: 5 × OIL 1L (Formula 1)
= 5 L, from a tin of Formula 10 = 0.5 tin. A recipe fills the inputs for you. Change to what was really used →
Save. The litres box shows used vs made (packing loss). Stock goes down for inputs and up for the product.
No GST on a conversion (it is on the item's own sale / purchase).

### Stock tally — Inventory › Stock tally
Count the shelf, type **Actual qty** (leave blank to skip), Save → one adjustment entry for the differences.

---

## Part 3 — Reports (Accounts)

| Report | Where | Notes |
|---|---|---|
| Today's sales, counters online | Dashboard | |
| Cash book | Accounts › Day Book | One company, or **All my companies (combined)** |
| Customer / supplier / bank statement | Accounts › Account statement | Lists every ledger with balance; F3 to pick |
| Bills by type / date / counter | Billing › Sales bills · Purchases · All vouchers | Open a bill for its entries and history |
| Stock, litres, value | Inventory › Stock report | Also totals by GRR name |
| Billed without enough stock | Inventory › Stock overrides | |
| GST | GST › GST reports | GSTR-1, GSTR-3B, HSN, sales & purchase registers — month, CSV for Excel |

---

## Where do I add …?

| To add | Go to |
|---|---|
| Company | Setup › Companies › + New company |
| **Bank account** | **Ledgers / customers › + New ledger, Class = Bank**, then Setup › Companies › Default bank |
| Counter (billing PC) | Setup › Counters › + New counter |
| User / biller | Setup › Users › + New user |
| Item | F2 company → Items › + New item |
| Recipe | Production › Add recipe |
| Customer / supplier | Ledgers / customers › + New ledger (or F3 → `+` while billing) |
| Expense account | Ledgers / customers › + New ledger, Class = Expenses |
| Opening balance | Advanced (Django admin) › Ledgers › Ledger openings |
| Price group / special rate | Advanced (Django admin) › Price groups / Customer item rates |
| Receipt, expense, cash deposit | Day Entry |
