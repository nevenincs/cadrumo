"""Typed DTOs for the overview calendar read model.

The models separate legal obligation rows
(:class:`OverviewCalendarEntry`), observed local events
(:class:`OverviewCalendarEvent`), and filing evidence
(:class:`OverviewCalendarFilingEvidence`). Filing evidence keeps
:class:`OverviewLocalFilingState` distinct from
:class:`OverviewAeatSubmissionState` so local readiness, AEAT submission,
and justificante verification remain auditable independent axes.

These DTOs are consumed by :func:`application.overview.calendar.build_overview_calendar`
and serialized by the overview CLI payload layer. Period-bearing models hydrate
serialized :class:`~core.period.Period` values back into typed periods so merge
keys stay aligned with the registry-token authority.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Literal, Protocol, Self, runtime_checkable

from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    NonNegativeInt,
    PlainSerializer,
    computed_field,
    model_validator,
)

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.filing_year import FilingYear
from ...core.identity.aeat_csv import AeatCsv
from ...core.identity.hex_ids import CalculationRevisionId, FilingRecordId, SnapshotId, WorkUnitId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.notificacion_estado_servicio import NotificacionEstadoServicio
from ...core.period import Period
from ...core.post_filing_event import PostFilingEventKind
from ...core.prose_elision import ElidedProse
from ...core.source_locator import SourceUrl
from ...core.time.date_range import validate_inclusive_date_range
from ...domain.calculations.registry.applicability_models import ApplicabilityVerdict, TaxpayerModelFact
from ...domain.calculations.registry.ids import RevisionId
from ...domain.deadlines.festivos import DeadlineHolidayCoverage, HolidayJurisdiction
from ...domain.deadlines.models import ObligationStatus, Recovery
from ..operator_actions.models import DeclaredNextAction
from .coverage import ObligationCoverageReport
from .suppressed_verdict_words import SUPPRESSING_VERDICTS


def _hydrate_calendar_period(value: object) -> object:
    """Hydrate a calendar JSON period string into :class:`~core.period.Period`."""
    if isinstance(value, str):
        return Period.from_string(value)
    return value


def _serialize_calendar_period(value: Period) -> str:
    """Render a typed calendar period for JSON serialization."""
    return str(value)


_CalendarPeriod = Annotated[
    Period,
    BeforeValidator(_hydrate_calendar_period),
    PlainSerializer(_serialize_calendar_period, return_type=str),
]


class OverviewPeriodState(StrEnum):
    """Closed user-facing state derived from deadline obligation status."""

    DUE = "due"
    LATE = "late"
    FILED = "filed"
    UNKNOWN = "unknown"


class OverviewCensoEnrolmentState(StrEnum):
    """Live Modelo 036 / censo provenance state for one calendar obligation."""

    NOT_CHECKED = "not_checked"
    NOT_REQUIRED = "not_required"
    UNVERIFIED = "unverified"
    VERIFIED = "verified"


class OverviewCalendarEntrySource(StrEnum):
    """Origin of one overview calendar row."""

    REGISTRY_DEADLINE = "registry_deadline"
    LOCAL_WORK_UNIT = "local_work_unit"


class OverviewLocalFilingState(StrEnum):
    """Local application-side filing axis for one calendar obligation.

    These values describe the application's internal filing lifecycle only.
    They are intentionally separate from :class:`OverviewAeatSubmissionState`
    so a ready or imported local record cannot imply official AEAT submission.
    """

    NOT_READY_TO_FILE = "not_ready_to_file"
    READY_TO_FILE = "ready_to_file"
    EXTERNAL_BASELINE_IMPORTED = "external_baseline_imported"


OverviewLocalFilingStateValue = Literal[
    OverviewLocalFilingState.NOT_READY_TO_FILE,
    OverviewLocalFilingState.READY_TO_FILE,
    OverviewLocalFilingState.EXTERNAL_BASELINE_IMPORTED,
]
"""The local filing lifecycle where a CLI payload must accept the plain token.

