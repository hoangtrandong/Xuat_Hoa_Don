"""Canonical Decimal money helpers for accounting, VAT & debt calculations."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any

MONEY_QUANT = Decimal("0.01")
VND_QUANT = Decimal("1")
MONEY_ZERO = Decimal("0.00")


def to_money(value: Any) -> Decimal:
    """Convert any numeric value to a 2-decimal-place Decimal using ROUND_HALF_UP."""
    if value is None or value == "":
        return MONEY_ZERO
    if isinstance(value, Decimal):
        return value.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return Decimal(str(value)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def round_vnd(value: Any) -> int:
    """Round a monetary amount to the nearest integer VND using Vietnamese accounting ROUND_HALF_UP.

    Unlike Python's built-in round() (Banker's rounding: round(2.5) == 2),
    round_vnd(2.5) == 3 and round_vnd(-2.5) == -3, matching TT 78 / NĐ 123 e-invoice rules.
    """
    if value is None or value == "":
        return 0
    dec = value if isinstance(value, Decimal) else Decimal(str(value))
    return int(dec.quantize(VND_QUANT, rounding=ROUND_HALF_UP))


def calc_vat_vnd(amount_before_tax: Any, vat_rate: Any) -> int:
    """Calculate VND VAT amount using Decimal + ROUND_HALF_UP (returns 0 for 0% / KCT <= 0)."""
    if vat_rate is None or vat_rate == "":
        return 0
    rate_dec = vat_rate if isinstance(vat_rate, Decimal) else Decimal(str(vat_rate))
    if rate_dec <= 0:
        return 0
    base_dec = amount_before_tax if isinstance(amount_before_tax, Decimal) else Decimal(str(amount_before_tax or 0))
    return round_vnd(base_dec * rate_dec / Decimal("100"))


def money_to_float(value: Any) -> float:
    """Serialize Decimal money to JSON-safe float rounded to 2 decimal places."""
    return float(to_money(value))
