"""Kraken-like rounding. USD 8 dp, qty floored 8 dp, tax whole cents."""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

_QTY = Decimal("0.00000001")
_USD = Decimal("0.00000001")
_CENT = Decimal("0.01")


def _dec(x: float | int | str) -> Decimal:
    return Decimal(str(x))


def floor_qty(qty: float) -> float:
    """Never round up — that would spend past the sized budget."""
    if qty <= 0:
        return 0.0
    return float(_dec(qty).quantize(_QTY, rounding=ROUND_DOWN))


def round_usd(amount: float) -> float:
    """Quote-currency ticks. Half-up so 0.5¢ does not vanish."""
    return float(_dec(amount).quantize(_USD, rounding=ROUND_HALF_UP))


def round_tax(amount: float) -> float:
    """If-live tax is a dollar estimate you could owe. Cents, not 1e-16 dust."""
    if amount <= 0:
        return 0.0
    return float(_dec(amount).quantize(_CENT, rounding=ROUND_HALF_UP))
