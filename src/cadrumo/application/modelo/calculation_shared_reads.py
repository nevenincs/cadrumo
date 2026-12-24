"""The reads one calculation invocation shares between its checks and its calculation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from ..invoices.catalogue_reads_ports import BucketBoundCatalogueReader
from .invoice_catalogue_cache import MemoizedInvoiceCatalogueReader
from .transaction_catalogue_cache import MemoizedTransactionCatalogueRepository

if TYPE_CHECKING:
    from .calculation_action_ports import CalculationActionPorts


class CalculationSharedReads:
    """The period's movements and the invoices one invocation has read, kept while the store stays as read.

    The refusal check that runs before anything is written and the calculation
    that follows read the same period. They share what was read only while the
    store's content epoch is the one it was read under: every phase asks
    :meth:`admit` first, and a store that moved since the earlier phase empties
    the reads, so the phase reads afresh exactly as it would have alone. The
    object belongs to one invocation's ports and is never kept beyond them.
    """

    __slots__ = ("_invoices", "_read_under", "_store_epoch", "transactions")

    def __init__(
        self,
        transactions: MemoizedTransactionCatalogueRepository,
        *,
        invoices: MemoizedInvoiceCatalogueReader | None,
        store_epoch: Callable[[], str],
    ) -> None:
        """Hold the invocation's readers with nothing read yet."""
        self.transactions = transactions
        self._invoices = invoices
        self._store_epoch = store_epoch
        self._read_under: str | None = None

    def admit(self) -> None:
        """Keep the reads for the phase about to run only if the store has not moved since they were made."""
        epoch = self._store_epoch()
        if epoch == self._read_under:
            return
        self.transactions.forget()
        if self._invoices is not None:
            self._invoices.forget()
        self._read_under = epoch


def with_shared_calculation_reads(ports: CalculationActionPorts) -> CalculationActionPorts:
    """Return ``ports`` for one invocation whose checks and calculation share their period reads.

    Ports that cannot read their store's epoch are returned as they are: each
    phase then reads for itself.
    """
    held = ports.ledger_preflight
    if held is None or ports.shared_reads is not None:
        return ports
    reads = ports.invoice_catalogue_read_ports
    reader = reads.invoice_reader
    invoices: MemoizedInvoiceCatalogueReader | None = None
    if isinstance(reader, MemoizedInvoiceCatalogueReader):
        invoices = reader
    elif isinstance(reader, BucketBoundCatalogueReader):
        invoices = MemoizedInvoiceCatalogueReader(reader, bucket_id=reader.bucket_id)
        reads = replace(reads, invoice_reader=invoices)
    return replace(
        ports,
        invoice_catalogue_read_ports=reads,
        shared_reads=CalculationSharedReads(
            MemoizedTransactionCatalogueRepository(ports.transaction_repository),
            invoices=invoices,
            store_epoch=held.store_epoch,
        ),
    )


__all__ = ["CalculationSharedReads", "with_shared_calculation_reads"]
