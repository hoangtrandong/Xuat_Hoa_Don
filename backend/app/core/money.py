"""Canonical Decimal money helpers for accounting & debt calculations."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any

MONEY_QUANT = Decimal("0.01")
MONEY_ZERO = Decimal("0.00")


def to_money(value: Any) -> Decimal:
    """Convert any numeric value to a 2-decimal-place Decimal using ROUND_HALF_UP."""
    if value is None or value == "":
        return MONEY_ZERO
    if isinstance(value, Decimal):
        return value.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return Decimal(str(value)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def money_to_float(value: Any) -> float:
    """Serialize Decimal money to JSON-safe float rounded to 2 decimal places."""
    return float(to_money(value))
