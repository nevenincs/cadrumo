"""Calendar aggregation and evidence merge for the overview read model.

The facade composes a :class:`~cadrumo.domain.deadlines.models.Schedule` from
:class:`~cadrumo.domain.deadlines.models.TaxpayerProfile` facts and projects
already-loaded local state into :class:`OverviewCalendar` DTOs. Legal
obligation rows come from the deadline engine; observed
:class:`OverviewCalendarEvent` rows and :class:`OverviewCalendarFilingEvidence`
rows come from persisted Modelo records, local live-read snapshots, and
loaded justificante metadata supplied by the caller.

This module is local-only and pure with respect to I/O: it never starts a
live AEAT read and never verifies a justificante by fetching external
state. It only reconciles evidence the storage or CLI layer has already
loaded, preserving distinct :class:`OverviewLocalFilingState` and
:class:`OverviewAeatSubmissionState` axes.

See Also:
    :mod:`cadrumo.application.overview.calendar_models`
        Defines the calendar DTOs returned by these builders.
    :class:`~cadrumo.domain.deadlines.engine.DeadlineEngine`
        Deadline authority that produces the legal obligation schedule merged
        into the overview calendar.
    :func:`~cadrumo.application.overview.calendar_evidence.calendar_filing_evidence_from_sources`
        Pure evidence merge for local filing records, live captures,
        filed-declaration observations, and loaded justificante metadata.
    :class:`~cadrumo.application.live.justificante.JustificanteCaptureSnapshot`
        Persisted live justificante capture projected as AEAT-side evidence
        only when matching metadata is already loaded.
    :class:`~ModeloRecord`
        Local filing record projected on the local filing axis, separate from
        AEAT submission state.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING

from ...core.external_constants import OutputLanguage
from ...core.i18n.render import tr
from ...core.logging import get_logger
from ...core.modelo import Modelo
from ...core.time.clock import now
from ...domain.calculations.registry.applicability import (
    derive_modelo_applicability,
    taxpayer_model_is_declared,
    undeclared_taxpayer_model_facts,
)
from ...domain.calculations.registry.applicability_models import (
    ApplicabilityVerdict,
    ModeloApplicability,
    TaxpayerModelFact,
)
from ...domain.deadlines.domiciliation_cutoff import resolve_payment_cutoff
from ...domain.deadlines.effective_close import EffectiveFilingDeadline
from ...domain.deadlines.engine import DeadlineEngine, ScheduleProducer, public_effective_close
from ...domain.deadlines.errors import NoDeadlineWindowsError
from ...domain.deadlines.festivos import DeadlineHolidayCoverage
from ...domain.deadlines.models import (
    ModeloDeadline,
    ObligationStatus,
    Schedule,
    TaxpayerProfile,
    UndeterminedObligation,
)
from ...domain.deadlines.plazo import resolve_filing_window
from ...domain.deadlines.recargo import build_recovery_for_overdue
from ...domain.modelos.work_unit import WorkUnit, WorkUnitState
from ..operator_actions.models import DeclaredNextAction
from .calendar_evidence import (
    calendar_entry_filing_evidence,
    calendar_events_with_filing_evidence,
)
from .calendar_models import (
    CalendarCompleteness,
    OverviewCalendar,
    OverviewCalendarEntry,
    OverviewCalendarEntrySource,
    OverviewCalendarEvent,
    OverviewCalendarFilingEvidence,
    OverviewCalendarRange,
    OverviewCensoEnrolmentState,
    OverviewLocalFilingState,
    SuppressedCalendarEntry,
    calendar_list_order_key,
    user_state_for,
)
from .calendar_warnings import (
    IVA_BLOCK_QUESTION_LOCALE_KEYS,
    PROFILE_FIELD_WARNING_LOCALE_KEYS,
    build_completeness_and_warnings,
    calendar_aeat_evidence_conflict_warnings,
    calendar_applicability_disagreement_warnings,
    calendar_censo_enrolment_state,
    calendar_censo_reconciliation_warnings,
    calendar_deadline_windows_unavailable_warnings,
    calendar_iva_block_unanswered_warnings,
    calendar_modelo_202_election_warnings,
    calendar_regime_incompatibility_warnings,
    calendar_unverified_justificante_warnings,
)
from .coverage import ObligationCoverageReport, build_obligation_coverage
from .modelo202_instalment import Modelo202InstalmentVerdict, modelo_202_instalment_verdict
from .next_actions import declare_next_action
from .suppressed_verdict_words import EXCLUDING_VERDICTS

if TYPE_CHECKING:
    from ...core.period import Period
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.deadlines.filing_window_projection import FilingWindowResolution
    from .applicability_evidence import FilingYearApplicabilityEvidence


_log = get_logger(__name__)

#: Every unanswered profile fact the calendar names is answered in the profile editor.
_PROFILE_EDIT_ACTION_ID = "operator.profile.edit"
_UNDETERMINED_IVA_WINDOW_REASON_LOCALE_KEY = "workspace.declarations.calendar.suppressed.verdict.incomplete"


def _window_intersects_range(
    opens_on: date,
    nominal_closes_on: date,
    *,
    modelo: str,
    calendar_range: OverviewCalendarRange,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Return whether [opens_on, effective close date] intersects the range.

    A nominal close date just before the range can move into it when it falls
    on a non-business day, so the row is placed by the effective date its
    entry will display. The effective date never precedes the nominal one, so
    it is only resolved when the nominal date alone would exclude the row.
    """
    if opens_on > calendar_range.to_date:
        return False
    if nominal_closes_on >= calendar_range.from_date:
        return True
    deadline = public_effective_close(nominal_closes_on, modelo=modelo, operation=operation)
    return deadline.closes_on >= calendar_range.from_date


def _started_period_reaches_range(
    period: Period,
    calendar_range: OverviewCalendarRange,
    *,
    started_by: date | None,
) -> bool:
    """Return whether ``period`` had begun by ``started_by`` and its own span reaches into the range.

    A period in progress is owed once it ends, whenever its filing window
    opens, so a calendar that keeps started periods lists it beside the
    windows already open. ``None`` keeps none: the range then reads filing
    windows alone. A period with no calendar span (an instalment or an
    event) is placed by its window only.
    """
    if started_by is None or not period.has_date_span():
        return False
    start = period.start_date
    return start <= started_by and start <= calendar_range.to_date and period.end_date >= calendar_range.from_date


