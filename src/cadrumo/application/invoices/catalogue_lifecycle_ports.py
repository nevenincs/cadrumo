"""Application-owned capabilities for the invoice catalogue lifecycle.

This module uses :class:`CalculationRevision`, the saved calculation revision.
A correction plan reads the :class:`InvoiceCatalogue` and, by key, the
movements of the :class:`TransactionCatalogue` it links to.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Protocol

from ...domain.attachments.models import Attachment
from ...domain.buckets.event import BucketEvent
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.models import Invoice
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.work_unit import WorkUnit
from ...domain.transactions.models import Transaction, TransactionCatalogue
from .catalogue_creation_ports import (
    CatalogueInvoiceAuditCommitPort,
    CatalogueInvoiceEventRepositoryPort,
    CatalogueInvoiceRepositoryPort,
)
from .catalogue_read_projection import CatalogueInvoiceSnapshot
from .catalogue_reads_ports import InvoiceCatalogueReadPorts, InvoiceDocumentManifestReader


class SealedRevisionReaderPort(Protocol):
    """Read the sealed revisions of one bucket with the work unit each belongs to."""

    def sealed_revisions(self) -> tuple[tuple[CalculationRevision, WorkUnit], ...]:
        """Return every sealed revision whose work unit is in this bucket."""
        ...


@dataclass(frozen=True, slots=True)
class InvoiceCorrection:
    """Canonical invoice, affected movements, audit entries and prebuilt commit receipt."""

    catalogue: InvoiceCatalogue
    invoice: Invoice
    previous_invoice_id: str
    movements: tuple[Transaction, ...]
    events: tuple[BucketEvent, ...]
    snapshot: CatalogueInvoiceSnapshot


class InvoiceCorrectionMovementReader(Protocol):
    """Read, by key, the movements an invoice correction judges."""

    def __call__(self, invoice_ids: Sequence[str], transaction_ids: Collection[str], /) -> TransactionCatalogue:
        """Return the stored movements citing one of ``invoice_ids``, holding one as evidence, or named.

        A movement cites an invoice through its ``invoice_id``; it holds one
        as evidence through its purchase evidence or an attachment.
        ``transaction_ids`` names further movements to read; an id not stored
        is left out.
        """
        ...


type InvoiceCorrectionPlan = Callable[
    [InvoiceCatalogue, InvoiceCorrectionMovementReader, tuple[Attachment, ...]], InvoiceCorrection
]


class InvoiceCorrectionCommitPort(Protocol):
    """Apply a correction under catalogue, evidence and finalized-source guards."""

    def __call__(self, plan: InvoiceCorrectionPlan, /) -> InvoiceCorrection:
        """Replan on a competing write and return only the committed correction."""
        ...


@dataclass(frozen=True, slots=True)
class CatalogueLifecyclePorts:
    """Required read, mutation, and audit capabilities for one bucket."""

    read_ports: InvoiceCatalogueReadPorts
    invoice_repository: CatalogueInvoiceRepositoryPort
    event_repository: CatalogueInvoiceEventRepositoryPort
    audit_commit: CatalogueInvoiceAuditCommitPort
    sealed_revisions: SealedRevisionReaderPort
    #: The profile's document manifests, so a changed or removed invoice is served with its documents.
    documents: InvoiceDocumentManifestReader
    correction_commit: InvoiceCorrectionCommitPort | None = None


class CatalogueLifecyclePortsFactory(Protocol):
    """Construct the complete invoice lifecycle bundle for one bucket."""

    def __call__(
        self,
        *,
        bucket_id: str,
        operation: PinnedAuthorityOperation,
        mutation_writer: Callable[[Callable[[], None]], None] | None = None,
    ) -> CatalogueLifecyclePorts:
        """Return all lifecycle capabilities bound to ``bucket_id``.

        ``mutation_writer``, when given, admits every commit those capabilities
        make, so an operation can journal a possible effect only once a write
        is about to begin.
        """
        ...


__all__ = ["CatalogueLifecyclePorts", "CatalogueLifecyclePortsFactory", "SealedRevisionReaderPort"]
