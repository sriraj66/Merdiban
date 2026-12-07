# Merdiban — Questions Round 2

Follow-ups from your round-1 answers. Write under each `Answer:` line.
Design: `plans/design-draft-v2.md`

---

### R1. Debtors / Creditors (from Q7)
Your answer was "yeah". To be sure — the software will use the **standard** meaning:
- Trade **Debtors** = customers who buy from us and owe us money
- Trade **Creditors** = suppliers we buy from and owe money to
Correct?

Answer:Yes.

### R2. What does "Formula" mean on the item? (from Q8)
Example: Name `OIL 5KG 10`, GRR Name `OIL 5KG`, Formula `10`.
Which one is it?
- (a) 10 units inside one box/pack (e.g. 1 box = 10 × 5KG)
- (b) a conversion factor used in the recipe
- (c) used to calculate the rate (e.g. rate × 10)
- (d) something else — please explain with one real example

Answer: Leve this part. ill explain later.

**Answered later in requirment.md:** Formula = litres in ONE unit of the item.
- Gingerly OIL 15KG Tin (GRR name: Gingerly Oil Tin) → formula 16.5 (1 tin = 16.5 litres)
- Gingerly oil 500ML (20PKT) (GRR name: Gingerly oil 500ML) → formula (500 × 20) / 1000 = 10
Built: Formula is a number (litres per unit) with a size × pieces calculator on the item form; stock report shows
litres and totals by GRR name; conversion shows litres used vs made (packing loss).

### R3. Cost rate after purchase (from Q12)
The amount calculation is clear (include tax → qty × rate, else qty × rate1).
Separate question: when stock is valued (stock report, P&L), should the cost **exclude GST**
(normal when the company claims GST input credit) or **include GST**?

Answer: Both

### R4. Discount priority (from Q13)
If a customer has more than one discount, the first match below wins. OK?
1. Customer special rate for this item
2. Customer's group special rate for this item
3. Customer discount %
4. Group discount %
5. Normal item rate

Answer: Ok

### R5. Bank accounts
UPI/NEFT/RTGS money — does each company have one bank account, or several (e.g. two banks, or a
separate UPI account)? Should the biller choose the bank while billing?

Answer: user can add N ledgers (bank accounts).

### R6. E-invoice and offline bills
Are any of the companies required to do e-invoicing (turnover above ₹5 crore)? If yes, a B2B bill
printed while the Master or internet is down won't have the IRN/QR. Options:
- (a) Print without QR, reprint with QR once the Master gets the IRN (check with the auditor)
- (b) For B2B bills of those companies only, wait for the IRN before printing (needs Master + internet)
- (c) Not applicable — no company needs e-invoice now

Answer:c

### R7. Edits from other counters
Plan: a bill can be edited offline on the counter that made it; on other counters / Accounts only
while online. Is that OK, or must every counter be able to edit any bill even offline?

Answer:ok

### R8. Day Book scope
One Day Book per company (each company has its own cash in hand), or one combined cash box
for all companies at a counter?

Answer: have seprate and combined option

### R9. Walk-in customers
For cash bills without a customer name — use one common "Cash Customer", or must every bill
have a name/mobile?

Answer: just cash bill thats it

### R10. Rounding
Round the bill total to the nearest rupee (e.g. ₹2,449.60 → ₹2,450.00, with a "Round off" line)?

Answer: have an option