def entry_intersects_range(
    obligation: ModeloDeadline,
    calendar_range: OverviewCalendarRange,
    *,
    operation: PinnedAuthorityOperation,
    started_by: date | None = None,
) -> bool:
    """Return whether ``obligation``'s filing window, to its effective close date, intersects the range.

    A window whose close is unknown keeps its nominal close as its effective
    one, the only close known for it. With ``started_by``, an obligation whose
    period had begun by that day and reaches into the range is kept as well,
    though its window opens after the range.
    """
    del operation
    if obligation.opens_on <= calendar_range.to_date and obligation.adjusted_closes_on >= calendar_range.from_date:
        return True
    return _started_period_reaches_range(obligation.period, calendar_range, started_by=started_by)


def _calendar_entry_key(entry: OverviewCalendarEntry) -> tuple[str, int, str]:
    return (
        entry.modelo,
        entry.filing_year or entry.period.filing_year,
        entry.period.registry_token,
    )


def _work_unit_key(unit: WorkUnit) -> tuple[str, int, str]:
    return (str(unit.modelo), unit.filing_year, unit.period.registry_token)


def registry_window_for_work_unit(
    unit: WorkUnit,
    *,
    operation: PinnedAuthorityOperation,
) -> FilingWindowResolution | None:
    """Return the deadline window resolution for ``unit`` when one is authored or projected.

    Window matching belongs to the deadline domain, which owns the year/token
    rule, authored-over-projected precedence and the no-window behaviour.
    Overview is a projection: it consumes the same resolution the
    extemporaneidad surface consumes, reads the ``opens_on`` field that surface
    does not need, and takes the payment cutoff from the deadline domain's
    cutoff resolver.
    """
    return resolve_filing_window(
        str(unit.modelo),
        unit.filing_year,
        unit.period,
        authority=operation,
    )


def _work_unit_window_span(unit: WorkUnit, resolution: FilingWindowResolution | None) -> tuple[date, date]:
    """Return the calendar span used to place a local work unit row."""
    if resolution is not None:
        return resolution.opens_on, resolution.closes_on
    if unit.period.has_date_span():
        return unit.period.start_date, unit.period.end_date
    anchor = unit.created_at.date()
    return anchor, anchor


def _work_unit_intersects_range(
    unit: WorkUnit,
    calendar_range: OverviewCalendarRange,
    *,
    operation: PinnedAuthorityOperation,
    started_by: date | None,
) -> bool:
    if _started_period_reaches_range(unit.period, calendar_range, started_by=started_by):
        return True
    resolution = registry_window_for_work_unit(unit, operation=operation)
    opens_on, closes_on = _work_unit_window_span(unit, resolution)
    return _window_intersects_range(
        opens_on,
        closes_on,
        modelo=str(unit.modelo),
        calendar_range=calendar_range,
        operation=operation,
    )


def _work_unit_has_filing_pointers(unit: WorkUnit) -> bool:
    return unit.filed_calculation_revision_id is not None or unit.current_filing_record_id is not None


def _filing_evidence_has_local_state(
    unit: WorkUnit,
    filing_evidence: tuple[OverviewCalendarFilingEvidence, ...],
) -> bool:
    key = _work_unit_key(unit)
    for evidence in filing_evidence:
        if evidence.modelo is None or evidence.filing_year is None or evidence.period is None:
            continue
        evidence_key = (evidence.modelo, evidence.filing_year, evidence.period.registry_token)
        if evidence_key == key and evidence.local_filing_state is not OverviewLocalFilingState.NOT_READY_TO_FILE:
            return True
    return False


def local_work_unit_status(
    unit: WorkUnit,
    deadline: EffectiveFilingDeadline,
    today: date,
    due_soon_days: int,
) -> ObligationStatus:
    """Classify a local work unit, applying overview's filing gate first.

    The filing-pointer gate is overview's own concern and is the only
    intentional difference from the deadline engine's classification: a unit
    the operator has already filed locally is FILED regardless of dates. Every
    date boundary past that gate is the canonical deadline posture, read from
    :meth:`~cadrumo.domain.deadlines.effective_close.EffectiveFilingDeadline.posture_on`
    rather than restated, so a close whose holiday calendar is unpublished is
    ``UNKNOWN`` here exactly as in the schedule.
    """
    if _work_unit_has_filing_pointers(unit):
        return ObligationStatus.FILED
    return deadline.posture_on(today, due_soon_days=due_soon_days).status


def _filing_evidence_with_work_unit_pointers(
    unit: WorkUnit,
    filing_evidence: tuple[OverviewCalendarFilingEvidence, ...],
) -> tuple[OverviewCalendarFilingEvidence, ...]:
    if not _work_unit_has_filing_pointers(unit):
        return filing_evidence
    if _filing_evidence_has_local_state(unit, filing_evidence):
        return filing_evidence
    pointer_evidence = OverviewCalendarFilingEvidence(
        modelo=str(unit.modelo),
        filing_year=unit.filing_year,
        period=unit.period,
        local_filing_state=OverviewLocalFilingState.READY_TO_FILE,
        local_filing_record_id=unit.current_filing_record_id,
        local_calculation_revision_id=unit.filed_calculation_revision_id,
        evidence_source="work_unit_filing_pointers",
    )
    return (*filing_evidence, pointer_evidence)


def _annotate_entry_with_work_unit(
    entry: OverviewCalendarEntry,
    unit: WorkUnit,
) -> OverviewCalendarEntry:
    """Attach a local work unit to the registry row of its declaration.

    The row's status is the deadline engine's posture for the same close and
    reference date; only overview's filing gate can replace it, with FILED.
    """
    filed = _work_unit_has_filing_pointers(unit) or entry.filing_evidence.aeat_filed
    status = ObligationStatus.FILED if filed else entry.status
    effective_filing_evidence = _filing_evidence_with_work_unit_pointers(unit, (entry.filing_evidence,))
    return entry.model_copy(
        update={
            "status": status,
            "user_state": user_state_for(status),
            "days_overdue": entry.days_overdue if status is ObligationStatus.OVERDUE else None,
            "filing_evidence": effective_filing_evidence[-1],
            "local_work_unit_id": unit.work_unit_id,
            "local_work_unit_name": unit.name,
            "local_work_unit_revision_id": unit.revision_id,
            "recovery": None if status is ObligationStatus.FILED else entry.recovery,
            "recovery_action": None if status is ObligationStatus.FILED else entry.recovery_action,
        },
    )


