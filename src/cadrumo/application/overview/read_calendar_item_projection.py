"""Validated item snapshots used by overview calendar projections."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Self

from pydantic import BaseModel, Field, NonNegativeInt, model_validator

from ...core.external_constants import OutputLanguage
from ...core.filing_year import FilingYear
from ...core.i18n.render import tr
from ...core.identity.hex_ids import CalculationRevisionId, FilingRecordId, SnapshotId, WorkUnitId
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.notificacion_estado_servicio import NotificacionEstadoServicio
from ...core.period import Period
from ...core.post_filing_event import PostFilingEventKind
from ...domain.calculations.registry.applicability_models import ApplicabilityVerdict
from ...domain.deadlines.festivos import DeadlineHolidayCoverage, HolidayJurisdiction
from ...domain.deadlines.models import ObligationStatus, RecargoBand, Recovery
from ..modelo.work_form_wording import period_words
from ..operations.error_detail import MAX_OPERATION_ERROR_WORDS_LENGTH, served_words_language
from ..operations.public_scalar import PublicDecimal
from .calendar_models import (
    CalendarWarning,
    OverviewAeatEvidenceConcern,
    OverviewAeatSubmissionState,
    OverviewCalendarEntry,
    OverviewCalendarEntrySource,
    OverviewCalendarEvent,
    OverviewCalendarEventType,
    OverviewCalendarFilingEvidence,
    OverviewCalendarScope,
    OverviewCensoEnrolmentState,
    OverviewFilingStatus,
    OverviewLocalFilingState,
    OverviewPeriodState,
    SuppressedCalendarEntry,
    days_until_close,
    deadline_scopes,
    decide_filing_status,
    require_decided_derivations,
)
from .filing_status_words import filing_status_words
from .pipeline_projection import PipelineNextActionSnapshot
from .suppressed_verdict_words import suppressed_verdict_words


def _period(value: str) -> Period:
    return Period.from_string(value)


class OverviewFilingEvidenceSnapshot(BaseModel):
    """Filing axes without raw identity or custom period serialization."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    modelo: str | None = None
    filing_year: FilingYear | None = None
    period: str | None = None
    local_filing_state: OverviewLocalFilingState
    local_filing_record_id: FilingRecordId | None = None
    local_calculation_revision_id: CalculationRevisionId | None = None
    local_filed_at: datetime | None = None
    aeat_submission_state: OverviewAeatSubmissionState
    aeat_submitted_at: datetime | None = None
    aeat_reference_id: str | None = None
    aeat_snapshot_id: SnapshotId | None = None
    aeat_evidence_kind: str | None = None
    aeat_evidence_conflict_reference_ids: tuple[str, ...] = ()
    aeat_evidence_concerns: tuple[OverviewAeatEvidenceConcern, ...] = ()
    verified_justificante_csv: str | None = None
    justificante_required: bool
    justificante_verified: bool
    evidence_source: str | None = None

    @model_validator(mode="after")
    def _canonical(self) -> Self:
        self.to_evidence()
        return self

    @classmethod
    def from_evidence(cls, value: OverviewCalendarFilingEvidence) -> Self:
        """Copy the canonical evidence axes without a whole aggregate."""
        return cls.model_validate(
            value.model_dump(mode="python", exclude={"period"})
            | {"period": str(value.period) if value.period else None}
        )

    def to_evidence(self) -> OverviewCalendarFilingEvidence:
        """Revalidate the filing evidence against canonical invariants."""
        return OverviewCalendarFilingEvidence.model_validate(
            self.model_dump(mode="python", exclude={"period"})
            | {"period": _period(self.period) if (self.period is not None and self.period) else None}
        )


class OverviewRecoveryBandSnapshot(BaseModel):
    """The displayed statutory recargo band, with canonical decimal text."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    id: str
    min_completed_months: NonNegativeInt
    max_completed_months: int | None
    surcharge_pct: PublicDecimal
    interest_applies: bool
    legal_ref: str

    @classmethod
    def from_band(cls, value: RecargoBand) -> Self:
        """Copy only the established recargo band fields."""
        return cls(
            id=value.id,
            min_completed_months=value.min_completed_months,
            max_completed_months=value.max_completed_months,
            surcharge_pct=PublicDecimal(decimal=str(value.surcharge_pct)),
            interest_applies=value.interest_applies,
            legal_ref=value.legal_ref,
        )

    def to_band(self) -> RecargoBand:
        """Restore canonical band validation for existing readback rendering."""
        return RecargoBand(
            id=self.id,
            min_completed_months=self.min_completed_months,
            max_completed_months=self.max_completed_months,
            surcharge_pct=Decimal(self.surcharge_pct.decimal),
            interest_applies=self.interest_applies,
            legal_ref=self.legal_ref,
        )


class OverviewRecoverySnapshot(BaseModel):
    """Read-only statutory recovery fact, without execution capability."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    still_filable: bool
    recargo_band: OverviewRecoveryBandSnapshot

    @classmethod
    def from_recovery(cls, value: Recovery) -> Self:
        """Capture the existing statutory recovery annotation."""
        return cls(
            still_filable=value.still_filable, recargo_band=OverviewRecoveryBandSnapshot.from_band(value.recargo_band)
        )

    def to_recovery(self) -> Recovery:
        """Restore the canonical annotation for existing text rendering."""
        return Recovery(still_filable=self.still_filable, recargo_band=self.recargo_band.to_band())


