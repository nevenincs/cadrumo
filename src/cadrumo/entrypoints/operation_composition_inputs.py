"""Sole production composition seam for the supervised operation platform.

Every registered operation is built by one named composition group, one per
owning operation module. A group imports its builders inside its own function,
so composing one group costs only that operation family's imports. The eager
production registry composes every group; the manifest-backed registry answers
contracts from the generated manifest and composes a group only when one of
its operations is used.

Core types: :class:`~cadrumo.adapters.persistence.profile.transactions.TransactionCatalogueRepository`,
:class:`CalculationRevision` and :class:`SecureObjectRepository`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import cached_property, partial
from typing import TYPE_CHECKING
from uuid import UUID

from ..application.operations.contract_manifest import (
    OperationGroupBuild,
)
from ..application.operations.registry import OperationPublicContractSetV1
from ..core.config import Settings, load_settings
from ..core.errors.hierarchy import InternalInvariantError

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from ..adapters.persistence.profile.verify_observations import VerifyObservationRepository
    from ..adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
    from ..application.auth.operation_definitions import AuthOperationPorts, ProfileRotationFinalizer
    from ..application.auth.operator_scope_ports import OperatorScopePorts
    from ..application.connectivity_probe import ConnectivityProbePort
    from ..application.invoices.catalogue_creation_ports import CatalogueCreationPortsFactory
    from ..application.invoices.catalogue_lifecycle_ports import CatalogueLifecyclePortsFactory
    from ..application.invoices.inspection_read_ports import InvoiceInspectionReadPortsFactory
    from ..application.ledger.action_ports import LedgerActionPortsFactory
    from ..application.ledger.counterparty_establishment_ports import CounterpartyEstablishmentRepositoryFactory
    from ..application.ledger.evidence_followup_contracts import LedgerEvidenceFollowupOperationPorts
    from ..application.ledger.own_account_ports import OwnAccountRepositoryFactory
    from ..application.ledger.participation_read import TransactionParticipationIndexRepositoryFactory
    from ..application.ledger.read_ports import LedgerReadPortsFactory
    from ..application.ledger.rule_repository import LedgerClassificationRuleRepositoryFactory
    from ..application.live.notification_documents import NotificationDocumentService
    from ..application.live.notification_openings import NotificationOpeningPorts
    from ..application.live.notification_ports import NotificationsPorts
    from ..application.live.sede_view_ports import SedeViewStreamOpener
    from ..application.live.verify import VerifySurface
    from ..application.live.verify_capture_operation import VerifyLiveObservation
    from ..application.modelo.aggregate_ports import ModeloAggregateOperationPorts, ModeloAggregateOperationPortsFactory
    from ..application.modelo.amendment_action_ports import AmendmentActionPortsFactory
    from ..application.modelo.calculation_action_ports import CalculationActionPortsFactory
    from ..application.modelo.dependency_read_ports import DependencyReadPortsFactory
    from ..application.modelo.edit_receipt_ports import ModeloEditReceiptRepositoryFactory
    from ..application.modelo.edit_refusal_projection import ModeloEditRefusalProjectionStore
    from ..application.modelo.export_cited_values import ExportCitedValuesReader
    from ..application.modelo.export_ports import ModeloExportPortsFactory
    from ..application.modelo.filing_action_ports import FilingActionPortsFactory
    from ..application.modelo.history_ports import ModeloHistoryPortsFactory
    from ..application.modelo.invoice_withholding_capture_contracts import (
        ModeloInvoiceWithholdingCapturePorts,
        ModeloInvoiceWithholdingCapturePortsFactory,
    )
    from ..application.modelo.operation_shared import ModeloWorkVerifyProfileResolver
    from ..application.modelo.participation_index_rebuild_ports import ParticipationIndexRebuildPortsFactory
    from ..application.modelo.query_read_contracts import ModeloQueryReadPortsFactory
    from ..application.modelo.verification_repository_ports import VerificationRepositoryBundleFactory
    from ..application.modelo.work_lifecycle_ports import ActiveWorkLifecyclePortsFactory
    from ..application.modelo.workbench_read import ModeloWorkbenchReadPorts, ModeloWorkbenchReadPortsFactory
    from ..application.operations.execution_actor import OperationExecutionCallerReader
    from ..application.operations.operation_definition import OperationDefinition
    from ..application.operations.registry import OperationPublicDefinitionRegistrationV1
    from ..application.operations.secret_reply import OperationSecretReplyOpener
    from ..application.overview.pipeline_read_ports import PipelineReadPortsFactory
    from ..application.overview.read_ports import OverviewReadPortsFactory
    from ..application.user_profile.api_key_administration import ProfileDataKeyLender
    from ..application.user_profile.automation_operations import (
        AutomationAdministrationFactory,
        AutomationInventoryReader,
    )
    from ..application.user_profile.door_switch_administration import DoorSwitchStoreFactory
    from ..application.user_profile.history_operation import ProfileHistoryReadPorts
    from ..application.workbench_capture_memory import WorkbenchCaptureMemoryOwner
    from ..application.workbench_generation_home_operation import WorkbenchHomeReader
    from ..application.workbench_generation_operation import WorkbenchGenerationReader
    from ..application.workflow.run_read_ports import WorkflowRunReadPortsFactory
    from ..core.identity_check_verdict import IdentityCheckVerdictValue
    from ..domain.attachments.protocols import AttachmentStoreProtocol
    from ..domain.calculations.registry.authority import PinnedAuthorityOperation
    from ..domain.modelos.calculation_revision import CalculationRevision
    from .live_state_composition import FiledRegisterSource


def supplied[T](value: T | None, default: T) -> T:
    """Return the injected capability, else its production default."""
    return default if value is None else value


def build_profile_history_read_ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> ProfileHistoryReadPorts:
    """Bind canonical event history to the worker's exact profile and authority pin."""
    from ..adapters.persistence.profile.buckets import build_bucket_event_history_repository
    from ..application.user_profile.history_operation import ProfileHistoryReadPorts

    return ProfileHistoryReadPorts(
        bucket_id=bucket_id,
        operation=operation,
        event_repository=build_bucket_event_history_repository(bucket_id=bucket_id),
    )


