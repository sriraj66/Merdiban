"""Financial year helpers. FY = 1 April to 31 March (confirmed Q18)."""
from __future__ import annotations

import datetime as dt


def fy_start_year(day: dt.date) -> int:
    return day.year if day.month >= 4 else day.year - 1


def fy_bounds(day: dt.date) -> tuple[dt.date, dt.date]:
    y = fy_start_year(day)
    return dt.date(y, 4, 1), dt.date(y + 1, 3, 31)


def fy_label(day: dt.date) -> str:
    """'26-27' for any date between 1-Apr-2026 and 31-Mar-2027."""
    y = fy_start_year(day)
    return f"{y % 100:02d}-{(y + 1) % 100:02d}"


def bill_number(company_code: str, terminal_code: str, fy: str, number: int) -> str:
    """A/T1/26-27/000123 — one gap-free series per company + counter + FY (Q1)."""
    return f"{company_code}/{terminal_code}/{fy}/{number:06d}"


def voucher_number(company_code: str, prefix: str, terminal_code: str, fy: str, number: int) -> str:
    """Sales keep the short form; other types carry a prefix: C/PUR/T5/26-27/000001, C/DE/M/26-27/000004."""
    if not prefix:
        return bill_number(company_code, terminal_code, fy, number)
    return f"{company_code}/{prefix}/{terminal_code}/{fy}/{number:06d}"