def _calendar_entry_from_work_unit(
    unit: WorkUnit,
    *,
    today: date,
    due_soon_days: int,
    filing_evidence: tuple[OverviewCalendarFilingEvidence, ...],
    live_censo_verified_profile_keys: tuple[str, ...] | None,
    operation: PinnedAuthorityOperation,
) -> OverviewCalendarEntry:
    resolution = registry_window_for_work_unit(unit, operation=operation)
    opens_on, closes_on = _work_unit_window_span(unit, resolution)
    effective = public_effective_close(closes_on, modelo=str(unit.modelo), operation=operation)
    # An unknown close judges nothing past its nominal date, a payment cutoff included.
    payment_cutoff_on = (
        resolve_payment_cutoff(str(unit.modelo), resolution.window, operation=operation).cutoff_on
        if resolution is not None and effective.close_known
        else None
    )
    effective_filing_evidence = _filing_evidence_with_work_unit_pointers(unit, filing_evidence)
    work_unit_fields = {
        "source": OverviewCalendarEntrySource.LOCAL_WORK_UNIT,
        "local_work_unit_id": unit.work_unit_id,
        "local_work_unit_name": unit.name,
        "local_work_unit_revision_id": unit.revision_id,
    }
    obligation = ModeloDeadline(
        modelo=Modelo(str(unit.modelo)),
        period=unit.period,
        opens_on=opens_on,
        closes_on=closes_on,
        adjusted_closes_on=effective.closes_on,
        holiday_coverage=effective.holiday_coverage,
        shift_reason=effective.shift_reason,
        shift_jurisdictions=effective.jurisdictions,
        shift_holiday_refs=effective.holiday_refs,
        payment_cutoff_on=payment_cutoff_on,
        # Overview's filing-pointer gate runs first; every date boundary past it
        # is judged against the close the filer actually has.
        status=local_work_unit_status(unit, effective, today, due_soon_days),
        boe_references=(),
        recovery=None,
    )
    return calendar_entry_from_obligation(
        obligation,
        filing_evidence=effective_filing_evidence,
        live_censo_verified_profile_keys=live_censo_verified_profile_keys,
        today=today,
        due_soon_days=due_soon_days,
        operation=operation,
    ).model_copy(update=work_unit_fields)


def _first_unit_per_address(work_units: tuple[WorkUnit, ...]) -> tuple[WorkUnit, ...]:
    """Keep one unit in use per natural address, so a duplicated address names one dated entry."""
    first: dict[tuple[str, int, str], WorkUnit] = {}
    in_use = (item for item in work_units if item.state is not WorkUnitState.DESCARTADO)
    for unit in sorted(in_use, key=lambda item: item.work_unit_id):
        first.setdefault(_work_unit_key(unit), unit)
    return tuple(first.values())


def local_work_unit_entries(
    work_units: tuple[WorkUnit, ...],
    *,
    calendar_range: OverviewCalendarRange,
    today: date,
    operation: PinnedAuthorityOperation,
    engine: ScheduleProducer | None = None,
    filing_evidence: tuple[OverviewCalendarFilingEvidence, ...] = (),
    live_censo_verified_profile_keys: tuple[str, ...] | None = None,
    started_by: date | None = None,
) -> tuple[OverviewCalendarEntry, ...]:
    """Date each local declaration from its own registry window, with no obligation schedule.

    Used where the taxpayer model is undeclared or its projection was refused:
    the generic schedule is unknown, yet a declaration the profile holds still
    has a registry window and a deadline. One entry names each natural address.
    ``started_by`` keeps a declaration whose period had begun by that day, as
    :func:`entry_intersects_range` does.
    """
    due_soon_days = (engine if engine is not None else DeadlineEngine(authority=operation)).due_soon_days
    return _merge_work_units_into_entries(
        (),
        work_units=_first_unit_per_address(work_units),
        calendar_range=calendar_range,
        started_by=started_by,
        today=today,
        due_soon_days=due_soon_days,
        filing_evidence=filing_evidence,
        live_censo_verified_profile_keys=live_censo_verified_profile_keys,
        operation=operation,
    )


def _unit_earns_own_row(
    unit: WorkUnit,
    key: tuple[str, int, str],
    *,
    withheld_addresses: frozenset[tuple[str, int, str]],
    calendar_range: OverviewCalendarRange,
    operation: PinnedAuthorityOperation,
    started_by: date | None,
) -> bool:
    """Whether ``unit``, which no registry row annotates, is shown as a calendar row of its own."""
    # A declaration the operator opened is not evidence that the obligation is owed: where the
    # obligation's own facts withheld its row, only a local filing earns the unit a row of its own.
    if key in withheld_addresses and not _work_unit_has_filing_pointers(unit):
        return False
    return _work_unit_intersects_range(unit, calendar_range, operation=operation, started_by=started_by)


def _merge_work_units_into_entries(
    entries: tuple[OverviewCalendarEntry, ...],
    *,
    work_units: tuple[WorkUnit, ...],
    withheld_addresses: frozenset[tuple[str, int, str]] = frozenset(),
    calendar_range: OverviewCalendarRange,
    started_by: date | None,
    today: date,
    due_soon_days: int,
    filing_evidence: tuple[OverviewCalendarFilingEvidence, ...],
    live_censo_verified_profile_keys: tuple[str, ...] | None,
    operation: PinnedAuthorityOperation,
) -> tuple[OverviewCalendarEntry, ...]:
    merged = list(entries)
    registry_index = {_calendar_entry_key(entry): index for index, entry in enumerate(entries)}
    annotated_registry_keys: set[tuple[str, int, str]] = set()
    for unit in sorted(
        (item for item in work_units if item.state is not WorkUnitState.DESCARTADO),
        key=lambda item: (str(item.modelo), item.filing_year, item.period.registry_token, item.work_unit_id),
    ):
        key = _work_unit_key(unit)
        existing_index = registry_index.get(key)
        if existing_index is not None and key not in annotated_registry_keys:
            merged[existing_index] = _annotate_entry_with_work_unit(merged[existing_index], unit)
            annotated_registry_keys.add(key)
            continue
        if not _unit_earns_own_row(
            unit,
            key,
            withheld_addresses=withheld_addresses,
            calendar_range=calendar_range,
            operation=operation,
            started_by=started_by,
        ):
            continue
        merged.append(
            _calendar_entry_from_work_unit(
                unit,
                today=today,
                due_soon_days=due_soon_days,
                filing_evidence=filing_evidence,
                live_censo_verified_profile_keys=live_censo_verified_profile_keys,
                operation=operation,
            ),
        )
    return tuple(
        sorted(
            merged,
            key=lambda entry: calendar_list_order_key(
                adjusted_closes_on=entry.adjusted_closes_on,
                status=entry.status,
                modelo=entry.modelo,
                period=str(entry.period),
                local_work_unit_id=entry.local_work_unit_id,
            ),
        ),
    )


