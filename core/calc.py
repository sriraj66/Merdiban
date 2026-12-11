"""Bill maths shared by Biller and Master — the single source of truth for totals.

Rules
- Money is ``Decimal`` with 2 places (never float). Rates keep 4 places.
- Each line is taxed on its own and rounded to paise, then lines are summed.
- include_tax=True : amount = qty x rate   (rate already contains GST), tax backed out.
- include_tax=False: amount = qty x rate1 (rate1 is without GST),     tax added on top.
- Intra-state  -> CGST + SGST (half each; CGST is rounded half-up, SGST gets the rest, so
  CGST can be one paisa more — e.g. tax 0.05 = CGST 0.03 + SGST 0.02).
  Inter-state  -> IGST.
- Bill-level discount (minus) and other charges such as freight / loading (plus) apply to the bill after
  tax, like the shop's old software ("Disc Amt", "Others"); they are not part of the taxable value.
- Optional round-off of the bill total to the nearest rupee (after discount and other charges).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, ROUND_HALF_EVEN

TWO = Decimal("0.01")
FOUR = Decimal("0.0001")
ZERO = Decimal("0")
HUNDRED = Decimal("100")


def d(value) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if value is None or value == "":
        return ZERO
    return Decimal(str(value))


def money(value) -> Decimal:
    return d(value).quantize(TWO, rounding=ROUND_HALF_UP)


def rate4(value) -> Decimal:
    return d(value).quantize(FOUR, rounding=ROUND_HALF_UP)


def rate1_from_rate(rate, gst_pct) -> Decimal:
    """Rate without tax from rate with tax."""
    return rate4(d(rate) / (1 + d(gst_pct) / HUNDRED))


def rate_from_rate1(rate1, gst_pct) -> Decimal:
    """Rate with tax from rate without tax."""
    return rate4(d(rate1) * (1 + d(gst_pct) / HUNDRED))


@dataclass
class LineInput:
    qty: Decimal
    rate: Decimal  # with tax
    rate1: Decimal  # without tax
    gst_pct: Decimal


@dataclass
class LineResult:
    taxable: Decimal
    cgst: Decimal
    sgst: Decimal
    igst: Decimal
    amount: Decimal  # taxable + tax

    @property
    def tax(self) -> Decimal:
        return self.cgst + self.sgst + self.igst


@dataclass
class BillResult:
    lines: list[LineResult] = field(default_factory=list)
    taxable: Decimal = ZERO
    cgst: Decimal = ZERO
    sgst: Decimal = ZERO
    igst: Decimal = ZERO
    gross: Decimal = ZERO  # sum of the lines (taxable + tax)
    discount: Decimal = ZERO
    other: Decimal = ZERO
    tcs: Decimal = ZERO
    round_off: Decimal = ZERO
    total: Decimal = ZERO

    def as_dict(self) -> dict:
        return {
            "taxable": str(self.taxable),
            "cgst": str(self.cgst),
            "sgst": str(self.sgst),
            "igst": str(self.igst),
            "gross": str(self.gross),
            "discount": str(self.discount),
            "other_charges": str(self.other),
            "tcs_amount": str(self.tcs),
            "round_off": str(self.round_off),
            "total": str(self.total),
        }


def calc_line(line: LineInput, include_tax: bool, inter_state: bool) -> LineResult:
    qty, gst = d(line.qty), d(line.gst_pct)
    if include_tax:
        amount = money(qty * d(line.rate))
        taxable = money(amount / (1 + gst / HUNDRED))
        tax = amount - taxable
    else:
        taxable = money(qty * d(line.rate1))
        tax = money(taxable * gst / HUNDRED)
        amount = taxable + tax
    if inter_state:
        return LineResult(taxable, ZERO, ZERO, tax, amount)
    cgst = money(tax / 2)
    return LineResult(taxable, cgst, tax - cgst, ZERO, amount)


def calc_bill(lines: list[LineInput], include_tax: bool, inter_state: bool, round_off: bool,
              discount=ZERO, other=ZERO, tcs=ZERO) -> BillResult:
    result = BillResult(discount=money(discount), other=money(other), tcs=money(tcs))
    for line in lines:
        r = calc_line(line, include_tax, inter_state)
        result.lines.append(r)
        result.taxable += r.taxable
        result.cgst += r.cgst
        result.sgst += r.sgst
        result.igst += r.igst
        result.gross += r.amount
    net = result.gross - result.discount + result.other + result.tcs
    if round_off:
        # The old program rounds the bill with .NET Math.Round(Decimal) = banker's rounding: an exact .50 goes to the
        # even rupee (100.50 -> 100, 101.50 -> 102). Same here, so a bill totals the same as it did before.
        rounded = net.quantize(Decimal("1"), rounding=ROUND_HALF_EVEN)
        result.round_off = rounded - net
    result.total = net + result.round_off
    return result


def is_inter_state(company_state: str | None, party_state: str | None) -> bool:
    """Inter-state only when both states are known and differ (walk-in = intra-state)."""
    return bool(company_state and party_state and company_state != party_state)


def state_from_gstin(gstin: str | None) -> str:
    gstin = (gstin or "").strip()
    return gstin[:2] if len(gstin) >= 2 and gstin[:2].isdigit() else ""
