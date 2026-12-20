"""Outward adapters for the catalogue-invoice creation capability.

The application bundle exposes only domain catalogue values and application
errors.  These wrappers bind the existing encrypted repositories and ECB
provider to that contract, translating storage/upstream failures before they
reach an application caller;
:class:`CalculationRevision`, the saved calculation revision. The wrappers
read through a :class:`SecureObjectRepository` and the
:class:`TransactionCatalogueRepository`, from which the movements an invoice
names are read by key as a :class:`TransactionCatalogue`.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Protocol, override

from ....application.invoices.catalogue_creation_ports import (
    CatalogueCreationPorts,
    CatalogueInvoiceAuditCommitPort,
    CatalogueInvoiceEventRepositoryPort,
    CatalogueInvoicePersistenceError,
    CatalogueInvoiceRateError,
    CatalogueInvoiceRateProviderPort,
    CatalogueInvoiceRepositoryPort,
)
from ....application.invoices.catalogue_intake_operation_ports import InvoiceIntakeCommitConflictError
from ....application.invoices.catalogue_lifecycle_ports import (
    CatalogueLifecyclePorts,
    InvoiceCorrection,
    InvoiceCorrectionPlan,
)
from ....application.invoices.catalogue_selection import InvoiceLookupRefusalReason, InvoiceLookupRefusedError
from ....application.ledger.confirmation_record_repository import ConfirmationRecordRepositoryProtocol
from ....application.ledger.persistence_ports import LedgerPersistenceConflictError
from ....core.identity.digest import ContentDigest
from ....core.secure_object_write import SecureObjectRevisionAssertion, SecureObjectWrite
from ....domain.attachments.models import Attachment
from ....domain.buckets.errors import BucketEventValidationError
from ....domain.buckets.event import BucketEvent, BucketEventHistoryCatalogue
from ....domain.buckets.event_repository import (
    BucketEventHistoryPersistenceError,
    append_bucket_event,
    bucket_event_history_write,
)
from ....domain.buckets.protocols import BucketEventAppendRepositoryProtocol
from ....domain.calculations.registry.tax_id_format import SubjectTaxId
from ....domain.currency.errors import ExchangeRateProviderError
from ....domain.currency.models import EurRateLookup
from ....domain.currency.service import ExchangeRateProvider
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.errors import InvoicePersistenceError, InvoiceValidationError
from ....domain.invoices.models import Invoice
from ....domain.modelos.calculation_revision import SEALED_REVISION_STATES, CalculationRevision
from ....domain.modelos.work_unit import WorkUnit
from ....domain.transactions.models import TransactionCatalogue
from ..storage.attachment import AttachmentStore
from ..storage.errors import SecureObjectRevisionConflictError, StorageError
from ..storage.secure_object_namespaces import OPERATION_SECURE_REFERENCE_NAMESPACE
from ..storage.sql.secure_objects import SecureObjectRepository
from .buckets import BucketEventHistoryRepository
from .catalogue_reads import build_invoice_catalogue_read_ports
from .confirmation_records import ConfirmationRecordRepository
from .invoices import InvoiceCatalogueRepository
from .modelos_calculation import CalculationRevisionCatalogueRepository

if TYPE_CHECKING:
    from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from .modelos_work_units import WorkUnitCatalogueRepository
from .percepciones_observations import PercepcionObservationRepositoryAdapter
from .retencion_observations import RetencionObservationRepositoryAdapter
from .transactions import TransactionCatalogueRepository

_COMMIT_RETRY_ATTEMPTS = 4
"""How often a revision-guarded invoice commit is tried before its conflict is reported."""


_ADD_ATTEMPTS = 4


class _InvoiceAuditRepository(Protocol):
    """Concrete co-commit operations the audit adapter needs from invoices."""

    def load_revisioned(self, *, operation: PinnedAuthorityOperation) -> tuple[InvoiceCatalogue, str]:
        """Return the invoice catalogue and its observed revision."""
        ...

    def load_by_ids(self, invoice_ids: Iterable[str], *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        """Return the stored invoices among ``invoice_ids``, reading only those."""
        ...

    def insert_with_secure_object_writes(
        self,
        invoices: Sequence[Invoice],
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Commit new invoices, each written only while absent, with related secure objects."""
        ...

    def save_with_secure_object_writes(
        self,
        catalogue: InvoiceCatalogue,
        *,
        expected_revision_id: str,
        extra_writes: tuple[SecureObjectWrite, ...],
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Commit the guarded invoice write with related secure objects.

        Core types:
        :class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`.
        """
        ...


class _EventAuditRepository(Protocol):
    """Concrete event-history operations the audit adapter needs."""

    def load_revisioned(self) -> tuple[BucketEventHistoryCatalogue, str]:
        """Return the audit singleton and its observed revision."""
        ...

    def to_secure_object_write(
        self,
        catalogue: BucketEventHistoryCatalogue,
        *,
        expected_revision_id: str | None = None,
    ) -> SecureObjectWrite:
        """Prepare a guarded event-history write without committing it."""
        ...


class CatalogueCreationInvoiceRepositoryAdapter(CatalogueInvoiceRepositoryPort):
    """Translate the encrypted invoice repository to the creation port."""

    def __init__(self, *, repository: InvoiceCatalogueRepository, operation: PinnedAuthorityOperation) -> None:
        """Bind the encrypted invoice catalogue repository and the operation it validates under."""
        self._repository = repository
        self._operation = operation

    @override
    def load(self) -> InvoiceCatalogue:
        """Load one catalogue, hiding storage-specific failure types."""
        try:
            return self._repository.load(operation=self._operation)
        except (InvoicePersistenceError, StorageError, OSError) as exc:
            raise CatalogueInvoicePersistenceError("invoice_catalogue_load") from exc

    @override
    def mutate(self, mutation: Callable[[InvoiceCatalogue], InvoiceCatalogue]) -> InvoiceCatalogue:
        """Apply one guarded mutation, preserving domain validation refusals.

        Core types:
        :class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`.
        """
        try:
            return self._repository.mutate(mutation, operation=self._operation)
        except InvoiceValidationError:
            raise
        except (InvoicePersistenceError, StorageError, OSError) as exc:
            raise CatalogueInvoicePersistenceError("invoice_catalogue_mutate") from exc

    @override
    def invoice_ids_with_prefix(self, prefix: str) -> tuple[str, ...]:
        """Return the stored ids starting with ``prefix``, by index."""
        try:
            return self._repository.invoice_ids_with_prefix(prefix)
        except (InvoicePersistenceError, StorageError, OSError) as exc:
            raise CatalogueInvoicePersistenceError("invoice_catalogue_load") from exc

    @override
    def load_by_ids(self, invoice_ids: Iterable[str]) -> InvoiceCatalogue:
        """Load the named invoices only, hiding storage-specific failure types."""
        try:
            return self._repository.load_by_ids(invoice_ids, operation=self._operation)
        except (InvoicePersistenceError, StorageError, OSError) as exc:
            raise CatalogueInvoicePersistenceError("invoice_catalogue_load") from exc

    @override
    def remove(self, opened: Invoice) -> bool:
        """Remove the invoice's own row, guarded on the row as it was opened."""
        try:
            self._repository.remove_with_secure_object_writes(opened, (), operation=self._operation)
        except SecureObjectRevisionConflictError:
            return False
        except (InvoicePersistenceError, StorageError, OSError) as exc:
            raise CatalogueInvoicePersistenceError("invoice_catalogue_mutate") from exc
        return True


class CatalogueCreationEventRepositoryAdapter(CatalogueInvoiceEventRepositoryPort):
    """Translate the encrypted bucket-event repository to the creation port."""

    def __init__(self, *, repository: BucketEventHistoryRepository) -> None:
        """Bind the encrypted bucket-event history repository."""
        self._repository = repository

    @override
    def exists(self) -> bool:
        """Report event-history presence through the application contract."""
        try:
            return self._repository.exists()
        except (BucketEventHistoryPersistenceError, StorageError, OSError) as exc:
            raise CatalogueInvoicePersistenceError("bucket_event_history_exists") from exc

    @override
    def load(self) -> BucketEventHistoryCatalogue:
        """Load event history, hiding storage-specific failure types."""
        try:
            return self._repository.load()
        except (BucketEventHistoryPersistenceError, StorageError, OSError) as exc:
            raise CatalogueInvoicePersistenceError("bucket_event_history_load") from exc

    def load_revisioned(self) -> tuple[BucketEventHistoryCatalogue, str]:
        """Load event history and its compare-and-swap revision."""
        try:
            return self._repository.load_revisioned()
        except (BucketEventHistoryPersistenceError, StorageError, OSError) as exc:
            raise CatalogueInvoicePersistenceError("bucket_event_history_load") from exc

    @override
    def save(self, catalogue: BucketEventHistoryCatalogue) -> None:
        """Persist event history through the existing encrypted repository."""
        try:
            self._repository.save(catalogue)
        except (BucketEventHistoryPersistenceError, StorageError, OSError) as exc:
            raise CatalogueInvoicePersistenceError("bucket_event_history_save") from exc

    @override
    def to_secure_object_write(
        self,
        catalogue: BucketEventHistoryCatalogue,
        *,
        expected_revision_id: str | None = None,
    ) -> SecureObjectWrite:
        """Prepare the inherited co-commit write capability."""
        try:
            return self._repository.to_secure_object_write(
                catalogue,
                expected_revision_id=expected_revision_id,
            )
        except (BucketEventHistoryPersistenceError, StorageError, OSError) as exc:
            raise CatalogueInvoicePersistenceError("bucket_event_history_prepare_write") from exc

    @override
    def append_guarded(
        self,
        appender: Callable[[BucketEventHistoryCatalogue], BucketEventHistoryCatalogue],
        *,
        attempts: int = 4,
    ) -> BucketEventHistoryCatalogue:
        """Append one event through the repository revision guard."""
        try:
            return self._repository.append_guarded(appender, attempts=attempts)
        except BucketEventValidationError:
            raise
        except BucketEventHistoryPersistenceError as exc:
            raise CatalogueInvoicePersistenceError("bucket_event_history_append") from exc
        except (StorageError, OSError) as exc:
            raise CatalogueInvoicePersistenceError("bucket_event_history_append") from exc


class CatalogueCreationAuditCommitAdapter(CatalogueInvoiceAuditCommitPort):
    """Co-commit one invoice mutation and one bucket event under both guards."""

    def __init__(
        self,
        *,
        invoice_repository: _InvoiceAuditRepository,
        event_repository: _EventAuditRepository,
        operation: PinnedAuthorityOperation,
        commit: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        """Bind the two secure singleton catalogues that share each batch, and the operation they validate under."""
        self._invoice_repository = invoice_repository
        self._event_repository = event_repository
        self._operation = operation
        self._commit = commit

    @override
    def add_with_event(self, invoice: Invoice, event: BucketEvent) -> bool:
        """Write one new invoice row and its audit entry in one batch, reading only that row."""
        stored = (invoice.invoice_id,)
        try:
            # The event history is shared: a concurrent append refuses the batch,
            # which is then composed again from a fresh history read.
            for _ in range(_ADD_ATTEMPTS):
                if invoice.invoice_id in self._invoice_repository.load_by_ids(stored, operation=self._operation):
                    return False
                event_write = self._event_write(event)
                try:
                    self._insert(invoice, event_write)
                except SecureObjectRevisionConflictError:
                    continue
                except InvoiceIntakeCommitConflictError as exc:
                    if not isinstance(exc.__cause__, SecureObjectRevisionConflictError):
                        raise
                    continue
                return True
        except InvoiceValidationError:
            raise
        except (InvoicePersistenceError, BucketEventHistoryPersistenceError, StorageError, OSError) as exc:
            raise CatalogueInvoicePersistenceError("invoice_catalogue_and_event_commit") from exc
        raise CatalogueInvoicePersistenceError("invoice_catalogue_and_event_commit_conflict")

    def _event_write(self, event: BucketEvent) -> SecureObjectWrite:
        """Compose the uncommitted write recording ``event``."""
        repository = self._event_repository
        if isinstance(repository, BucketEventAppendRepositoryProtocol):
            # An append stored as an object of its own is composed without reading the history.
            return repository.append_write((event,))
        events, revision_id = repository.load_revisioned()
        return repository.to_secure_object_write(append_bucket_event(events, event), expected_revision_id=revision_id)

    def _insert(self, invoice: Invoice, event_write: SecureObjectWrite) -> None:
        """Commit the row, written only while absent, with its event write."""
        if self._commit is None:
            self._invoice_repository.insert_with_secure_object_writes(
                (invoice,), (event_write,), operation=self._operation
            )
            return

        def save() -> None:
            try:
                self._invoice_repository.insert_with_secure_object_writes(
                    (invoice,), (event_write,), operation=self._operation
                )
            except SecureObjectRevisionConflictError as exc:
                raise InvoiceIntakeCommitConflictError("prepared invoice batch lost its CAS revision") from exc

        self._commit(save)

    @override
    def mutate_with_event(
        self,
        mutation: Callable[[InvoiceCatalogue], InvoiceCatalogue],
        event: BucketEvent,
        *,
        attempts: int = 4,
    ) -> InvoiceCatalogue:
        """Retry guarded composition without exposing a partial write.

        Core types:
        :class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`.
        """
        last_conflict: SecureObjectRevisionConflictError | None = None
        for _attempt in range(attempts):
            try:
                current, invoice_revision_id = self._invoice_repository.load_revisioned(operation=self._operation)
                updated = mutation(current)
                event_write = self._event_write(event)

                self._commit_prepared_invoice_batch(updated, invoice_revision_id, event_write)
            except SecureObjectRevisionConflictError as exc:
                last_conflict = exc
                continue
            except InvoiceIntakeCommitConflictError as exc:
                if not isinstance(exc.__cause__, SecureObjectRevisionConflictError):
                    raise
                last_conflict = exc.__cause__
                continue
            except InvoiceValidationError:
                raise
            except (InvoicePersistenceError, BucketEventHistoryPersistenceError, StorageError, OSError) as exc:
                raise CatalogueInvoicePersistenceError("invoice_catalogue_and_event_commit") from exc
            return updated
        if last_conflict is not None:
            raise CatalogueInvoicePersistenceError("invoice_catalogue_and_event_commit_conflict") from last_conflict
        raise AssertionError("invoice audit co-commit exhausted without a conflict")

    def _commit_prepared_invoice_batch(
        self, updated: InvoiceCatalogue, invoice_revision_id: str, event_write: SecureObjectWrite
    ) -> None:
        """Submit one prepared co-write through the optional intake commit fence."""

        def save(
            prepared: InvoiceCatalogue = updated,
            prepared_revision_id: str = invoice_revision_id,
            prepared_event: SecureObjectWrite = event_write,
        ) -> None:
            try:
                self._invoice_repository.save_with_secure_object_writes(
                    prepared,
                    expected_revision_id=prepared_revision_id,
                    extra_writes=(prepared_event,),
                    operation=self._operation,
                )
            except SecureObjectRevisionConflictError as exc:
                if self._commit is None:
                    raise
                raise InvoiceIntakeCommitConflictError("prepared invoice batch lost its CAS revision") from exc

        if self._commit is None:
            save()
        else:
            self._commit(save)


class CatalogueCreationRateProviderAdapter(CatalogueInvoiceRateProviderPort):
    """Translate the host's exchange-rate provider to the application rate capability."""

    def __init__(self, *, provider: ExchangeRateProvider) -> None:
        """Bind the host-composed exchange-rate provider."""
        self._provider = provider

    @property
    @override
    def rate_source_id(self) -> str:
        """Return the provider's stable authority identifier."""
        return self._provider.rate_source_id

    @override
    def lookup_eur_rate(self, currency: str, rate_date: date) -> EurRateLookup:
        """Look up a rate while hiding outbound-provider failure types."""
        try:
            return self._provider.lookup_eur_rate(currency, rate_date)
        except (ExchangeRateProviderError, OSError) as exc:
            raise CatalogueInvoiceRateError("exchange_rate_lookup") from exc


@dataclass(frozen=True, slots=True)
class CatalogueCorrectionCommitAdapter:
    """Co-commit an invoice correction with its source and audit records."""

    objects: SecureObjectRepository
    invoices: InvoiceCatalogueRepository
    transactions: TransactionCatalogueRepository
    events: BucketEventHistoryRepository
    documents: AttachmentStore
    confirmations: ConfirmationRecordRepositoryProtocol
    operation: PinnedAuthorityOperation

    def __call__(self, plan: InvoiceCorrectionPlan, /) -> InvoiceCorrection:
        """Retry a rejected batch against fresh sources and the same operator baseline."""
        for attempt in range(_COMMIT_RETRY_ATTEMPTS):
            try:
                return self._commit(plan)
            except LedgerPersistenceConflictError as exc:
                if attempt == _COMMIT_RETRY_ATTEMPTS - 1:
                    raise CatalogueInvoicePersistenceError("invoice_catalogue_and_event_commit_conflict") from exc
            except (InvoicePersistenceError, BucketEventHistoryPersistenceError, StorageError, OSError) as exc:
                raise CatalogueInvoicePersistenceError("invoice_catalogue_and_event_commit") from exc
        raise AssertionError("invoice correction exhausted without a conflict")

    def _commit(self, plan: InvoiceCorrectionPlan) -> InvoiceCorrection:
        # Operation operands do not participate in the financial or source reads.
        excluding = frozenset({OPERATION_SECURE_REFERENCE_NAMESPACE.namespace})
        epoch = self.objects.content_epoch(excluding=excluding)
        catalogue, revision = self.invoices.load_revisioned(operation=self.operation)
        # The movements are read by key after this revision is taken, and the
        # batch asserts it, so no movement can change between the plan and the
        # commit without refusing it.
        transaction_revision = self.transactions.load_revision()
        manifests = tuple(self.documents.iter_manifests())
        correction = plan(catalogue, self._read_movements, manifests)
        invoice_rows = self.invoices.row_batch(
            correction.catalogue, expected_revision_id=revision, operation=self.operation
        )
        writes = (
            *invoice_rows.writes,
            *self._source_writes(correction, manifests),
            bucket_event_history_write(self.events, correction.events),
        )
        self.objects.apply_batch(
            writes,
            invoice_rows.deletions,
            assertions=(
                *invoice_rows.assertions,
                *self.transactions.revision_assertions(expected_revision_id=transaction_revision),
            ),
            expected_content_epoch=epoch,
            content_epoch_excluding=excluding,
            update_routing=invoice_rows.update_routing,
        )
        return correction

    def _read_movements(self, invoice_ids: Sequence[str], transaction_ids: Collection[str], /) -> TransactionCatalogue:
        citing = self.transactions.transaction_ids_citing_invoices(invoice_ids, operation=self.operation)
        holding = self.transactions.transaction_ids_holding_evidence(invoice_ids, operation=self.operation)
        named = {
            *transaction_ids,
            *(transaction_id for ids in citing.values() for transaction_id in ids),
            *(transaction_id for ids in holding.values() for transaction_id in ids),
        }
        return self.transactions.load_by_ids(named, operation=self.operation)

    def _source_writes(
        self, correction: InvoiceCorrection, manifests: tuple[Attachment, ...]
    ) -> tuple[SecureObjectWrite, ...]:
        old_id = correction.previous_invoice_id
        new_id = correction.invoice.invoice_id
        if old_id == new_id:
            return ()
        if any(
            record.observation.source_object_id == old_id
            for record in RetencionObservationRepositoryAdapter(objects=self.objects).iter_records()
        ) or any(
            record.observation.source_id == old_id
            for record in PercepcionObservationRepositoryAdapter(objects=self.objects).iter_records()
        ):
            raise InvoiceValidationError(
                "a withholding observation references the invoice identity",
                context={"invoice_id": old_id, "cause": "withholding_observation_reference"},
            )
        document_ids = {manifest.attachment_id for manifest in manifests if old_id in manifest.linked_invoice_ids}
        if any(
            (record.evidence_sha256 or record.evidence_reference) not in document_ids
            for record in self.confirmations.for_invoice(old_id)
        ):
            raise InvoiceValidationError(
                "invoice confirmation evidence has no preserved document anchor",
                context={"invoice_id": old_id, "cause": "confirmation_evidence_reference"},
            )
        return (
            *(
                self.transactions.prepare_invoice_correction(
                    movement,
                    corrected_invoice_id=new_id,
                    occurred_at=correction.events[0].occurred_at,
                    operation=self.operation,
                )
                for movement in correction.movements
            ),
            *(
                write
                for write, already in (
                    self.documents.prepare_invoice_association(document_id, new_id, retaining_invoice_id=old_id)
                    for document_id in sorted(document_ids)
                )
                if not already
            ),
        )


@dataclass(frozen=True, slots=True)
class CatalogueDocumentAssociationAdapter:
    """Append a digest's invoice anchor while both the parent and manifest are current."""

    objects: SecureObjectRepository
    invoices: InvoiceCatalogueRepository
    documents: AttachmentStore
    operation: PinnedAuthorityOperation

    def __call__(self, attachment_id: ContentDigest, invoice_id: str, /) -> bool:
        """Return whether the exact association already existed when committed."""
        for attempt in range(_COMMIT_RETRY_ATTEMPTS):
            catalogue, revision = self.invoices.load_revisioned(operation=self.operation)
            invoice = catalogue.get(invoice_id)
            if invoice is None or invoice.bucket_id not in (None, self.invoices.bucket_id):
                raise InvoiceLookupRefusedError(reason=InvoiceLookupRefusalReason.NOT_FOUND, invoice_id=invoice_id)
            write, already = self.documents.prepare_invoice_association(attachment_id, invoice_id)
            assertions = self.invoices.revision_assertions(expected_revision_id=revision)
            try:
                if already:
                    if write.expected_revision_id is None:
                        raise AssertionError("an invoice association must carry the observed manifest revision")
                    manifest = SecureObjectRevisionAssertion(
                        namespace=write.namespace,
                        object_key=attachment_id,
                        expected_revision_id=write.expected_revision_id,
                    )
                    self.objects.apply_batch((), assertions=(*assertions, manifest))
                else:
                    self.objects.apply_batch((write,), assertions=assertions)
            except SecureObjectRevisionConflictError:
                if attempt == _COMMIT_RETRY_ATTEMPTS - 1:
                    raise
            else:
                return already
        raise AssertionError("invoice association exhausted without a conflict")

    def dissociate(self, attachment_id: ContentDigest, invoice_id: str, /) -> bool:
        """Drop the invoice anchor from the digest's manifest; return whether it was recorded when committed."""
        for attempt in range(_COMMIT_RETRY_ATTEMPTS):
            catalogue, revision = self.invoices.load_revisioned(operation=self.operation)
            invoice = catalogue.get(invoice_id)
            if invoice is None or invoice.bucket_id not in (None, self.invoices.bucket_id):
                raise InvoiceLookupRefusedError(reason=InvoiceLookupRefusalReason.NOT_FOUND, invoice_id=invoice_id)
            write, was_linked = self.documents.prepare_invoice_dissociation(attachment_id, invoice_id)
            if not was_linked:
                return False
            try:
                self.objects.apply_batch(
                    (write,), assertions=self.invoices.revision_assertions(expected_revision_id=revision)
                )
            except SecureObjectRevisionConflictError:
                if attempt == _COMMIT_RETRY_ATTEMPTS - 1:
                    raise
            else:
                return True
        raise AssertionError("invoice dissociation exhausted without a conflict")


@dataclass(frozen=True, slots=True)
class CatalogueSealedRevisionReaderAdapter:
    """Read the sealed revisions of one bucket from its modelo repositories."""

    bucket_id: str
    work_unit_repository: WorkUnitCatalogueRepository
    calculation_repository: CalculationRevisionCatalogueRepository
    operation: PinnedAuthorityOperation

    def sealed_revisions(self) -> tuple[tuple[CalculationRevision, WorkUnit], ...]:
        """Scan the live catalogues, never a derived index, as the ledger guard does."""
        work_units = self.work_unit_repository.load()
        sealed: list[tuple[CalculationRevision, WorkUnit]] = []
        for revision in self.calculation_repository.load(operation=self.operation).values():
            if revision.state not in SEALED_REVISION_STATES:
                continue
            work_unit = work_units.get(revision.work_unit_id)
            if work_unit is not None and work_unit.bucket_id == self.bucket_id:
                sealed.append((revision, work_unit))
        return tuple(sealed)


def build_catalogue_document_association(
    *, bucket_id: str, operation: PinnedAuthorityOperation
) -> CatalogueDocumentAssociationAdapter:
    """Bind the invoice parent and digest-keyed manifest to the same bucket store."""
    from ..storage.runtime_repository import secure_object_repository_for_bucket

    bucket_id = bucket_id.strip()
    objects = secure_object_repository_for_bucket(bucket_id)
    return CatalogueDocumentAssociationAdapter(
        objects=objects,
        invoices=InvoiceCatalogueRepository(bucket_id=bucket_id, objects=objects),
        documents=AttachmentStore(objects=objects, bucket_id=bucket_id),
        operation=operation,
    )


def build_catalogue_creation_ports(
    *,
    bucket_id: str,
    operation: PinnedAuthorityOperation,
    commit: Callable[[Callable[[], None]], None] | None = None,
) -> CatalogueCreationPorts:
    """Bind the existing encrypted repositories and the host's rate provider for a bucket."""
    from ....application.exchange_rate_provider import exchange_rate_provider

    association = build_catalogue_document_association(bucket_id=bucket_id, operation=operation)
    invoice_repository = association.invoices
    event_repository = BucketEventHistoryRepository(objects=association.objects)
    return CatalogueCreationPorts(
        invoice_repository=CatalogueCreationInvoiceRepositoryAdapter(
            repository=invoice_repository, operation=operation
        ),
        event_repository=CatalogueCreationEventRepositoryAdapter(repository=event_repository),
        audit_commit=CatalogueCreationAuditCommitAdapter(
            invoice_repository=invoice_repository,
            event_repository=event_repository,
            operation=operation,
            commit=commit,
        ),
        rate_provider=CatalogueCreationRateProviderAdapter(provider=exchange_rate_provider()),
        documents=association.documents,
        associate_document=association,
    )


def build_catalogue_lifecycle_ports(
    *,
    bucket_id: str,
    operation: PinnedAuthorityOperation,
    taxpayer_tax_id: SubjectTaxId | None = None,
    mutation_writer: Callable[[Callable[[], None]], None] | None = None,
) -> CatalogueLifecyclePorts:
    """Bind read, mutation, and audit adapters for one invoice bucket.

    ``taxpayer_tax_id`` is the profile's own tax identity. The sealed-revision
    scan decodes every stored calculation revision, and an M303 rectificativa
    cannot be decoded without it, so a bucket holding one refuses every invoice
    correction when the scan runs without.

    ``mutation_writer`` admits every commit the bundle makes: the invoice, its
    audit event and any other secure object all share one fenced repository.
    """
    normalized_bucket_id = bucket_id.strip()
    from ..storage.runtime_repository import secure_object_repository_for_bucket

    objects = secure_object_repository_for_bucket(normalized_bucket_id)
    if mutation_writer is not None:
        objects = objects.with_mutation_writer(mutation_writer)
    invoice_repository = InvoiceCatalogueRepository(bucket_id=normalized_bucket_id, objects=objects)
    event_repository = BucketEventHistoryRepository(objects=objects)
    documents = AttachmentStore(objects=objects, bucket_id=normalized_bucket_id)
    return CatalogueLifecyclePorts(
        read_ports=build_invoice_catalogue_read_ports(bucket_id=normalized_bucket_id),
        invoice_repository=CatalogueCreationInvoiceRepositoryAdapter(
            repository=invoice_repository, operation=operation
        ),
        event_repository=CatalogueCreationEventRepositoryAdapter(repository=event_repository),
        audit_commit=CatalogueCreationAuditCommitAdapter(
            invoice_repository=invoice_repository,
            event_repository=event_repository,
            operation=operation,
        ),
        sealed_revisions=CatalogueSealedRevisionReaderAdapter(
            bucket_id=normalized_bucket_id,
            work_unit_repository=WorkUnitCatalogueRepository(objects=objects),
            calculation_repository=CalculationRevisionCatalogueRepository(
                objects=objects,
                m303_rectificativa_taxpayer_tax_id=taxpayer_tax_id,
            ),
            operation=operation,
        ),
        documents=documents,
        correction_commit=CatalogueCorrectionCommitAdapter(
            objects=objects,
            invoices=invoice_repository,
            transactions=TransactionCatalogueRepository(bucket_id=normalized_bucket_id, objects=objects),
            events=event_repository,
            documents=documents,
            confirmations=ConfirmationRecordRepository(bucket_id=normalized_bucket_id, settings=None),
            operation=operation,
        ),
    )


__all__ = [
    "CatalogueCreationAuditCommitAdapter",
    "CatalogueCreationEventRepositoryAdapter",
    "CatalogueCreationInvoiceRepositoryAdapter",
    "CatalogueCreationRateProviderAdapter",
    "CatalogueSealedRevisionReaderAdapter",
    "build_catalogue_creation_ports",
    "build_catalogue_document_association",
    "build_catalogue_lifecycle_ports",
]
