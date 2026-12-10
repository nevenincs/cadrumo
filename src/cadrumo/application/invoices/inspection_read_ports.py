"""Narrow explicit-profile invoice inspection capabilities."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.invoices.catalogue import StoredInvoiceCatalogue
from .catalogue_reads_ports import InvoiceCatalogueReader, InvoiceDocumentManifestReader


class BoundInvoiceCatalogueReader(InvoiceCatalogueReader, Protocol):
    """A canonical catalogue reader whose storage profile is explicit."""

    @property
    def bucket_id(self) -> str | None:
        """Return the storage profile to validate before opening private records."""
        ...

    def load_authenticated(self) -> StoredInvoiceCatalogue:
        """Return the authenticated stored invoices, each validated only when read."""
        ...

    def load_authenticated_by_ids(self, invoice_ids: Iterable[str]) -> StoredInvoiceCatalogue:
        """Return the authenticated stored invoices among ``invoice_ids``, reading only those."""
        ...

    def invoice_page(self, *, limit: int, after: tuple[date, str] | None = None) -> tuple[tuple[date, str], ...]:
        """Return up to ``limit`` ``(issue date, invoice id)`` pairs, newest first, after ``after``."""
        ...

    def invoice_ids_with_prefix(self, prefix: str) -> tuple[str, ...]:
        """Return, in order, the stored invoice ids starting with ``prefix``."""
        ...


@dataclass(frozen=True, slots=True)
class InvoiceInspectionReadPorts:
    """The invoice reads bound to one worker profile: its catalogue and the documents kept for it."""

    bucket_id: str
    invoices: BoundInvoiceCatalogueReader
    documents: InvoiceDocumentManifestReader


class InvoiceInspectionReadPortsFactory(Protocol):
    """Compose only invoice reads under the retained operation authority."""

    def __call__(self, *, bucket_id: str, operation: PinnedAuthorityOperation) -> InvoiceInspectionReadPorts:
        """Bind the explicit profile without ambient fallback."""
        ...