class OverviewCalendarEntrySnapshot(BaseModel):
    """One validated deadline row and its already-derived local observations."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    modelo: str
    period: str
    opens_on: date
    closes_on: date
    adjusted_closes_on: date
    shift_reason: str
    holiday_refs: tuple[str, ...]
    jurisdictions: tuple[HolidayJurisdiction, ...]
    holiday_coverage: DeadlineHolidayCoverage
    payment_cutoff_on: date | None
    evaluated_on: date
    days_overdue: NonNegativeInt | None
    status: ObligationStatus
    user_state: OverviewPeriodState
    recovery: OverviewRecoverySnapshot | None
    recovery_action: PipelineNextActionSnapshot | None
    filing_year: FilingYear | None
    censo_enrolment_state: OverviewCensoEnrolmentState
    filing_evidence: OverviewFilingEvidenceSnapshot
    source: OverviewCalendarEntrySource
    local_work_unit_id: WorkUnitId | None
    local_work_unit_name: str | None
    local_work_unit_revision_id: str | None
    profile_confirmation_required: bool = False
    missing_profile_information: tuple[str, ...] = ()
    filing_status_words: str = Field(min_length=1, max_length=MAX_OPERATION_ERROR_WORDS_LENGTH)
    filing_status_words_language: OutputLanguage
    period_words: str = Field(min_length=1, max_length=MAX_OPERATION_ERROR_WORDS_LENGTH)
    """The period as the declarations list names it, in ``filing_status_words_language``."""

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
                    aeat_submission_state=self.filing_evidence.aeat_submission_state,
                    local_filing_state=self.filing_evidence.local_filing_state,
                    period_state=self.user_state,
                ),
                "scopes": deadline_scopes(
                    adjusted_closes_on=self.adjusted_closes_on,
                    evaluated_on=self.evaluated_on,
                    status=self.status,
                    user_state=self.user_state,
                ),
            },
        )
        return self

    @model_validator(mode="after")
    def _canonical(self) -> Self:
        self.to_entry()
        return self

    @classmethod
    def from_entry(
        cls,
        value: OverviewCalendarEntry,
        *,
        profile_confirmation_required: bool = False,
        missing_profile_information: tuple[str, ...] = (),
    ) -> Self:
        """Copy the canonical row while replacing its custom period and actions."""
        data = value.model_dump(
            mode="python",
            exclude={
                "period",
                "filing_evidence",
                "recovery",
                "recovery_action",
            },
        )
        language = served_words_language()
        return cls.model_validate(
            data
            | {
                "period": str(value.period),
                "filing_status_words": filing_status_words(value.filing_status, language),
                "filing_status_words_language": language,
                "period_words": period_words(value.period, language),
                "profile_confirmation_required": profile_confirmation_required,
                "missing_profile_information": missing_profile_information,
                "filing_evidence": OverviewFilingEvidenceSnapshot.from_evidence(value.filing_evidence),
                "recovery": OverviewRecoverySnapshot.from_recovery(value.recovery) if value.recovery else None,
                "recovery_action": PipelineNextActionSnapshot.from_action(value.recovery_action)
                if value.recovery_action
                else None,
            }
        )

    def to_entry(self) -> OverviewCalendarEntry:
        """Revalidate deadlines, user state, evidence and recovery consistency."""
        return OverviewCalendarEntry.model_validate(
            self.model_dump(
                mode="python",
                exclude={
                    "period",
                    "filing_evidence",
                    "recovery",
                    "recovery_action",
                    "profile_confirmation_required",
                    "missing_profile_information",
                    "filing_status_words",
                    "filing_status_words_language",
                    "period_words",
                    "days_until_close",
                    "filing_status",
                    "scopes",
                },
            )
            | {
                "period": _period(self.period),
                "filing_evidence": self.filing_evidence.to_evidence(),
                "recovery": self.recovery.to_recovery() if self.recovery else None,
                "recovery_action": self.recovery_action.to_action() if self.recovery_action else None,
            }
        )


class OverviewCalendarEventSnapshot(BaseModel):
    """Observed event fields currently emitted, excluding authenticated identity."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    event_type: OverviewCalendarEventType
    post_filing_kind: PostFilingEventKind | None
    notificacion_estado_servicio: NotificacionEstadoServicio | None
    notified_not_before: date | None
    event_date: date
    source: str
    summary: str
    reference_id: str
    snapshot_id: SnapshotId | None
    modelo: str | None
    filing_year: FilingYear | None
    period: str | None
    status: str | None
    source_url: str | None
    aeat_submission_state: OverviewAeatSubmissionState | None
    aeat_submitted_at: datetime | None
    justificante_verified: bool | None
    verified_justificante_csv: str | None

    @model_validator(mode="after")
    def _canonical(self) -> Self:
        self.to_event()
        return self

    @classmethod
    def from_event(cls, value: OverviewCalendarEvent) -> Self:
        """Capture one already-projected calendar event without raw identity."""
        return cls.model_validate(
            value.model_dump(mode="python", exclude={"period", "authenticated_identity"})
            | {"period": str(value.period) if value.period else None}
        )

    def to_event(self) -> OverviewCalendarEvent:
        """Restore the canonical event and AEAT evidence invariants."""
        return OverviewCalendarEvent.model_validate(
            self.model_dump(mode="python", exclude={"period"})
            | {"period": _period(self.period) if (self.period is not None and self.period) else None}
        )


