"""Deterministic inward fakes for invoice creation policy tests."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from datetime import date
from decimal import Decimal

from ....core.secure_object_write import SecureObjectWrite
from ....domain.attachments.models import Attachment
from ....domain.buckets.event import BucketEvent, BucketEventHistoryCatalogue
from ....domain.buckets.event_repository import append_bucket_event
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.currency.models import EurRateLookup
from ....domain.currency.tests.fx_lookup import eur_rate_lookup
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.models import Invoice
from ....domain.transactions.models import TransactionCatalogue
from ..catalogue_creation_ports import CatalogueCreationPorts, CatalogueInvoiceRepositoryPort
from ..catalogue_lifecycle_ports import InvoiceCorrection, InvoiceCorrectionCommitPort, InvoiceCorrectionPlan
from ..catalogue_reads_ports import InvoiceCatalogueReader


class _InMemoryInvoiceRepository:
    """Minimal guarded catalogue mutation seam for application tests."""

    def __init__(self) -> None:
        self._catalogue = InvoiceCatalogue()

    def load(self) -> InvoiceCatalogue:
        return self._catalogue

    def mutate(self, mutation: Callable[[InvoiceCatalogue], InvoiceCatalogue]) -> InvoiceCatalogue:
        self._catalogue = mutation(self._catalogue)
        return self._catalogue

    def invoice_ids_with_prefix(self, prefix: str) -> tuple[str, ...]:
        return tuple(sorted(key for key in self._catalogue.invoices if key.startswith(prefix)))

    def load_by_ids(self, invoice_ids: Iterable[str]) -> InvoiceCatalogue:
        named = set(invoice_ids)
        return InvoiceCatalogue.model_validate(
            {"invoices": {key: value for key, value in self._catalogue.invoices.items() if key in named}}
        )

    def remove(self, opened: Invoice) -> bool:
        if self._catalogue.get(opened.invoice_id) != opened:
            return False
        self._catalogue = InvoiceCatalogue.model_validate(
            {"invoices": {key: value for key, value in self._catalogue.invoices.items() if key != opened.invoice_id}}
        )
        return True


class _InMemoryEventRepository:
    """In-memory append-guard seam; no persistence behavior is asserted here."""

    def __init__(self) -> None:
        self._catalogue = BucketEventHistoryCatalogue()

    def exists(self) -> bool:
        return bool(self._catalogue.events)

    def load(self) -> BucketEventHistoryCatalogue:
        return self._catalogue

    def save(self, catalogue: BucketEventHistoryCatalogue) -> None:
        self._catalogue = catalogue

    def load_revisioned(self) -> tuple[BucketEventHistoryCatalogue, str]:
        raise AssertionError("revisioned event loading is outside this creation fake")

    def to_secure_object_write(
        self,
        catalogue: BucketEventHistoryCatalogue,
        *,
        expected_revision_id: str | None = None,
    ) -> SecureObjectWrite:
        del catalogue, expected_revision_id
        raise AssertionError("secure event writes are outside this creation fake")

    def append_guarded(
        self,
        appender: Callable[[BucketEventHistoryCatalogue], BucketEventHistoryCatalogue],
        *,
        attempts: int = 4,
    ) -> BucketEventHistoryCatalogue:
        del attempts
        self._catalogue = appender(self._catalogue)
        return self._catalogue


class _InMemoryAuditCommit:
    """Inward all-or-nothing invoice and audit seam for application tests."""

    def __init__(self, invoices: _InMemoryInvoiceRepository, events: _InMemoryEventRepository) -> None:
        self._invoices = invoices
        self._events = events

    def add_with_event(self, invoice: Invoice, event: BucketEvent) -> bool:
        stored = self._invoices.load()
        if invoice.invoice_id in stored:
            return False
        updated_events = append_bucket_event(self._events.load(), event)
        self._invoices._catalogue = InvoiceCatalogue.model_validate(
            {"invoices": {**stored.invoices, invoice.invoice_id: invoice}}
        )
        self._events._catalogue = updated_events
        return True

    def mutate_with_event(
        self,
        mutation: Callable[[InvoiceCatalogue], InvoiceCatalogue],
        event: BucketEvent,
        *,
        attempts: int = 4,
    ) -> InvoiceCatalogue:
        del attempts
        updated_invoices = mutation(self._invoices.load())
        updated_events = append_bucket_event(self._events.load(), event)
        self._invoices._catalogue = updated_invoices
        self._events._catalogue = updated_events
        return updated_invoices


class _InMemoryRateProvider:
    """No-rate provider for EUR-only invoice policy cases."""

    @property
    def rate_source_id(self) -> str:
        return "test_reference"

    def lookup_eur_rate(self, currency: str, rate_date: date) -> EurRateLookup:
        return eur_rate_lookup(self._rate(currency, rate_date), rate_date=rate_date, source=self.rate_source_id)

    def _rate(self, currency: str, rate_date: date) -> Decimal | None:
        del currency, rate_date
        return None


class _InMemoryDocumentManifests:
    """A profile whose attachment custody holds no document."""

    def manifests_linked_to(self, invoice_ids: Collection[str]) -> tuple[Attachment, ...]:
        del invoice_ids
        return ()


def in_memory_catalogue_creation_ports() -> CatalogueCreationPorts:
    """Compose fresh inward fakes for one application test scenario."""
    invoices = _InMemoryInvoiceRepository()
    events = _InMemoryEventRepository()
    return CatalogueCreationPorts(
        invoice_repository=invoices,
        event_repository=events,
        audit_commit=_InMemoryAuditCommit(invoices, events),
        rate_provider=_InMemoryRateProvider(),
        documents=_InMemoryDocumentManifests(),
    )


class _BoundInvoiceReader:
    """Read the in-memory catalogue through the reader port, as the composed lifecycle reads it."""

    def __init__(self, repository: CatalogueInvoiceRepositoryPort) -> None:
        self._repository = repository

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        return self._repository.load()


def in_memory_invoice_reader(ports: CatalogueCreationPorts) -> InvoiceCatalogueReader:
    """Read back the invoices held by ``ports`` through the catalogue reader port."""
    return _BoundInvoiceReader(ports.invoice_repository)


def in_memory_invoice_correction_commit(ports: CatalogueCreationPorts) -> InvoiceCorrectionCommitPort:
    """Run the correction policy for an in-memory catalogue with no movements or documents."""

    def commit(plan: InvoiceCorrectionPlan) -> InvoiceCorrection:
        correction = plan(
            ports.invoice_repository.load(), lambda _invoice_ids, _transaction_ids: TransactionCatalogue(), ()
        )
        (event,) = correction.events
        ports.audit_commit.mutate_with_event(lambda _: correction.catalogue, event)
        return correction

    return commit


__all__ = ["in_memory_catalogue_creation_ports", "in_memory_invoice_correction_commit", "in_memory_invoice_reader"]
