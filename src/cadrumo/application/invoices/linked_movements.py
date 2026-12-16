"""The ledger movements linked to a set of invoices, read by key.

A link is one fact stored on both records; a record written before the two
were kept together can hold it on the movement alone. The movements read are
therefore the ones each invoice names and the ones that cite it, and no other
row of the ledger.

It works with :class:`Invoice`, :class:`TransactionCatalogue`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Protocol

from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.invoices.models import Invoice
from ...domain.transactions.models import TransactionCatalogue

__all__ = ["LinkedMovementsReader", "read_movements_linked_to"]


class LinkedMovementsReader(Protocol):
    """The two keyed ledger reads that find the movements of an invoice."""

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the named movements."""
        ...

    def transaction_ids_citing_invoices(
        self, invoice_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return the movements citing each invoice."""
        ...


def read_movements_linked_to(
    reader: LinkedMovementsReader, invoices: Iterable[Invoice], *, operation: PinnedAuthorityOperation
) -> TransactionCatalogue:
    """Read the movements ``invoices`` name and the movements that cite one of them."""
    held = tuple(invoices)
    linked = {transaction_id for invoice in held for transaction_id in invoice.linked_transaction_ids}
    if held:
        citing = reader.transaction_ids_citing_invoices(
            sorted({invoice.invoice_id for invoice in held}), operation=operation
        )
        linked.update(transaction_id for transaction_ids in citing.values() for transaction_id in transaction_ids)
    return reader.load_by_ids(sorted(linked), operation=operation)
