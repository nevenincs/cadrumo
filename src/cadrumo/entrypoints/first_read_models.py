"""The models a profile's first reads build, and the public schemas of the operations its views open with.

:data:`FIRST_READ_MODELS` were recorded as built inside the first status and
calendar reads of a signed-in worker. :data:`FIRST_VIEW_SCHEMA_MODELS` are the
request and result models of every operation composed together with one the
desktop submits on opening a view, whose schemas each such composition proves.
A model missing here is built and proven on first use as before; a renamed one
fails :func:`prepare_first_read_models` and its test.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from ..application.operations.registry_schema_validation import strict_model_json_schema
from ..core.deferred_models import build_deferred_models, named_models

FIRST_READ_MODELS: Final[Mapping[str, tuple[str, ...]]] = {
    "cadrumo.adapters.persistence.operations.journal": ("OperationReplayRequest",),
    "cadrumo.adapters.persistence.operations.journal_validation": ("OperationJournalRecord",),
    "cadrumo.adapters.persistence.storage.envelope.contract": ("Envelope",),
    "cadrumo.adapters.persistence.storage.master_key.idle_timeout": ("IdleEvaluation",),
    "cadrumo.adapters.persistence.storage.runtime": ("StorageRuntime",),
    "cadrumo.adapters.persistence.storage.runtime_readiness": ("StorageRuntimeSession", "StorageRuntimeReadiness"),
    "cadrumo.adapters.persistence.storage.sql.secure_object_records": ("SecureObjectRecord", "SecureObjectRawRow"),
    "cadrumo.application.aggregation.source_mesh": ("CalculationSourceContext", "CalculationSourceResolution"),
    "cadrumo.application.filing.producer_snapshot": ("TaxpayerIdentityFacts", "PresenterIdentity"),
    "cadrumo.application.modelo.declarations_calendar": (
        "DeclarationsCalendarSourceObservationV1",
        "DeclarationsCalendarEntryRefV1",
        "DeclarationsCalendarSourceStateV1",
        "DeclarationsCalendarProfileQuestionV1",
        "DeclarationsCalendarProjectionV1",
    ),
    "cadrumo.application.modelo.declarations_calendar_suppressed": ("DeclarationsCalendarSuppressedEntryV1",),
    "cadrumo.application.modelo.declarations_list_projection": (
        "ModeloDeclarationListRowV1",
        "ModeloDeclarationProfileQuestionV1",
    ),
    "cadrumo.application.modelo.declarations_workspace_contracts": (
        "DeclarationsWorkspaceProjectionV1",
        "DeclarationsWorkspaceZoneObservationV1",
        "DeclarationsWorkspaceZoneStateV1",
    ),
    "cadrumo.application.modelo.verification_projection": ("ModeloArgumentSnapshot",),
    "cadrumo.application.modelo.work_plazo": ("ModeloWorkConditionalRecargoPreview",),
    "cadrumo.application.operations.error_detail": ("OperationErrorDetailV1", "OperationErrorContextEntryV1"),
    "cadrumo.application.operations.frontend_projection": (
        "OperationNoPendingInteractionV1",
        "OperationPublicProjectionV1",
    ),
    "cadrumo.application.operations.frontend_requests": (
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
    "cadrumo.application.operations.models": ("OperationIdentity", "OperationTerminalReceipt"),
    "cadrumo.application.operations.next_step": ("OperationCreateWorkStepV1", "OperationOpenProfileFieldStepV1"),
    "cadrumo.application.operations.persistence.events": (
        "OperationNoticeEvent",
        "OperationPhaseEvent",
        "OperationEffectEvent",
        "OperationTerminalEvent",
    ),
    "cadrumo.application.operations.persistence.journal": (
        "OperationRecoveryInventoryDelta",
        "OperationPersistedSnapshot",
        "OperationProgressFoldInput",
        "OperationObservationMaterialization",
    ),
    "cadrumo.application.operations.persistence.leases": (
        "OperationOwnerLease",
        "OperationLeaseResult",
        "OperationLeaseObservation",
    ),
    "cadrumo.application.operations.persistence.replay": ("OperationReplayPage",),
    "cadrumo.application.operations.provenance": ("OperationAdmissionProvenance",),
    "cadrumo.application.operations.public_period": ("PublicPeriod",),
    "cadrumo.application.operations.public_scalar": ("PublicNamedScalar",),
    "cadrumo.application.operations.registry": ("OperationPublicDefinitionDescriptionV1",),
    "cadrumo.application.operator_actions.models": ("DeclaredNextAction",),
    "cadrumo.application.overview.calendar_envelope": ("OverviewCalendarSupport",),
    "cadrumo.application.overview.calendar_models": (
        "CalendarCompleteness",
        "OverviewCalendarFilingEvidence",
        "OverviewCalendarEntry",
        "CalendarWarning",
        "OverviewCalendar",
        "SuppressedCalendarEntry",
    ),
    "cadrumo.application.overview.coverage": ("ObligationCoverageReport", "AdvisedObligation"),
    "cadrumo.application.overview.home": (
        "HomeZoneState",
        "HomeAgendaEntry",
        "HomeProjectionInput",
        "HomeProjectionV1",
    ),
    "cadrumo.application.overview.pipeline_projection": ("PipelineNextActionSnapshot",),
    "cadrumo.application.overview.read_calendar_item_projection": (
        "OverviewCalendarEntrySnapshot",
        "OverviewRecoverySnapshot",
        "OverviewRecoveryBandSnapshot",
        "OverviewFilingEvidenceSnapshot",
        "OverviewCalendarWarningSnapshot",
        "OverviewSuppressedEntrySnapshot",
        "OverviewCalendarEventSnapshot",
    ),
    "cadrumo.application.overview.read_calendar_projection": (
        "OverviewCalendarSnapshot",
        "OverviewAgendaSnapshot",
        "OverviewBacklogSnapshot",
    ),
    "cadrumo.application.overview.read_payload": (
        "OverviewStatusRead",
        "OverviewCalendarRead",
        "OverviewAgendaRead",
        "OverviewBacklogRead",
        "OverviewExplainRead",
        "OverviewPrepareRead",
    ),
    "cadrumo.application.overview.read_projection": (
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
    "cadrumo.application.overview.read_request": ("OverviewReadRequest",),
    "cadrumo.application.overview.read_result": ("OverviewReadProjection", "OverviewReadResult"),
    "cadrumo.application.wizard.models": (
        "WizardCondition",
        "WizardChoice",
        "WizardVisibility",
        "WizardQuestion",
        "WizardSection",
        "WizardFlow",
    ),
    "cadrumo.core.config_support": ("StorageRouteClassification",),
    "cadrumo.core.json_contract": ("ResolvedActionReference",),
    "cadrumo.core.secure_object_write": ("SecureObjectRoute", "SecureObjectWrite", "SecureObjectRevisionAssertion"),
    "cadrumo.domain.buckets.event": ("BucketEventHistoryCatalogue",),
    "cadrumo.domain.calculations.registry.applicability_models": (
        "ModeloApplicability",
        "ModeloApplicabilityRule",
        "ModeloApplicabilityExclusion",
    ),
    "cadrumo.domain.calculations.registry.facts.resolution": ("EventFactQuery", "ScalarFactQuery"),
    "cadrumo.domain.calculations.registry.profile_grounding": ("ProfileKeyGrounding",),
    "cadrumo.domain.calculations.registry.schema": ("ModeloRevision",),
    "cadrumo.domain.calculations.registry.schema_deadlines": ("DeadlineWindowDefinition",),
    "cadrumo.domain.calculations.registry.schema_references": ("TemporalSupportEnvelope", "SourceReference"),
    "cadrumo.domain.calculations.registry.schema_revision_members": ("ApplicabilityRuleDefinition",),
    "cadrumo.domain.calculations.registry.snapshot_globals": (
        "SupportedFilingYearsCatalogue",
        "SnapshotGlobalCatalogues",
    ),
    "cadrumo.domain.categories.profile": ("CategoryProfile",),
    "cadrumo.domain.categories.proportionality": (
        "CategoryCitation",
        "IvaMixedUseRule",
        "ProportionalityRule",
        "StatutoryCapAmount",
        "StatutoryCapVariant",
    ),
    "cadrumo.domain.deadlines.domiciliation_cutoff": (
        "UnavailablePaymentCutoff",
        "AuthoredPaymentCutoff",
        "DerivedPaymentCutoff",
    ),
    "cadrumo.domain.deadlines.festivos": ("Holiday", "HolidayCalendar", "DeadlineShift"),
    "cadrumo.domain.deadlines.filing_window_projection": ("FilingWindowRuleEvidence", "ProjectedFilingWindow"),
    "cadrumo.domain.deadlines.models": (
        "ModeloIVAProfile",
        "ModeloEnrollment",
        "TaxpayerProfile",
        "RecargoBand",
        "Recovery",
        "ModeloDeadline",
        "UndeterminedObligation",
        "Schedule",
    ),
    "cadrumo.domain.invoices.catalogue": ("InvoiceCatalogue",),
    "cadrumo.domain.modelos.calculation_revision": ("CalculationRevisionCatalogue",),
    "cadrumo.domain.modelos.filing_record": ("ModeloRecordCatalogue",),
    "cadrumo.domain.modelos.verification_report": ("VerificationReportCatalogue",),
    "cadrumo.domain.modelos.work_unit": ("WorkUnitCatalogue",),
    "cadrumo.domain.transactions.models": ("TransactionCatalogue",),
    "cadrumo.domain.usage_ratios.model": ("UsageRatioProfile",),
    "cadrumo.domain.user_profile.setup_answers": ("SetupAnswers",),
    "cadrumo.domain.user_profile.values": ("UserProfileRecord",),
}
"""Each defining module and the models in it a profile's first reads build."""