def _shift_reason_part_statement(part: str) -> str:
    """Return the localized label for one shift-reason token; holiday names pass through."""
    if part == "business_day":
        return tr("application.overview.calendar.shift.business_day")
    if part == "calendar_unavailable":
        return tr("application.overview.calendar.shift.calendar_unavailable")
    if part == "domingo":
        return tr("application.overview.calendar.shift.domingo")
    if part == "modelo_exception":
        return tr("application.overview.calendar.shift.modelo_exception")
    if part == "sabado":
        return tr("application.overview.calendar.shift.sabado")
    return part


def shift_reason_statement(shift_reason: str) -> str:
    """Return the localized statement of why a close date moved, or why it did not."""
    return " + ".join(_shift_reason_part_statement(part) for part in shift_reason.split(" + "))


def holiday_coverage_statement(coverage: DeadlineHolidayCoverage, language: OutputLanguage | None = None) -> str:
    """Return the localized statement of which holidays an effective close date accounts for.

    Every frontend renders this one statement, so none can describe an
    unverified date as final. ``language`` renders it, the configured output
    language when not given.
    """
    locale = None if language is None else language.value
    if coverage is DeadlineHolidayCoverage.NATIONAL_ONLY:
        return tr("application.overview.calendar.holiday_coverage.national_only", locale=locale)
    if coverage is DeadlineHolidayCoverage.NOT_SHIFTED:
        return tr("application.overview.calendar.holiday_coverage.not_shifted", locale=locale)
    return tr("application.overview.calendar.holiday_coverage.calendar_unavailable", locale=locale)


def _censo_enrolment_state_for(
    modelo: str,
    *,
    live_censo_verified_profile_keys: tuple[str, ...] | None,
    operation: PinnedAuthorityOperation,
    censo_enrolment_states: dict[str, OverviewCensoEnrolmentState] | None,
) -> OverviewCensoEnrolmentState:
    """Resolve a modelo's censo enrolment state once per calendar build."""
    censo_enrolment_state = None if censo_enrolment_states is None else censo_enrolment_states.get(modelo)
    if censo_enrolment_state is None:
        censo_enrolment_state = calendar_censo_enrolment_state(
            modelo=modelo,
            live_censo_verified_profile_keys=live_censo_verified_profile_keys,
            operation=operation,
        )
        if censo_enrolment_states is not None:
            censo_enrolment_states[modelo] = censo_enrolment_state
    return censo_enrolment_state


def calendar_entry_from_obligation(
    obligation: ModeloDeadline,
    *,
    filing_evidence: tuple[OverviewCalendarFilingEvidence, ...],
    live_censo_verified_profile_keys: tuple[str, ...] | None,
    today: date,
    due_soon_days: int,
    operation: PinnedAuthorityOperation,
    censo_enrolment_states: dict[str, OverviewCensoEnrolmentState] | None = None,
) -> OverviewCalendarEntry:
    """Build an overview calendar entry from a modelo obligation and its filing evidence."""
    # The obligation already carries the effective close and the status its
    # producer read from the canonical posture, on this same reference date.
    # Overview's filing-evidence gate below is its own concern and stays here.
    adjusted = obligation.adjusted_closes_on
    holiday_coverage = obligation.holiday_coverage
    period = obligation.period
    status = obligation.status
    evidence = calendar_entry_filing_evidence(
        modelo=obligation.modelo,
        filing_year=period.filing_year,
        period=period,
        evidence=filing_evidence,
    )
    if evidence.aeat_filed:
        status = ObligationStatus.FILED
    recovery = None
    if status is ObligationStatus.OVERDUE:
        try:
            recovery = build_recovery_for_overdue(
                closes_on=adjusted,
                reference_today=today,
                modelo=str(obligation.modelo),
                period=period,
                operation=operation,
            )
        except (FileNotFoundError, ValueError) as exc:
            _log.debug(
                "overview calendar has no recovery registry entry",
                extra={
                    "modelo": str(obligation.modelo),
                    "period": str(period),
                    "error_type": type(exc).__name__,
                },
            )
    censo_enrolment_state = _censo_enrolment_state_for(
        obligation.modelo,
        live_censo_verified_profile_keys=live_censo_verified_profile_keys,
        operation=operation,
        censo_enrolment_states=censo_enrolment_states,
    )
    return OverviewCalendarEntry(
        modelo=obligation.modelo,
        period=period,
        opens_on=obligation.opens_on,
        closes_on=obligation.closes_on,
        adjusted_closes_on=adjusted,
        shift_reason=obligation.shift_reason,
        holiday_refs=obligation.shift_holiday_refs,
        jurisdictions=obligation.shift_jurisdictions,
        holiday_coverage=holiday_coverage,
        payment_cutoff_on=obligation.payment_cutoff_on,
        evaluated_on=today,
        days_overdue=(today - adjusted).days if status is ObligationStatus.OVERDUE else None,
        status=status,
        user_state=user_state_for(status),
        recovery=recovery,
        recovery_action=(
            declare_next_action(
                "operator.modelo.work.create",
                modelo=str(obligation.modelo),
                year=period.filing_year,
                period=period.registry_token,
            )
            if recovery is not None
            else None
        ),
        filing_year=period.filing_year,
        censo_enrolment_state=censo_enrolment_state,
        filing_evidence=evidence,
    )


@dataclass(frozen=True, slots=True)
class CalendarJudgementShare:
    """The schedules and applicability verdicts calendars of one taxpayer may share.

    A share is valid only among calendars built for the same profile,
    applicability evidence, pinned operation and day: a read that builds the
    same taxpayer's calendar twice, once to scope its filing evidence and once
    with it, judges each year, each obligation and its coverage once.
    ``schedules`` holds ``None`` for a year without deadline windows.
    """

    schedules: dict[int, Schedule | None] = field(default_factory=dict)
    applicability: dict[tuple[str, Period], ModeloApplicability] = field(default_factory=dict)
    coverage: dict[tuple[frozenset[str], frozenset[str]], ObligationCoverageReport] = field(default_factory=dict)
    verdicts: dict[tuple[int, int], tuple[TaxpayerProfile, dict[tuple[str, bool], ModeloApplicability]]] = field(
        default_factory=dict
    )


