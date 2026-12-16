"""The keys a movement is found by from the amount it moves.

Which open movement settles an invoice is asked of every movement of a
ledger, whatever its date. A movement states one key for the whole cents it
moves in its flow and currency, and an asker names the keys of every amount
within its tolerance, so the question is answered by keyed lookup of those
few keys rather than by reading every movement.

It works with :class:`Transaction`.
"""

from __future__ import annotations

from decimal import ROUND_FLOOR, Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover — typing-only import
    from .enums import TransactionDirection
    from .models import Transaction

__all__ = ["movement_amount_key", "movement_amount_keys_within"]

_CENTS = Decimal(100)


def _whole_cents(amount: Decimal) -> int:
    return int((amount * _CENTS).to_integral_value(rounding=ROUND_FLOOR))


def _key(direction: TransactionDirection, currency: str, cents: int) -> str:
    return f"{direction.value}:{currency}:{cents}"


def movement_amount_key(transaction: Transaction) -> str:
    """Return the key of the whole cents ``transaction`` moves in its flow and currency."""
    return _key(transaction.direction, transaction.raw.currency, _whole_cents(transaction.raw.amount))


def movement_amount_keys_within(
    direction: TransactionDirection, currency: str, amount: Decimal, tolerance: Decimal
) -> tuple[str, ...]:
    """Return the keys of every movement of ``direction`` and ``currency`` within ``tolerance`` of ``amount``.

    The keys name whole cents, so they also name movements just outside the
    tolerance; the asker still compares each movement found.
    """
    lowest = max(0, _whole_cents(amount - tolerance))
    highest = _whole_cents(amount + tolerance)
    return tuple(_key(direction, currency, cents) for cents in range(lowest, highest + 1))
