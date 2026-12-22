"""Test support: by-id movement reads answered from a catalogue a test already holds."""

from __future__ import annotations

from collections.abc import Iterable

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.transactions.models import TransactionCatalogue


class HeldTransactionCatalogue:
    """Serve by-id reads from a catalogue the caller already decrypted whole."""

    def __init__(self, catalogue: TransactionCatalogue) -> None:
        """Hold ``catalogue``; every by-id read is answered from it."""
        self._catalogue = catalogue

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the held movements among ``transaction_ids``."""
        return TransactionCatalogue.from_transactions(
            (
                transaction
                for transaction_id in transaction_ids
                if (transaction := self._catalogue.get(transaction_id)) is not None
            ),
            authority=operation,
        )