def build_modelo_invoice_withholding_capture_ports(*, profile_id: str) -> ModeloInvoiceWithholdingCapturePorts:
    """Bind canonical withholding services to the selected encrypted profile."""
    from ..adapters.persistence.profile.invoices import InvoiceCatalogueRepository
    from ..application.modelo.invoice_withholding_capture_contracts import ModeloInvoiceWithholdingCapturePorts
    from .adapter_composition_ports import build_retencion_observation_ports, build_withholding_observation_service

    return ModeloInvoiceWithholdingCapturePorts(
        profile_id=profile_id,
        invoice_catalogue_repository=InvoiceCatalogueRepository(bucket_id=profile_id),
        retencion_observation_repository=build_retencion_observation_ports(bucket_id=profile_id).repository,
        withholding_observation_service=build_withholding_observation_service(bucket_id=profile_id),
    )


def build_modelo_workbench_read_ports(bucket_id: str, operation: PinnedAuthorityOperation) -> ModeloWorkbenchReadPorts:
    """Bind the repositories one declaration's workbench reads from to the worker's profile."""
    from ..adapters.persistence.profile.invoices import InvoiceCatalogueRepository
    from ..adapters.persistence.profile.own_accounts import OwnAccountRepository
    from ..adapters.persistence.profile.transactions import TransactionCatalogueRepository
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
    from ..adapters.persistence.storage.secure_object_namespaces import (
        LEDGER_READINESS_REPORT_NAMESPACE,
        OPERATION_SECURE_REFERENCE_NAMESPACE,
    )
    from ..application.modelo.calculation_actions import calculation_reconciliation_source_needs
    from ..application.modelo.export_ports import M303ArrivalPorts
    from ..application.modelo.iva_wallet_hold import iva_wallet_calculation_refusal
    from ..application.modelo.profile_readiness_gate import load_modelo_work_profile
    from ..application.modelo.workbench_read import ModeloWorkbenchLedgerPorts, ModeloWorkbenchReadPorts
    from ..core.time.clock import now
    from .adapter_composition_ports import build_borrador_100_snapshot_repository
    from .adapter_composition_work_ports import build_calculation_action_ports
    from .calculation_revision_composition import bind_calculation_revision_persistence_from_profile
    from .ledger_action_composition import ledger_readiness_store

    objects = secure_object_repository_for_bucket(bucket_id)
    # Every operation, this read included, keeps its request and result in the first; no form input
    # is. The second holds only what reads keep of their own derivations, each derived from objects
    # of other namespaces and served only while the state it names stands.
    unread = frozenset({OPERATION_SECURE_REFERENCE_NAMESPACE.namespace, LEDGER_READINESS_REPORT_NAMESPACE.namespace})
    calculation_binding = bind_calculation_revision_persistence_from_profile(
        bucket_id=bucket_id,
        objects=objects,
        operation=operation,
    )
    ports = build_calculation_action_ports(bucket_id=bucket_id, operation=operation, objects=objects)
    return ModeloWorkbenchReadPorts(
        work_units=ports.work_unit_repository,
        calculations=ports.calculation_repository,
        verifications=calculation_binding.verification_repository(),
        activity_assets=ports.activity_asset_history_repository,
        borrador_snapshots=build_borrador_100_snapshot_repository(bucket_id=bucket_id),
        bucket_events=ports.bucket_event_repository,
        filings=ports.filing_repository,
        own_accounts=OwnAccountRepository(objects=objects),
        credit_resolutions=ports.credit_resolution_reader,
        m303_arrivals=M303ArrivalPorts(
            prorrata_register=ports.prorrata_register_repository,
            bienes_inversion=ports.bienes_inversion_repository,
            transaction=ports.transaction_repository,
            invoices=ports.invoice_catalogue_read_ports.invoice_reader,
        ),
        profile=lambda: load_modelo_work_profile(
            bucket_id=bucket_id,
            profile_decode_context=operation.profile_decode_context(),
        ),
        ledger=ModeloWorkbenchLedgerPorts(
            transactions=ports.transaction_repository,
            invoices=ports.invoice_catalogue_read_ports.invoice_reader,
            usage_ratios=ports.usage_ratio_profile_loader,
            readiness=ledger_readiness_store(
                objects,
                bucket_id,
                transactions=TransactionCatalogueRepository(bucket_id=bucket_id, objects=objects),
                invoices=InvoiceCatalogueRepository(bucket_id=bucket_id),
                operation=operation,
            ),
        ),
        reconciliation_sources=lambda unit, snapshot, calculations: calculation_reconciliation_source_needs(
            unit, snapshot, ports=ports, calculation_catalogue=calculations
        ),
        observations=ports.observation_repository,
        iva_wallet_refusal=lambda unit, profile, calculations, work_units: iva_wallet_calculation_refusal(
            unit, profile=profile, ports=ports, calculations=calculations, work_units=work_units, evaluated_at=now()
        ),
        store_epoch=partial(objects.content_epoch, excluding=unread),
        export_cited_values=build_export_cited_values_reader(bucket_id, operation, objects),
    )


