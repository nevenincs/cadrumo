"""The models a profile's first reads build, and the public schemas of the operations its views open with.

:data:`FIRST_READ_MODELS` were recorded as built inside the first status,
calendar, AEAT sync, ledger list and declaration revision, binding and form
reads of a signed-in worker. :data:`FIRST_VIEW_SCHEMA_MODELS` are the
request and result models of every operation composed together with one the
desktop submits on opening a view, whose schemas each such composition proves.
A model missing here is built and proven on first use as before; a renamed one
fails :func:`prepare_first_read_models` and its test.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from importlib import import_module
from types import ModuleType
from typing import Final

from ..application.operations.registry_schema_validation import strict_model_json_schema
from ..core.deferred_models import DeferredModels, build_deferred_models, named_models

FIRST_READ_MODELS: Final[tuple[DeferredModels, ...]] = (
    DeferredModels("cadrumo.adapters.persistence.operations.journal", ("OperationReplayRequest",)),
    DeferredModels("cadrumo.adapters.persistence.operations.journal_validation", ("OperationJournalRecord",)),
    DeferredModels(
        "cadrumo.adapters.persistence.profile.calculation_revision_override_migration",
        ("CalculationRevisionOverrideMigrationResult",),
    ),
    DeferredModels("cadrumo.adapters.persistence.storage.envelope.contract", ("Envelope",)),
    DeferredModels("cadrumo.adapters.persistence.storage.master_key.idle_timeout", ("IdleEvaluation",)),
    DeferredModels("cadrumo.adapters.persistence.storage.runtime", ("StorageRuntime",)),
    DeferredModels(
        "cadrumo.adapters.persistence.storage.runtime_readiness", ("StorageRuntimeSession", "StorageRuntimeReadiness")
    ),
    DeferredModels(
        "cadrumo.adapters.persistence.storage.sql.secure_object_records", ("SecureObjectRecord", "SecureObjectRawRow")
    ),
    DeferredModels("cadrumo.application.actividad_asset.history", ("ActivityAssetHistory",)),
    DeferredModels("cadrumo.application.aeat_sync.workspace", ("AeatSyncWorkspaceSourceObservationV1",)),
    DeferredModels(
        "cadrumo.application.aggregation.source_mesh", ("CalculationSourceContext", "CalculationSourceResolution")
    ),
    DeferredModels("cadrumo.application.calculations.observations_repository", ("ObservationLayers",)),
    DeferredModels("cadrumo.application.filing.producer_snapshot", ("TaxpayerIdentityFacts", "PresenterIdentity")),
    DeferredModels("cadrumo.application.ledger.list_query", ("LedgerTransactionListQuery",)),
    DeferredModels("cadrumo.application.live.filed_register_ledger", ("FiledRegisterLedger",)),
    DeferredModels(
        "cadrumo.application.modelo.declarations_calendar",
        (
            "DeclarationsCalendarSourceObservationV1",
            "DeclarationsCalendarEntryRefV1",
            "DeclarationsCalendarSourceStateV1",
            "DeclarationsCalendarProfileQuestionV1",
            "DeclarationsCalendarProjectionV1",
        ),
    ),
    DeferredModels(
        "cadrumo.application.modelo.declarations_calendar_suppressed", ("DeclarationsCalendarSuppressedEntryV1",)
    ),
    DeferredModels(
        "cadrumo.application.modelo.declarations_list_projection",
        (
            "ModeloDeclarationListRowV1",
            "ModeloDeclarationProfileQuestionV1",
        ),
    ),
    DeferredModels(
        "cadrumo.application.modelo.declarations_workspace_contracts",
        (
            "DeclarationsWorkspaceProjectionV1",
            "DeclarationsWorkspaceZoneObservationV1",
            "DeclarationsWorkspaceZoneStateV1",
        ),
    ),
    DeferredModels("cadrumo.application.modelo.edit_baseline_projection", ("ModeloEditApplyBaselineV1",)),
    DeferredModels("cadrumo.application.modelo.edit_models", ("ModeloEditSubmissionV1", "ModeloEditRefusedV1")),
    DeferredModels("cadrumo.application.modelo.query_read_contracts", ("ModeloBindingsResolveProjection",)),
    DeferredModels("cadrumo.application.modelo.typed_query_contracts", ("ModeloBindingsResolveTypedProjection",)),
    DeferredModels("cadrumo.application.modelo.verification_projection", ("ModeloArgumentSnapshot",)),
    DeferredModels("cadrumo.application.modelo.work_form_declaration_facts", ("ModeloFormCalculationNote",)),
    DeferredModels(
        "cadrumo.application.modelo.work_form_models", ("ModeloFormField", "ModeloFormSection", "ModeloWorkForm")
    ),
    DeferredModels("cadrumo.application.modelo.work_plazo", ("ModeloWorkConditionalRecargoPreview",)),
    DeferredModels("cadrumo.application.modelo.work_review", ("ModeloWorkReviewCasilla",)),
    DeferredModels("cadrumo.application.modelo.workbench_operations", ("ModeloEditRenewRequest",)),
    DeferredModels(
        "cadrumo.application.modelo.workbench_projection",
        (
            "ModeloWorkbenchFormProjectionV1",
            "PublicModeloWorkFormLoadV1",
            "PublicModeloWorkForm",
            "PublicModeloFormPage",
            "PublicModeloFormSection",
        ),
    ),
    DeferredModels(
        "cadrumo.application.operations.error_detail", ("OperationErrorDetailV1", "OperationErrorContextEntryV1")
    ),
    DeferredModels(
        "cadrumo.application.operations.frontend_projection",
        (
            "OperationNoPendingInteractionV1",
            "OperationPublicProjectionV1",
        ),
    ),
    DeferredModels(
        "cadrumo.application.operations.frontend_requests",
        (
            "OperationSubmissionReceiptV1",
            "OperationPublicNoticeEventV1",
            "OperationPublicPhaseEventV1",
            "OperationPublicEventPageV1",
            "OperationObservationSuccessV1",
            "OperationPublicEffectEventV1",
            "OperationPublicTerminalEventV1",
            "OperationResultProjectionRequestV1",
            "OperationResultProjectionSuccessV1",
        ),
    ),
    DeferredModels("cadrumo.application.operations.models", ("OperationIdentity", "OperationTerminalReceipt")),
    DeferredModels(
        "cadrumo.application.operations.next_step", ("OperationCreateWorkStepV1", "OperationOpenProfileFieldStepV1")
    ),
    DeferredModels(
        "cadrumo.application.operations.persistence.events",
        (
            "OperationNoticeEvent",
            "OperationPhaseEvent",
            "OperationEffectEvent",
            "OperationTerminalEvent",
        ),
    ),
    DeferredModels(
        "cadrumo.application.operations.persistence.journal",
        (
            "OperationRecoveryInventoryEntry",
            "OperationPersistedSnapshot",
            "OperationProgressFoldInput",
            "OperationObservationMaterialization",
        ),
    ),
    DeferredModels(
        "cadrumo.application.operations.persistence.leases",
        (
            "OperationOwnerLease",
            "OperationLeaseResult",
            "OperationLeaseObservation",
        ),
    ),
    DeferredModels("cadrumo.application.operations.persistence.replay", ("OperationReplayPage",)),
    DeferredModels("cadrumo.application.operations.provenance", ("OperationAdmissionProvenance",)),
    DeferredModels("cadrumo.application.operations.public_period", ("PublicPeriod",)),
    DeferredModels("cadrumo.application.operations.public_scalar", ("PublicNamedScalar",)),
    DeferredModels("cadrumo.application.operations.registry", ("OperationPublicDefinitionDescriptionV1",)),
    DeferredModels("cadrumo.application.operator_actions.models", ("DeclaredNextAction",)),
    DeferredModels("cadrumo.application.overview.calendar_envelope", ("OverviewCalendarSupport",)),
    DeferredModels(
        "cadrumo.application.overview.calendar_models",
        (
            "CalendarCompleteness",
            "OverviewCalendarFilingEvidence",
            "OverviewCalendarEntry",
            "CalendarWarning",
            "OverviewCalendar",
            "SuppressedCalendarEntry",
        ),
    ),
    DeferredModels("cadrumo.application.overview.coverage", ("ObligationCoverageReport", "AdvisedObligation")),
    DeferredModels(
        "cadrumo.application.overview.home",
        (
            "HomeZoneState",
            "HomeAgendaEntry",
            "HomeProjectionInput",
            "HomeProjectionV1",
        ),
    ),
    DeferredModels("cadrumo.application.overview.pipeline_projection", ("PipelineNextActionSnapshot",)),
    DeferredModels(
        "cadrumo.application.overview.read_calendar_item_projection",
        (
            "OverviewCalendarEntrySnapshot",
            "OverviewRecoverySnapshot",
            "OverviewRecoveryBandSnapshot",
            "OverviewFilingEvidenceSnapshot",
            "OverviewCalendarWarningSnapshot",
            "OverviewSuppressedEntrySnapshot",
            "OverviewCalendarEventSnapshot",
        ),
    ),
    DeferredModels(
        "cadrumo.application.overview.read_calendar_projection",
        (
            "OverviewCalendarSnapshot",
            "OverviewAgendaSnapshot",
            "OverviewBacklogSnapshot",
        ),
    ),
    DeferredModels(
        "cadrumo.application.overview.read_payload",
        (
            "OverviewStatusRead",
            "OverviewCalendarRead",
            "OverviewAgendaRead",
            "OverviewBacklogRead",
            "OverviewExplainRead",
            "OverviewPrepareRead",
        ),
    ),
    DeferredModels(
        "cadrumo.application.overview.read_projection",
        (
            "OverviewStatusSnapshot",
            "OverviewPeriodStatusSnapshot",
            "OverviewDraftSnapshot",
            "OverviewNoticeSnapshot",
            "OverviewCalendarSurveySnapshot",
            "OverviewLockedProfileSnapshot",
            "OverviewExplainSnapshot",
            "OverviewPrepareSnapshot",
            "OverviewPrepareStepSnapshot",
        ),
    ),
    DeferredModels("cadrumo.application.overview.read_request", ("OverviewReadRequest",)),
    DeferredModels("cadrumo.application.overview.read_result", ("OverviewReadProjection", "OverviewReadResult")),
    DeferredModels(
        "cadrumo.application.wizard.models",
        (
            "WizardCondition",
            "WizardChoice",
            "WizardVisibility",
            "WizardQuestion",
            "WizardSection",
            "WizardFlow",
        ),
    ),
    DeferredModels("cadrumo.core.config_support", ("StorageRouteClassification",)),
    DeferredModels("cadrumo.core.json_contract", ("ResolvedActionReference",)),
    DeferredModels(
        "cadrumo.core.secure_object_write", ("SecureObjectRoute", "SecureObjectWrite", "SecureObjectRevisionAssertion")
    ),
    DeferredModels("cadrumo.domain.buckets.event", ("BucketEventHistoryCatalogue",)),
    DeferredModels(
        "cadrumo.domain.calculations.registry.applicability_models",
        (
            "ModeloApplicability",
            "ModeloApplicabilityRule",
            "ModeloApplicabilityExclusion",
        ),
    ),
    DeferredModels("cadrumo.domain.calculations.registry.bindings_previous_filing", ("PreviousFilingProvider",)),
    DeferredModels("cadrumo.domain.calculations.registry.facts.resolution", ("EventFactQuery", "ScalarFactQuery")),
    DeferredModels("cadrumo.domain.calculations.registry.profile_grounding", ("ProfileKeyGrounding",)),
    DeferredModels("cadrumo.domain.calculations.registry.query_builders", ("ResolvedRegistryQueryContext",)),
    DeferredModels("cadrumo.domain.calculations.registry.query_reports", ("ModeloBindingQueryRow",)),
    DeferredModels("cadrumo.domain.calculations.registry.runtime_catalogues", ("RuntimeRegistryCatalogues",)),
    DeferredModels(
        "cadrumo.domain.calculations.registry.schema", ("ModeloRevision", "ModeloDefinition", "RegistrySnapshot")
    ),
    DeferredModels("cadrumo.domain.calculations.registry.schema_catalogues", ("RegistryCatalogues",)),
    DeferredModels("cadrumo.domain.calculations.registry.schema_deadlines", ("DeadlineWindowDefinition",)),
    DeferredModels("cadrumo.domain.calculations.registry.schema_exports", ("ExportLayoutDefinition",)),
    DeferredModels("cadrumo.domain.calculations.registry.schema_form_layouts", ("FormLayoutDefinition",)),
    DeferredModels(
        "cadrumo.domain.calculations.registry.schema_references", ("TemporalSupportEnvelope", "SourceReference")
    ),
    DeferredModels("cadrumo.domain.calculations.registry.schema_revision_members", ("ApplicabilityRuleDefinition",)),
    DeferredModels("cadrumo.domain.calculations.registry.schema_surfaces", ("CalculationCompletenessManifest",)),
    DeferredModels(
        "cadrumo.domain.calculations.registry.snapshot_globals",
        (
            "SupportedFilingYearsCatalogue",
            "SnapshotGlobalCatalogues",
        ),
    ),
    DeferredModels("cadrumo.domain.calculations.registry.temporal", ("ModeloDirectoryMetadata",)),
    DeferredModels("cadrumo.domain.categories.profile", ("CategoryProfile",)),
    DeferredModels(
        "cadrumo.domain.categories.proportionality",
        (
            "CategoryCitation",
            "IvaMixedUseRule",
            "ProportionalityRule",
            "StatutoryCapAmount",
            "StatutoryCapVariant",
        ),
    ),
    DeferredModels(
        "cadrumo.domain.deadlines.domiciliation_cutoff",
        (
            "UnavailablePaymentCutoff",
            "AuthoredPaymentCutoff",
            "DerivedPaymentCutoff",
        ),
    ),
    DeferredModels("cadrumo.domain.deadlines.festivos", ("Holiday", "HolidayCalendar", "DeadlineShift")),
    DeferredModels(
        "cadrumo.domain.deadlines.filing_window_projection", ("FilingWindowRuleEvidence", "ProjectedFilingWindow")
    ),
    DeferredModels(
        "cadrumo.domain.deadlines.models",
        (
            "ModeloIVAProfile",
            "ModeloEnrollment",
            "TaxpayerProfile",
            "RecargoBand",
            "Recovery",
            "ModeloDeadline",
            "UndeterminedObligation",
            "Schedule",
        ),
    ),
    DeferredModels("cadrumo.domain.invoices.catalogue", ("InvoiceCatalogue",)),
    DeferredModels("cadrumo.domain.modelos.calculation_revision", ("CalculationRevisionCatalogue",)),
    DeferredModels("cadrumo.domain.modelos.calculation_revision_aggregate", ("CalculationRevisionAggregateContext",)),
    DeferredModels(
        "cadrumo.domain.modelos.calculation_revision_rendering", ("CalculationRenderingSnapshot", "SavedRenderingBody")
    ),
    DeferredModels("cadrumo.domain.modelos.filing_record", ("ModeloRecordCatalogue",)),
    DeferredModels("cadrumo.domain.modelos.verification_report", ("VerificationReportCatalogue",)),
    DeferredModels("cadrumo.domain.modelos.work_unit", ("WorkUnitCatalogue", "WorkUnit")),
    DeferredModels("cadrumo.domain.transactions.models", ("TransactionCatalogue",)),
    DeferredModels("cadrumo.domain.transactions.own_accounts", ("OwnAccountRegister",)),
    DeferredModels("cadrumo.domain.usage_ratios.model", ("UsageRatioProfile",)),
    DeferredModels("cadrumo.domain.user_profile.setup_answers", ("SetupAnswers",)),
    DeferredModels("cadrumo.domain.user_profile.values", ("UserProfileRecord",)),
)
"""Each defining module and the models in it a profile's first reads build."""


