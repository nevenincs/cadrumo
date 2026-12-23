"""Application-owned read capabilities for invoice and transaction catalogues.

Core types:
:class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`,
:class:`~cadrumo.domain.transactions.models.TransactionCatalogue`.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol, runtime_checkable

from ...core.errors.hierarchy import CadrumoError
from ...domain.attachments.models import Attachment
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.transactions.date_partition import LedgerDatePartition
from ...domain.transactions.dates import TransactionDateKind
from ...domain.transactions.models import Transaction, TransactionCatalogue


class InvoiceCatalogueReadPersistenceError(CadrumoError):
    """Translated failure while loading a catalogue for link verification."""

    def __init__(self, operation: str) -> None:
        """Carry the application operation without exposing storage details."""
        self.operation = operation
        super().__init__(f"invoice catalogue read operation failed: {operation}")


class InvoiceCatalogueReader(Protocol):
    """Read capability for the application-facing invoice catalogue projection."""

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        """Return the validated invoice catalogue for the composed bucket."""
        ...


class TransactionCatalogueReader(Protocol):
    """Read capability for the application-facing transaction projection.

    Every read names the rows it concerns: ids, a date window, a keyed fact
    or one page of a walk. None returns the whole ledger.
    """

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return only the named transactions; an id the bucket does not hold is omitted."""
        ...

    def load_fully_validated_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the named transactions with every admission check re-run on each; an id not held is omitted."""
        ...

    def transaction_ids_in_window(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> tuple[str, ...]:
        """Return, in order, the ids of the rows whose eligible date span overlaps ``[start, end]``, decrypting none."""
        ...

    def load_for_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the transactions whose filing date lies in ``[start, end]`` inclusive."""
        ...

    def load_dated_in_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the transactions any of whose dates lies in ``[start, end]`` inclusive.

        The dates are the filing date, the IVA eligible span, the booked date
        and a stated accrual date. A reader with its own date rule applies it
        to these rows; no row that rule could place in the window is missing.
        """
        ...

    def dated_transaction_ids(
        self,
        kind: TransactionDateKind,
        start: date | None = None,
        end: date | None = None,
        *,
        operation: PinnedAuthorityOperation,
    ) -> Mapping[str, date]:
        """Return the ``kind`` date of each transaction stating one, within ``[start, end]`` when given."""
        ...

    def transaction_ids_citing_invoices(
        self, invoice_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``invoice_ids``, the ids of the transactions that cite it."""
        ...

    def transaction_ids_holding_evidence(
        self, references: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``references``, the ids of the transactions holding it as evidence or attachment."""
        ...

    def transaction_ids_moving_amounts(
        self, amount_keys: Collection[str], *, operation: PinnedAuthorityOperation
    ) -> frozenset[str]:
        """Return the ids of the transactions carrying one of ``amount_keys``, the keys of the amount a row moves."""
        ...

    def transaction_ids_in_split_groups(
        self, split_group_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``split_group_ids``, the ids of the rows a split or merge put in that group."""
        ...

    def filed_day_counts(
        self, start: date | None = None, end: date | None = None, *, operation: PinnedAuthorityOperation
    ) -> Mapping[date, int]:
        """Return how many transactions are filed on each day of ``[start, end]``, reading none of them."""
        ...

    def iter_filed_pages(
        self,
        *,
        page_size: int,
        start: date = date.min,
        end: date = date.max,
        descending: bool = False,
        fully_validated: bool = False,
        operation: PinnedAuthorityOperation,
    ) -> Iterator[tuple[Transaction, ...]]:
        """Yield the transactions filed in ``[start, end]`` in filing-date then id order, ``page_size`` at a time."""
        ...

    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        """Return the bucket's transactions split at the requested date window."""
        ...


class InvoiceDocumentManifestReader(Protocol):
    """Read the profile's attachment manifests, which hold which document belongs to which invoice."""

    def manifests_linked_to(self, invoice_ids: Collection[str]) -> tuple[Attachment, ...]:
        """Return, in attachment-id order, the stored manifests recording any of ``invoice_ids``, read by key."""
        ...


@runtime_checkable
class BucketBoundCatalogueReader(Protocol):
    """A catalogue reader backed by one profile bucket's store."""

    @property
    def bucket_id(self) -> str | None:
        """Return the bucket the reader is bound to, or ``None`` when unbound."""
        ...


@dataclass(frozen=True, slots=True)
class InvoiceCatalogueReadPorts:
    """Required catalogue capabilities for one composed ledger read path."""

    invoice_reader: InvoiceCatalogueReader
    transaction_reader: TransactionCatalogueReader


__all__ = [
    "BucketBoundCatalogueReader",
    "InvoiceCatalogueReadPersistenceError",
    "InvoiceCatalogueReadPorts",
    "InvoiceCatalogueReader",
    "InvoiceDocumentManifestReader",
    "TransactionCatalogueReader",
]