def build_export_cited_values_reader(
    bucket_id: str, operation: PinnedAuthorityOperation, objects: SecureObjectRepository
) -> ExportCitedValuesReader:
    """Resolve what the latest exported file would cite now, through the export's own ports and the active profile.

    It reads a :class:`CalculationRevision` through the :class:`SecureObjectRepository` of the active profile.
    The workbench read binds it, and so does every read that states whether an exported file still matches.
    """
    from ..application.modelo.export_cited_values import current_export_cited_values_digest
    from ..application.modelo.operation_shared import (
        resolve_active_workflow_profile,
        resolve_work_unit_workflow_profile,
    )
    from ..core.errors.hierarchy import CadrumoError
    from ..domain.calculations.registry.governed_fact_scope import validating_governed_facts
    from .adapter_composition_ports import build_modelo_export_ports

    def read(
        revision: CalculationRevision, exported: Mapping[str, str], exported_at: datetime, actor: str
    ) -> str | None:
        with validating_governed_facts(operation):
            try:
                ports = build_modelo_export_ports(
                    bucket_id=bucket_id,
                    m303_rectificativa_taxpayer_tax_id=resolve_active_workflow_profile(operation).tax_id,
                    operation=operation,
                    objects=objects,
                )
                profile = resolve_work_unit_workflow_profile(
                    resolve_active_workflow_profile,
                    revision.work_unit_id,
                    work_unit_repository=ports.work_unit,
                    operation=operation,
                )
            except CadrumoError:
                return None
            return current_export_cited_values_digest(
                revision,
                exported,
                exported_at,
                actor,
                workflow_profile=profile,
                export_ports=ports,
                operation=operation,
            )

    return read