Rooted in the enum above rather than respelled; the separation from
:class:`OverviewAeatSubmissionState` that the enum's own docstring insists on is
preserved exactly, because this literal admits only these three members.
"""


class OverviewAeatSubmissionState(StrEnum):
    """Observed AEAT-side submission evidence for one calendar obligation.

    :attr:`OverviewAeatSubmissionState.NOT_OBSERVED` is the default until
    already-loaded official evidence proves a submitted, accepted, or
    justificante-verified state. Overview calendar commands never create this
    evidence by contacting AEAT.
    """

    NOT_OBSERVED = "not_observed"
    SUBMITTED_OBSERVED = "submitted_observed"
    ACCEPTED = "accepted"
    JUSTIFICANTE_VERIFIED = "justificante_verified"


class OverviewFilingStatus(StrEnum):
    """The one filing status a calendar row states, decided from its evidence axes.

    AEAT evidence outranks the local record and the local record outranks the
    deadline, so a row never repeats a claim a stronger source already settled.
    A local record never claims AEAT: ``recorded_locally`` says the application
    holds a filing record that AEAT has not been observed to confirm.
    ``evidence_withheld`` is a period its evidence shows filed, read where that
    evidence is withheld, so it claims neither an AEAT submission nor a local
    record.
    """

    RECEIPT_VERIFIED = "receipt_verified"
    ACCEPTED = "accepted"
    SUBMITTED = "submitted"
    IMPORTED = "imported"
    RECORDED_LOCALLY = "recorded_locally"
    EVIDENCE_WITHHELD = "evidence_withheld"
    DUE = "due"
    OVERDUE = "overdue"
    UNKNOWN = "unknown"


_FILING_STATUS_FOR_AEAT_STATE: MappingProxyType[OverviewAeatSubmissionState, OverviewFilingStatus] = MappingProxyType(
    {
        OverviewAeatSubmissionState.JUSTIFICANTE_VERIFIED: OverviewFilingStatus.RECEIPT_VERIFIED,
        OverviewAeatSubmissionState.ACCEPTED: OverviewFilingStatus.ACCEPTED,
        OverviewAeatSubmissionState.SUBMITTED_OBSERVED: OverviewFilingStatus.SUBMITTED,
    },
)
_FILING_STATUS_FOR_PERIOD_STATE: MappingProxyType[OverviewPeriodState, OverviewFilingStatus] = MappingProxyType(
    {
        OverviewPeriodState.DUE: OverviewFilingStatus.DUE,
        OverviewPeriodState.LATE: OverviewFilingStatus.OVERDUE,
        OverviewPeriodState.UNKNOWN: OverviewFilingStatus.UNKNOWN,
        OverviewPeriodState.FILED: OverviewFilingStatus.EVIDENCE_WITHHELD,
    },
)


def decide_filing_status(
    *,
    aeat_submission_state: OverviewAeatSubmissionState | None,
    local_filing_state: OverviewLocalFilingState | None,
    period_state: OverviewPeriodState,
) -> OverviewFilingStatus:
    """Decide the one filing status of a row from its AEAT, local and deadline axes.

    A period is FILED only from a local filing record, which makes its local
    state ready or imported, or from AEAT evidence. So a FILED period with
    neither a local record nor an observed AEAT state is one whose evidence
    this read withholds, and it is said as that. ``None`` is an axis the read
    withholds; it states nothing.
    """
    aeat = None if aeat_submission_state is None else _FILING_STATUS_FOR_AEAT_STATE.get(aeat_submission_state)
    if aeat is not None:
        return aeat
    if local_filing_state is OverviewLocalFilingState.EXTERNAL_BASELINE_IMPORTED:
        return OverviewFilingStatus.IMPORTED
    if local_filing_state is OverviewLocalFilingState.READY_TO_FILE:
        return OverviewFilingStatus.RECORDED_LOCALLY
    return _FILING_STATUS_FOR_PERIOD_STATE[period_state]


class OverviewCalendarScope(StrEnum):
    """A calendar scope a row belongs to; a row belongs to every scope that holds for it."""

    PAST = "past"
    AHEAD = "ahead"
    UPCOMING = "upcoming"
    OVERDUE = "overdue"
    FILED = "filed"
    EVIDENCE_UNKNOWN = "evidence_unknown"


def deadline_scopes(
    *,
    adjusted_closes_on: date,
    evaluated_on: date,
    status: ObligationStatus,
    user_state: OverviewPeriodState,
    aeat_evidence_withheld: bool = False,
) -> tuple[OverviewCalendarScope, ...]:
    """The deadline scopes a row belongs to on ``evaluated_on``, in declaration order.

    An unknown close is only bounded below by its nominal date, so its window
    is not known to have closed and the row is not past; it is ahead only
    while that earliest date is on or after ``evaluated_on``. Any row whose
    close is on or after ``evaluated_on`` is ahead, whatever its state. Overdue needs both a
    passed close and the overdue posture; upcoming needs an open close and a
    due posture. A row whose AEAT evidence the read withholds is also in
    ``evidence_unknown``.
    """
    closed = adjusted_closes_on < evaluated_on
    held = {
        OverviewCalendarScope.PAST: closed and status is not ObligationStatus.UNKNOWN,
        OverviewCalendarScope.AHEAD: not closed,
        OverviewCalendarScope.UPCOMING: not closed and user_state is OverviewPeriodState.DUE,
        OverviewCalendarScope.OVERDUE: closed and user_state is OverviewPeriodState.LATE,
        OverviewCalendarScope.FILED: user_state is OverviewPeriodState.FILED,
        OverviewCalendarScope.EVIDENCE_UNKNOWN: aeat_evidence_withheld,
    }
    return tuple(scope for scope in OverviewCalendarScope if held.get(scope, False))


_ATTENTION_RANK: MappingProxyType[OverviewPeriodState, int] = MappingProxyType(
    {
        OverviewPeriodState.LATE: 0,
        OverviewPeriodState.DUE: 1,
        OverviewPeriodState.UNKNOWN: 2,
        OverviewPeriodState.FILED: 3,
    }
)


def calendar_list_order_key(
    *,
    adjusted_closes_on: date,
    status: ObligationStatus,
    modelo: str,
    period: str,
    local_work_unit_id: str | None,
) -> tuple[int, int, bool, date, str, str, str]:
    """The calendar's served order: by the month a window closes in, known closes first, then date and identity.

    An unknown close sorts by its earliest date only as a steady order, after
    the known closes of its month.
    """
    return (
        adjusted_closes_on.year,
        adjusted_closes_on.month,
        status is ObligationStatus.UNKNOWN,
        adjusted_closes_on,
        modelo,
        period,
        local_work_unit_id or "",
    )


def calendar_attention_order_key(
    *,
    adjusted_closes_on: date,
    status: ObligationStatus,
    user_state: OverviewPeriodState,
    modelo: str,
    period: str,
    local_work_unit_id: str | None,
) -> tuple[int, bool, date, str, str, str]:
    """The order rows need the operator in: late, due, unknown, filed; then known closes first, date and identity."""
    return (
        _ATTENTION_RANK[user_state],
        status is ObligationStatus.UNKNOWN,
        adjusted_closes_on,
        modelo,
        period,
        local_work_unit_id or "",
    )


def days_until_close(
    *, adjusted_closes_on: date, evaluated_on: date, holiday_coverage: DeadlineHolidayCoverage
) -> int | None:
    """Signed days from ``evaluated_on`` to the effective close: 0 on the closing day, negative once past.

    ``None`` when the close is unknown, because its date is only the earliest
    it can close.
    """
    if holiday_coverage is DeadlineHolidayCoverage.CALENDAR_UNAVAILABLE:
        return None
    return (adjusted_closes_on - evaluated_on).days


def require_decided_derivations(model: BaseModel, decided: Mapping[str, object]) -> None:
    """Refuse a public row whose stored derivations differ from what its own fields decide.

    A public row stores its decided values (a public operation model carries no
    computed output), so a reader or producer can never supply its own.
    """
    for name, value in decided.items():
        if getattr(model, name) != value:
            raise ValueError(f"{type(model).__name__} serves a {name} it does not decide")


_USER_STATE_FOR_OBLIGATION_STATUS: MappingProxyType[ObligationStatus, OverviewPeriodState] = MappingProxyType(
    {
        ObligationStatus.UPCOMING: OverviewPeriodState.DUE,
        ObligationStatus.DUE_SOON: OverviewPeriodState.DUE,
        ObligationStatus.DUE_TODAY: OverviewPeriodState.DUE,
        ObligationStatus.OVERDUE: OverviewPeriodState.LATE,
        ObligationStatus.FILED: OverviewPeriodState.FILED,
        ObligationStatus.NOT_APPLICABLE: OverviewPeriodState.UNKNOWN,
        ObligationStatus.UNKNOWN: OverviewPeriodState.UNKNOWN,
    },
)

OverviewAeatSubmissionStateValue = Literal[
    OverviewAeatSubmissionState.NOT_OBSERVED,
    OverviewAeatSubmissionState.SUBMITTED_OBSERVED,
    OverviewAeatSubmissionState.ACCEPTED,
    OverviewAeatSubmissionState.JUSTIFICANTE_VERIFIED,
]
"""The same vocabulary in the form a payload boundary can accept.