FIRST_VIEW_SCHEMA_MODELS: Final[tuple[DeferredModels, ...]] = (
    DeferredModels(
        "cadrumo.application.aeat_sync.status_operation", ("AeatSyncStatusRequest", "AeatSyncStatusResultV1")
    ),
    DeferredModels(
        "cadrumo.application.ledger.entry_options_operation",
        (
            "LedgerEntryOptionsRequest",
            "LedgerEntryOptionsProjection",
        ),
    ),
    DeferredModels("cadrumo.application.ledger.list_operation", ("LedgerListRequest", "LedgerListProjection")),
    DeferredModels("cadrumo.application.ledger.status_operation", ("LedgerStatusRequest", "LedgerStatusProjection")),
    DeferredModels(
        "cadrumo.application.live.notification_messages_operation",
        ("NotificationMessagesRequest", "NotificationMessagesPublicResultV1"),
    ),
    DeferredModels(
        "cadrumo.application.live.notifications_read_operation",
        (
            "NotificationsLatestRequest",
            "NotificationsLatestPublicResultV1",
            "NotificationsListRequest",
            "NotificationsListPublicResultV1",
            "NotificationsShowRequest",
            "NotificationsShowPublicResultV1",
        ),
    ),
    DeferredModels("cadrumo.application.overview.read_request", ("OverviewReadRequest",)),
    DeferredModels("cadrumo.application.overview.read_result", ("OverviewReadProjection",)),
    DeferredModels(
        "cadrumo.application.user_profile.record_group_contracts",
        (
            "ProfileRecordGroupsRequest",
            "ProfileRecordGroupsProjection",
        ),
    ),
    DeferredModels(
        "cadrumo.application.workbench_generation_home_operation",
        (
            "WorkbenchHomeOperationRequest",
            "WorkbenchHomeOperationProjection",
        ),
    ),
)
"""Each defining module and the schema models the groups of operations the desktop submits as it opens its first views
bind."""


def imported_models(declarations: tuple[DeferredModels, ...]) -> Iterator[tuple[ModuleType, tuple[str, ...]]]:
    """Import each declared defining module, with the names it declares."""
    return ((import_module(declaration.module), declaration.names) for declaration in declarations)


def prepare_first_read_models(proceed: Callable[[], bool] = lambda: True) -> int:
    """Build the first reads' deferred models and prove the first views' schemas now; return how many were deferred.

    ``proceed`` is asked before each defining module; once it says no, the
    rest is left to the reads that first need it.
    """
    built = 0
    for declaration in (*FIRST_READ_MODELS, *FIRST_VIEW_SCHEMA_MODELS):
        if not proceed():
            return built
        built += build_deferred_models(imported_models((declaration,)))
    for declaration in FIRST_VIEW_SCHEMA_MODELS:
        if not proceed():
            return built
        for model in named_models(imported_models((declaration,))):
            strict_model_json_schema(model)
    return built


__all__ = [
    "FIRST_READ_MODELS",
    "FIRST_VIEW_SCHEMA_MODELS",
    "imported_models",
    "prepare_first_read_models",
]