def build_modelo_aggregate_operation_ports(*, profile_id: str) -> ModeloAggregateOperationPorts:
    """Bind the existing aggregate and ledger-payment services to one profile."""
    from ..adapters.persistence.profile.catalogue_reads import build_invoice_catalogue_read_ports
    from ..adapters.persistence.profile.transactions import TransactionCatalogueRepository
    from ..application.modelo.aggregate_ports import ModeloAggregateOperationPorts
    from .adapter_composition_ports import (
        build_percepcion_observation_ports,
        build_retencion_observation_ports,
        build_withholding_observation_service,
    )

    return ModeloAggregateOperationPorts(
        profile_id=profile_id,
        transaction_catalogue_repository=TransactionCatalogueRepository(bucket_id=profile_id),
        retencion_observation_repository=build_retencion_observation_ports(bucket_id=profile_id).repository,
        percepcion_observation_repository=build_percepcion_observation_ports(bucket_id=profile_id).repository,
        withholding_observation_service=build_withholding_observation_service(bucket_id=profile_id),
        invoice_catalogue=build_invoice_catalogue_read_ports(bucket_id=profile_id),
    )


def build_auth_operation_ports(operator_scope_ports: OperatorScopePorts | None = None) -> AuthOperationPorts:
    """Compose the outer capabilities the registered auth executors run against."""
    from ..adapters.outbound.aeat.browser.factory import default_browser_session_factory
    from ..adapters.persistence.storage.certificate_secret_backend import build_certificate_secret_backend
    from ..adapters.persistence.storage.operator_scope import build_operator_scope_ports
    from ..application.auth.operation_definitions import AuthOperationPorts
    from .adapter_composition_ports import build_operator_probe_ports

    return AuthOperationPorts(
        certificate_secret_backend_factory=build_certificate_secret_backend,
        browser_session_factory=default_browser_session_factory,
        operator_probe_ports=build_operator_probe_ports(),
        operator_scope_ports=operator_scope_ports or build_operator_scope_ports(),
    )


async def acquire_registry_verify_observation(
    surface: VerifySurface,
    nif: str,
    expected: IdentityCheckVerdictValue | None,
    operation: PinnedAuthorityOperation,
    *,
    resolved_settings: Settings,
) -> VerifyLiveObservation:
    """Acquire exactly one canonical verdict observation under the same resolved settings."""
    from ..application.live.verify import VerifySurface
    from ..application.live.verify_capture_operation import VerifyLiveObservation
    from ..core.identity.tax_id import tax_id_identity_token

    del operation
    expected_by_nif = {tax_id_identity_token(nif): expected or "unknown"}
    if surface is VerifySurface.NIF_IVA:
        from ..adapters.outbound.aeat.sede.nif_iva_check import collect_nif_iva_check_observations

        result = await collect_nif_iva_check_observations(b"", expected=expected_by_nif, settings=resolved_settings)
    else:
        from ..adapters.outbound.aeat.sede.groi_check import collect_groi_observations

        result = await collect_groi_observations(b"", expected=expected_by_nif, settings=resolved_settings)
    if len(result.observations) != 1:
        raise ValueError("verify acquisition must return exactly one observation")
    return VerifyLiveObservation.model_validate(result.observations[0], from_attributes=True)


