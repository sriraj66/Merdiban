"""Amount in words, Indian style: 1,25,050.50 -> "One Lakh Twenty Five Thousand Fifty Rupees and Fifty Paise Only"."""
from decimal import ROUND_HALF_UP, Decimal

ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve",
        "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def _two(n: int) -> str:
    return ONES[n] if n < 20 else (TENS[n // 10] + (" " + ONES[n % 10] if n % 10 else ""))


def _three(n: int) -> str:
    h, rest = divmod(n, 100)
    return " ".join(x for x in [(ONES[h] + " Hundred") if h else "", _two(rest) if rest else ""] if x)


def number_words(n: int) -> str:
    if n == 0:
        return "Zero"
    parts = []
    crore, n = divmod(n, 10_000_000)
    lakh, n = divmod(n, 100_000)
    thousand, n = divmod(n, 1000)
    if crore:
        parts.append(number_words(crore) + " Crore")
    if lakh:
        parts.append(_two(lakh) + " Lakh")
    if thousand:
        parts.append(_two(thousand) + " Thousand")
    if n:
        parts.append(_three(n))
    return " ".join(parts)


def rupees_in_words(amount) -> str:
    amount = Decimal(amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    neg = amount < 0
    amount = abs(amount)
    rupees, paise = int(amount), int((amount - int(amount)) * 100)
    text = number_words(rupees) + " Rupees"
    if paise:
        text += " and " + _two(paise) + " Paise"
    return ("Minus " if neg else "") + text + " Only"
