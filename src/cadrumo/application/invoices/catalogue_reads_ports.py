"""Application-owned read capabilities for invoice and transaction catalogues.

Core types:
:class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`,
:class:`~cadrumo.domain.transactions.models.TransactionCatalogue`.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from typing import Protocol, runtime_checkable

from ...core.errors.hierarchy import CadrumoError
from ...domain.attachments.models import Attachment
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.transactions.date_partition import LedgerDatePartition
from ...domain.transactions.models import TransactionCatalogue


class InvoiceCatalogueReadPersistenceError(CadrumoError):
    """Translated failure while loading a catalogue for link verification."""

    def __init__(self, operation: str) -> None:
        """Carry the application operation without exposing storage details."""
        self.operation = operation
        super().__init__(f"invoice catalogue read operation failed: {operation}")


class InvoiceCatalogueReader(Protocol):
    """Read capability for the application-facing invoice catalogue projection."""

    def load(self) -> InvoiceCatalogue:
        """Return the validated invoice catalogue for the composed bucket."""
        ...


class TransactionCatalogueReader(Protocol):
    """Read capability for the application-facing transaction projection."""

    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        """Return the validated transaction catalogue for the composed bucket."""
        ...

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return only the named transactions; an id the bucket does not hold is omitted, as from :meth:`load`."""
        ...

    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        """Return the bucket's transactions split at the requested date window."""
        ...


class InvoiceDocumentManifestReader(Protocol):
    """Read the profile's attachment manifests, which hold which document belongs to which invoice."""

    def iter_manifests(self) -> Iterator[Attachment]:
        """Iterate every stored attachment manifest of the composed profile."""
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
