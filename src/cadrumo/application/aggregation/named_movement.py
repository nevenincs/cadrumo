"""The words a person knows one ledger movement by, for a note that names it."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field

from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.transactions.enums import TransactionDirection
from ...domain.transactions.models import Transaction


class NamedMovement(BaseModel):
    """The date, description and signed amount a person knows a movement by.

    A note about a movement that reaches no box says which one it is in these
    words, so the filer finds it without opening every note.
    """

    model_config = STRICT_FROZEN_CONFIG

    on: date
    description: str = Field(max_length=4096)
    amount: Decimal
    """Signed as the person sees it: a payment below zero."""
    currency: str = Field(min_length=1, max_length=16)

    @classmethod
    def of(cls, transaction: Transaction) -> NamedMovement:
        """Name ``transaction`` by the date it was paid, its description and its signed amount."""
        raw = transaction.raw
        signed = -raw.amount if transaction.direction is TransactionDirection.OUTGOING else raw.amount
        return cls(
            on=raw.value_date or raw.booked_date,
            description=raw.description.strip()[:4096] or "-",
            amount=signed,
            currency=raw.currency,
        )


class LedgerRowIssueFacts(BaseModel):
    """What an aggregation issue says about its ledger row, so a note can name it."""

    model_config = STRICT_FROZEN_CONFIG

    movement: NamedMovement | None = None
    """The row in the words a person knows it by."""
    inconsistent_field: str | None = Field(default=None, min_length=1, max_length=64)
    """The field to look at when the row's own amounts disagree, on that issue only."""


__all__ = ["LedgerRowIssueFacts", "NamedMovement"]
