"""The plain states a ledger count groups transactions by, and a count of rows by them.

Counting rows by lifecycle or review state does not need a row's contents, so
a store can answer it from these canonical tokens alone. They are
low-information enumerations: no amount, text, counterparty or identifier.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import NamedTuple

from .enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from .facets import transaction_review_status
from .models import Transaction


class TransactionStateKey(NamedTuple):
    """The canonical state tokens one transaction is counted by."""

    lifecycle_state: str
    review_status: str
    business_classification: str
    direction: str


type TransactionStateTally = Mapping[TransactionStateKey, int]
"""How many transactions carry each combination of states."""


def transaction_state_key(transaction: Transaction) -> TransactionStateKey:
    """Return the canonical state tokens ``transaction`` is counted by."""
    return TransactionStateKey(
        lifecycle_state=transaction.lifecycle_state.value,
        review_status=transaction_review_status(transaction),
        business_classification=transaction.business_classification.value,
        direction=transaction.direction.value,
    )


def tally_transaction_states(transactions: Iterable[Transaction]) -> dict[TransactionStateKey, int]:
    """Count decoded ``transactions`` by their state tokens, as a store's plain tally counts them."""
    tally: dict[TransactionStateKey, int] = {}
    for transaction in transactions:
        key = transaction_state_key(transaction)
        tally[key] = tally.get(key, 0) + 1
    return tally


def tallied_count(
    tally: TransactionStateTally,
    *,
    lifecycle_state: TransactionLifecycleState | None = None,
    review_status: str | None = None,
    business_classification: BusinessClassification | None = None,
    direction: TransactionDirection | None = None,
) -> int:
    """Return how many tallied rows match every state given; an omitted state matches any."""
    return sum(
        count
        for key, count in tally.items()
        if (lifecycle_state is None or key.lifecycle_state == lifecycle_state.value)
        and (review_status is None or key.review_status == review_status)
        and (business_classification is None or key.business_classification == business_classification.value)
        and (direction is None or key.direction == direction.value)
    )


__all__ = [
    "TransactionStateKey",
    "TransactionStateTally",
    "tallied_count",
    "tally_transaction_states",
    "transaction_state_key",
]