def verify_live_preflight(settings: Settings, profile_id: UUID, operation: PinnedAuthorityOperation) -> None:
    """Refuse a live identity check that the access gate does not allow."""
    from ..core.access_gate.gate import AeatAccessGate

    del operation, profile_id
    AeatAccessGate(settings).require_live_read()


def verify_persistence(settings: Settings, bucket_id: str) -> VerifyObservationRepository:
    """Bind the verify observation store to one profile."""
    from ..adapters.persistence.profile.verify_observations import VerifyObservationRepository

    return VerifyObservationRepository(bucket_id=bucket_id, settings=settings)


def notification_ports(settings: Settings) -> NotificationsPorts:
    """Compose the notification read ports under the resolved settings."""
    from .live_state_composition import compose_notifications_ports

    return compose_notifications_ports(settings=settings)


def notification_opening_ports(settings: Settings) -> NotificationOpeningPorts:
    """Compose the ports of opening an unread message under the resolved settings."""
    from .live_state_composition import compose_notification_opening_ports

    return compose_notification_opening_ports(settings=settings)


def notification_document_service(settings: Settings) -> NotificationDocumentService:
    """Compose the notification-document custody service under the resolved settings."""
    from .live_state_composition import compose_notification_document_service

    return compose_notification_document_service(settings=settings)