def _schedules_for_calendar_range(
    profile: TaxpayerProfile,
    calendar_range: OverviewCalendarRange,
    *,
    today: date,
    engine: ScheduleProducer | None,
    operation: PinnedAuthorityOperation,
    applicability_evidence: FilingYearApplicabilityEvidence | None,
    share: CalendarJudgementShare | None = None,
) -> tuple[ScheduleProducer, list[Schedule], list[int]]:
    """Return the deadline engine, per-year schedules and unresolved years for ``calendar_range``.

    A year inside the range with no registered deadline windows is a registry
    data gap (registry-track gap R1), not an error: the year contributes zero
    entries and every other covered year still resolves. The year is returned
    as unresolved so the calendar reports it as unknown rather than as a year
    in which nothing is due.
    This catch is deliberately the narrow ``_NoDeadlineWindowsError``
    subtype; a genuine registry-integrity fault (validation failure,
    profile-condition evaluation failure) raises the bare
    ``ScheduleComputationError`` and must propagate, mirroring the graceful
    degradation ``overview explain`` applies via the same narrow catch.
    """
    period_projection = None if applicability_evidence is None else applicability_evidence.profile_for_period
    deadline_engine = (
        engine if engine is not None else DeadlineEngine(authority=operation, profile_for_period=period_projection)
    )
    schedules: list[Schedule] = []
    unresolved_years: list[int] = []
    for year in calendar_range.covered_years():
        if share is not None and year in share.schedules:
            kept = share.schedules[year]
            if kept is None:
                unresolved_years.append(year)
            else:
                schedules.append(kept)
            continue
        schedule: Schedule | None = None
        try:
            schedule = deadline_engine.compute(profile, year, today=today)
            schedules.append(schedule)
        except NoDeadlineWindowsError as exc:
            _log.warning(
                "overview calendar could not resolve deadline windows for a covered year",
                extra={"year": year, "error_type": type(exc).__name__},
            )
            unresolved_years.append(year)
        if share is not None:
            share.schedules[year] = schedule
    return deadline_engine, schedules, unresolved_years


def _obligation_applicability(
    modelo: str,
    period: Period,
    profile: TaxpayerProfile,
    applicability_evidence: FilingYearApplicabilityEvidence | None,
    operation: PinnedAuthorityOperation,
    share: CalendarJudgementShare | None = None,
) -> ModeloApplicability:
    """Judge this filing period using its profile and the filing year's record evidence."""
    key = (str(modelo), period)
    if share is not None:
        kept = share.applicability.get(key)
        if kept is not None:
            return kept
    judged = _judged_obligation_applicability(modelo, period, profile, applicability_evidence, operation, share)
    if share is not None:
        share.applicability[key] = judged
    return judged


def _judged_obligation_applicability(
    modelo: str,
    period: Period,
    profile: TaxpayerProfile,
    applicability_evidence: FilingYearApplicabilityEvidence | None,
    operation: PinnedAuthorityOperation,
    share: CalendarJudgementShare | None = None,
) -> ModeloApplicability:
    filing_year = period.filing_year
    reference_date = date(filing_year, 12, 31)
    if applicability_evidence is not None:
        period_projection = applicability_evidence.profile_for_period
        if period_projection is None:
            profile = applicability_evidence.profile_for_year(filing_year)
        else:
            profile = period_projection(period)
            if period.has_date_span():
                reference_date = period.end_date
    verdicts = None
    if share is not None:
        # One projection and one year's payer facts decide alike for each of a modelo's periods.
        slot = share.verdicts.get((id(profile), filing_year))
        if slot is None or slot[0] is not profile:
            slot = share.verdicts[id(profile), filing_year] = (profile, {})
        verdicts = slot[1]
    return derive_modelo_applicability(
        profile,
        modelo,
        reference_date=reference_date,
        operation=operation,
        verdicts=verdicts,
        ledger_payer_facts=(
            {} if applicability_evidence is None else applicability_evidence.ledger_payer_facts_for_year(filing_year)
        ),
        records_derivation_notes=(
            {}
            if applicability_evidence is None
            else applicability_evidence.records_derivation_notes_for_year(filing_year)
        ),
    )


def _suppressed_calendar_entry(
    obligation: ModeloDeadline,
    applicability: ModeloApplicability,
    doors: tuple[DeclaredNextAction, ...],
) -> SuppressedCalendarEntry:
    """Record why a non-applicable obligation is left off the calendar, with the doors that move it on."""
    return SuppressedCalendarEntry(
        modelo=obligation.modelo,
        period=obligation.period,
        opens_on=obligation.opens_on,
        closes_on=obligation.closes_on,
        adjusted_closes_on=obligation.adjusted_closes_on,
        verdict=applicability.verdict,
        reason=applicability.reason,
        actions=doors,
    )


def _with_instalment_verdict(
    obligation: ModeloDeadline,
    applicability: ModeloApplicability,
    applicability_evidence: FilingYearApplicabilityEvidence | None,
    operation: PinnedAuthorityOperation,
) -> Modelo202InstalmentVerdict:
    """Decide a Modelo 202 instalment where facts were read; any other obligation keeps its verdict."""
    if applicability_evidence is None or applicability_evidence.modelo_202_instalment_facts is None:
        return Modelo202InstalmentVerdict(applicability)
    return modelo_202_instalment_verdict(
        applicability,
        instalment=obligation.period,
        profile=applicability_evidence.profile_for_year(obligation.period.filing_year),
        facts_reader=applicability_evidence.modelo_202_instalment_facts,
        operation=operation,
    )


