"""Assembly of a catalogue from transactions a read already validated.

It works with :class:`Transaction`, :class:`TransactionCatalogue`.
"""

from __future__ import annotations

from collections.abc import Iterable
from types import MappingProxyType

from .errors import TransactionValidationError
from .models import Transaction, TransactionCatalogue

__all__ = ["catalogue_from_loaded_transactions"]


def catalogue_from_loaded_transactions(transactions: Iterable[Transaction]) -> TransactionCatalogue:
    """Assemble a catalogue from rows that already crossed the secure boundary.

    The repository read parsed each row through its encrypted envelope and
    checked that its embedded id matches the addressed object key. Running
    ``TransactionCatalogue.from_transactions`` here would repeat every
    transaction model validator for the same immutable objects. Keep the
    catalogue mapping frozen, while relying on those preceding row-level
    validation and identity checks for the member invariants.
    """
    members: dict[str, Transaction] = {}
    for transaction in transactions:
        if transaction.transaction_id in members:
            raise TransactionValidationError(f"duplicate transaction_id: {transaction.transaction_id}")
        members[transaction.transaction_id] = transaction
    return TransactionCatalogue.model_construct(transactions=MappingProxyType(members))