@dataclass(kw_only=True, eq=False)
class OperationCompositionInputs:
    """What every composition group shares.

    A ``None`` capability selects its production default, which only the
    group that uses it imports. ``contracts`` answers the composed registry's
    own public contracts; edit admission judges against them.
    """

    settings: Settings | None = None
    contracts: Callable[[], OperationPublicContractSetV1] | None = None
    auth_definitions: tuple[OperationDefinition, ...] | None = None
    censal_definition: OperationDefinition | None = None
    verify_nif_iva_definition: OperationDefinition | None = None
    verify_tgvi_definition: OperationDefinition | None = None
    google_export_definition: OperationDefinition | None = None
    evidence_followup_ports: LedgerEvidenceFollowupOperationPorts | None = None
    modelo_query_read_ports_factory: ModeloQueryReadPortsFactory | None = None
    modelo_export_ports_factory: ModeloExportPortsFactory | None = None
    calculation_action_ports_factory: CalculationActionPortsFactory | None = None
    attachment_store_factory: Callable[[str], AttachmentStoreProtocol] | None = None
    amendment_action_ports_factory: AmendmentActionPortsFactory | None = None
    filing_action_ports_factory: FilingActionPortsFactory | None = None
    work_lifecycle_ports_factory: ActiveWorkLifecyclePortsFactory | None = None
    modelo_history_ports_factory: ModeloHistoryPortsFactory | None = None
    workflow_run_read_ports_factory: WorkflowRunReadPortsFactory | None = None
    dependency_read_ports_factory: DependencyReadPortsFactory | None = None
    pipeline_read_ports_factory: PipelineReadPortsFactory | None = None
    overview_read_ports_factory: OverviewReadPortsFactory | None = None
    invoice_inspection_read_ports_factory: InvoiceInspectionReadPortsFactory | None = None
    invoice_creation_ports_factory: CatalogueCreationPortsFactory | None = None
    modelo_aggregate_operation_ports_factory: ModeloAggregateOperationPortsFactory | None = None
    modelo_invoice_withholding_capture_ports_factory: ModeloInvoiceWithholdingCapturePortsFactory | None = None
    invoice_lifecycle_ports_factory: CatalogueLifecyclePortsFactory | None = None
    modelo_edit_receipt_repository_factory: ModeloEditReceiptRepositoryFactory | None = None
    verification_repository_bundle_factory: VerificationRepositoryBundleFactory | None = None
    ledger_action_ports_factory: LedgerActionPortsFactory | None = None
    ledger_read_ports_factory: LedgerReadPortsFactory | None = None
    ledger_rule_repository_factory: LedgerClassificationRuleRepositoryFactory | None = None
    counterparty_repository_factory: CounterpartyEstablishmentRepositoryFactory | None = None
    own_account_repository_factory: OwnAccountRepositoryFactory | None = None
    ledger_participation_repository_factory: TransactionParticipationIndexRepositoryFactory | None = None
    participation_rebuild_ports_factory: ParticipationIndexRebuildPortsFactory | None = None
    operator_scope_ports: OperatorScopePorts | None = None
    automation_administration_factory: AutomationAdministrationFactory | None = None
    automation_inventory_reader: AutomationInventoryReader | None = None
    workbench_generation_reader: WorkbenchGenerationReader | None = None
    workbench_home_reader: WorkbenchHomeReader | None = None
    profile_rotation_finalizer: ProfileRotationFinalizer | None = None
    modelo_profile_resolver: ModeloWorkVerifyProfileResolver | None = None
    modelo_workbench_read_ports_factory: ModeloWorkbenchReadPortsFactory | None = None
    execution_caller_reader: OperationExecutionCallerReader | None = None
    connectivity_probe: ConnectivityProbePort | None = None
    #: The register the single and bulk filed captures read and the check run before reading it;
    #: ``None`` reads the AEAT Sede after checking the profile's provider credentials.
    filed_register: FiledRegisterSource | None = None
    sede_view_stream_opener: SedeViewStreamOpener | None = None
    #: The worker host's doors for the person's key acts; ``None`` refuses every add and display.
    profile_data_key_lender: ProfileDataKeyLender | None = None
    secret_reply_opener: OperationSecretReplyOpener | None = None
    #: The runtime's store of the door's switch; ``None`` refuses every switch act.
    door_switch_store: DoorSwitchStoreFactory | None = None
    #: The capture memory list-shaped reads share for the session's profile; ``None`` shares none.
    #: Its owner closes it when a session ends, which only a composition that hears of that may promise.
    capture_memory: WorkbenchCaptureMemoryOwner | None = None
    #: A host's own keeper of refused Apply prerequisites; ``None`` keeps them in this composition.
    edit_prerequisite_store: ModeloEditRefusalProjectionStore | None = None

    @cached_property
    def resolved_settings(self) -> Settings:
        """The supplied settings or the production default."""
        return self.settings or load_settings()

    @cached_property
    def scope(self) -> OperatorScopePorts:
        """The injected operator scope or the native operator authority."""
        from ..adapters.persistence.storage.operator_scope import build_operator_scope_ports

        return self.operator_scope_ports or build_operator_scope_ports()

    @cached_property
    def filed_capture_register(self) -> FiledRegisterSource:
        """The injected filed register or the AEAT Sede."""
        from .live_state_composition import AEAT_SEDE_FILED_REGISTER

        return self.filed_register or AEAT_SEDE_FILED_REGISTER

    @cached_property
    def auth_ports(self) -> AuthOperationPorts:
        """The auth capabilities, bound to the one operator scope."""
        return build_auth_operation_ports(self.scope)

    @cached_property
    def edit_prerequisites(self) -> ModeloEditRefusalProjectionStore:
        """The refused Apply prerequisites this composition's worker retains in memory.

        A refused Apply's named prerequisite stays here until the workbench
        reads it once; the journal never holds it.
        """
        from ..application.modelo.edit_refusal_projection import ModeloEditRefusalProjectionStore

        return self.edit_prerequisite_store or ModeloEditRefusalProjectionStore()

    @cached_property
    def own_accounts(self) -> OwnAccountRepositoryFactory:
        """The injected own-account repository factory or the profile adapter."""
        if self.own_account_repository_factory is not None:
            return self.own_account_repository_factory
        from ..adapters.persistence.profile.own_accounts import OwnAccountRepository

        return OwnAccountRepository

    def registry_contracts(self) -> OperationPublicContractSetV1:
        """Return the composed registry's contracts, refusing before it exists."""
        if self.contracts is None:
            raise InternalInvariantError("the operation registry's contracts are read before it is composed")
        return self.contracts()

    def calculation_actions(self) -> CalculationActionPortsFactory:
        """The injected calculation-action ports factory or the production adapter."""
        from .adapter_composition_work_ports import build_calculation_action_ports

        return supplied(self.calculation_action_ports_factory, build_calculation_action_ports)

    def work_lifecycle(self) -> ActiveWorkLifecyclePortsFactory:
        """The injected active-work lifecycle ports factory or the production adapter."""
        from .adapter_composition_work_ports import build_active_work_lifecycle_ports

        return supplied(self.work_lifecycle_ports_factory, build_active_work_lifecycle_ports)

    def verification_bundle(self) -> VerificationRepositoryBundleFactory:
        """The injected verification repository bundle factory or the production adapter."""
        from .adapter_composition_work_ports import build_verification_repository_bundle

        return supplied(self.verification_repository_bundle_factory, build_verification_repository_bundle)

    def modelo_history(self) -> ModeloHistoryPortsFactory:
        """The injected Modelo history ports factory or the production adapter."""
        from .adapter_composition_ports import build_modelo_history_ports

        return supplied(self.modelo_history_ports_factory, build_modelo_history_ports)

    def workflow_runs(self) -> WorkflowRunReadPortsFactory:
        """The injected workflow-run read ports factory or the production adapter."""
        from .workflow_run_composition import build_workflow_run_read_ports

        return supplied(self.workflow_run_read_ports_factory, build_workflow_run_read_ports)

    def attachments(self) -> Callable[[str], AttachmentStoreProtocol]:
        """The injected attachment store factory or the production adapter."""
        from .adapter_composition_ports import build_attachment_store

        return supplied(self.attachment_store_factory, build_attachment_store)

    def modelo_exports(self) -> ModeloExportPortsFactory:
        """The injected Modelo export ports factory or the production adapter."""
        from .adapter_composition_ports import build_modelo_export_ports

        return supplied(self.modelo_export_ports_factory, build_modelo_export_ports)

    def modelo_profile(self) -> ModeloWorkVerifyProfileResolver:
        """The injected Modelo profile resolver or the active workflow profile."""
        from ..application.modelo.operation_shared import resolve_active_workflow_profile

        return supplied(self.modelo_profile_resolver, resolve_active_workflow_profile)

    def ledger_actions(self) -> LedgerActionPortsFactory:
        """The injected ledger action ports factory or the production composition."""
        from .ledger_action_composition import compose_ledger_action_ports

        return supplied(self.ledger_action_ports_factory, compose_ledger_action_ports)

    def ledger_reads(self) -> LedgerReadPortsFactory:
        """The injected ledger read ports factory or the production composition."""
        from .ledger_action_composition import compose_ledger_read_ports

        return supplied(self.ledger_read_ports_factory, compose_ledger_read_ports)

    def ledger_rules(self) -> LedgerClassificationRuleRepositoryFactory:
        """The injected classification rule repository factory or the profile adapter."""
        from ..adapters.persistence.profile.ledger_classification_rules import LedgerClassificationRuleRepository

        return supplied(self.ledger_rule_repository_factory, LedgerClassificationRuleRepository)

    def ledger_participation(self) -> TransactionParticipationIndexRepositoryFactory:
        """The injected participation index repository factory or the profile adapter."""
        from ..adapters.persistence.profile.participation_index import TransactionParticipationIndexRepository

        return supplied(self.ledger_participation_repository_factory, TransactionParticipationIndexRepository)

    def invoice_lifecycle(self) -> CatalogueLifecyclePortsFactory:
        """The injected invoice catalogue lifecycle ports factory or the profile adapter."""
        from .adapter_composition_ports import build_invoice_lifecycle_ports

        return supplied(self.invoice_lifecycle_ports_factory, build_invoice_lifecycle_ports)

    def invoice_inspection(self) -> InvoiceInspectionReadPortsFactory:
        """The injected invoice inspection read ports factory or the production composition."""
        from .invoice_inspection_composition import build_invoice_inspection_read_ports

        return supplied(self.invoice_inspection_read_ports_factory, build_invoice_inspection_read_ports)


#: Build every operation one composition group owns.


def built(
    definitions: Iterable[OperationDefinition], registrations: Iterable[OperationPublicDefinitionRegistrationV1]
) -> OperationGroupBuild:
    """Compose built."""
    return OperationGroupBuild(definitions=tuple(definitions), registrations=tuple(registrations))