def _calendar_obligation_projection(
    obligation: ModeloDeadline,
    *,
    profile: TaxpayerProfile,
    calendar_range: OverviewCalendarRange,
    show_suppressed: bool,
    filing_evidence: tuple[OverviewCalendarFilingEvidence, ...],
    live_censo_verified_profile_keys: tuple[str, ...] | None,
    today: date,
    due_soon_days: int,
    operation: PinnedAuthorityOperation,
    censo_enrolment_states: dict[str, OverviewCensoEnrolmentState],
    applicability_evidence: FilingYearApplicabilityEvidence | None = None,
    started_by: date | None = None,
    share: CalendarJudgementShare | None = None,
) -> tuple[
    OverviewCalendarEntry | None,
    SuppressedCalendarEntry | None,
    str | None,
    str | None,
    str | None,
    bool,
]:
    """Classify one scheduled obligation for the requested calendar projection.

    The fifth result names the modelo when the obligation waits on an
    unstated art. 40.3 election inside the range; the sixth reports whether
    the obligation's own facts withheld its row, as a Modelo 202 instalment's
    do: those facts include the base the operator stated on the instalment's
    declaration, so that declaration cannot stand in for a row they withheld.
    """
    intersects_range = entry_intersects_range(
        obligation,
        calendar_range,
        operation=operation,
        started_by=started_by,
    )
    applicability = _obligation_applicability(
        obligation.modelo, obligation.period, profile, applicability_evidence, operation, share
    )
    disagreeing_modelo = (
        obligation.modelo if applicability.evidence_disagreement is not None and intersects_range else None
    )
    instalment = _with_instalment_verdict(obligation, applicability, applicability_evidence, operation)
    applicability, doors = instalment.applicability, instalment.doors
    election_unstated_modelo = obligation.modelo if instalment.election_unstated and intersects_range else None
    if applicability.verdict is not ApplicabilityVerdict.APPLICABLE:
        suppressed_entry = (
            _suppressed_calendar_entry(obligation, applicability, doors)
            if show_suppressed and intersects_range
            else None
        )
        withheld = instalment.decided_by_facts
        return None, suppressed_entry, None, disagreeing_modelo, election_unstated_modelo, withheld

    if not intersects_range:
        return None, None, obligation.modelo, disagreeing_modelo, None, False
    entry = calendar_entry_from_obligation(
        obligation,
        filing_evidence=filing_evidence,
        live_censo_verified_profile_keys=live_censo_verified_profile_keys,
        today=today,
        due_soon_days=due_soon_days,
        operation=operation,
        censo_enrolment_states=censo_enrolment_states,
    )
    return entry, None, obligation.modelo, disagreeing_modelo, None, False


def _entries_and_suppressed_from_schedules(
    schedules: list[Schedule],
    *,
    profile: TaxpayerProfile,
    calendar_range: OverviewCalendarRange,
    show_suppressed: bool,
    filing_evidence: tuple[OverviewCalendarFilingEvidence, ...],
    live_censo_verified_profile_keys: tuple[str, ...] | None,
    today: date,
    due_soon_days: int,
    operation: PinnedAuthorityOperation,
    applicability_evidence: FilingYearApplicabilityEvidence | None = None,
    started_by: date | None = None,
    share: CalendarJudgementShare | None = None,
) -> tuple[
    list[OverviewCalendarEntry],
    list[SuppressedCalendarEntry],
    set[str],
    set[str],
    set[str],
    frozenset[tuple[str, int, str]],
]:
    """Project every schedule's obligations into applicable calendar entries.

    Each modelo's applicability is DERIVED from the taxpayer model. Only a
    positively ``APPLICABLE`` verdict earns a calendar row. An obligation the
    taxpayer model excludes (``NOT_APPLICABLE`` -- e.g. Modelo 130 for a pure
    landlord) is dropped; so is a cuota self-assessment routed to the
    attribution pass-through (``ATTRIBUTION_PASS_THROUGH`` -- a comunidad de
    bienes owes no IS / IRPF cuota of its own); so is a modelo the seed table
    cannot yet decide (``INCOMPLETE`` -- no seed rule). Surfacing any of
    these as a confident due row would diverge from ``explain`` and
    re-create the confident-wrong-obligation defect. The seed covers the
    core persona set; full per-modelo coverage is a deferred expansion (see
    ``_SEED_COVERAGE_NOTICE``).

    With ``applicability_evidence``, each obligation is decided on the profile
    in force for its filing period and on the ledger derivations for its year. The
    fourth result names the modelos whose in-range rows carry a disagreement
    between the profile answer and the ledger, the fifth those whose
    in-range rows wait on an unstated art. 40.3 election, and the sixth the
    natural addresses whose own facts withheld the row.
    """
    entries: list[OverviewCalendarEntry] = []
    suppressed: list[SuppressedCalendarEntry] = []
    coverage_surface_modelos: set[str] = set()
    disagreeing_modelos: set[str] = set()
    election_unstated_modelos: set[str] = set()
    withheld_addresses: set[tuple[str, int, str]] = set()
    # Every row shares this pinned authority and live-censo tuple. Resolve
    # enrolment once per modelo, rather than reloading rules for each period.
    censo_enrolment_states: dict[str, OverviewCensoEnrolmentState] = {}
    for obligation in (row for schedule in schedules for row in schedule.obligations):
        entry, suppressed_entry, covered_modelo, disagreeing_modelo, unstated, withheld = (
            _calendar_obligation_projection(
                obligation,
                profile=profile,
                calendar_range=calendar_range,
                show_suppressed=show_suppressed,
                filing_evidence=filing_evidence,
                live_censo_verified_profile_keys=live_censo_verified_profile_keys,
                today=today,
                due_soon_days=due_soon_days,
                operation=operation,
                censo_enrolment_states=censo_enrolment_states,
                applicability_evidence=applicability_evidence,
                started_by=started_by,
                share=share,
            )
        )
        if entry is not None:
            entries.append(entry)
        if suppressed_entry is not None:
            suppressed.append(suppressed_entry)
        if covered_modelo is not None:
            coverage_surface_modelos.add(covered_modelo)
        if disagreeing_modelo is not None:
            disagreeing_modelos.add(disagreeing_modelo)
        if unstated is not None:
            election_unstated_modelos.add(unstated)
        if withheld:
            withheld_addresses.add(
                (str(obligation.modelo), obligation.period.filing_year, obligation.period.registry_token)
            )
    return (
        entries,
        suppressed,
        coverage_surface_modelos,
        disagreeing_modelos,
        election_unstated_modelos,
        frozenset(withheld_addresses),
    )


def _question_locale_key(path: str) -> str | None:
    """Return the sentence key naming the unanswered question at ``path``, if any names it."""
    return IVA_BLOCK_QUESTION_LOCALE_KEYS.get(path) or PROFILE_FIELD_WARNING_LOCALE_KEYS.get(path)


def _excluded_undetermined_entry(
    item: UndeterminedObligation, applicability: ModeloApplicability
) -> SuppressedCalendarEntry:
    """Hold a window off the schedule because its modelo is excluded, whatever the open question's answer.

    The exclusion is the reason: no door leads to the question, which would not change it.
    """
    return SuppressedCalendarEntry(
        modelo=item.modelo,
        period=item.period,
        opens_on=item.opens_on,
        closes_on=item.closes_on,
        adjusted_closes_on=item.closes_on,
        verdict=applicability.verdict,
        reason=applicability.reason,
    )


