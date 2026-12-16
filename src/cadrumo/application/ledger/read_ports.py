"""Exact-profile repositories needed to select ledger rows and their history.

Core types: :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`,
:class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from ..invoices.catalogue_reads_ports import InvoiceCatalogueReader

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from datetime import date

    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.invoices.catalogue import InvoiceCatalogue
    from ...domain.transactions.facets import TransactionFacet
    from ...domain.transactions.models import Transaction, TransactionCatalogue
    from .protocols import BucketEventHistoryCoCommitWriterProtocol, TransactionCatalogueCoCommitWriterProtocol


@runtime_checkable
class DatedMovementPageReader(Protocol):
    """Offer a bounded date-ordered page when the bucket's routing index is complete."""

    def load_date_page(
        self,
        start: date,
        end: date,
        *,
        descending: bool,
        after: tuple[date, str] | None,
        limit: int,
        operation: PinnedAuthorityOperation,
    ) -> tuple[tuple[Transaction, ...], int] | None:
        """Return up to ``limit`` rows after ``after`` and the window's total, or None for the catalogue fallback."""
        ...


@runtime_checkable
class FacetMovementPageReader(Protocol):
    """Offer a bounded date-ordered page of the rows carrying named facets, read from their keyed index."""

    def load_facet_page(
        self,
        start: date,
        end: date,
        *,
        facets: Sequence[tuple[TransactionFacet, str | None]],
        descending: bool,
        after: tuple[date, str] | None,
        limit: int,
        among: frozenset[str] | None = None,
        operation: PinnedAuthorityOperation,
    ) -> tuple[tuple[Transaction, ...], int] | None:
        """Return up to ``limit`` rows after ``after`` and the selection's total, or None for the catalogue.

        ``among`` keeps only the transactions it names; with it ``facets`` may be empty.
        """
        ...


class LinkedInvoiceReader(InvoiceCatalogueReader, Protocol):
    """Read the invoices a page of movements is linked to, by key."""

    def load_by_ids(self, invoice_ids: Iterable[str], /, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        """Return the stored invoices among ``invoice_ids``, reading only those."""
        ...

    def invoice_ids_citing_transactions(self, transaction_ids: Sequence[str]) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``transaction_ids``, the ordered ids of the stored invoices that cite it."""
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
    invoice_repository: LinkedInvoiceReader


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

    def load_fully_validated(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        """Return the catalogue after validating every row in full.

        Core types: :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`.
        """
        ...


class LedgerReadPortsFactory(Protocol):
    """Bind the read repositories to the admitted profile and authority."""

    def __call__(self, *, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerReadPorts:
        """Return repositories for one admitted read."""
        ...
