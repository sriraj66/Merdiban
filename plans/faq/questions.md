# Merdiban — Open Questions

Write your answer under each `Answer:` line. Short answers are fine.
Related design: `plans/design-draft-v1.md`

---

## A. Sync / Offline

### Q1. Bill number format
Offline counters can't ask the Master for the next number. Proposal: one series per
Company + Counter + Financial Year, e.g. `A/T1/25-26/000123`, `A/T2/25-26/000045`.
OK? Or must all counters share one continuous series? (Shared series offline = gaps or renumbering.)

Answer: We have invidual counter specfic. that is fine.

### Q4. Size of the setup
How many billing counters (N)? Roughly how many bills per day? Is the Master machine also used as a billing counter?

Answer: THe master is not user as billing counter. and 5+ countres are the 5 one is cappable of biling all the companies at one place.

### Q5. Stock not enough while billing
Allow silently / warn and allow / block?

Answer: warning not allow, when biller accept the concept procees to allow.  but ne need to be gow with -.

### Q6. Edit / cancel a printed bill
Who can do it (any user / admin only)? Same day only, or any time before year closing?

Answer: any user.

---

## B. Accounting logic

### Q2. Inter-company sales (A sells to C)
Should the system auto-create the matching purchase in Company C, or will they enter it manually in C?

Answer: Let deside after prototype compleated.

### Q3. Credit / cash / pay-later
Your doc says Credit = UPI/NEFT/RTGS, Cash = in hand.
(a) Is there also a true credit sale (customer pays later, balance stays in their ledger)?
(b) Can one bill be split (part cash, part UPI)?

Answer: Yes we need an option to split the pament, and the respective cash and credit must tally with the inhand daily book and the account statement. (a) is abailabel how we are doing is will mark as credit and generat the invlice. it will added to to customer legger how credit and balance for the customer. once he send bak will add the entry to the legger.

### Q7. Trade debtors / Trade creditors meaning
Your doc: "Trade debtors → selling product to us, Trade creditors → getting product from us".
Standard accounting is the reverse (debtors = customers who owe us, creditors = suppliers we owe).
Which meaning should the software use?

Answer: yeah

### Q9. CJO in Day Entry
Does a CJO (NEFT/UPI/RTGS) entry show in the Day Book, or only in the bank / ledger statements?

Answer: no only cash entry in day entry.

---

## C. Inventory / Conversions

### Q8. Formula field and conversion recipe
Item `OIL 5KG 10`, GRR Name `OIL 5KG`, Formula `10` — what does the 10 mean?
(Packs per tin? Conversion factor? Rate multiplier?)
Is the conversion recipe (e.g. 5 tins → x × 1L + y × 5L) fixed per item, or entered every time?

Answer: is fixed and saved in the products.

### Q11. "Type 01 in code means auto fill"
What gets auto-filled, and from where? (Copy from another item? Next free code? Something else?)

Answer: yeah u need to auto fill from the par.no of the item. added in the invetory

### Q12. Rate vs Rate1 in purchase
Is `rate` the supplier's tax-inclusive rate and `rate1` the taxable value (without tax)?
Which one becomes the item's cost rate?

Answer: that depends on are we selecting include tax or without tax. if include tas need to multiply with rate if not multiple with rate1.

### Q13. Discount customers
Fixed special rate per customer per item, or a % discount per customer (or per customer group/class)?

Answer: per customer and per group. if both have. are fine for us.

---

## D. Printing / UI

### Q10. Printer
80 mm thermal / 58 mm thermal / dot-matrix / A4 laser? Bill in English only, or Tamil item names too?

Answer: English and Tamil Name, lets skip this for now. will add an sample tempate of the bill.

### Q14. Barcodes
Do they use barcodes / a barcode scanner?

Answer: no

### Q17. Accounts screen style (Django)
For the Accounts screens: Django templates + HTMX (simpler, all in Django, keyboard-friendly)
or a separate React frontend talking to Django REST Framework?

Answer: Django is better + htmxx is fine. the UI is going to use by some 30+ age peoples. so have accessibility. and ctrl+k wyick search options. and easy to see and professiona. no morden is required.

---

## E. GST / Financial Year

### Q15. E-invoice / e-way bill
Needed? (Needs internet — would be an optional Master-only job, outside the LAN-only rule.)

Answer:yes the master only job. the master has the internet acces.

### Q18. Financial year dates
Always 1 April – 31 March for all companies?

Answer:yes

### Q19. Which year-end / GST reports are required?
Tick what they need: Profit & Loss, Balance Sheet, Trial Balance, GSTR-1 (B2B, B2C, HSN summary),
GSTR-3B summary, Purchase register (for GSTR-2B matching), Sales register, Stock summary, others?

Answer: all, also if any need ill tell you.

### Q20. Closing stock valuation
How should closing stock be valued for P&L: item cost rate, weighted average purchase rate, or last purchase rate?

Answer: I dont know how it is, leaave it for now.

### Q21. Reopening a closed year
After year closing, can an admin reopen the old year to correct entries (then re-close)? Or is it locked forever?

Answer: allow addmin flexible access with extra verification (master key for editing the prev year)

### Q22. Bill number restart
Restart at 1 every new FY for every series (sales, purchase, conversion, day entry)? Or only sales bills?

Answer: restart bills for now, let me update i confermed witht he client.

---

## F. Data

### Q16. Existing software / data import
Do they use Tally or any other software now? Need to import ledgers, opening stock, opening balances?

Answer: unknow, lets implement that once. done ill check.
