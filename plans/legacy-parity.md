# Behaviour parity with the old program (audit of 2026-12-12)

Four read-only audits compared how the old program (Billing.exe) *behaves* with Merdiban: billing, accounts and statements,
stock and production, GST and tax. They read the old program's strings, SQL and (for the bill screens, production and
category stock) its compiled code. The legacy program was never run and there is no real legacy data here, so rows marked
*unverified* rest on captions and SQL only. The raw tables are in the session scratchpad (`parity/*.md`).

## Fixed
| Difference | Old program | Now |
|---|---|---|
| Round-off tie | .NET `Math.Round(Decimal)` = banker's rounding: ₹100.50 → 100, ₹101.50 → 102 | `core/calc.py` rounds the bill to the even rupee on an exact .50 (the counter screen asks the server, so both agree) |
| Closing stock in P&L / Balance Sheet | a figure the accountant types (company `stkval`); no item calculation | optional typed closing stock per company and year (Profit & Loss and Balance Sheet, "Closing stock" box); it also becomes the next year's opening stock; the calculated average-cost value stays visible beside it |
| Stock valuation in stock statements | value = closing × the item's selling rate | Stock report has an extra column "At selling rate"; average cost stays the main value (answer Q20) |
| HSN summary | split into B2B and B2C lists; quantity in the base unit (qty × formula = litres); item description | tab, CSV and GSTR-1 JSON (`hsn_b2b` / `hsn_b2c`, `user_desc`) split the same way; litres when the item has a formula |
| Sales / Purchase view | filter by kind of bill | "Kind of bill" filter (Cash / Credit / Estimate cash / Estimate credit / Return) |

## Needs a decision from the client
1. **Tax-inclusive rate on the party bill (`bill1`).** The old screen rounds qty, rate1 and GST to 2 decimals *before* working out the tax, so
   its total is not exactly qty × rate (rate 50 incl. 12 %, qty 1000: the old bill came to ₹49,997 while its AMOUNT column showed 50,000).
   Merdiban gives exactly 50,000. The counter cash bill does not round like that. Which should it be? Merdiban is the arithmetically correct one.
2. **Stock check while billing.** The old program has a company setting (`stockcalc`): when on, a bill line that exceeds the stock is *refused*; Merdiban
   always warns and lets the user override (and logs it). Add the setting?
3. **Rate band ("CHK RATE").** The old program, with company `margincalc` on, rejects a typed rate outside the item's rate ± `marginc` %. Merdiban only warns below cost.
4. **CJOU entries.** In the old Day Book they look like journals between two ledgers (with a Total Dr / Cr / Difference check); Merdiban treats CJO as the bank side of a
   receipt / payment. Are the old CJOU rows bank receipts or true journals?
5. **Ledger TYPE** (Balance Sheet / Profit & Loss / Trading A/C) of the old ledger master is not imported or used. A direct expense set to Trading A/C would move from
   the trading account to P&L here. Do they use it?
6. **Outstanding.** The old program works the unpaid bills out from the whole ledger, oldest first; Merdiban subtracts only what Day Entry set against a bill, so a receipt
   saved without choosing bills, a return or an opening balance can leave a bill "due". Switch to ledger-based oldest-first, with Day Entry's choices as an override?
7. **Item groups.** The old program books sales / purchase ledgers by *item group*, and its Category Stock is by group with a keyed-in valuation rate and a Profit % column.
   Merdiban maps by item class and has no group. Build item groups?
8. **GST month compare.** The old screen lets the accountant key in the figures filed and a reason (table `gstcal`), with exempt sales and ITC columns. Add?
9. **Gst Entry.** The old screen takes several GST slabs, cess and a type (normal / expenses / capital) in one invoice; Merdiban takes one rate per entry, no cess.
10. **Tax rounding and credit notes in the tax report.** The old program stores tax per rate bucket per bill; Merdiban rounds each line. The old tax report may not net sales returns.
    This needs one real month of legacy data (`gsales` / the printed report) to compare — a legacy backup would settle it.

## Left as they are (deliberate or minor)
- Bill numbers, Day Entry numbers, cancel-instead-of-delete, live balances instead of Reprocess — decided earlier.
- Quantity precision on the party bill (old: 2 decimals, Merdiban: 3 and refuses a fraction on a whole-unit item); shortcut keys (old F1 search, F2 print, F7 rate,
  F11 modify, F12 cancel; Merdiban F3 / F4 / F8 / F10); cashbill round-off editable (old) vs a toggle; Delivery Challan and ORIGINAL / COPY on prints; purchase lines
  start at 0 in the old program, at cost here; an overtypable TCS amount on a sale.
- Per-line CGST / SGST rounded independently in the old program (0.03 + 0.03 on a 0.05 tax); Merdiban keeps them equal (0.03 + 0.02) as the returns require.
- Production: the old production entry only moves quantity (no cost transfer); Merdiban moves the cost (average-cost valuation, answer Q20).
- Item master: the old one refuses delete when an item has transactions; Merdiban has no delete, only inactive. `rol`, `binno`, dealer and list price do not exist in the old table.
- Commission: the old report counts `btype = 'SALES'` only; Merdiban also includes returns and cash bills (unverified).
- Trial Balance: Merdiban adds "P&L b/f" and "Difference in opening balances" lines so it always balances; the old one had neither.
- Balance Sheet groups: by the old program's `main` head ledgers vs fixed classes here.
