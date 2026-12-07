"""Exact-profile repositories needed to select ledger rows and their history."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from datetime import date

    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.transactions.models import Transaction, TransactionCatalogue
    from ..invoices.catalogue_reads_ports import InvoiceCatalogueReader
    from .protocols import BucketEventHistoryCoCommitWriterProtocol, TransactionCatalogueCoCommitWriterProtocol


@runtime_checkable
class DatedMovementPageReader(Protocol):
    """Offer a bounded date-ordered page when the bucket's routing index is complete."""

    def load_date_page(
        self, start: date, end: date, *, descending: bool, offset: int, limit: int
    ) -> tuple[tuple[Transaction, ...], int] | None:
        """Return the requested rows and total, or None when routing needs the catalogue fallback."""
        ...


@dataclass(frozen=True)
class LedgerReadPorts:
    """Read composition without calculation or evidence hydration.

    The invoice catalogue is read only to say which listed movements pay an
    invoice that states a retención, and which kind of invoice a movement is
    linked to.
    """

    operation: PinnedAuthorityOperation
    transaction_repository: TransactionCatalogueCoCommitWriterProtocol
    bucket_event_repository: BucketEventHistoryCoCommitWriterProtocol
    invoice_repository: InvoiceCatalogueReader


class FullyValidatedTransactionCatalogueReader(Protocol):
    """Read one profile's whole transaction catalogue with every admission check re-run.

    An ordinary catalogue read trusts the secure store's binding for each row's
    id; this read re-derives it too, so a stored row that no longer satisfies
    admission is refused rather than read.
    """

    @property
    def bucket_id(self) -> str:
        """Return the profile bucket the reader is bound to."""
        ...

    def load_fully_validated(self) -> TransactionCatalogue:
        """Return the catalogue after validating every row in full.

        Core types: :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`.
        """
        ...


class LedgerReadPortsFactory(Protocol):
    """Bind the read repositories to the admitted profile and authority."""

    def __call__(self, *, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerReadPorts:
        """Return repositories for one admitted read."""
        ...