FIRST_VIEW_OPERATIONS: Final[tuple[str, ...]] = (
    "workbench.home",
    "ledger.list",
    "ledger.status",
    "ledger.entry-options",
    "live.sync.status",
    "overview.calendar",
    "live.notifications.latest",
    "user-profile.record-groups",
)
"""The operations the desktop submits as it opens Home, ledger, AEAT sync, calendar, notifications and records."""

FIRST_VIEW_SCHEMA_MODELS: Final[Mapping[str, tuple[str, ...]]] = {
    "cadrumo.application.aeat_sync.status_operation": ("AeatSyncStatusRequest", "AeatSyncStatusResultV1"),
    "cadrumo.application.ledger.entry_options_operation": (
        "LedgerEntryOptionsRequest",
        "LedgerEntryOptionsProjection",
    ),
    "cadrumo.application.ledger.list_operation": ("LedgerListRequest", "LedgerListProjection"),
    "cadrumo.application.ledger.status_operation": ("LedgerStatusRequest", "LedgerStatusProjection"),
    "cadrumo.application.live.notifications_read_operation": (
        "NotificationsLatestRequest",
        "NotificationsLatestPublicResultV1",
        "NotificationsListRequest",
        "NotificationsListPublicResultV1",
        "NotificationsShowRequest",
        "NotificationsShowPublicResultV1",
    ),
    "cadrumo.application.overview.read_request": ("OverviewReadRequest",),
    "cadrumo.application.overview.read_result": ("OverviewReadProjection",),
    "cadrumo.application.user_profile.record_group_contracts": (
        "ProfileRecordGroupsRequest",
        "ProfileRecordGroupsProjection",
    ),
    "cadrumo.application.workbench_generation_home_operation": (
        "WorkbenchHomeOperationRequest",
        "WorkbenchHomeOperationProjection",
    ),
}
"""Each defining module and the schema models the groups of :data:`FIRST_VIEW_OPERATIONS` bind."""


def prepare_first_read_models() -> int:
    """Build the first reads' deferred models and prove the first views' schemas now; return how many were deferred."""
    built = build_deferred_models(FIRST_READ_MODELS) + build_deferred_models(FIRST_VIEW_SCHEMA_MODELS)
    for model in named_models(FIRST_VIEW_SCHEMA_MODELS):
        strict_model_json_schema(model)
    return built


__all__ = ["FIRST_READ_MODELS", "FIRST_VIEW_OPERATIONS", "FIRST_VIEW_SCHEMA_MODELS", "prepare_first_read_models"]