class OverviewCalendarWarningSnapshot(BaseModel):
    """One grounded warning and its declared next action."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    code: str
    message: str
    fix_action: PipelineNextActionSnapshot
    affected_modelos: tuple[str, ...]
    # ``message`` is a locale key. A client that cannot render product keys
    # reads this sentence, rendered in the read's output language.
    text: str | None = None
    # The profile field whose answer settles the warning, which a surface
    # links the sentence to; ``None`` when no single field does.
    profile_field_path: str | None = None

    @classmethod
    def from_warning(cls, value: CalendarWarning) -> Self:
        """Preserve warning grounding and canonical action."""
        return cls(
            code=value.code,
            message=value.message,
            fix_action=PipelineNextActionSnapshot.from_action(value.fix_action),
            affected_modelos=value.affected_modelos,
            text=tr(value.message),
            profile_field_path=value.profile_field_path,
        )

    def to_warning(self) -> CalendarWarning:
        """Restore one canonical warning for localized output."""
        return CalendarWarning(
            code=self.code,
            message=self.message,
            fix_action=self.fix_action.to_action(),
            affected_modelos=self.affected_modelos,
            profile_field_path=self.profile_field_path,
        )


class OverviewSuppressedEntrySnapshot(BaseModel):
    """One explicitly requested row the calendar holds off its schedule.

    ``verdict_words`` is what the verdict means for the taxpayer, rendered by the
    worker in ``verdict_words_language``: a frontend shows it instead of wording
    a tax meaning of its own. ``reason`` is the registry's own wording and claims
    no language. An ``INCOMPLETE`` row says the calendar could not decide the
    obligation from the stored facts, which is neither owed nor excluded.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    modelo: str
    period: str
    opens_on: date
    closes_on: date
    adjusted_closes_on: date
    verdict: ApplicabilityVerdict
    verdict_words: str = Field(min_length=1, max_length=MAX_OPERATION_ERROR_WORDS_LENGTH)
    verdict_words_language: OutputLanguage
    reason: str
    actions: tuple[PipelineNextActionSnapshot, ...] = ()

    @classmethod
    def from_entry(cls, value: SuppressedCalendarEntry) -> Self:
        """Copy the registry-derived suppression verdict and its doors, worded in the worker's language."""
        language = served_words_language()
        return cls(
            modelo=value.modelo,
            period=str(value.period),
            opens_on=value.opens_on,
            closes_on=value.closes_on,
            adjusted_closes_on=value.adjusted_closes_on,
            verdict=value.verdict,
            verdict_words=suppressed_verdict_words(value.verdict, language),
            verdict_words_language=language,
            reason=value.reason,
            actions=tuple(PipelineNextActionSnapshot.from_action(action) for action in value.actions),
        )

    def to_entry(self) -> SuppressedCalendarEntry:
        """Revalidate the canonical suppressed obligation; the served words are presentation, not state."""
        return SuppressedCalendarEntry(
            modelo=self.modelo,
            period=_period(self.period),
            opens_on=self.opens_on,
            closes_on=self.closes_on,
            adjusted_closes_on=self.adjusted_closes_on,
            verdict=self.verdict,
            reason=self.reason,
            actions=tuple(action.to_action() for action in self.actions),
        )


__all__ = [
    "OverviewCalendarEntrySnapshot",
    "OverviewCalendarEventSnapshot",
    "OverviewCalendarWarningSnapshot",
    "OverviewFilingEvidenceSnapshot",
    "OverviewRecoveryBandSnapshot",
    "OverviewRecoverySnapshot",
    "OverviewSuppressedEntrySnapshot",
]