A bare enum under strict validation refuses the plain token a serialised payload
carries, and a coercing annotation cannot be used on a surface that forbids a
customised core schema. A literal over the enum's own members accepts the token and
adds no hook. Rooted in the vocabulary above, so a member added there reaches this
form too.
"""


def user_state_for(obligation_status: ObligationStatus) -> OverviewPeriodState:
    """Return the :class:`OverviewPeriodState` for a deadline engine status."""
    return _USER_STATE_FOR_OBLIGATION_STATUS[obligation_status]


@runtime_checkable
class _CalendarJustificanteStateCarrier(Protocol):
    """Fields governed by the calendar justificante evidence invariant."""

    aeat_submission_state: OverviewAeatSubmissionState | None
    justificante_verified: bool | None
    verified_justificante_csv: AeatCsv | None


class _CalendarJustificanteStateInvariant(BaseModel):
    """Enforce the shared AEAT submission and justificante evidence invariant."""

    @model_validator(mode="after")
    def _enforce_justificante_state_consistency(self) -> Self:
        if not isinstance(self, _CalendarJustificanteStateCarrier):
            raise ValueError("calendar justificante invariant requires the governed evidence fields")
        value = self
        if value.aeat_submission_state is None and value.justificante_verified is None:
            return self
        if value.aeat_submission_state is OverviewAeatSubmissionState.JUSTIFICANTE_VERIFIED:
            if value.justificante_verified is not True:
                raise ValueError(
                    "justificante_verified must be true when aeat_submission_state is justificante_verified",
                )
            if value.verified_justificante_csv is None:
                raise ValueError(
                    "verified_justificante_csv is required when justificante_verified is true",
                )
            return self
        if value.justificante_verified is True:
            raise ValueError(
                "justificante_verified cannot be true unless aeat_submission_state is justificante_verified",
            )
        if value.verified_justificante_csv is not None:
            raise ValueError(
                "verified_justificante_csv cannot be set unless aeat_submission_state is justificante_verified",
            )
        return self


class OverviewCalendarRange(BaseModel):
    """Inclusive date window for the ``overview calendar`` query.

    :func:`application.overview.calendar.build_overview_calendar` expands the
    window to the covered filing years and filters legal obligation rows back to
    this inclusive range.
    """

    model_config = STRICT_FROZEN_CONFIG

    from_date: date
    to_date: date

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _enforce_window_order(self) -> OverviewCalendarRange:
        validate_inclusive_date_range(self.from_date, self.to_date)
        return self

    def covered_years(self) -> tuple[int, ...]:
        """Every filing year this range can touch, including the prior one.

        The year before the range start is included because a filing window
        opens in the year after the period it covers.
        """
        earliest = self.from_date.year - 1
        return tuple(range(earliest, self.to_date.year + 1))

    def covers(self, candidate: date) -> bool:
        """Whether *candidate* falls inside this range, both ends included."""
        return self.from_date <= candidate <= self.to_date


class OverviewAeatEvidenceConcern(StrEnum):
    """A register observation that cannot establish current completion."""

    INACTIVE_REGISTER = "inactive_register"
    UNKNOWN_REGISTER = "unknown_register"


class OverviewCalendarFilingEvidence(_CalendarJustificanteStateInvariant):
    """Filing evidence attached to one legal calendar obligation.

    The local fields describe the application's filing-record axis; the
    AEAT fields describe observed submission evidence from persisted official
    sources. Validators require ``justificante_verified`` and
    ``verified_justificante_csv`` to agree exactly with
    :attr:`OverviewAeatSubmissionState.JUSTIFICANTE_VERIFIED`, preventing a
    malformed event from claiming receipt verification without CSV evidence.
    """

    model_config = STRICT_FROZEN_CONFIG

    modelo: str | None = Field(default=None, min_length=1, max_length=16)
    filing_year: FilingYear | None = None
    period: _CalendarPeriod | None = None
    local_filing_state: OverviewLocalFilingState = OverviewLocalFilingState.NOT_READY_TO_FILE
    local_filing_record_id: FilingRecordId | None = None
    local_calculation_revision_id: CalculationRevisionId | None = None
    local_filed_at: datetime | None = None
    aeat_submission_state: OverviewAeatSubmissionState = OverviewAeatSubmissionState.NOT_OBSERVED
    aeat_submitted_at: datetime | None = None
    aeat_reference_id: str | None = Field(default=None, min_length=1, max_length=128)
    aeat_snapshot_id: SnapshotId | None = None
    aeat_evidence_kind: str | None = Field(default=None, min_length=1, max_length=64)
    aeat_evidence_conflict_reference_ids: tuple[str, ...] = Field(default_factory=tuple)
    aeat_evidence_concerns: tuple[OverviewAeatEvidenceConcern, ...] = ()
    verified_justificante_csv: AeatCsv | None = None
    justificante_required: bool = True
    justificante_verified: bool = False
    evidence_source: str | None = Field(default=None, min_length=1, max_length=64)

    @property
    def aeat_filed(self) -> bool:
        """An active official filing completes its obligation independently of receipt linkage."""
        return (
            self.aeat_submission_state is not OverviewAeatSubmissionState.NOT_OBSERVED
            and not self.aeat_evidence_conflict_reference_ids
            and not self.aeat_evidence_concerns
        )


class OverviewCalendarEntry(BaseModel):
    """One legal ``(modelo, period)`` row in the calendar view.

    The deadline fields mirror :class:`~domain.deadlines.models.ModeloDeadline`.
    The optional :class:`OverviewCalendarFilingEvidence` row attaches local and
    AEAT evidence without changing the legal deadline status from the deadline
    engine.

    A row whose status is :attr:`~domain.deadlines.models.ObligationStatus.UNKNOWN`
    is a projected window whose close is unknown: ``closes_on`` and
    ``adjusted_closes_on`` both hold its nominal close, a lower bound the close
    is never earlier than, its holiday coverage is ``CALENDAR_UNAVAILABLE``, and
    it carries no payment cutoff, overdue age or recovery.
    """

    model_config = STRICT_FROZEN_CONFIG

    modelo: str = Field(min_length=1, max_length=16)
    period: _CalendarPeriod
    opens_on: date
    closes_on: date
    adjusted_closes_on: date
    shift_reason: str = Field(min_length=1, max_length=64)
    holiday_refs: tuple[str, ...] = Field(default_factory=tuple)
    jurisdictions: tuple[HolidayJurisdiction, ...] = Field(default_factory=tuple)
    holiday_coverage: DeadlineHolidayCoverage
    payment_cutoff_on: date | None = None
    evaluated_on: date
    days_overdue: NonNegativeInt | None = None
    status: ObligationStatus
    user_state: OverviewPeriodState
    recovery: Recovery | None = None
    recovery_action: DeclaredNextAction | None = Field(default=None, exclude=True)
    filing_year: FilingYear | None = None
    censo_enrolment_state: OverviewCensoEnrolmentState = OverviewCensoEnrolmentState.NOT_CHECKED
    filing_evidence: OverviewCalendarFilingEvidence = Field(default_factory=lambda: OverviewCalendarFilingEvidence())
    source: OverviewCalendarEntrySource = OverviewCalendarEntrySource.REGISTRY_DEADLINE
    local_work_unit_id: WorkUnitId | None = None
    local_work_unit_name: str | None = Field(default=None, min_length=1, max_length=256)
    local_work_unit_revision_id: RevisionId | None = Field(default=None, min_length=1, max_length=128)

    @computed_field
    @property
    def days_until_close(self) -> int | None:
        """Signed days to the effective close; ``None`` while the close is unknown."""
        return days_until_close(
            adjusted_closes_on=self.adjusted_closes_on,
            evaluated_on=self.evaluated_on,
            holiday_coverage=self.holiday_coverage,
        )

    @computed_field
    @property
    def filing_status(self) -> OverviewFilingStatus:
        """The one filing status this row states."""
        return decide_filing_status(
            aeat_submission_state=self.filing_evidence.aeat_submission_state,
            local_filing_state=self.filing_evidence.local_filing_state,
            period_state=self.user_state,
        )

    @computed_field
    @property
    def scopes(self) -> tuple[OverviewCalendarScope, ...]:
        """The deadline scopes this row belongs to on its evaluation date."""
        return deadline_scopes(
            adjusted_closes_on=self.adjusted_closes_on,
            evaluated_on=self.evaluated_on,
            status=self.status,
            user_state=self.user_state,
        )

    @model_validator(mode="after")
    def _enforce_window_order(self) -> OverviewCalendarEntry:
        if self.opens_on > self.closes_on:
            raise ValueError(f"OverviewCalendarEntry.opens_on ({self.opens_on}) is after closes_on ({self.closes_on})")
        if self.payment_cutoff_on is not None and self.payment_cutoff_on > self.closes_on:
            raise ValueError(
                f"OverviewCalendarEntry.payment_cutoff_on ({self.payment_cutoff_on}) "
                f"is after closes_on ({self.closes_on})",
            )
        if self.adjusted_closes_on < self.closes_on:
            raise ValueError(
                f"OverviewCalendarEntry.adjusted_closes_on ({self.adjusted_closes_on}) "
                f"precedes closes_on ({self.closes_on}); the shift rule may only move "
                f"a deadline forward.",
            )
        return self

    @model_validator(mode="after")
    def _enforce_holiday_coverage_consistency(self) -> OverviewCalendarEntry:
        unevaluated = self.holiday_coverage in (
            DeadlineHolidayCoverage.NOT_SHIFTED,
            DeadlineHolidayCoverage.CALENDAR_UNAVAILABLE,
        )
        if unevaluated and self.adjusted_closes_on != self.closes_on:
            raise ValueError("OverviewCalendarEntry cannot shift a deadline its holiday coverage did not evaluate")
        return self

    @model_validator(mode="after")
    def _enforce_unknown_close_consistency(self) -> OverviewCalendarEntry:
        if self.status is not ObligationStatus.UNKNOWN:
            return self
        if self.holiday_coverage is not DeadlineHolidayCoverage.CALENDAR_UNAVAILABLE:
            raise ValueError("OverviewCalendarEntry with an unknown close must report the calendar as unavailable")
        if self.payment_cutoff_on is not None or self.recovery is not None:
            raise ValueError("OverviewCalendarEntry with an unknown close carries no payment cutoff or recovery")
        return self

    @model_validator(mode="after")
    def _enforce_user_state_consistency(self) -> OverviewCalendarEntry:
        expected = _USER_STATE_FOR_OBLIGATION_STATUS[self.status]
        if self.user_state is not expected:
            raise ValueError(
                f"OverviewCalendarEntry.user_state ({self.user_state}) "
                f"disagrees with engine status mapping ({expected})",
            )
        return self

    @model_validator(mode="after")
    def _enforce_overdue_age_consistency(self) -> OverviewCalendarEntry:
        expected = max(0, (self.evaluated_on - self.adjusted_closes_on).days)
        if self.status is ObligationStatus.OVERDUE:
            if self.days_overdue != expected or expected == 0:
                raise ValueError("OverviewCalendarEntry.days_overdue must measure the effective overdue deadline")
        elif self.days_overdue is not None:
            raise ValueError("OverviewCalendarEntry.days_overdue is only valid for an overdue obligation")
        return self

    @model_validator(mode="after")
    def _enforce_recovery_action_consistency(self) -> OverviewCalendarEntry:
        if (self.recovery is None) != (self.recovery_action is None):
            raise ValueError("OverviewCalendarEntry recovery and recovery_action must be present together")
        return self


class OverviewCalendarEventType(StrEnum):
    """Observed event categories shown alongside legal filing windows."""

    FILING = "filing"
    MESSAGE = "message"


OverviewCalendarEventTypeValue = Literal[
    OverviewCalendarEventType.FILING,
    OverviewCalendarEventType.MESSAGE,
]
"""The same event categories for a CLI payload field."""


#: The calendar-event ``summary`` annotation: elides rather than refusing.
#:
#: Built by interpolating a modelo label and its period into a sentence, so an
#: unusually long obligation label is enough to cross the cap. Refusing would
#: fail the whole calendar read over one event's wording.
_EventSummary = Annotated[str, ElidedProse(256)]


class OverviewCalendarEvent(_CalendarJustificanteStateInvariant):
    """One observed local event attached to an overview calendar range.

    Filing events may carry :class:`OverviewAeatSubmissionState` when a
    persisted snapshot already observed it. Messages and unverified filings
    remain event-only observations and do not imply
    :class:`OverviewCalendarFilingEvidence` or receipt verification.

    ``post_filing_kind`` carries the fine-grained
    :class:`~core.post_filing_event.PostFilingEventKind` procedural category (requerimiento,
    propuesta de liquidación, diligencia de embargo, …) classified from the
    pulled notification / expediente, so the coarse ``event_type`` axis does not
    collapse a demand for documents and an informational comunicación onto the
    same ``message`` row.

    ``notificacion_estado_servicio`` carries the orthogonal
    :class:`~core.notificacion_estado_servicio.NotificacionEstadoServicio` service state — whether the
    notification is still inside its Ley 39/2015 art. 43.2 window, was accessed,
    or has lapsed into rechazo tácito and is therefore legally served. It is
    populated only for ``message`` rows projected from notification snapshots,
    where a ``fecha de notificación`` and an access flag exist to compute it
    from; every other event source leaves it ``None``.

    ``notified_not_before`` is the earliest day a notification still waiting at
    AEAT can count as notified. It is a lower bound, never a proven date.
    """

    model_config = STRICT_FROZEN_CONFIG

    event_type: OverviewCalendarEventType
    post_filing_kind: PostFilingEventKind | None = None
    notificacion_estado_servicio: NotificacionEstadoServicio | None = None
    notified_not_before: date | None = None
    event_date: date
    source: str = Field(min_length=1, max_length=64)
    summary: _EventSummary
    reference_id: str = Field(min_length=1, max_length=128)
    snapshot_id: SnapshotId | None = None
    modelo: str | None = Field(default=None, min_length=1, max_length=16)
    filing_year: FilingYear | None = None
    period: _CalendarPeriod | None = None
    status: str | None = Field(default=None, max_length=64)
    source_url: SourceUrl | None = None
    authenticated_identity: str | None = Field(default=None, max_length=32, exclude=True)
    aeat_submission_state: OverviewAeatSubmissionState | None = None
    aeat_submitted_at: datetime | None = None
    justificante_verified: bool | None = None
    verified_justificante_csv: AeatCsv | None = None

    @model_validator(mode="after")
    def _enforce_notification_service_state_on_message_events(self) -> OverviewCalendarEvent:
        """Reject a notification service state attached to a non-message event."""
        if self.notificacion_estado_servicio is not None and self.event_type is not OverviewCalendarEventType.MESSAGE:
            raise ValueError("notificacion_estado_servicio may only be set on message events")
        if (
            self.notified_not_before is not None
            and self.notificacion_estado_servicio is not NotificacionEstadoServicio.EN_PLAZO
        ):
            raise ValueError("notified_not_before may only be set on a notification still waiting")
        return self


class CalendarWarning(BaseModel):
    """One under-specified-profile warning attached to a calendar query.

    Attributes:
        code: Stable warning identity; for a profile-completeness gap this is
            the profile field's declared selector token.
        message: Locale key for the operator-facing explanation.
        fix_action: The catalogue action that answers this warning. It carries
            no command string and no CLI path: resolution against the live
            command surface belongs to the presentation boundary, which projects
            the resolved form onto this warning's envelope notice.

            It is excluded from serialization deliberately. An unresolved
            declaration on the wire would be a second, weaker statement of the
            same remedy the notice already carries fully resolved, and a remedy
            field inside a result payload is the shape the envelope contract
            reserves for the notice channel.
        affected_modelos: Obligation rows this gap can distort.
        profile_field_path: The dotted profile path of the one field whose
            answer settles this warning, so a surface opens that field rather
            than the profile as a whole; ``None`` when no single field does.
    """

    model_config = STRICT_FROZEN_CONFIG

    code: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=128)
    fix_action: DeclaredNextAction = Field(exclude=True)
    affected_modelos: tuple[str, ...] = Field(default=())
    profile_field_path: str | None = Field(default=None, min_length=1, max_length=128)


class CalendarCompleteness(BaseModel):
    """Breakdown of explicit profile values versus deadline-engine defaults."""

    model_config = STRICT_FROZEN_CONFIG

    explicitly_set_keys: tuple[str, ...] = Field(default=())
    defaulted_keys: tuple[str, ...] = Field(default=())
    computable_modelos: tuple[str, ...] = Field(default=())
    defaulted_modelos: tuple[str, ...] = Field(default=())


class SuppressedCalendarEntry(BaseModel):
    """One non-applicable obligation retained by ``--show-suppressed``.

    ``actions`` are the doors that move an undecided obligation on, the primary
    first and its alternatives after it. Like every calendar door they carry no
    command text and are excluded from plain serialization; the presentation
    boundary resolves them against the live command surface.
    """

    model_config = STRICT_FROZEN_CONFIG

    modelo: str = Field(min_length=1, max_length=16)
    period: _CalendarPeriod
    opens_on: date
    closes_on: date
    adjusted_closes_on: date
    verdict: ApplicabilityVerdict
    reason: str = Field(min_length=1)
    actions: tuple[DeclaredNextAction, ...] = Field(default=(), exclude=True)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _window_is_ordered(self) -> Self:
        if self.opens_on > self.adjusted_closes_on or self.closes_on > self.adjusted_closes_on:
            raise ValueError("a suppressed obligation's window closes before it opens")
        # A held-off row is served with the sentence of its verdict; one with
        # no sentence would fail the whole calendar read when it is projected,
        # so it is refused where it is built.
        if self.verdict not in SUPPRESSING_VERDICTS:
            raise ValueError("a suppressed obligation carries a verdict that holds nothing off the schedule")
        return self


class OverviewCalendar(BaseModel):
    """Result of an ``aeat app overview calendar`` query.

    ``entries`` contains legal filing windows, ``events`` contains additive
    local observations, and ``suppressed_entries`` preserves filtered
    applicability rows only when the caller explicitly requests them.
    ``coverage`` is the always-populated reconciliation of the full registry
    modelo set against ``entries``: its ``advised`` bucket names every filing
    obligation the surface would otherwise have silently dropped, so a machine
    consumer never has to infer coverage from the presence or absence of a row.
    """

    model_config = STRICT_FROZEN_CONFIG

    range: OverviewCalendarRange
    evaluated_on: date
    entries: tuple[OverviewCalendarEntry, ...]
    generated_at: datetime
    warnings: tuple[CalendarWarning, ...] = Field(default=())
    completeness: CalendarCompleteness = Field(default_factory=CalendarCompleteness)
    taxpayer_model_declared: bool = True
    incomplete_reason: str | None = None
    undeclared_profile_facts: tuple[TaxpayerModelFact, ...] = Field(default=())
    """Every profile fact the taxpayer model still lacks, each named by the profile path that answers it."""
    suppressed_entries: tuple[SuppressedCalendarEntry, ...] = Field(default=())
    events: tuple[OverviewCalendarEvent, ...] = Field(default=())
    coverage: ObligationCoverageReport = Field(default_factory=ObligationCoverageReport)

    @model_validator(mode="after")
    def _undeclared_facts_match_the_model(self) -> Self:
        if self.taxpayer_model_declared and self.undeclared_profile_facts:
            raise ValueError("a calendar with a declared taxpayer model names no undeclared profile fact")
        return self


class OverviewStatusReport(BaseModel):
    """Current active-profile readiness counters for ``overview status``.

    Produced from :class:`~application.state_projection_models.OperatorStateProjection`
    by :func:`application.overview.status_report.overview_status_report_from_projection`.
    """

    model_config = STRICT_FROZEN_CONFIG

    active_profile_name: str | None = None
    transactions: NonNegativeInt
    invoices: NonNegativeInt
    drafts: NonNegativeInt
    work_units: int = Field(default=0, ge=0)
    discarded_work_units: int = Field(default=0, ge=0)
    calculation_revisions: int = Field(default=0, ge=0)
    unreadable_rows: NonNegativeInt | None
    """Rows the current key cannot decrypt, or ``None`` when storage integrity was not checked."""
    filing_obligation_advisories: tuple[str, ...] = Field(default=())
    unsupported_work_create_modelos: tuple[str, ...] = Field(default=())
    sede_only_irnr_modelo: str | None = None
    """The IRNR income modelo the authority names for a non-resident profile, filed through the Sede only."""

    @model_validator(mode="after")
    def _sede_only_modelo_is_unsupported(self) -> Self:
        if self.sede_only_irnr_modelo is not None and (
            self.sede_only_irnr_modelo not in self.unsupported_work_create_modelos
        ):
            raise ValueError("a Sede-only IRNR modelo has no local work-create path")
        return self


__all__ = [
    "CalendarCompleteness",
    "CalendarWarning",
    "OverviewAeatSubmissionState",
    "OverviewCalendar",
    "OverviewCalendarEntry",
    "OverviewCalendarEntrySource",
    "OverviewCalendarEvent",
    "OverviewCalendarEventType",
    "OverviewCalendarFilingEvidence",
    "OverviewCalendarRange",
    "OverviewCalendarScope",
    "OverviewCensoEnrolmentState",
    "OverviewFilingStatus",
    "OverviewLocalFilingState",
    "OverviewPeriodState",
    "OverviewStatusReport",
    "SuppressedCalendarEntry",
    "calendar_attention_order_key",
    "calendar_list_order_key",
    "days_until_close",
    "deadline_scopes",
    "decide_filing_status",
    "require_decided_derivations",
    "user_state_for",
]
