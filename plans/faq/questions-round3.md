# Merdiban — Questions Round 3 (from the current software)

We read the software you use now (Sarveen Billing) to make sure Merdiban misses nothing.
Some of its features may not be used by your shop. Write under each `Answer:` line.
Full list: `plans/legacy-gap-list.md`.

---

### L1. Selling packs from bulk stock
In the current software, a bill line can point to a "stock item" with a formula. Example: selling OIL 1LTR takes
1 litre off the 15 KG TIN stock. Do you sell like this? Or do you always make the packs first (Production / conversion)
and then sell them?

Answer: Exacty like in the old software
> Built: Item › “Sold from the stock of” (the old “stock item”). Units taken from the bulk = qty × pack Formula ÷ bulk Formula (litres), or × Formula when the bulk has none.

### L2. TCS
The current software adds TCS on sales bills (customer TCS flag, company TCS %) and has TCS reports and bill formats.
Do you still collect TCS on any sales? (We believe TCS on sale of goods was removed from 1 Apr 2025; please check
with your auditor.)

Answer: how it was in legacy.
> Built as in the old program: company TCS on / % / turnover limit (₹50 lakh), customer TCS Yes / No / by turnover, TCS on the whole bill value (with GST) after discount and freight, before round off. The old “TCS Entry” (a TCS-only bill) is not built — tell us if you still need it.

### L3. Discount and commission per box / tin
There is a screen with Disc (BOX), Disc (TINS), Comm (BOX), Comm (TINS) per customer, an "Agent", and a Commission
Report. Do you give agents commission, or customers a fixed discount per box / tin? Please give one example.

Answer: yes, will give discount based on costimers and agent commision.
> Built: Ledger › Discount ₹ per BOX / per NOS (old Disc(BOX) / Disc(TINS) — the old code used UOM NOS for “tins”), Agent + Commission ₹ per BOX / NOS, Commission report.

### L4. Interest on overdue credit
There is an Interest Statement (interest % on days overdue). Do you charge or calculate interest for credit customers?

Answer: same as old software
> Built: Interest statement (running balance × days × rate % ÷ 36500, report only), and an interest column on the bill-wise Outstanding.

### L5. Empty cylinders / tins and deposits
There are "Empty Cylinder Entry" and "Deposits Entry" screens. Do you track returnable cylinders / tins or
security deposits per customer?

Answer: yes, same as legacy code
> In the old program these two screens never worked (the menu items were dead / opened other screens and saved nothing usable). What did work was a quantity balance on ledgers — built: Ledger › Keep a quantity balance, Day Entry Qty (D given / C taken back), report “Cylinders / tins balance”. **Deposits: please tell us how you handle a security deposit** (amount taken from a customer, given back later?) — today it can be a ledger “Security deposits” in Day Entry.

### L6. Estimate bills
The current software can make "ESTIMATE CASH / CREDIT" bills (no GST). Do you use them?

Answer: yes. need that same as old code.
> Built as in the old code: own number series, printed “ESTIMATION” without GST details — but GST is still worked out and shown in the GST reports, exactly like the old program (it never removed GST from estimates).

### L7. Counter-wise cash bills
Cash bills can be split by item counter and print a slip per counter. Do you use this? How?

Answer: yeas seperate cash books for the contier. and combined. same as old one.
> Built: Day Book and Cash book for one counter or all combined; bill print grouped by item counter with a slip per counter (Setup › Companies › Counter slips).

### L8. Bill-level discount and "Others"
Bills have a discount amount and an "Others" amount (freight / loading) on the whole bill. Do you use both?

Answer:  yes. same as old.

### L9. Lorry number and e-way bill
Should bills have a vehicle (lorry) number and e-way bill number, with a warning when the bill is above the e-way
bill limit? Is e-invoice still not needed (earlier answer R6)?

Answer: same as old

### L10. Company fields F1 to F10
The company screen has fields F1 to F10. What are they used for?

Answer: i dont know check with the code.
> From the code: F1, F3–F9 were Day Book hotkeys — pressing the key typed a stored ledger code (F2 / F10 unused). Built: Setup › Companies › Day Entry F-keys, e.g. F1=SBI.

### L11. Old data
Can you give us a backup (mysqldump) of the current database for each company, so we can import ledgers, items,
opening balances and unpaid bills into Merdiban?

Answer: i dont have the data, but better to have the options to import depers onthe sql.
> Built: Setup › Import from old software (upload the .sql backup, see a preview, import). Brings ledgers, balances on a chosen day, items + stock, unpaid bills (users are not imported).