def _undetermined_calendar_entry(item: UndeterminedObligation) -> SuppressedCalendarEntry:
    """Hold a window an unanswered fact leaves undecided off the schedule, with the door to the question.

    The window is neither owed nor excluded until the question is answered: an
    applicable modelo whose cadence is unknown has no dated window of its own,
    since the monthly and quarterly windows differ.
    """
    return SuppressedCalendarEntry(
        modelo=item.modelo,
        period=item.period,
        opens_on=item.opens_on,
        closes_on=item.closes_on,
        adjusted_closes_on=item.closes_on,
        verdict=ApplicabilityVerdict.INCOMPLETE,
        reason=" ".join(
            tr(key) for key in (_question_locale_key(path) for path in item.deciding_paths) if key is not None
        )
        or tr(_UNDETERMINED_IVA_WINDOW_REASON_LOCALE_KEY),
        actions=(declare_next_action(_PROFILE_EDIT_ACTION_ID),),
    )


def _undetermined_in_range(
    schedules: list[Schedule],
    calendar_range: OverviewCalendarRange,
    *,
    operation: PinnedAuthorityOperation,
    started_by: date | None,
) -> tuple[UndeterminedObligation, ...]:
    """Return the undecided windows of ``schedules`` that reach into ``calendar_range``, or whose period has."""
    return tuple(
        item
        for schedule in schedules
        for item in schedule.undetermined
        if _started_period_reaches_range(item.period, calendar_range, started_by=started_by)
        or _window_intersects_range(
            item.opens_on,
            item.closes_on,
            modelo=str(item.modelo),
            calendar_range=calendar_range,
            operation=operation,
        )
    )


def _undetermined_verdicts(
    undetermined: tuple[UndeterminedObligation, ...],
    profile: TaxpayerProfile,
    *,
    operation: PinnedAuthorityOperation,
    applicability_evidence: FilingYearApplicabilityEvidence | None,
    share: CalendarJudgementShare | None = None,
) -> dict[tuple[str, Period], ModeloApplicability]:
    """Judge each undecided window's modelo on the facts of its filing period.

    A window whose modelo the profile confidently excludes is not owed under
    any answer, so the open question does not concern it.
    """
    verdicts: dict[tuple[str, Period], ModeloApplicability] = {}
    for item in undetermined:
        key = (str(item.modelo), item.period)
        if key not in verdicts:
            verdicts[key] = _obligation_applicability(*key, profile, applicability_evidence, operation, share)
    return verdicts


def _owed_undetermined(
    undetermined: tuple[UndeterminedObligation, ...],
    verdicts: Mapping[tuple[str, Period], ModeloApplicability],
) -> tuple[UndeterminedObligation, ...]:
    return tuple(
        item for item in undetermined if verdicts[(str(item.modelo), item.period)].verdict not in EXCLUDING_VERDICTS
    )


def _undeclared_fact_sentence(fact: TaxpayerModelFact) -> str:
    """Say why the calendar waits for one unstated taxpayer-model fact."""
    if fact is TaxpayerModelFact.ENTITY_TYPE:
        return tr("application.overview.calendar.taxpayer_model_undeclared.entity_type")
    return tr("application.overview.calendar.taxpayer_model_undeclared.irpf_income_categories")


def _undeclared_taxpayer_calendar(
    profile: TaxpayerProfile,
    calendar_range: OverviewCalendarRange,
    *,
    operation: PinnedAuthorityOperation,
    today: date,
    engine: ScheduleProducer | None,
    events: tuple[OverviewCalendarEvent, ...],
    filing_evidence: tuple[OverviewCalendarFilingEvidence, ...],
    work_units: tuple[WorkUnit, ...],
    live_censo_verified_profile_keys: tuple[str, ...] | None,
    started_by: date | None,
) -> OverviewCalendar:
    """Build the incomplete calendar of a profile whose taxpayer model is undeclared.

    Every unstated fact is named at once, from the owner the profile's own
    readiness reads, so answering one never reveals another that was owed all
    along.
    """
    undeclared = undeclared_taxpayer_model_facts(
        profile.entity_type, profile.irpf_income_categories, authority=operation
    )
    # An undeclared taxpayer model yields an explicit
    # incomplete answer — never a confident wrong obligation. The
    # engine does not fall back to the autónomo guess. The profile's own
    # local declarations are not guesses: each keeps its dated entry from
    # its registry window, so the operator still sees when it is due.
    # Coverage is reconciled with those declarations surfaced and nothing
    # else, so the report honestly shows the rest of the obligation universe
    # as advised/undetermined rather than empty — an undeclared profile can
    # under-scope the most, so it must not read as "nothing to file".
    work_entries = local_work_unit_entries(
        work_units,
        calendar_range=calendar_range,
        today=today,
        operation=operation,
        engine=engine,
        filing_evidence=filing_evidence,
        live_censo_verified_profile_keys=live_censo_verified_profile_keys,
        started_by=started_by,
    )
    return OverviewCalendar(
        range=calendar_range,
        evaluated_on=today,
        entries=work_entries,
        generated_at=now(),
        warnings=(),
        completeness=CalendarCompleteness(),
        taxpayer_model_declared=False,
        incomplete_reason=" ".join(_undeclared_fact_sentence(fact) for fact in undeclared),
        undeclared_profile_facts=undeclared,
        events=calendar_events_with_filing_evidence(events, filing_evidence),
        coverage=build_obligation_coverage(
            profile,
            {str(unit.modelo) for unit in work_units if unit.state is not WorkUnitState.DESCARTADO},
            today=today,
            operation=operation,
        ),
    )


