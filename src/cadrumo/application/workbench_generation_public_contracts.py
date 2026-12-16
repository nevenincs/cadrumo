"""Strict versioned public projection of the complete workbench generation.

Only incompatible canonical nodes are mirrored; compatible children retain their
existing typed models. Projection and restoration validate the original models.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Self

from pydantic import BaseModel, NonNegativeInt, model_validator

from cadrumo.application.aeat_sync.workspace import (
    AeatSyncAeatObservationState,
    AeatSyncDiscrepancyKind,
    AeatSyncJustificanteState,
    AeatSyncLocalFilingState,
    AeatSyncReconciliationState,
    AeatSyncSourceState,
    AeatSyncWorkspaceCensusRowV1,
    AeatSyncWorkspaceNotificationRowV1,
    AeatSyncWorkspaceOverviewRowV1,
    AeatSyncWorkspaceZoneStateV1,
)
from cadrumo.application.ledger.workspace import (
    LedgerInvoiceReconciliationRefV1,
    LedgerLinkInconsistencyRefV1,
    LedgerWorkspaceAreaStateV1,
    LedgerWorkspaceEntryRefV1,
)
from cadrumo.application.modelo.declaration_summary import DeclarationSummaryState
from cadrumo.application.modelo.declarations_calendar import (
    DeclarationsCalendarSourceStateV1,
)
from cadrumo.application.modelo.declarations_workspace_contracts import (
    DeclarationsLifecycleKind,
    DeclarationsWorkspaceZoneStateV1,
)
from cadrumo.application.modelo.work_form_declaration_facts import ModeloFormResultDirection
from cadrumo.application.operator_actions.models import ActionReference
from cadrumo.application.overview.calendar_models import (
    OverviewAeatSubmissionState,
    OverviewCalendarEntrySource,
    OverviewCalendarRange,
    OverviewCalendarScope,
    OverviewFilingStatus,
    OverviewLocalFilingState,
    OverviewPeriodState,
    days_until_close,
    deadline_scopes,
    decide_filing_status,
    require_decided_derivations,
)
from cadrumo.application.overview.coverage import ObligationCoverageReport
from cadrumo.application.overview.home import (
    HomeAccountSession,
    HomeDeclarationState,
    HomeLedgerReadiness,
    HomeZoneState,
)
from cadrumo.application.search.workbench import WorkbenchDestinationAdmission
from cadrumo.application.workbench_generation_contracts import (
    WorkbenchGenerationAvailability,
)
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.result_disposition import ResultDisposition
from cadrumo.domain.calculations.registry.applicability_models import ApplicabilityVerdict
from cadrumo.domain.deadlines.festivos import DeadlineHolidayCoverage
from cadrumo.domain.deadlines.models import ObligationStatus
from cadrumo.domain.iva.refund_eligibility import RefundEligibilityBasis, RefundEligibilityOutcome
from cadrumo.domain.modelos.calculation_revision import CalculationRevisionState
from cadrumo.domain.modelos.calculation_revision_sources import CalculationNoteFact
from cadrumo.domain.modelos.filing_record import (
    AeatConfirmationState,
    ExternalEvidenceKind,
    FilingDeclarationKind,
    FilingOrigin,
    ModeloRecordStatus,
)
from cadrumo.domain.modelos.ledger_filing_snapshot import FiledRegisterState
from cadrumo.domain.modelos.work_unit import WorkUnitState

from ..core.models import STRICT_FROZEN_CONFIG
from .modelo.reconciliation_evidence_kind import ModeloReconciliationEvidenceKind
from .modelo.reconciliation_records import ModeloReconciliationDiffKind
from .operations.public_period import PublicPeriod
from .user_profile.censal_observation import CensalObservation
from .workbench_generation_modelo_contracts import (
    PublicActionArgumentBinding,
    PublicModeloGenerationStateV1,
    PublicModeloWorkConditionalRecargoPreview,
)


class PublicWorkbenchGenerationV1(BaseModel):
    """Typed local-human workbench view of WorkbenchGenerationV1."""

    model_config = STRICT_FROZEN_CONFIG

    contract_version: Literal[1]
    assembled_at: datetime
    home: PublicHomeGenerationStateV1
    ledger: PublicLedgerGenerationStateV1
    declarations: PublicDeclarationsGenerationStateV1
    declarations_calendar: PublicDeclarationsCalendarGenerationResultV1
    aeat_sync: PublicAeatSyncGenerationResultV1
    modelo: PublicModeloGenerationStateV1
    search: PublicSearchGenerationStateV1
    ledger_admission: WorkbenchDestinationAdmission
    declarations_admission: WorkbenchDestinationAdmission
    aeat_sync_admission: WorkbenchDestinationAdmission


class PublicAeatSyncGenerationResultV1(BaseModel):
    """Typed local-human workbench view of AeatSyncGenerationResultV1."""

    model_config = STRICT_FROZEN_CONFIG

    availability: WorkbenchGenerationAvailability
    observed_at: datetime | None
    refusal: str | None
    projection: PublicAeatSyncWorkspaceProjectionV1 | None


class PublicAeatSyncWorkspaceProjectionV1(BaseModel):
    """Typed local-human workbench view of AeatSyncWorkspaceProjectionV1."""

    model_config = STRICT_FROZEN_CONFIG

    contract_version: int
    zones: tuple[AeatSyncWorkspaceZoneStateV1, ...]
    overview: tuple[AeatSyncWorkspaceOverviewRowV1, ...]
    census: tuple[AeatSyncWorkspaceCensusRowV1, ...]
    census_observation: CensalObservation | None
    filed_declarations: tuple[PublicAeatSyncWorkspaceFiledDeclarationRowV1, ...]
    notifications: tuple[AeatSyncWorkspaceNotificationRowV1, ...]
    evidence_comparison: tuple[PublicAeatSyncWorkspaceEvidenceComparisonRowV1, ...]
    reconciliation: tuple[PublicAeatSyncWorkspaceReconciliationRowV1, ...]


class PublicAeatSyncWorkspaceEvidenceComparisonRowV1(BaseModel):
    """Typed local-human workbench view of AeatSyncWorkspaceEvidenceComparisonRowV1."""

    model_config = STRICT_FROZEN_CONFIG

    supported_actions: tuple[ActionReference, ...]
    supported_operations: tuple[str, ...]
    modelo: str
    filing_year: int
    period: PublicPeriod
    local_state: AeatSyncSourceState
    aeat_state: AeatSyncSourceState
    local_observed_at: datetime | None
    aeat_observed_at: datetime | None
    discrepancy_kind: AeatSyncDiscrepancyKind
    local_value: str | None
    aeat_value: str | None


class PublicAeatSyncWorkspaceFiledDeclarationRowV1(BaseModel):
    """Typed local-human workbench view of AeatSyncWorkspaceFiledDeclarationRowV1."""

    model_config = STRICT_FROZEN_CONFIG

    supported_actions: tuple[ActionReference, ...]
    supported_operations: tuple[str, ...]
    modelo: str
    filing_year: int
    period: PublicPeriod
    local_filing_state: AeatSyncLocalFilingState
    local_filed_at: datetime | None
    aeat_observation_state: AeatSyncAeatObservationState
    aeat_observed_at: datetime | None
    justificante_state: AeatSyncJustificanteState
    justificante_observed_at: datetime | None


class PublicModeloReconciliationDiff(BaseModel):
    """Historical difference with its stored source and legal references."""

    model_config = STRICT_FROZEN_CONFIG
    field_name: str
    work_unit_value: str
    evidence_value: str
    kind: str
    diff_kind: ModeloReconciliationDiffKind
    legal_refs: tuple[str, ...]
    source_refs: tuple[str, ...]


class PublicAeatSyncWorkspaceReconciliationRowV1(BaseModel):
    """Typed local-human workbench view of AeatSyncWorkspaceReconciliationRowV1."""

    model_config = STRICT_FROZEN_CONFIG

    supported_actions: tuple[ActionReference, ...]
    supported_operations: tuple[str, ...]
    modelo: str
    filing_year: int
    period: PublicPeriod
    local_state: AeatSyncSourceState
    aeat_state: AeatSyncSourceState
    local_observed_at: datetime | None
    aeat_observed_at: datetime | None
    discrepancy_kind: AeatSyncDiscrepancyKind
    local_value: str | None
    aeat_value: str | None
    reconciliation_state: AeatSyncReconciliationState
    evidence_kind: ModeloReconciliationEvidenceKind | None
    diffs: tuple[PublicModeloReconciliationDiff, ...]
    advisory_count: int
    comparison_id: str | None
    calculation_revision_id: str | None
    work_unit_id: str | None
    evidence_id: str | None
    historical: bool


class PublicDeclarationsGenerationStateV1(BaseModel):
    """Typed local-human workbench view of DeclarationsGenerationStateV1."""

    model_config = STRICT_FROZEN_CONFIG

    availability: WorkbenchGenerationAvailability
    observed_at: datetime | None
    refusal: str | None
    projection: PublicDeclarationsWorkspaceProjectionV1 | None


class PublicDeclarationsWorkspaceProjectionV1(BaseModel):
    """Typed local-human workbench view of DeclarationsWorkspaceProjectionV1."""

    model_config = STRICT_FROZEN_CONFIG

    contract_version: int
    bucket_id: str
    zones: tuple[DeclarationsWorkspaceZoneStateV1, ...]
    declarations: tuple[PublicDeclarationsWorkspaceDeclarationRefV1, ...]
    calculation_revisions: tuple[PublicDeclarationsWorkspaceCalculationRevisionRefV1, ...]
    filings: tuple[PublicDeclarationsWorkspaceFilingRefV1, ...]
    lifecycle: tuple[PublicDeclarationsWorkspaceLifecycleRefV1, ...]
    creation_targets: tuple[PublicDeclarationTarget, ...]


class PublicDeclarationTarget(BaseModel):
    """Typed local-human workbench view of DeclarationTarget."""

    model_config = STRICT_FROZEN_CONFIG

    modelo: str
    period: PublicPeriod
    profile_requirements: tuple[str, ...]
    not_applicable_reason: str | None = None


class PublicDeclarationsWorkspaceCalculationRevisionRefV1(BaseModel):
    """Typed local-human workbench view of DeclarationsWorkspaceCalculationRevisionRefV1."""

    model_config = STRICT_FROZEN_CONFIG

    calculation_revision_id: str
    work_unit_id: str
    modelo: str
    filing_year: int
    period: PublicPeriod
    state: CalculationRevisionState
    created_at: datetime
    updated_at: datetime
    is_current: bool
    is_filed: bool


class PublicDeclarationsWorkspaceDeclarationRefV1(BaseModel):
    """Typed local-human workbench view of DeclarationsWorkspaceDeclarationRefV1."""

    model_config = STRICT_FROZEN_CONFIG

    work_unit_id: str
    modelo: str
    filing_year: int
    period: PublicPeriod
    state: WorkUnitState
    has_current_calculation: bool
    has_current_filing: bool
    settled_result: str | None
    summary: PublicDeclarationSummary | None


class PublicDeclarationSummary(BaseModel):
    """Typed local-human workbench view of DeclarationSummary."""

    model_config = STRICT_FROZEN_CONFIG

    state: DeclarationSummaryState
    blocking_count: int | None
    checked: bool
    result: PublicModeloFormResult | None
    is_correction: bool
    calculation_outdated: bool
    proven_zero_notes: tuple[CalculationNoteFact, ...]
    filed_before_grade_cap: bool
    technical_reason: str | None


class PublicRefundEligibility(BaseModel):
    """Typed local-human view of RefundEligibility: whether the IVA refund may be asked for, and why.

    ``legal_refs`` are the registry's declared references for the provisions the
    outcome rests on. A frontend renders the header's words; this carries the
    machine-readable outcome beside them so none of it is re-derived there.
    """

    model_config = STRICT_FROZEN_CONFIG

    outcome: RefundEligibilityOutcome
    basis: RefundEligibilityBasis
    legal_refs: tuple[str, ...]


class PublicModeloFormResult(BaseModel):
    """Typed local-human workbench view of ModeloFormResult."""

    model_config = STRICT_FROZEN_CONFIG

    casilla_id: str
    box: str | None
    value: str | None
    direction: ModeloFormResultDirection
    disposition: ResultDisposition | None
    election_may_change: bool
    refund_eligibility: PublicRefundEligibility | None


class PublicDeclarationsWorkspaceFilingRefV1(BaseModel):
    """Typed local-human workbench view of DeclarationsWorkspaceFilingRefV1."""

    model_config = STRICT_FROZEN_CONFIG

    filing_record_id: str
    work_unit_id: str
    calculation_revision_id: str
    modelo: str
    filing_year: int
    period: PublicPeriod
    filed_at: datetime
    local_status: ModeloRecordStatus
    origin: FilingOrigin
    confirmation: AeatConfirmationState
    declaration_kind: FilingDeclarationKind
    amends_filing_record_id: str | None
    superseded_by_filing_record_id: str | None
    member_nif: str | None
    evidence_kind: ExternalEvidenceKind | None


class PublicDeclarationsWorkspaceLifecycleRefV1(BaseModel):
    """Typed local-human workbench view of DeclarationsWorkspaceLifecycleRefV1."""

    model_config = STRICT_FROZEN_CONFIG

    fact_id: str
    work_unit_id: str
    modelo: str
    filing_year: int
    period: PublicPeriod
    occurred_at: datetime
    kind: DeclarationsLifecycleKind


class PublicDeclarationsCalendarGenerationResultV1(BaseModel):
    """Typed local-human workbench view of DeclarationsCalendarGenerationResultV1."""

    model_config = STRICT_FROZEN_CONFIG

    availability: WorkbenchGenerationAvailability
    observed_at: datetime | None
    refusal: str | None
    projection: PublicDeclarationsCalendarProjectionV1 | None


class PublicDeclarationsCalendarProjectionV1(BaseModel):
    """Typed local-human workbench view of DeclarationsCalendarProjectionV1."""

    model_config = STRICT_FROZEN_CONFIG

    contract_version: int
    as_of: date
    generated_at: datetime
    query_range: OverviewCalendarRange
    sources: tuple[DeclarationsCalendarSourceStateV1, ...]
    entries: tuple[PublicDeclarationsCalendarEntryRefV1, ...]
    coverage: ObligationCoverageReport
    suppressed_entries: tuple[PublicDeclarationsCalendarSuppressedEntryV1, ...]
    profile_questions: tuple[PublicDeclarationsCalendarProfileQuestionV1, ...]


class PublicDeclarationsCalendarProfileQuestionV1(BaseModel):
    """Typed local-human workbench view of DeclarationsCalendarProfileQuestionV1."""

    model_config = STRICT_FROZEN_CONFIG

    profile_field_path: str
    affected_modelos: tuple[str, ...]


class PublicDeclarationsCalendarEntryRefV1(BaseModel):
    """Typed local-human workbench view of DeclarationsCalendarEntryRefV1."""

    model_config = STRICT_FROZEN_CONFIG

    modelo: str
    filing_year: int
    period: PublicPeriod
    opens_on: date
    closes_on: date
    adjusted_closes_on: date
    shift_reason: str
    holiday_coverage: DeadlineHolidayCoverage
    payment_cutoff_on: date | None
    evaluated_on: date
    days_overdue: int | None
    legal_status: ObligationStatus
    user_state: OverviewPeriodState
    local_filing_state: OverviewLocalFilingState | None
    aeat_submission_state: OverviewAeatSubmissionState | None
    justificante_verified: bool | None
    evidence_conflicted: bool
    aeat_submitted_at: datetime | None
    aeat_reference_id: str | None
    aeat_needs_check: bool
    source: OverviewCalendarEntrySource
    conditional_recargo_preview: PublicModeloWorkConditionalRecargoPreview | None
    recovery_action: PublicDeclaredNextAction | None
    days_until_close: int | None
    filing_status: OverviewFilingStatus
    scopes: tuple[OverviewCalendarScope, ...]

    @model_validator(mode="after")
    def _derivations_are_decided(self) -> Self:
        require_decided_derivations(
            self,
            {
                "days_until_close": days_until_close(
                    adjusted_closes_on=self.adjusted_closes_on,
                    evaluated_on=self.evaluated_on,
                    holiday_coverage=self.holiday_coverage,
                ),
                "filing_status": decide_filing_status(
                    aeat_submission_state=self.aeat_submission_state,
                    local_filing_state=self.local_filing_state,
                    period_state=self.user_state,
                ),
                "scopes": deadline_scopes(
                    adjusted_closes_on=self.adjusted_closes_on,
                    evaluated_on=self.evaluated_on,
                    status=self.legal_status,
                    user_state=self.user_state,
                    aeat_evidence_withheld=self.aeat_submission_state is None,
                ),
            },
        )
        return self


class PublicDeclarationsCalendarSuppressedEntryV1(BaseModel):
    """Typed local-human workbench view of DeclarationsCalendarSuppressedEntryV1."""

    model_config = STRICT_FROZEN_CONFIG

    modelo: str
    filing_year: int
    period: PublicPeriod
    opens_on: date
    closes_on: date
    adjusted_closes_on: date
    verdict: ApplicabilityVerdict
    verdict_words: str
    verdict_words_language: OutputLanguage
    reason: str


class PublicHomeGenerationStateV1(BaseModel):
    """Typed local-human workbench view of HomeGenerationStateV1."""

    model_config = STRICT_FROZEN_CONFIG

    availability: WorkbenchGenerationAvailability
    observed_at: datetime | None
    refusal: str | None
    projection: PublicHomeProjectionV1 | None


class PublicHomeProjectionV1(BaseModel):
    """Typed local-human workbench view of HomeProjectionV1."""

    model_config = STRICT_FROZEN_CONFIG

    generated_at: datetime
    account: HomeAccountSession
    actions_state: HomeZoneState
    actions: tuple[PublicHomeNextAction, ...]
    declarations_state: HomeZoneState
    declarations: tuple[PublicHomeDeclarationResume, ...]
    ledger_state: HomeZoneState
    ledger: HomeLedgerReadiness | None
    agenda_state: HomeZoneState
    agenda_evidence_state: HomeZoneState
    agenda: tuple[PublicHomeAgendaEntry, ...]
    messages_state: HomeZoneState
    messages_requiring_attention: int | None


class PublicHomeNextAction(BaseModel):
    """Typed local-human workbench view of HomeNextAction."""

    model_config = STRICT_FROZEN_CONFIG

    rank: int
    action: PublicDeclaredNextAction
    reason_code: str
    modelo: str | None
    filing_year: int | None
    period: PublicPeriod | None
    action_words: str | None
    reason_words: str | None
    period_words: str | None
    modelo_words: str | None
    work_unit_id: str | None
    words_language: OutputLanguage | None


class PublicDeclaredNextAction(BaseModel):
    """Typed local-human workbench view of DeclaredNextAction."""

    model_config = STRICT_FROZEN_CONFIG

    action: ActionReference
    argument_bindings: tuple[PublicActionArgumentBinding, ...]


class PublicHomeAgendaEntry(BaseModel):
    """Typed local-human workbench view of HomeAgendaEntry."""

    model_config = STRICT_FROZEN_CONFIG

    modelo: str
    filing_year: int
    period: PublicPeriod
    due_on: date
    period_state: OverviewPeriodState
    local_filing_state: OverviewLocalFilingState
    aeat_submission_state: OverviewAeatSubmissionState
    due_on_text: str
    period_words: str
    words_language: OutputLanguage
    filing_status_words: str | None
    modelo_words: str | None
    due_words: str | None
    state_words: str | None
    work_unit_id: str | None
    filing_status: OverviewFilingStatus

    @model_validator(mode="after")
    def _filing_status_is_decided(self) -> Self:
        require_decided_derivations(
            self,
            {
                "filing_status": decide_filing_status(
                    aeat_submission_state=self.aeat_submission_state,
                    local_filing_state=self.local_filing_state,
                    period_state=self.period_state,
                )
            },
        )
        return self


class PublicHomeDeclarationResume(BaseModel):
    """Typed local-human workbench view of HomeDeclarationResume."""

    model_config = STRICT_FROZEN_CONFIG

    work_unit_id: str
    modelo: str
    filing_year: int
    period: PublicPeriod
    name: str
    state: HomeDeclarationState
    revision_id: str | None
    state_words: str | None
    period_words: str | None
    modelo_words: str | None
    words_language: OutputLanguage | None


class PublicLedgerGenerationStateV1(BaseModel):
    """Typed local-human workbench view of LedgerGenerationStateV1."""

    model_config = STRICT_FROZEN_CONFIG

    availability: WorkbenchGenerationAvailability
    observed_at: datetime | None
    refusal: str | None
    projection: PublicLedgerWorkspaceProjectionV1 | None


class PublicLedgerWorkspaceProjectionV1(BaseModel):
    """Typed local-human workbench view of LedgerWorkspaceProjectionV1."""

    model_config = STRICT_FROZEN_CONFIG

    contract_version: int
    bucket_id: str
    areas: tuple[LedgerWorkspaceAreaStateV1, ...]
    entries: tuple[LedgerWorkspaceEntryRefV1, ...]
    entry_total: NonNegativeInt
    invoice_reconciliations: tuple[LedgerInvoiceReconciliationRefV1, ...]
    link_inconsistencies: tuple[LedgerLinkInconsistencyRefV1, ...]
    affected_declarations: tuple[PublicLedgerAffectedDeclarationRefV1, ...]


class PublicLedgerAffectedDeclarationRefV1(BaseModel):
    """Typed local-human workbench view of LedgerAffectedDeclarationRefV1."""

    model_config = STRICT_FROZEN_CONFIG

    modelo: str
    filing_year: int
    period: PublicPeriod
    calculation_revision_id: str
    changed_count: int
    removed_count: int
    register_state: FiledRegisterState = FiledRegisterState.CURRENT
    register_change_count: int = 0
    invoice_state: FiledRegisterState = FiledRegisterState.CURRENT
    invoice_change_count: int = 0


class PublicSearchGenerationStateV1(BaseModel):
    """Search state only; private identity bases are rebuilt in the reader process."""

    model_config = STRICT_FROZEN_CONFIG

    availability: WorkbenchGenerationAvailability
    observed_at: datetime | None
    refusal: str | None


PublicWorkbenchGenerationV1.model_rebuild()
