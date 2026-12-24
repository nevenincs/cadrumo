"""The adapter composition shared by the CLI and TUI entrypoints.

A frontend process must bind the persistence and outbound adapters the
application layer resolves through explicitly composed ports before it serves
any work. That inventory is a property of the product, not of the frontend, so
it is declared once here and entered by the CLI root and the TUI devtools
fixture. The separately shipped external client distribution owns its independent
composition root and does not import this entrypoint module.

An entrypoint that forgets this scope fails on every custody-touching verb,
which is exactly the symptom that made the original external client gap visible.

Core types:
:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`,
:class:`~cadrumo.adapters.persistence.profile.transactions.TransactionCatalogueRepository`.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, override

if TYPE_CHECKING:
    from collections.abc import Callable
    from decimal import Decimal

    from ..adapters.outbound.aeat.sede.declarations import DeclaracionesRegisterSession
    from ..adapters.persistence.profile.buckets import BucketEventHistoryRepository
    from ..adapters.persistence.profile.confirmation_records import ConfirmationRecordRepository
    from ..adapters.persistence.profile.extraction_drafts import ExtractionDraftRepository
    from ..adapters.persistence.profile.invoices import InvoiceCatalogueRepository
    from ..adapters.persistence.profile.justificante import JustificanteRepository
    from ..adapters.persistence.profile.ledger_classification_rules import LedgerClassificationRuleRepository
    from ..adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
    from ..adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
    from ..adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
    from ..adapters.persistence.profile.participation_index import TransactionParticipationIndexRepository
    from ..adapters.persistence.profile.transactions import TransactionCatalogueRepository
    from ..adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
    from ..application.aggregation.ledger_membership import LedgerMembershipPorts
    from ..application.auth.session_types import AeatSession
    from ..application.diagnostics_ports import DiagnosticsPorts
    from ..application.invoices.source_resolver_ports import InvoiceSourceResolverPorts
    from ..application.ledger.column_roles import ColumnRoleMappingPort, ColumnRoleReaderUnavailable
    from ..application.ledger.evidence_ports import LedgerEvidencePorts, LedgerEvidenceVerifyPorts
    from ..application.ledger.statement_reading import StatementReaderPort
    from ..application.live.expedientes_ports import ExpedientesPorts
    from ..application.modelo.amendment_action_ports import AmendmentActionPorts
    from ..application.modelo.calculation_action_ports import CalculationActionPorts
    from ..application.modelo.filing_action_ports import FilingActionPorts
    from ..application.modelo.reconciliation_records import ModeloReconciliationPersistencePort
    from ..application.modelo.verification_repository_ports import (
        VerificationRepositoryBundle,
    )
    from ..application.modelo.work_lifecycle_ports import WorkLifecyclePorts
    from ..application.state_projection_ports import StateProjectionReadPorts
    from ..core.config import Settings
    from ..core.secure_object_write import SecureObjectWrite, SecureObjectWriteUnit
    from ..core.tabular import NormalizedTable
    from ..domain.calculations.registry.authority import PinnedAuthorityOperation
    from ..domain.calculations.registry.tax_id_format import SubjectTaxId
    from ..domain.modelos.protocols import CalculationRevisionCatalogueRepositoryProtocol
    from ..domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
    from ..domain.usage_ratios.model import UsageRatioProfile
    from .calculation_revision_composition import CalculationRevisionPersistenceBinding


from .adapter_composition_ports import (
    build_borrador_100_snapshot_repository,
    build_diagnostics_ports,
    build_draft_review_ports,
    build_pinned_profile_read_ports,
    build_retencion_observation_ports,
)


def build_state_projection_read_ports(
    *,
    operation: PinnedAuthorityOperation,
    diagnostics_ports: DiagnosticsPorts | None = None,
    objects: SecureObjectRepository | None = None,
    bucket_id: str | None = None,
) -> StateProjectionReadPorts:
    """Compose the state-projection read ports over the persistence adapters.

    Module-level so a caller that is not holding a
    :class:`ProfileAdapterComposition` -- the TUI's own workspace admission,
    for one -- reaches the same composition rather than assembling a second
    one from the same adapters.

    Parameter types: ``objects``
    (:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`).
    """
    from ..adapters.persistence.profile.invoices import InvoiceCatalogueRepository
    from ..adapters.persistence.profile.state_projection import StateProjectionPersistenceAdapter
    from ..adapters.persistence.profile.usage_ratios import load_usage_ratios
    from ..application.state_projection_ports import StateProjectionReadPorts
    from .calculation_revision_composition import bind_calculation_revision_persistence_from_profile

    taxpayer_tax_id: SubjectTaxId | None = None
    if objects is not None or bucket_id is not None:
        if objects is None or bucket_id is None:
            raise ValueError("a bound state projection needs its profile, repository and retained authority together")
        calculation_binding = bind_calculation_revision_persistence_from_profile(
            bucket_id=bucket_id,
            objects=objects,
            operation=operation,
        )
        taxpayer_tax_id = calculation_binding.taxpayer_tax_id

    projection_adapter = StateProjectionPersistenceAdapter(
        diagnostics_ports=diagnostics_ports or build_diagnostics_ports(bucket_id=bucket_id),
        operation=operation,
        objects=objects,
        bucket_id=bucket_id,
        m303_rectificativa_taxpayer_tax_id=taxpayer_tax_id,
    )
    return StateProjectionReadPorts(
        workspace=projection_adapter,
        profile=projection_adapter,
        usage_ratio_profile_loader=load_usage_ratios,
        invoice_reader_for=InvoiceCatalogueRepository,
        calculation_ports_for=build_calculation_action_ports,
    )


def _calculation_secure_objects(
    bucket_id: str,
    *,
    objects: SecureObjectRepository | None,
    mutation_writer: Callable[[Callable[[], None]], None] | None,
) -> SecureObjectRepository:
    """Use the caller's repository, or open the bucket's and fence its commits with ``mutation_writer``."""
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
    from ..core.errors.hierarchy import InternalInvariantError

    if objects is not None and mutation_writer is not None:
        raise InternalInvariantError("a calculation writer fences only the repository it opens")
    if objects is None:
        objects = secure_object_repository_for_bucket(bucket_id)
        if mutation_writer is not None:
            objects = objects.with_mutation_writer(mutation_writer)
    return objects


def _calculation_invoice_source_ports(
    *,
    bucket_id: str,
    objects: SecureObjectRepository,
    operation: PinnedAuthorityOperation,
    invoice_repository: InvoiceCatalogueRepository,
    calculation_binding: CalculationRevisionPersistenceBinding,
) -> InvoiceSourceResolverPorts:
    """Compose the invoice-sourced resolvers a calculation reads: catalogue, filed M349 and counterpart facts."""
    from ..adapters.persistence.profile.counterparty_establishment import CounterpartyEstablishmentRepository
    from ..adapters.persistence.profile.invoice_source_resolver import (
        CounterpartyFilingNameAdapter,
        CounterpartyProvinciaAdapter,
        InvoiceCatalogueSourceResolverAdapter,
        M349FiledDeclarationAdapter,
    )
    from ..application.invoices.source_resolver_ports import InvoiceSourceResolverPorts

    return InvoiceSourceResolverPorts(
        catalogue_reader=InvoiceCatalogueSourceResolverAdapter(
            repository=invoice_repository,
        ),
        m349_filed_declarations=M349FiledDeclarationAdapter(
            repository=calculation_binding.calculation_repository(),
            operation=operation,
        ),
        counterparty_provincias=CounterpartyProvinciaAdapter(
            repository=CounterpartyEstablishmentRepository(bucket_id=bucket_id, objects=objects),
        ),
        counterparty_filing_names=CounterpartyFilingNameAdapter(
            repository=CounterpartyEstablishmentRepository(bucket_id=bucket_id, objects=objects),
        ),
    )


def build_calculation_action_ports(
    *,
    bucket_id: str,
    operation: PinnedAuthorityOperation,
    profile_record: object | None = None,
    objects: SecureObjectRepository | None = None,
    mutation_writer: Callable[[Callable[[], None]], None] | None = None,
) -> CalculationActionPorts:
    """Compose every persisted authority required by one Modelo calculation.

    ``mutation_writer`` admits each actual secure-object commit; it fences a
    repository this call opens, so it cannot be combined with ``objects``.

    Parameter types: ``objects``
    (:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`).
    """
    from ..adapters.persistence.profile.actividad_asset import ActividadAssetHistoryRepository
    from ..adapters.persistence.profile.bienes_inversion import BienesInversionIvaRegisterRepository
    from ..adapters.persistence.profile.buckets import BucketEventHistoryRepository
    from ..adapters.persistence.profile.calculation_observations import (
        CalculationObservationRepository,
        IvaWalletDecisionRepository,
    )
    from ..adapters.persistence.profile.calculation_revision_override_migration import (
        migrate_stored_relation_overrides_to_binding_ids,
    )
    from ..adapters.persistence.profile.catalogue_reads import build_invoice_catalogue_read_ports
    from ..adapters.persistence.profile.credit_resolution_records import CreditResolutionRepositoryAdapter
    from ..adapters.persistence.profile.foreign_assets import ForeignAssetRegisterRepository
    from ..adapters.persistence.profile.inventory import InventoryLedgerRepository
    from ..adapters.persistence.profile.invoices import InvoiceCatalogueRepository
    from ..adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
    from ..adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
    from ..adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
    from ..adapters.persistence.profile.percepciones_observations import PercepcionObservationRepositoryAdapter
    from ..adapters.persistence.profile.prevision_social_contribution_records import (
        PrevisionSocialContributionRecordRepositoryAdapter,
    )
    from ..adapters.persistence.profile.prorrata_register import ProrrataRegisterRepository
    from ..adapters.persistence.profile.retencion_soportada_records import (
        RetencionSoportadaAbsenceRepositoryAdapter,
        RetencionSoportadaRecordRepositoryAdapter,
    )
    from ..adapters.persistence.profile.transactions import TransactionCatalogueRepository
    from ..adapters.persistence.profile.usage_ratios import load_usage_ratios
    from ..adapters.persistence.storage.secure_object_namespaces import (
        LEDGER_READINESS_REPORT_NAMESPACE,
        OPERATION_SECURE_REFERENCE_NAMESPACE,
    )
    from ..application.aggregation.percepciones_observations_repository import PercepcionObservationPorts
    from ..application.aggregation.retencion_soportada_repository import RetencionSoportadaPorts
    from ..application.ledger.preflight_memo import HeldLedgerPreflight, LedgerPreflightReports
    from ..application.modelo.calculation_action_ports import CalculationActionPorts
    from ..application.modelo.work_lifecycle_ports import WorkLifecyclePorts
    from .calculation_revision_composition import bind_calculation_revision_persistence_from_profile

    normalized_bucket_id = bucket_id.strip()
    objects = _calculation_secure_objects(normalized_bucket_id, objects=objects, mutation_writer=mutation_writer)
    calculation_binding = bind_calculation_revision_persistence_from_profile(
        bucket_id=normalized_bucket_id,
        objects=objects,
        operation=operation,
        profile_record=profile_record,
    )

    class RelationOverrideMigration:
        """Adapt the existing migration implementation to the application port."""

        def migrate(
            self,
            repository: CalculationRevisionCatalogueRepositoryProtocol,
            *,
            operation: PinnedAuthorityOperation,
        ) -> None:
            migrate_stored_relation_overrides_to_binding_ids(repository, operation=operation)

    invoice_repository = InvoiceCatalogueRepository(
        bucket_id=normalized_bucket_id,
        objects=objects,
    )
    work_unit_repository = WorkUnitCatalogueRepository(
        bucket_id=normalized_bucket_id,
        objects=objects,
    )
    bucket_event_repository = BucketEventHistoryRepository(objects=objects)
    bienes_inversion_repository = BienesInversionIvaRegisterRepository(
        bucket_id=normalized_bucket_id,
        objects=objects,
    )
    # One ledger repository serves the calculation and its invoice reads, so a row decoded once is not decoded again.
    transaction_repository = TransactionCatalogueRepository(bucket_id=normalized_bucket_id, objects=objects)
    # The calculation journals its own request and result in the first, and no readiness input is
    # there. The second holds only what reads keep of their own derivations: each is derived from
    # objects of other namespaces and served only while the state it names stands, so a read that
    # keeps one there has changed nothing a held read was computed from.
    journal_only = frozenset(
        {OPERATION_SECURE_REFERENCE_NAMESPACE.namespace, LEDGER_READINESS_REPORT_NAMESPACE.namespace}
    )

    return CalculationActionPorts(
        operation=operation,
        work_unit_repository=work_unit_repository,
        work_lifecycle_ports=WorkLifecyclePorts(
            work_unit_repository=work_unit_repository,
            bucket_event_repository=bucket_event_repository,
        ),
        calculation_repository=calculation_binding.calculation_repository(),
        verification_repository=calculation_binding.verification_repository(),
        bucket_event_repository=bucket_event_repository,
        transaction_repository=transaction_repository,
        activity_asset_history_repository=ActividadAssetHistoryRepository(
            bucket_id=normalized_bucket_id,
            objects=objects,
        ),
        usage_ratio_profile_loader=load_usage_ratios,
        profile_read_ports=build_pinned_profile_read_ports(bucket_id=normalized_bucket_id, operation=operation),
        invoice_repository=invoice_repository,
        invoice_catalogue_read_ports=build_invoice_catalogue_read_ports(
            bucket_id=normalized_bucket_id, objects=objects, transaction_repository=transaction_repository
        ),
        invoice_source_ports=_calculation_invoice_source_ports(
            bucket_id=normalized_bucket_id,
            objects=objects,
            operation=operation,
            invoice_repository=invoice_repository,
            calculation_binding=calculation_binding,
        ),
        filing_repository=ModeloRecordCatalogueRepository(
            bucket_id=normalized_bucket_id,
            objects=objects,
        ),
        prorrata_register_repository=ProrrataRegisterRepository(
            bucket_id=normalized_bucket_id,
            objects=objects,
        ),
        bienes_inversion_repository=bienes_inversion_repository,
        foreign_asset_register_repository=ForeignAssetRegisterRepository(
            bucket_id=normalized_bucket_id,
            objects=objects,
        ),
        inventory_repository=InventoryLedgerRepository(objects=objects),
        observation_repository=CalculationObservationRepository(objects=objects),
        percepciones_observation_ports=PercepcionObservationPorts(
            repository=PercepcionObservationRepositoryAdapter(objects=objects),
        ),
        iva_compensation_history_repository=IvaCompensationHistoryRepository(objects=objects),
        iva_compensation_decision_repository=IvaWalletDecisionRepository(objects=objects, operation=operation),
        borrador_snapshot_repository=build_borrador_100_snapshot_repository(
            bucket_id=normalized_bucket_id, objects=objects
        ),
        retencion_observation_ports=build_retencion_observation_ports(bucket_id=normalized_bucket_id, objects=objects),
        retencion_soportada_ports=RetencionSoportadaPorts(
            repository=RetencionSoportadaRecordRepositoryAdapter(objects=objects),
            absences=RetencionSoportadaAbsenceRepositoryAdapter(objects=objects),
        ),
        prevision_social_contribution_repository=PrevisionSocialContributionRecordRepositoryAdapter(objects=objects),
        credit_resolution_reader=CreditResolutionRepositoryAdapter(objects=objects),
        relation_override_migration=RelationOverrideMigration(),
        ledger_preflight=HeldLedgerPreflight(
            reports=LedgerPreflightReports(),
            store_epoch=lambda: objects.content_epoch(excluding=journal_only),
        ),
    )


def build_work_lifecycle_ports(*, bucket_id: str) -> WorkLifecyclePorts:
    """Compose the two required Modelo work-lifecycle authorities."""
    from ..adapters.persistence.profile.buckets import BucketEventHistoryRepository
    from ..adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
    from ..application.modelo.work_lifecycle_ports import WorkLifecyclePorts

    normalized_bucket_id = bucket_id.strip()
    objects = secure_object_repository_for_bucket(normalized_bucket_id)
    return WorkLifecyclePorts(
        work_unit_repository=WorkUnitCatalogueRepository(
            bucket_id=normalized_bucket_id,
            objects=objects,
        ),
        bucket_event_repository=BucketEventHistoryRepository(objects=objects),
    )


def build_active_work_lifecycle_ports() -> WorkLifecyclePorts:
    """Compose lifecycle authorities for the active profile operation scope."""
    from ..core.bucket_pointer import require_active_bucket_id

    return build_work_lifecycle_ports(bucket_id=require_active_bucket_id())


def build_amendment_action_ports(
    *,
    bucket_id: str,
    operation: PinnedAuthorityOperation,
    mutation_writer: Callable[[Callable[[], None]], None] | None = None,
) -> AmendmentActionPorts:
    """Compose every persisted authority required by one Modelo amendment.

    ``mutation_writer`` admits each actual secure-object commit, so every
    repository in the bundle shares the one fenced secure-object repository.
    """
    from ..adapters.persistence.profile.buckets import BucketEventHistoryRepository
    from ..adapters.persistence.profile.calculation_observations import CalculationObservationRepository
    from ..adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
    from ..adapters.persistence.profile.justificante import JustificanteRepository
    from ..adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
    from ..adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
    from ..adapters.persistence.profile.transactions import TransactionCatalogueRepository
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
    from ..application.modelo.amendment_action_ports import AmendmentActionPorts
    from .calculation_revision_composition import bind_calculation_revision_persistence_from_profile

    normalized_bucket_id = bucket_id.strip()
    objects = secure_object_repository_for_bucket(normalized_bucket_id)
    if mutation_writer is not None:
        objects = objects.with_mutation_writer(mutation_writer)
    calculation_binding = bind_calculation_revision_persistence_from_profile(
        bucket_id=normalized_bucket_id,
        objects=objects,
        operation=operation,
    )
    return AmendmentActionPorts(
        work_unit_repository=WorkUnitCatalogueRepository(
            bucket_id=normalized_bucket_id,
            objects=objects,
        ),
        calculation_repository=calculation_binding.calculation_repository(),
        filing_repository=ModeloRecordCatalogueRepository(
            bucket_id=normalized_bucket_id,
            objects=objects,
        ),
        justificante_repository=JustificanteRepository(objects=objects),
        bucket_event_repository=BucketEventHistoryRepository(objects=objects),
        transaction_repository=TransactionCatalogueRepository(
            bucket_id=normalized_bucket_id,
            objects=objects,
        ),
        observation_repository=CalculationObservationRepository(bucket_id=normalized_bucket_id, objects=objects),
        iva_compensation_history_repository=IvaCompensationHistoryRepository(
            bucket_id=normalized_bucket_id,
            objects=objects,
        ),
    )


def build_filing_action_ports(
    *,
    bucket_id: str,
    operation: PinnedAuthorityOperation,
    mutation_writer: Callable[[Callable[[], None]], None] | None = None,
) -> FilingActionPorts:
    """Compose every persisted authority required by one Modelo filing.

    ``mutation_writer`` admits each actual secure-object commit, so every
    repository in the bundle shares the one fenced secure-object repository.
    The workflow run history is the exception: it journals each gate attempt,
    a refused one included, as the attempt's own record rather than an effect
    of the filing, so a gate refusal settles with no effect.
    """
    from ..adapters.persistence.profile.buckets import BucketEventHistoryRepository
    from ..adapters.persistence.profile.calculation_observations import (
        CalculationObservationRepository,
        IvaWalletDecisionRepository,
    )
    from ..adapters.persistence.profile.credit_resolution_records import CreditResolutionRepositoryAdapter
    from ..adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
    from ..adapters.persistence.profile.justificante import JustificanteRepository
    from ..adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
    from ..adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
    from ..adapters.persistence.profile.participation_index import TransactionParticipationIndexRepository
    from ..adapters.persistence.profile.prorrata_register import ProrrataRegisterRepository
    from ..adapters.persistence.profile.workflow_gate import build_workflow_gate_ports
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
    from ..application.modelo.filing_action_ports import FilingActionPorts
    from ..application.workflow.persistence import WorkflowRunRepository
    from .calculation_revision_composition import bind_calculation_revision_persistence_from_profile

    normalized_bucket_id = bucket_id.strip()
    objects = secure_object_repository_for_bucket(normalized_bucket_id)
    run_history_objects = objects
    if mutation_writer is not None:
        objects = objects.with_mutation_writer(mutation_writer)
    calculation_binding = bind_calculation_revision_persistence_from_profile(
        bucket_id=normalized_bucket_id,
        objects=objects,
        operation=operation,
    )
    return FilingActionPorts(
        work_unit_repository=WorkUnitCatalogueRepository(
            bucket_id=normalized_bucket_id,
            objects=objects,
        ),
        calculation_repository=calculation_binding.calculation_repository(),
        filing_repository=ModeloRecordCatalogueRepository(
            bucket_id=normalized_bucket_id,
            objects=objects,
        ),
        verification_repository=calculation_binding.verification_repository(),
        justificante_repository=JustificanteRepository(objects=objects),
        observation_repository=CalculationObservationRepository(objects=objects),
        participation_index_repository=TransactionParticipationIndexRepository(
            bucket_id=normalized_bucket_id,
            objects=objects,
        ),
        prorrata_register_repository=ProrrataRegisterRepository(
            bucket_id=normalized_bucket_id,
            objects=objects,
        ),
        iva_compensation_history_repository=IvaCompensationHistoryRepository(objects=objects),
        bucket_event_repository=BucketEventHistoryRepository(objects=objects),
        iva_compensation_decision_repository=IvaWalletDecisionRepository(objects=objects, operation=operation),
        workflow_run_repository=WorkflowRunRepository(objects=run_history_objects),
        draft_review_ports=build_draft_review_ports(
            bucket_id=normalized_bucket_id, operation=operation, objects=objects
        ),
        workflow_gate_ports=build_workflow_gate_ports(bucket_id=normalized_bucket_id, objects=objects),
        retencion_observation_ports=build_retencion_observation_ports(bucket_id=normalized_bucket_id, objects=objects),
        credit_resolution_reader=CreditResolutionRepositoryAdapter(objects=objects),
    )


def build_ledger_evidence_ports(*, bucket_id: str) -> LedgerEvidencePorts:
    """Compose the encrypted catalogue, attachment custody, and event sink."""
    from ..adapters.inbound.einvoice.shape import probe_document_shape
    from ..adapters.persistence.profile.buckets import BucketEventHistoryRepository
    from ..adapters.persistence.profile.purchase_invoice_evidence import (
        LedgerEvidenceAttachmentIngestor,
        LedgerEvidenceRepositoryAdapter,
    )
    from ..adapters.persistence.storage.attachment import AttachmentStore
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
    from ..application.ledger.evidence_ports import LedgerEvidencePorts

    normalized_bucket_id = bucket_id.strip()
    objects = secure_object_repository_for_bucket(normalized_bucket_id)
    return LedgerEvidencePorts(
        evidence_repository=LedgerEvidenceRepositoryAdapter(objects=objects),
        attachment_ingestor=LedgerEvidenceAttachmentIngestor(store=AttachmentStore(objects=objects)),
        bucket_event_repository=BucketEventHistoryRepository(objects=objects),
        document_shape_probe=probe_document_shape,
    )


def build_ledger_evidence_verify_ports(*, bucket_id: str) -> LedgerEvidenceVerifyPorts:
    """Compose the evidence bundle and a byte reader over the same profile custody."""
    from ..adapters.inbound.einvoice.shape import probe_document_shape
    from ..adapters.persistence.profile.buckets import BucketEventHistoryRepository
    from ..adapters.persistence.profile.purchase_invoice_evidence import (
        LedgerEvidenceAttachmentIngestor,
        LedgerEvidenceRepositoryAdapter,
    )
    from ..adapters.persistence.storage.attachment import AttachmentStore
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
    from ..application.ledger.evidence_ports import LedgerEvidencePorts, LedgerEvidenceVerifyPorts

    objects = secure_object_repository_for_bucket(bucket_id.strip())
    store = AttachmentStore(objects=objects)
    return LedgerEvidenceVerifyPorts(
        evidence=LedgerEvidencePorts(
            evidence_repository=LedgerEvidenceRepositoryAdapter(objects=objects),
            attachment_ingestor=LedgerEvidenceAttachmentIngestor(store=store),
            bucket_event_repository=BucketEventHistoryRepository(objects=objects),
            document_shape_probe=probe_document_shape,
        ),
        attachment_store=store,
    )


def build_expedientes_ports(*, bucket_id: str) -> ExpedientesPorts:
    """Compose translated Sede reading and encrypted expedientes persistence."""
    from ..adapters.persistence.profile.filed_register_ledger import FiledRegisterLedgerRepository
    from ..adapters.persistence.profile.snapshots import SecureSnapshotRepository
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
    from ..adapters.persistence.storage.secure_object_namespaces import LIVE_EXPEDIENTES_SNAPSHOT_NAMESPACE
    from ..application.live.errors import LiveApplicationError, LiveApplicationInputError
    from ..application.live.expedientes import (
        ExpedientesSnapshotNotFoundError,
        PersistedExpedientesSnapshot,
        expedientes_snapshot_object_key,
    )
    from ..application.live.expedientes_ports import (
        ExpedientesDeclaration,
        ExpedientesDeclarationReaderProtocol,
        ExpedientesPorts,
        ExpedientesRegisterProtocol,
    )
    from ..application.live.filed_register_sweep import FiledRegisterQuestionPort
    from ..application.user_profile.access_errors import ProfileAccessRefusedError

    def snapshot_repository_factory(bucket: str) -> SecureSnapshotRepository[PersistedExpedientesSnapshot]:
        """Bind one encrypted snapshot repository to the requested bucket."""
        normalized = bucket.strip()
        return SecureSnapshotRepository(
            bucket_id=normalized,
            payload_model=PersistedExpedientesSnapshot,
            namespace_definition=LIVE_EXPEDIENTES_SNAPSHOT_NAMESPACE,
            object_key=expedientes_snapshot_object_key,
            not_found_factory=lambda snapshot_id: ExpedientesSnapshotNotFoundError(
                translated_message="application.live.expedientes.errors.snapshot_not_found",
                context={"snapshot_id": snapshot_id},
            ),
            ambiguous_prefix_factory=lambda snapshot_id, full_ids: ExpedientesSnapshotNotFoundError(
                translated_message="application.live.expedientes.errors.snapshot_prefix_ambiguous",
                context={"snapshot_id": snapshot_id, "match_count": len(full_ids)},
            ),
            domain_label="expedientes",
            input_error_cls=LiveApplicationInputError,
            objects=secure_object_repository_for_bucket(normalized),
        )

    class SedeExpedientesRegister(ExpedientesRegisterProtocol):
        """Expose the concrete Sede register session, which yields application rows."""

        def __init__(
            self,
            register: DeclaracionesRegisterSession,
            *,
            walk_timeout_ms: int,
            question_forms: tuple[FiledRegisterQuestionPort, ...],
        ) -> None:
            self._register = register
            self._walk_timeout_ms = walk_timeout_ms
            self._question_forms = question_forms

        @property
        @override
        def walk_timeout_ms(self) -> int:
            return self._walk_timeout_ms

        @property
        @override
        def sign_in_method(self) -> str:
            return self._register.sign_in_method

        @property
        @override
        def question_forms(self) -> tuple[FiledRegisterQuestionPort, ...]:
            return self._question_forms

        @override
        async def walk(self, *, modelo: str, ejercicio: int) -> tuple[ExpedientesDeclaration, ...]:
            try:
                return await self._register.walk(modelo=modelo, ejercicio=ejercicio)
            except (LiveApplicationError, ProfileAccessRefusedError):
                raise
            except Exception as exc:
                raise LiveApplicationError(
                    translated_message="errors.error.error_application_live",
                    context={"surface": "expedientes", "stage": "declaration_read"},
                ) from exc

    class SedeExpedientesDeclarationReader(ExpedientesDeclarationReaderProtocol):
        """Adapt the browser register lifecycle to the application port."""

        @asynccontextmanager
        @override
        async def open_register(
            self, session: AeatSession, *, settings: Settings, authority_operation: PinnedAuthorityOperation
        ):
            # Local reads compose these ports too; only opening the Sede register needs the browser stack.
            from ..adapters.outbound.aeat.sede.declarations import open_declarations_register, shared_playwright
            from ..adapters.outbound.aeat.sede.filed_data_capture_port import SedeRegisterQuestions

            try:
                async with (
                    shared_playwright(session) as playwright,
                    open_declarations_register(
                        session,
                        operation=authority_operation,
                        settings=settings,
                        playwright=playwright,
                        workers=settings.cadrumo_live_filed_register_sweep_workers,
                        through_engine=settings.cadrumo_live_filed_register_questions == "engine",
                        engine_forms=settings.cadrumo_live_filed_register_engine_forms,
                    ) as register,
                ):
                    yield SedeExpedientesRegister(
                        register,
                        walk_timeout_ms=settings.cadrumo_live_filed_register_walk_timeout_ms,
                        question_forms=tuple(SedeRegisterQuestions(form) for form in register.question_forms),
                    )
            except (LiveApplicationError, ProfileAccessRefusedError):
                raise
            except Exception as exc:
                raise LiveApplicationError(
                    translated_message="errors.error.error_application_live",
                    context={"surface": "expedientes", "stage": "register_open"},
                ) from exc

    return ExpedientesPorts(
        declaration_reader=SedeExpedientesDeclarationReader(),
        snapshot_repository_factory=snapshot_repository_factory,
        register_ledger=FiledRegisterLedgerRepository(bucket_id=bucket_id),
    )


def build_ledger_membership_ports(
    *,
    bucket_id: str,
    transaction_repository: TransactionCatalogueRepositoryProtocol,
    objects: SecureObjectRepository | None = None,
) -> LedgerMembershipPorts:
    """Compose read-only source admission capabilities over the verification bucket.

    Parameter types: ``objects``
    (:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`).
    """
    from ..adapters.persistence.profile.actividad_asset import ActividadAssetHistoryRepository
    from ..adapters.persistence.profile.bienes_inversion import BienesInversionIvaRegisterRepository
    from ..adapters.persistence.profile.catalogue_reads import build_invoice_catalogue_read_ports
    from ..adapters.persistence.profile.inventory import InventoryLedgerRepository
    from ..adapters.persistence.profile.prorrata_register import ProrrataRegisterRepository
    from ..adapters.persistence.profile.retencion_soportada_records import (
        RetencionSoportadaAbsenceRepositoryAdapter,
        RetencionSoportadaRecordRepositoryAdapter,
    )
    from ..adapters.persistence.profile.usage_ratios import load_usage_ratios
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
    from ..application.aggregation.ledger_membership import LedgerMembershipPorts
    from ..application.aggregation.retencion_soportada_repository import RetencionSoportadaPorts

    normalized_bucket_id = bucket_id.strip()
    objects = objects if objects is not None else secure_object_repository_for_bucket(normalized_bucket_id)
    return LedgerMembershipPorts(
        transaction_repository=transaction_repository,
        invoice_catalogue_read_ports=build_invoice_catalogue_read_ports(bucket_id=normalized_bucket_id),
        prorrata_register_repository=ProrrataRegisterRepository(bucket_id=normalized_bucket_id, objects=objects),
        bienes_inversion_repository=BienesInversionIvaRegisterRepository(
            bucket_id=normalized_bucket_id, objects=objects
        ),
        activity_asset_history_repository=ActividadAssetHistoryRepository(
            bucket_id=normalized_bucket_id, objects=objects
        ),
        usage_ratio_profile_loader=load_usage_ratios,
        inventory_repository=InventoryLedgerRepository(objects=objects),
        retencion_soportada_ports=RetencionSoportadaPorts(
            repository=RetencionSoportadaRecordRepositoryAdapter(objects=objects),
            absences=RetencionSoportadaAbsenceRepositoryAdapter(objects=objects),
        ),
    )


def build_verification_publication(
    objects: SecureObjectRepository,
) -> tuple[Callable[[], str], Callable[[SecureObjectWriteUnit, str, str], None]]:
    """Bind the verification source witness and guarded batch to the same bucket store.

    ``objects`` is that bucket's :class:`SecureObjectRepository`.
    """
    from ..adapters.persistence.storage.secure_object_namespaces import (
        FILING_DRAFTS_NAMESPACE,
        LEDGER_READINESS_REPORT_NAMESPACE,
        MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE,
        OPERATION_SECURE_REFERENCE_NAMESPACE,
        WORKFLOW_RUN_NAMESPACE,
    )
    from ..core.secure_object_write import SecureObjectRevisionAssertion

    # The verify workflow writes the draft and run history as outputs. The
    # supervisor's result/operand storage is also outside the grant inputs, and
    # so is what the workflow's own ledger reads keep of their derivations.
    excluding = frozenset(
        namespace.namespace
        for namespace in (
            FILING_DRAFTS_NAMESPACE,
            LEDGER_READINESS_REPORT_NAMESPACE,
            OPERATION_SECURE_REFERENCE_NAMESPACE,
            WORKFLOW_RUN_NAMESPACE,
        )
    )
    parent = MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE

    def commit(unit: SecureObjectWriteUnit, draft_revision_id: str, source_epoch: str) -> None:
        parent_assertion = SecureObjectRevisionAssertion(
            namespace=parent.namespace,
            object_key=parent.require_default_object_key(),
            expected_revision_id=draft_revision_id,
        )
        objects.apply_batch(
            unit.writes,
            assertions=(parent_assertion, *unit.assertions),
            expected_content_epoch=source_epoch,
            content_epoch_excluding=excluding,
        )

    return lambda: objects.content_epoch(excluding=excluding), commit


def build_verification_repository_bundle(
    bucket_id: str,
    *,
    operation: PinnedAuthorityOperation,
    objects: SecureObjectRepository | None = None,
    mutation_writer: Callable[[Callable[[], None]], None] | None = None,
    publication_objects: SecureObjectRepository | None = None,
) -> VerificationRepositoryBundle:
    """Bind one profile's repositories and rectificativa identity to the held authority.

    ``mutation_writer`` admits each actual secure-object commit; it fences a
    repository this call opens, so it cannot be combined with ``objects``. The
    workflow run history stays outside the fence: it journals each gate
    attempt, a refused one included, rather than an effect of the verification.
    Quickfile supplies ``publication_objects`` for the batch it already admits
    under the profile fence, so that batch does not acquire a second permit.

    Parameter types: ``objects``
    (:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`).
    """
    from ..adapters.persistence.profile.buckets import BucketEventHistoryRepository
    from ..adapters.persistence.profile.calculation_observations import (
        CalculationObservationRepository,
        IvaWalletDecisionRepository,
    )
    from ..adapters.persistence.profile.credit_resolution_records import CreditResolutionRepositoryAdapter
    from ..adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
    from ..adapters.persistence.profile.justificante import JustificanteRepository
    from ..adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
    from ..adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
    from ..adapters.persistence.profile.participation_index import TransactionParticipationIndexRepository
    from ..adapters.persistence.profile.percepciones_observations import PercepcionObservationRepositoryAdapter
    from ..adapters.persistence.profile.prorrata_register import ProrrataRegisterRepository
    from ..adapters.persistence.profile.transactions import TransactionCatalogueRepository
    from ..adapters.persistence.profile.workflow_gate import build_workflow_gate_ports
    from ..adapters.persistence.storage.attachment import AttachmentStore
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
    from ..application.aggregation.percepciones_observations_repository import PercepcionObservationPorts
    from ..application.modelo.verification_repository_ports import VerificationRepositoryBundle
    from ..application.workflow.persistence import WorkflowRunRepository
    from ..core.errors.hierarchy import InternalInvariantError
    from .calculation_revision_composition import bind_calculation_revision_persistence_from_profile

    normalized_bucket_id = bucket_id.strip()
    if objects is not None and mutation_writer is not None:
        raise InternalInvariantError("a verification writer fences only the repository it opens")
    if objects is None:
        objects = secure_object_repository_for_bucket(normalized_bucket_id)
        run_history_objects = objects
        if mutation_writer is not None:
            objects = objects.with_mutation_writer(mutation_writer)
    else:
        run_history_objects = objects
    calculation_binding = bind_calculation_revision_persistence_from_profile(
        bucket_id=normalized_bucket_id,
        objects=objects,
        operation=operation,
    )
    transaction_repository = TransactionCatalogueRepository(bucket_id=normalized_bucket_id, objects=objects)
    publication_store = publication_objects or objects
    if publication_store.engine is not objects.engine:
        raise InternalInvariantError("verification publication must use the source bucket's store")
    publication_source_epoch, commit_publication = build_verification_publication(publication_store)
    return VerificationRepositoryBundle(
        calculation=calculation_binding.calculation_repository(),
        work_unit=WorkUnitCatalogueRepository(bucket_id=normalized_bucket_id, objects=objects),
        filing=ModeloRecordCatalogueRepository(bucket_id=normalized_bucket_id, objects=objects),
        transaction=transaction_repository,
        verification=calculation_binding.verification_repository(),
        bucket_event=BucketEventHistoryRepository(objects=objects),
        observation=CalculationObservationRepository(objects=objects),
        iva_compensation_history=IvaCompensationHistoryRepository(objects=objects),
        iva_compensation_decision=IvaWalletDecisionRepository(objects=objects, operation=operation),
        participation_index=TransactionParticipationIndexRepository(bucket_id=normalized_bucket_id, objects=objects),
        workflow_run=WorkflowRunRepository(objects=run_history_objects),
        justificante=JustificanteRepository(objects=objects),
        draft_review_ports=build_draft_review_ports(
            bucket_id=normalized_bucket_id, operation=operation, objects=objects
        ),
        workflow_gate_ports=build_workflow_gate_ports(bucket_id=normalized_bucket_id, objects=objects),
        retencion_observation_ports=build_retencion_observation_ports(bucket_id=normalized_bucket_id, objects=objects),
        percepcion_observation_ports=PercepcionObservationPorts(
            repository=PercepcionObservationRepositoryAdapter(objects=objects),
        ),
        ledger_membership_ports=build_ledger_membership_ports(
            bucket_id=normalized_bucket_id, transaction_repository=transaction_repository, objects=objects
        ),
        credit_resolution=CreditResolutionRepositoryAdapter(objects=objects),
        prorrata_register=ProrrataRegisterRepository(bucket_id=normalized_bucket_id, objects=objects),
        attachment=AttachmentStore(objects=objects),
        publication_source_epoch=publication_source_epoch,
        commit_publication=commit_publication,
    )


def bucket_event_history_repository(*, bucket_id: str) -> BucketEventHistoryRepository:
    """Compose bucket event history repository for the operation scope."""
    from ..adapters.persistence.profile.buckets import build_bucket_event_history_repository

    return build_bucket_event_history_repository(bucket_id=bucket_id)


def load_usage_ratios(*, bucket_id: str, operation: PinnedAuthorityOperation) -> UsageRatioProfile:
    """Compose load usage ratios for the operation scope."""
    from ..adapters.persistence.profile.usage_ratios import load_usage_ratios

    return load_usage_ratios(bucket_id=bucket_id, operation=operation)


def save_usage_ratios_with_secure_object_writes(
    profile: UsageRatioProfile,
    extra_writes: tuple[SecureObjectWrite, ...],
    *,
    bucket_id: str,
) -> None:
    """Compose the usage-ratio save that commits with other secure-object writes."""
    from ..adapters.persistence.profile.usage_ratios import save_usage_ratios_with_secure_object_writes

    save_usage_ratios_with_secure_object_writes(profile, extra_writes, bucket_id=bucket_id)


def load_usage_ratios_with_censo_guard(
    *,
    bucket_id: str,
    raw_afectacion_ratio: Decimal | None,
    year: int,
    operation: PinnedAuthorityOperation,
) -> UsageRatioProfile:
    """Compose load usage ratios with censo guard for the operation scope."""
    from ..adapters.persistence.profile.usage_ratios import load_usage_ratios_with_censo_guard

    return load_usage_ratios_with_censo_guard(
        bucket_id=bucket_id,
        raw_afectacion_ratio=raw_afectacion_ratio,
        year=year,
        operation=operation,
    )


def confirmation_record_repository(*, bucket_id: str, settings: Settings | None) -> ConfirmationRecordRepository:
    """Compose confirmation record repository for the operation scope."""
    from ..adapters.persistence.profile.confirmation_records import ConfirmationRecordRepository

    return ConfirmationRecordRepository(bucket_id=bucket_id, settings=settings)


def extraction_draft_repository(*, bucket_id: str, settings: Settings) -> ExtractionDraftRepository:
    """Compose extraction draft repository for the operation scope."""
    from ..adapters.persistence.profile.extraction_drafts import ExtractionDraftRepository

    return ExtractionDraftRepository(bucket_id=bucket_id, settings=settings)


def transaction_participation_index_repository(
    *,
    bucket_id: str | None = None,
) -> TransactionParticipationIndexRepository:
    """Compose transaction participation index repository for the operation scope."""
    from ..adapters.persistence.profile.participation_index import TransactionParticipationIndexRepository

    return TransactionParticipationIndexRepository(bucket_id=bucket_id)


def ledger_classification_rule_repository(*, bucket_id: str) -> LedgerClassificationRuleRepository:
    """Compose ledger classification rule repository for the operation scope."""
    from ..adapters.persistence.profile.ledger_classification_rules import LedgerClassificationRuleRepository

    return LedgerClassificationRuleRepository(bucket_id=bucket_id)


def transaction_catalogue_repository(*, bucket_id: str) -> TransactionCatalogueRepository:
    """Compose transaction catalogue repository for the operation scope."""
    from ..adapters.persistence.profile.transactions import TransactionCatalogueRepository

    return TransactionCatalogueRepository(bucket_id=bucket_id)


def calculation_revision_catalogue_repository(
    *, bucket_id: str, operation: PinnedAuthorityOperation | None
) -> CalculationRevisionCatalogueRepository:
    """Compose calculation revision catalogue repository for the operation scope."""
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
    from .calculation_revision_composition import bind_calculation_revision_persistence_from_profile

    return bind_calculation_revision_persistence_from_profile(
        bucket_id=bucket_id,
        objects=secure_object_repository_for_bucket(bucket_id.strip()),
        operation=operation,
    ).calculation_repository()


def modelo_record_catalogue_repository(*, bucket_id: str) -> ModeloRecordCatalogueRepository:
    """Compose modelo record catalogue repository for the operation scope."""
    from ..adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository

    return ModeloRecordCatalogueRepository(bucket_id=bucket_id)


def justificante_repository(*, bucket_id: str) -> JustificanteRepository:
    """Compose justificante repository for the operation scope."""
    from ..adapters.persistence.profile.justificante import JustificanteRepository

    return JustificanteRepository(bucket_id=bucket_id)


def work_unit_catalogue_repository(*, bucket_id: str) -> WorkUnitCatalogueRepository:
    """Compose work unit catalogue repository for the operation scope."""
    from ..adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository

    return WorkUnitCatalogueRepository(bucket_id=bucket_id)


def modelo_reconciliation_persistence() -> ModeloReconciliationPersistencePort:
    """Compose modelo reconciliation persistence for the operation scope."""
    from ..adapters.persistence.profile.modelo_reconciliation import build_modelo_reconciliation_persistence

    return build_modelo_reconciliation_persistence()


def resolve_column_roles(table: NormalizedTable) -> ColumnRoleMappingPort | ColumnRoleReaderUnavailable | None:
    """Compose resolve column roles for the operation scope."""
    from ..adapters.outbound.llm import column_role_mapping

    return column_role_mapping.resolve_column_roles(table)


def statement_reader() -> StatementReaderPort:
    """Compose statement reader for the operation scope."""
    from ..adapters.outbound.llm.statement_reading import StatementReader

    return StatementReader()
