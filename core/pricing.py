"""Which rate a customer gets for an item. First match wins (confirmed in R4):

1. Customer special rate for this item        tag CUST
2. Customer's group special rate for item     tag GRP
3. Item rate - customer discount %            tag CUST%
4. Item rate - group discount %               tag GRP%
5. Item standard rate                         tag STD
   … less the customer's ₹ per BOX / NOS discount   tag CUSTU (old software's Disc(BOX) / Disc(TINS))

All rates here are *with tax*; rate1 is derived from it.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .calc import HUNDRED, d, rate1_from_rate, rate4


@dataclass
class PriceResult:
    rate: Decimal
    rate1: Decimal
    rule: str


def resolve_rate(
    *,
    item_rate,
    gst_pct,
    customer_item_rate=None,
    group_item_rate=None,
    customer_discount_pct=None,
    group_discount_pct=None,
    per_unit_discount=None,
) -> PriceResult:
    if customer_item_rate is not None:
        rate, rule = d(customer_item_rate), "CUST"
    elif group_item_rate is not None:
        rate, rule = d(group_item_rate), "GRP"
    elif d(customer_discount_pct) > 0:
        rate, rule = d(item_rate) * (1 - d(customer_discount_pct) / HUNDRED), "CUST%"
    elif d(group_discount_pct) > 0:
        rate, rule = d(item_rate) * (1 - d(group_discount_pct) / HUNDRED), "GRP%"
    else:
        rate, rule = d(item_rate), "STD"
        if d(per_unit_discount) > 0:  # flat ₹ off the rate with tax, never below zero
            rate, rule = max(rate - d(per_unit_discount), d(0)), "CUSTU"
    rate = rate4(rate)
    return PriceResult(rate=rate, rate1=rate1_from_rate(rate, gst_pct), rule=rule)