def build_overview_calendar(
    profile: TaxpayerProfile,
    calendar_range: OverviewCalendarRange,
    *,
    operation: PinnedAuthorityOperation,
    today: date,
    engine: ScheduleProducer | None = None,
    raw_values: Mapping[str, object] | None = None,
    show_suppressed: bool = False,
    events: tuple[OverviewCalendarEvent, ...] = (),
    filing_evidence: tuple[OverviewCalendarFilingEvidence, ...] = (),
    work_units: tuple[WorkUnit, ...] = (),
    live_censo_verified_profile_keys: tuple[str, ...] | None = None,
    applicability_evidence: FilingYearApplicabilityEvidence | None = None,
    include_started_periods: bool = False,
    share: CalendarJudgementShare | None = None,
) -> OverviewCalendar:
    """Build a calendar over the inclusive range from already-loaded evidence.

    The caller supplies a generation-pinned authority operation and a reference
    date. An optional engine and raw values drive obligation scheduling; events,
    filing evidence, and work units are merged without storage or network I/O.
    Suppressed obligations are included only when ``show_suppressed`` is true.
    Live censo keys and per-filing-year applicability evidence inform warnings
    and applicability decisions. A year without registered deadline windows
    contributes no entries and is reported as an unavailable-windows warning.
    An undeclared taxpayer model yields an incomplete calendar with obligation
    coverage rather than guessed obligations.

    The range places each obligation by its filing window. With
    ``include_started_periods`` it also keeps an obligation whose period had
    begun by ``today`` and reaches into the range, so the period in progress
    is listed with its deadline though its window opens after the range.

    A ``share`` lets several calendars of the same taxpayer, evidence and day
    judge each year's schedule and each obligation once.

    ``profile`` is a :class:`TaxpayerProfile`.
    """
    started_by = today if include_started_periods else None
    if not taxpayer_model_is_declared(profile, authority=operation):
        return _undeclared_taxpayer_calendar(
            profile,
            calendar_range,
            operation=operation,
            today=today,
            engine=engine,
            events=events,
            filing_evidence=filing_evidence,
            work_units=work_units,
            live_censo_verified_profile_keys=live_censo_verified_profile_keys,
            started_by=started_by,
        )

    deadline_engine, schedules, unresolved_years = _schedules_for_calendar_range(
        profile,
        calendar_range,
        today=today,
        engine=engine,
        operation=operation,
        applicability_evidence=applicability_evidence,
        share=share,
    )
    due_soon_days = deadline_engine.due_soon_days
    (
        entries,
        suppressed,
        coverage_surface_modelos,
        disagreeing_modelos,
        election_unstated_modelos,
        withheld_addresses,
    ) = _entries_and_suppressed_from_schedules(
        schedules,
        profile=profile,
        calendar_range=calendar_range,
        show_suppressed=show_suppressed,
        filing_evidence=filing_evidence,
        live_censo_verified_profile_keys=live_censo_verified_profile_keys,
        today=today,
        due_soon_days=due_soon_days,
        operation=operation,
        applicability_evidence=applicability_evidence,
        started_by=started_by,
        share=share,
    )
    entries.sort(
        key=lambda entry: (
            entry.closes_on,
            entry.modelo,
            entry.period.filing_year,
            entry.period.registry_token,
        ),
    )
    suppressed.sort(key=lambda s: (s.modelo, s.period.filing_year, s.period.registry_token))
    entries_tuple = _merge_work_units_into_entries(
        tuple(entries),
        work_units=work_units,
        withheld_addresses=withheld_addresses,
        calendar_range=calendar_range,
        started_by=started_by,
        today=today,
        due_soon_days=due_soon_days,
        filing_evidence=filing_evidence,
        live_censo_verified_profile_keys=live_censo_verified_profile_keys,
        operation=operation,
    )
    completeness, warnings = build_completeness_and_warnings(raw_values, entries_tuple, operation=operation)
    all_undetermined = tuple(item for schedule in schedules for item in schedule.undetermined)
    undetermined_verdicts = _undetermined_verdicts(
        all_undetermined, profile, operation=operation, applicability_evidence=applicability_evidence, share=share
    )
    owed_undetermined = _owed_undetermined(all_undetermined, undetermined_verdicts)
    undetermined_in_range = _undetermined_in_range(
        schedules, calendar_range, operation=operation, started_by=started_by
    )
    undetermined = _owed_undetermined(undetermined_in_range, undetermined_verdicts)
    if show_suppressed:
        suppressed.extend(
            _undetermined_calendar_entry(item)
            if item in undetermined
            else _excluded_undetermined_entry(item, undetermined_verdicts[(str(item.modelo), item.period)])
            for item in undetermined_in_range
        )
        suppressed.sort(key=lambda s: (s.modelo, s.period.filing_year, s.period.registry_token))
    iva_block_warnings = calendar_iva_block_unanswered_warnings(
        profile.iva_block_unanswered_paths,
        undetermined,
        already_warned=(warning.code for warning in warnings),
        operation=operation,
    )
    censo_warnings = calendar_censo_reconciliation_warnings(
        entries=entries_tuple,
        live_censo_verified_profile_keys=live_censo_verified_profile_keys,
    )
    enriched_events = calendar_events_with_filing_evidence(events, filing_evidence)
    justificante_warnings = calendar_unverified_justificante_warnings(
        entries=entries_tuple,
        events=enriched_events,
    )
    evidence_conflict_warnings = calendar_aeat_evidence_conflict_warnings(entries=entries_tuple)
    regime_incompatibility_warnings = calendar_regime_incompatibility_warnings(
        iva_regime=profile.iva_regime,
        entries=entries_tuple,
        evaluated_on=today,
        operation=operation,
    )
    # Only a registry window the profile positively owes surfaces a modelo. A
    # declaration the filer started by hand answers nothing for the other
    # periods, so its modelo is still reconciled on the profile's own answers.
    undetermined_modelos = frozenset(str(item.modelo) for item in owed_undetermined)
    coverage_key = (frozenset(coverage_surface_modelos), undetermined_modelos)
    coverage = None if share is None else share.coverage.get(coverage_key)
    if coverage is None:
        coverage = build_obligation_coverage(
            profile if applicability_evidence is None else applicability_evidence.profile_for_year(today.year),
            coverage_surface_modelos,
            today=today,
            operation=operation,
            undetermined_modelos=undetermined_modelos,
        )
        if share is not None:
            share.coverage[coverage_key] = coverage
    return OverviewCalendar(
        range=calendar_range,
        evaluated_on=today,
        entries=entries_tuple,
        generated_at=now(),
        warnings=(
            warnings
            + iva_block_warnings
            + censo_warnings
            + justificante_warnings
            + evidence_conflict_warnings
            + regime_incompatibility_warnings
            + calendar_applicability_disagreement_warnings(disagreeing_modelos)
            + calendar_modelo_202_election_warnings(election_unstated_modelos, operation=operation)
            + calendar_deadline_windows_unavailable_warnings(unresolved_years)
        ),
        completeness=completeness,
        suppressed_entries=tuple(suppressed),
        events=enriched_events,
        coverage=coverage,
    )
