"""The filing list preserves local drafts alongside unlinked AEAT completions."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest

from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ....core.period import Period
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.deadlines.effective_close import DEFAULT_DUE_SOON_DAYS
from ....domain.deadlines.festivos import DeadlineHolidayCoverage
from ....domain.deadlines.models import ObligationStatus
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.work_unit import WorkUnitState
from ....domain.user_profile.labels import profile_field_label_key
from ...overview.calendar import holiday_coverage_statement
from ...overview.calendar_models import (
    OverviewAeatSubmissionState,
    OverviewCalendarEntrySource,
    OverviewCalendarRange,
    OverviewLocalFilingState,
    OverviewPeriodState,
)
from ...overview.coverage import AdvisedObligation, CoverageAdviceReason, ObligationCoverageReport
from ...overview.home import HomeAvailability
from ..declaration_summary import DeclarationSummary, DeclarationSummaryState
from ..declaration_targets import DeclarationTarget
from ..declarations_calendar import (
    DeclarationsCalendarEntryRefV1,
    DeclarationsCalendarProfileQuestionV1,
    DeclarationsCalendarProjectionV1,
    DeclarationsCalendarSource,
    DeclarationsCalendarSourceStateV1,
)
from ..declarations_list import (
    DECLARATION_GROUP_LOCALE_KEYS,
    DeclarationListGroup,
    DeclarationListNextStep,
    DeclarationListRow,
    calendar_sources,
    deadline_note_words,
    declaration_list_rows,
    declaration_list_state_order_key,
    group_words,
    source_notices,
    zone_states,
)
from ..declarations_list_operation import (
    ModeloDeclarationsListProjectionV1,
    ModeloDeclarationsListRequest,
    project_declarations_list,
)
from ..declarations_list_projection import ModeloDeclarationListRowV1, worded_creation_targets, worded_list_row
from ..declarations_workspace_contracts import (
    DeclarationsWorkspaceAvailability,
    DeclarationsWorkspaceDeclarationRefV1,
    DeclarationsWorkspaceProjectionV1,
    DeclarationsWorkspaceSource,
    DeclarationsWorkspaceZone,
    DeclarationsWorkspaceZoneStateV1,
)
from ..work_form_header import ModeloFormDeadlineTone
from ..work_form_wording import date_text

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon

_AS_OF = date(_YEAR, 4, 30)
_NOW = datetime(_YEAR, 4, 30, 12, tzinfo=UTC)
_PERIOD = Period.from_year_and_code(_YEAR, "1T")


def _undated(_modelo: str, _period: Period) -> date | None:
    """A registry dating no address, so only the calendar's rows carry deadlines."""
    return None


def worded_declaration_list(
    workspace: DeclarationsWorkspaceProjectionV1,
    calendar: DeclarationsCalendarProjectionV1 | None,
    language: OutputLanguage,
) -> tuple[ModeloDeclarationListRowV1, ...]:
    """Every row of the list, in its order, said in ``language``."""
    return tuple(worded_list_row(row, language) for row in declaration_list_rows(workspace, calendar))


def _workspace(*declarations: DeclarationsWorkspaceDeclarationRefV1):
    return DeclarationsWorkspaceProjectionV1(
        bucket_id="13000000-0000-4000-8000-000000000450",
        zones=tuple(
            DeclarationsWorkspaceZoneStateV1(
                zone=zone,
                availability=DeclarationsWorkspaceAvailability.AVAILABLE,
                observed_at=_NOW,
                sources=tuple(DeclarationsWorkspaceSource),
                item_count=len(declarations) if zone is DeclarationsWorkspaceZone.DECLARATIONS else 0,
            )
            for zone in DeclarationsWorkspaceZone
        ),
        declarations=declarations,
        calculation_revisions=(),
        filings=(),
        lifecycle=(),
    )


def _local(state: DeclarationSummaryState, *, work: str = "a" * 64):
    return DeclarationsWorkspaceDeclarationRefV1(
        work_unit_id=work,
        modelo="303",
        filing_year=_YEAR,
        period=_PERIOD,
        state=WorkUnitState.BORRADOR,
        has_current_calculation=state is not DeclarationSummaryState.DRAFT,
        has_current_filing=state is DeclarationSummaryState.RECORDED,
        summary=DeclarationSummary(state=state),
    )


def _entry(*, external: bool, conflicted: bool = False, period: Period = _PERIOD, close: date = date(_YEAR, 4, 21)):
    filed = external and not conflicted
    return DeclarationsCalendarEntryRefV1(
        modelo="303",
        filing_year=_YEAR,
        period=period,
        opens_on=date(_YEAR, 4, 1),
        closes_on=close,
        adjusted_closes_on=close,
        shift_reason="unchanged",
        holiday_coverage=DeadlineHolidayCoverage.NATIONAL_ONLY,
        evaluated_on=_AS_OF,
        days_overdue=None if filed else (_AS_OF - close).days if close < _AS_OF else None,
        legal_status=ObligationStatus.FILED
        if filed
        else ObligationStatus.OVERDUE
        if close < _AS_OF
        else ObligationStatus.UPCOMING,
        user_state=OverviewPeriodState.FILED
        if filed
        else OverviewPeriodState.LATE
        if close < _AS_OF
        else OverviewPeriodState.DUE,
        local_filing_state=OverviewLocalFilingState.NOT_READY_TO_FILE,
        aeat_submission_state=OverviewAeatSubmissionState.SUBMITTED_OBSERVED
        if external
        else OverviewAeatSubmissionState.NOT_OBSERVED,
        justificante_verified=False,
        evidence_conflicted=conflicted,
        aeat_submitted_at=datetime(_YEAR, 4, 15, 9, 30, tzinfo=UTC) if external else None,
        source=OverviewCalendarEntrySource.REGISTRY_DEADLINE,
    )


def _calendar(*entries: DeclarationsCalendarEntryRefV1, advised: tuple[AdvisedObligation, ...] = ()):
    return DeclarationsCalendarProjectionV1(
        as_of=_AS_OF,
        generated_at=_NOW,
        query_range=OverviewCalendarRange(from_date=date(_YEAR, 1, 1), to_date=date(_YEAR, 12, 31)),
        sources=tuple(
            DeclarationsCalendarSourceStateV1(
                source=source,
                availability=HomeAvailability.AVAILABLE,
                observed_at=_NOW,
                item_count=len(entries),
            )
            for source in DeclarationsCalendarSource
        ),
        entries=entries,
        coverage=ObligationCoverageReport(advised=advised),
    )


def test_an_unlinked_external_filing_is_a_completed_row_with_its_own_date() -> None:
    calendar = _entry(external=True)

    rows = declaration_list_rows(_workspace(), _calendar(calendar))

    assert len(rows) == 1
    row = rows[0]
    assert row.group is DeclarationListGroup.AEAT_UNLINKED and row.state == "aeat_unlinked"
    assert row.declaration is None and row.calendar is calendar
    assert row.calendar.aeat_submitted_at == datetime(_YEAR, 4, 15, 9, 30, tzinfo=UTC)
    assert row.deadline == date(_YEAR, 4, 21)


def test_a_local_draft_stays_in_progress_when_that_period_is_already_filed_at_aeat() -> None:
    draft = _local(DeclarationSummaryState.DRAFT)
    calendar = _entry(external=True)

    rows = declaration_list_rows(_workspace(draft), _calendar(calendar))

    assert len(rows) == 2
    local = next(row for row in rows if row.declaration is draft)
    external = next(row for row in rows if row.declaration is None)
    assert local.state == "draft" and local.group is DeclarationListGroup.IN_PROGRESS
    assert local.declaration is not None and local.declaration.summary is not None
    assert local.declaration.summary.result is None
    assert external.state == "aeat_unlinked" and external.group is DeclarationListGroup.AEAT_UNLINKED


@pytest.mark.parametrize(
    "state", [DeclarationSummaryState.DRAFT, DeclarationSummaryState.CALCULATED, DeclarationSummaryState.CHECKED]
)
def test_an_external_completion_removes_original_draft_urgency_but_preserves_correction_urgency(
    state: DeclarationSummaryState,
) -> None:
    calendar = _entry(external=True)
    original = _local(state)
    correction = original.model_copy(update={"summary": DeclarationSummary(state=state, is_correction=True)})
    original_row = next(
        row for row in declaration_list_rows(_workspace(original), _calendar(calendar)) if row.declaration
    )
    correction_row = next(
        row for row in declaration_list_rows(_workspace(correction), _calendar(calendar)) if row.declaration
    )
    assert original_row.group is (
        DeclarationListGroup.READY if state is DeclarationSummaryState.CHECKED else DeclarationListGroup.IN_PROGRESS
    )
    assert correction_row.group is DeclarationListGroup.ATTENTION
    assert original_row.state == correction_row.state == state.value


def test_a_register_status_concern_is_visible_and_keeps_due_work_uncompleted() -> None:
    concern = _entry(external=False).model_copy(update={"aeat_needs_check": True})
    rows = declaration_list_rows(_workspace(), _calendar(concern))
    assert len(rows) == 1
    assert rows[0].state == "aeat_needs_check"
    assert rows[0].group is DeclarationListGroup.ATTENTION
    assert not any(row.state == "aeat_unlinked" for row in rows)


@pytest.mark.parametrize(
    ("state", "group"),
    [
        (DeclarationSummaryState.BLOCKED, DeclarationListGroup.ATTENTION),
        (DeclarationSummaryState.UNREADABLE, DeclarationListGroup.ATTENTION),
        (DeclarationSummaryState.CHECKED, DeclarationListGroup.READY),
        (DeclarationSummaryState.CALCULATED, DeclarationListGroup.IN_PROGRESS),
        (DeclarationSummaryState.RECORDED, DeclarationListGroup.RECORDED),
        (DeclarationSummaryState.SUPERSEDED, DeclarationListGroup.RECORDED),
    ],
)
def test_local_states_are_grouped_without_building_a_form(
    state: DeclarationSummaryState, group: DeclarationListGroup
) -> None:
    rows = declaration_list_rows(_workspace(_local(state)), None)

    assert len(rows) == 1 and rows[0].state == state.value and rows[0].group is group


def test_an_overdue_unstarted_period_and_a_conflicted_submission_both_need_attention() -> None:
    for entry in (_entry(external=False), _entry(external=True, conflicted=True)):
        rows = declaration_list_rows(_workspace(), _calendar(entry))
        assert len(rows) == 1 and rows[0].group is DeclarationListGroup.ATTENTION
        assert rows[0].state == ("aeat_needs_check" if entry.evidence_conflicted else "not_started")


def test_a_close_needs_attention_exactly_within_the_deadline_engines_due_soon_window() -> None:
    """The list and the calendar share one due-soon window: its last day needs attention, the day after does not."""
    window = timedelta(days=DEFAULT_DUE_SOON_DAYS)
    for close, group in (
        (_AS_OF + window, DeclarationListGroup.ATTENTION),
        (_AS_OF + window + timedelta(days=1), DeclarationListGroup.NOT_STARTED),
    ):
        unstarted = _entry(external=False, close=close)
        (row,) = declaration_list_rows(_workspace(), _calendar(unstarted))
        assert row.group is group
        local = next(
            row
            for row in declaration_list_rows(_workspace(_local(DeclarationSummaryState.DRAFT)), _calendar(unstarted))
            if row.declaration
        )
        assert local.group is (group if group is DeclarationListGroup.ATTENTION else DeclarationListGroup.IN_PROGRESS)


def test_a_later_period_is_not_hidden_by_this_periods_local_draft() -> None:
    later = _entry(external=False, period=Period.from_year_and_code(_YEAR, "2T"), close=date(_YEAR, 7, 21))

    rows = declaration_list_rows(_workspace(_local(DeclarationSummaryState.DRAFT)), _calendar(later))

    assert len(rows) == 2
    unstarted = next(row for row in rows if row.declaration is None)
    assert unstarted.period == later.period and unstarted.group is DeclarationListGroup.NOT_STARTED


def test_undetermined_and_window_missing_modelos_remain_visible_as_advice() -> None:
    advice = (
        AdvisedObligation(modelo="100", reason=CoverageAdviceReason.APPLICABILITY_UNDETERMINED),
        AdvisedObligation(modelo="349", reason=CoverageAdviceReason.APPLICABLE_WINDOW_MISSING),
    )

    rows = {row.modelo: row for row in declaration_list_rows(_workspace(), _calendar(advised=advice))}

    assert set(rows) == {"100", "349"}
    assert all(row.period is None for row in rows.values())
    assert {row.advice for row in rows.values()} == {item.reason for item in advice}
    assert (rows["100"].group, rows["100"].state) == (DeclarationListGroup.MAYBE, "maybe")
    # Owed, not in doubt: listed with the returns due, its window unknown.
    assert (rows["349"].group, rows["349"].state) == (DeclarationListGroup.NOT_STARTED, "deadline_unknown")


def test_the_list_counts_what_is_owed_apart_from_what_the_profile_leaves_undetermined() -> None:
    advice = (
        AdvisedObligation(modelo="130", reason=CoverageAdviceReason.APPLICABILITY_UNDETERMINED),
        AdvisedObligation(modelo="111", reason=CoverageAdviceReason.APPLICABILITY_UNDETERMINED),
        AdvisedObligation(modelo="100", reason=CoverageAdviceReason.APPLICABLE_WINDOW_MISSING),
    )
    later = _entry(external=False, period=Period.from_year_and_code(_YEAR, "2T"), close=date(_YEAR, 7, 21))
    recorded = _local(DeclarationSummaryState.RECORDED)
    request = ModeloDeclarationsListRequest(
        profile_id=UUID("13000000-0000-4000-8000-000000000450"), output_language=OutputLanguage.ES
    )

    projection = project_declarations_list(
        request, _workspace(recorded), _calendar(later, advised=advice), dated_by_registry=_undated
    )

    # The 303 2T due and the 100 owed without a window are pending; the recorded 1T is not.
    assert projection.pending_count == 2
    assert projection.undetermined_count == 2
    assert projection.undetermined_count_words == tr(
        "workspace.declarations.list.count.undetermined", count=2, locale="es"
    )
    restored = ModeloDeclarationsListProjectionV1.model_validate_json(projection.model_dump_json())
    assert restored == projection


@pytest.mark.parametrize("language", list(OutputLanguage))
def test_the_list_counts_its_overdue_and_open_deadlines_as_each_row_counts_its_days(language: OutputLanguage) -> None:
    soon = _entry(external=False, period=Period.from_year_and_code(_YEAR, "2T"), close=date(_YEAR, 5, 5))
    overdue = _entry(external=False)
    third = Period.from_year_and_code(_YEAR, "3T")
    recorded = _local(DeclarationSummaryState.RECORDED, work="c" * 64).model_copy(update={"period": third})
    recorded_deadline = _entry(external=False, period=third, close=date(_YEAR, 5, 2))
    advice = (AdvisedObligation(modelo="130", reason=CoverageAdviceReason.APPLICABILITY_UNDETERMINED),)
    request = ModeloDeclarationsListRequest(
        profile_id=UUID("13000000-0000-4000-8000-000000000450"), output_language=language
    )

    projection = project_declarations_list(
        request,
        _workspace(recorded),
        _calendar(soon, overdue, recorded_deadline, advised=advice),
        dated_by_registry=_undated,
    )

    # Each count agrees with the days the rows themselves carry; a recorded return and an advised one have none.
    assert projection.overdue_count == sum(1 for row in projection.rows if row.days_overdue is not None) == 1
    assert projection.due_count == sum(1 for row in projection.rows if row.days_remaining is not None) == 1
    assert projection.overdue_count_words == tr(
        "workspace.declarations.list.count.overdue", count=1, locale=language.value
    )
    assert projection.due_count_words == tr("workspace.declarations.list.count.due", count=1, locale=language.value)


def test_nothing_undetermined_says_no_undetermined_count() -> None:
    request = ModeloDeclarationsListRequest(
        profile_id=UUID("13000000-0000-4000-8000-000000000450"), output_language=OutputLanguage.EN
    )

    projection = project_declarations_list(
        request, _workspace(), _calendar(_entry(external=False)), dated_by_registry=_undated
    )

    assert (projection.pending_count, projection.undetermined_count) == (1, 0)
    assert projection.undetermined_count_words is None
    assert (projection.due_count, projection.due_count_words) == (0, None)


@pytest.mark.parametrize("language", list(OutputLanguage))
def test_an_undetermined_row_names_the_profile_fields_it_waits_on_with_a_door_to_each(
    language: OutputLanguage,
) -> None:
    path = "irpf.art109_activity_income_withholding_ge_70pct"
    advice = (
        AdvisedObligation(modelo="130", reason=CoverageAdviceReason.APPLICABILITY_UNDETERMINED),
        AdvisedObligation(modelo="038", reason=CoverageAdviceReason.APPLICABILITY_UNDETERMINED),
    )
    calendar = _calendar(advised=advice).model_copy(
        update={
            "profile_questions": (
                DeclarationsCalendarProfileQuestionV1(profile_field_path=path, affected_modelos=(ModeloCode("130"),)),
            )
        }
    )

    rows = {row.modelo: row for row in worded_declaration_list(_workspace(), calendar, language)}

    label = tr(profile_field_label_key("irpf", "art109_activity_income_withholding_ge_70pct"), locale=language.value)
    waiting = rows["130"]
    assert [question.label for question in waiting.profile_questions] == [label]
    assert [question.next_step.path for question in waiting.profile_questions] == [path]
    assert waiting.advice_words == tr("workspace.declarations.list.waiting_for", fields=label, locale=language.value)
    # A modelo no single field decides keeps the general sentence and offers no door.
    general = rows["038"]
    assert general.profile_questions == ()
    assert general.advice_words == tr(
        "workspace.declarations.list.advice.applicability_undetermined", locale=language.value
    )


def test_an_undetermined_modelo_stays_advised_beside_a_period_started_by_hand() -> None:
    advice = (AdvisedObligation(modelo="303", reason=CoverageAdviceReason.APPLICABILITY_UNDETERMINED),)

    rows = declaration_list_rows(_workspace(_local(DeclarationSummaryState.DRAFT)), _calendar(advised=advice))

    assert {(row.modelo, row.group) for row in rows} == {
        ("303", DeclarationListGroup.IN_PROGRESS),
        ("303", DeclarationListGroup.MAYBE),
    }


def test_a_window_missing_modelo_with_local_work_is_not_advised_again() -> None:
    advice = (AdvisedObligation(modelo="303", reason=CoverageAdviceReason.APPLICABLE_WINDOW_MISSING),)

    rows = declaration_list_rows(_workspace(_local(DeclarationSummaryState.DRAFT)), _calendar(advised=advice))

    assert [row.group for row in rows] == [DeclarationListGroup.IN_PROGRESS]


def test_each_row_names_its_step_and_keeps_the_aeats_facts_beside_its_own() -> None:
    blocked = _local(DeclarationSummaryState.BLOCKED).model_copy(
        update={"summary": DeclarationSummary(state=DeclarationSummaryState.BLOCKED, blocking_count=2)}
    )
    checked = _local(DeclarationSummaryState.CHECKED, work="b" * 64).model_copy(
        update={"period": Period.from_year_and_code(_YEAR, "2T")}
    )
    later = _entry(external=False, period=Period.from_year_and_code(_YEAR, "3T"), close=date(_YEAR, 10, 20))
    filed_elsewhere = _entry(external=True, period=Period.from_year_and_code(_YEAR, "4T"), close=date(_YEAR + 1, 1, 30))

    rows = {
        row.key: row
        for row in worded_declaration_list(
            _workspace(blocked, checked), _calendar(later, filed_elsewhere), OutputLanguage.EN
        )
    }

    fix = rows["a" * 64]
    assert (fix.next_step, fix.blocking_count, fix.opens_local_work) == (DeclarationListNextStep.FIX, 2, True)
    assert fix.work_unit_id == "a" * 64
    assert fix.state_words.startswith("▲ ")
    ready = rows["b" * 64]
    assert (ready.next_step, ready.opens_local_work, ready.group) == (
        DeclarationListNextStep.CREATE_FILE,
        True,
        DeclarationListGroup.READY,
    )
    due = next(row for row in rows.values() if row.key.startswith("due:"))
    assert (due.next_step, due.opens_local_work, due.work_unit_id) == (DeclarationListNextStep.START, False, None)
    assert due.deadline == date(_YEAR, 10, 20)
    unlinked = next(row for row in rows.values() if row.key.startswith("aeat:"))
    # A return the AEAT holds with no local work shows the AEAT's date, never a deadline or a local result.
    assert (unlinked.deadline, unlinked.result_words, unlinked.next_step) == (None, None, None)
    assert unlinked.aeat_submission_state is OverviewAeatSubmissionState.SUBMITTED_OBSERVED
    assert unlinked.aeat_submitted_at == datetime(_YEAR, 4, 15, 9, 30, tzinfo=UTC)
    assert all(row.modelo_title.startswith("Modelo 303") for row in rows.values())


def test_rows_are_said_in_the_language_asked_for() -> None:
    workspace = _workspace(_local(DeclarationSummaryState.DRAFT))
    english, spanish = (
        worded_declaration_list(workspace, None, language)[0] for language in (OutputLanguage.EN, OutputLanguage.ES)
    )

    assert (english.period_words, spanish.period_words) == (f"1st quarter {_YEAR}", f"1.er trimestre {_YEAR}")
    assert english.state_words != spanish.state_words
    assert english.next_step is spanish.next_step is DeclarationListNextStep.CONTINUE


@pytest.mark.parametrize("language", list(OutputLanguage))
def test_a_recorded_row_says_its_own_state_and_not_the_plural_heading_of_its_group(language: OutputLanguage) -> None:
    (row,) = worded_declaration_list(_workspace(_local(DeclarationSummaryState.RECORDED)), None, language)

    assert row.group is DeclarationListGroup.RECORDED
    assert row.state_words == tr("workspace.declarations.calendar.user.filed", locale=language.value)
    if language is OutputLanguage.ES:
        assert row.state_words == "Registrada como presentada"
        assert row.state_words != group_words(DeclarationListGroup.RECORDED, language)


def _zone_stale(workspace: DeclarationsWorkspaceProjectionV1) -> DeclarationsWorkspaceProjectionV1:
    zones = tuple(
        zone.model_copy(
            update={
                "availability": DeclarationsWorkspaceAvailability.STALE,
                "reason_code": "workbench.declarations.partial_read",
            }
        )
        if zone.zone is DeclarationsWorkspaceZone.FILING_HISTORY
        else zone
        for zone in workspace.zones
    )
    return workspace.model_copy(update={"zones": zones})


def test_an_open_deadline_counts_its_days_at_the_headers_thresholds_and_a_closed_row_has_none() -> None:
    soon = _entry(external=False, period=Period.from_year_and_code(_YEAR, "2T"), close=date(_YEAR, 5, 5))
    overdue = _entry(external=False)
    third = Period.from_year_and_code(_YEAR, "3T")
    recorded = _local(DeclarationSummaryState.RECORDED, work="c" * 64).model_copy(update={"period": third})
    recorded_deadline = _entry(external=False, period=third, close=date(_YEAR, 5, 2))

    rows = {
        row.key: row
        for row in worded_declaration_list(
            _workspace(recorded), _calendar(soon, overdue, recorded_deadline), OutputLanguage.EN
        )
    }

    due_soon = next(row for row in rows.values() if row.period_code == "2T")
    assert (due_soon.days_remaining, due_soon.days_overdue, due_soon.due_tone) == (5, None, ModeloFormDeadlineTone.SOON)
    assert due_soon.due_words == tr("workspace.modelo.header.deadline", date=f"May 5, {_YEAR}", days=5, locale="en")
    late = next(row for row in rows.values() if row.key.startswith("due:") and row.period_code == "1T")
    assert (late.days_remaining, late.days_overdue, late.due_tone) == (None, 9, ModeloFormDeadlineTone.URGENT)
    closed = rows["c" * 64]
    assert closed.deadline is not None, closed
    assert (closed.days_remaining, closed.days_overdue, closed.due_words, closed.due_tone) == (None, None, None, None)


def test_every_row_names_its_group_and_a_row_with_no_step_says_why() -> None:
    unlinked = _entry(external=True)
    advice = (AdvisedObligation(modelo="100", reason=CoverageAdviceReason.APPLICABILITY_UNDETERMINED),)

    rows = worded_declaration_list(_workspace(), _calendar(unlinked, advised=advice), OutputLanguage.EN)

    assert set(DECLARATION_GROUP_LOCALE_KEYS) == set(DeclarationListGroup)
    for row in rows:
        assert row.group_words == group_words(row.group, OutputLanguage.EN) != row.group.value
    filed = next(row for row in rows if row.state == "aeat_unlinked")
    assert filed.opens_aeat_filing and filed.next_step is None
    assert filed.help_words == tr("workspace.declarations.list.aeat_unlinked.help.confirmed", locale="en")
    maybe = next(row for row in rows if row.state == "maybe")
    assert not maybe.opens_aeat_filing and maybe.help_words == tr("workspace.declarations.list.maybe.help", locale="en")


def test_the_new_declaration_dialog_offers_the_admitted_addresses_with_the_due_one_first() -> None:
    draft = _local(DeclarationSummaryState.DRAFT)
    later = _entry(external=False, period=Period.from_year_and_code(_YEAR, "2T"), close=date(_YEAR, 7, 21))
    rows = declaration_list_rows(_workspace(draft), _calendar(later))
    admitted = (
        DeclarationTarget("303", _PERIOD),
        DeclarationTarget("303", later.period),
        DeclarationTarget("390", Period.from_year_and_code(_YEAR, "0A")),
    )

    targets = {
        (target.modelo, target.period_code): target
        for target in worded_creation_targets(
            rows, admitted, OutputLanguage.EN, as_of=_AS_OF, dated_by_registry=_undated
        )
    }

    assert set(targets) == {("303", "1T"), ("303", "2T"), ("390", "0A")}
    existing = targets["303", "1T"].existing
    assert existing is not None and existing.work_unit_id == "a" * 64 and existing.state_words
    suggested = targets["303", "2T"]
    assert suggested.suggested and suggested.expected and suggested.existing is None
    assert suggested.deadline == date(_YEAR, 7, 21) and suggested.deadline_text == f"Jul 21, {_YEAR}"
    assert not targets["390", "0A"].expected
    assert [target.suggested for target in targets.values()].count(True) == len({modelo for modelo, _ in targets})
    # With nothing admitted, the returns due are what the dialog offers.
    offered = [
        (item.modelo, item.period_code)
        for item in worded_creation_targets(rows, (), OutputLanguage.EN, as_of=_AS_OF, dated_by_registry=_undated)
    ]
    assert offered == [("303", "2T")]


def test_each_modelo_starts_on_its_return_due_else_its_latest_ended_period() -> None:
    due = _entry(external=False, period=Period.from_year_and_code(_YEAR, "2T"), close=date(_YEAR, 7, 21))
    rows = declaration_list_rows(_workspace(), _calendar(due))
    # The dialog was opened on 30 April of the horizon year: its ejercicio has not ended, the one before has.
    admitted = (
        DeclarationTarget("303", _PERIOD),
        DeclarationTarget("303", due.period),
        *(
            DeclarationTarget("390", Period.from_year_and_code(year, "0A"))
            for year in filing_year_envelope().years[-3:]
        ),
    )

    suggested = {
        (target.modelo, target.filing_year, target.period_code)
        for target in worded_creation_targets(
            rows, admitted, OutputLanguage.EN, as_of=_AS_OF, dated_by_registry=_undated
        )
        if target.suggested
    }

    assert suggested == {("303", _YEAR, "2T"), ("390", _YEAR - 1, "0A")}


def _annual_390_due(year: int) -> DeclarationsCalendarEntryRefV1:
    """An annual Modelo 390 listed due and not started, its window in January of the following year."""
    close = date(year + 1, 1, 30)
    return DeclarationsCalendarEntryRefV1(
        modelo="390",
        filing_year=year,
        period=Period.from_year_and_code(year, "0A"),
        opens_on=date(year + 1, 1, 1),
        closes_on=close,
        adjusted_closes_on=close,
        shift_reason="unchanged",
        holiday_coverage=DeadlineHolidayCoverage.NATIONAL_ONLY,
        evaluated_on=_AS_OF,
        days_overdue=(_AS_OF - close).days if close < _AS_OF else None,
        legal_status=ObligationStatus.OVERDUE if close < _AS_OF else ObligationStatus.UPCOMING,
        user_state=OverviewPeriodState.LATE if close < _AS_OF else OverviewPeriodState.DUE,
        local_filing_state=OverviewLocalFilingState.NOT_READY_TO_FILE,
        aeat_submission_state=OverviewAeatSubmissionState.NOT_OBSERVED,
        justificante_verified=False,
        evidence_conflicted=False,
        source=OverviewCalendarEntrySource.REGISTRY_DEADLINE,
    )


def test_a_modelo_with_several_years_due_starts_on_the_newest() -> None:
    # Two annual returns are listed due and not started: the dialog opens on the newer, and the older stays offered.
    older, newer = _annual_390_due(_YEAR - 2), _annual_390_due(_YEAR - 1)
    rows = declaration_list_rows(_workspace(), _calendar(older, newer))
    admitted = tuple(DeclarationTarget("390", entry.period) for entry in (older, newer))

    targets = worded_creation_targets(rows, admitted, OutputLanguage.EN, as_of=_AS_OF, dated_by_registry=_undated)

    assert [(target.filing_year, target.suggested) for target in targets] == [(_YEAR - 2, False), (_YEAR - 1, True)]


@pytest.mark.parametrize("language", tuple(OutputLanguage))
def test_every_period_offered_carries_its_deadline_or_says_why_it_has_none(language: OutputLanguage) -> None:
    listed = _annual_390_due(_YEAR - 1)
    unlisted = Period.from_year_and_code(_YEAR - 3, "0A")
    workspace = _workspace().model_copy(
        update={"creation_targets": (DeclarationTarget("390", unlisted), DeclarationTarget("390", listed.period))}
    )
    calendar = _calendar(listed)
    request = ModeloDeclarationsListRequest(
        profile_id=UUID("13000000-0000-4000-8000-000000000450"), output_language=language
    )

    targets = {
        target.filing_year: target
        for target in project_declarations_list(
            request, workspace, calendar, dated_by_registry=_undated
        ).creation_targets
    }
    unread = calendar.model_copy(
        update={
            "sources": tuple(
                source.model_copy(update={"availability": HomeAvailability.UNAVAILABLE, "item_count": None})
                if source.source is DeclarationsCalendarSource.SCHEDULE
                else source
                for source in calendar.sources
            )
        }
    )
    unread_target = next(
        target
        for target in project_declarations_list(request, workspace, unread, dated_by_registry=_undated).creation_targets
        if target.filing_year == _YEAR - 3
    )

    assert targets[_YEAR - 1].deadline == listed.adjusted_closes_on
    assert targets[_YEAR - 1].deadline_missing_words is None
    without = targets[_YEAR - 3]
    assert without.deadline is None and without.deadline_text is None
    assert without.deadline_missing_words == tr(
        "workspace.declarations.list.new.deadline_missing.not_listed",
        from_date=date_text(calendar.query_range.from_date, language),
        to_date=date_text(calendar.query_range.to_date, language),
        locale=language.value,
    )
    assert "{" not in without.deadline_missing_words
    assert unread_target.deadline_missing_words == tr(
        "workspace.declarations.list.new.deadline_missing.calendar_unread", locale=language.value
    )


def test_a_period_the_calendar_does_not_list_takes_the_deadline_its_registry_window_dates() -> None:
    # The calendar lists only what the profile owes; an address it leaves out, such as a modelo the profile has
    # not decided, still closes on the day the registry's own window dates, and says so rather than a range.
    listed = _annual_390_due(_YEAR - 1)
    unlisted = Period.from_year_and_code(_YEAR, "1T")
    dated_close = date(_YEAR, 4, 20)
    other_close = date(_YEAR - 1, 1, 1)
    workspace = _workspace().model_copy(
        update={"creation_targets": (DeclarationTarget("130", unlisted), DeclarationTarget("390", listed.period))}
    )
    request = ModeloDeclarationsListRequest(
        profile_id=UUID("13000000-0000-4000-8000-000000000450"), output_language=OutputLanguage.EN
    )
    asked: list[tuple[str, Period]] = []

    def registry(modelo: str, period: Period) -> date | None:
        asked.append((modelo, period))
        return dated_close if (modelo, period) == ("130", unlisted) else other_close

    targets = {
        target.modelo: target
        for target in project_declarations_list(
            request, workspace, _calendar(listed), dated_by_registry=registry
        ).creation_targets
    }

    assert targets["130"].deadline == dated_close
    assert targets["130"].deadline_text == date_text(dated_close, OutputLanguage.EN)
    assert targets["130"].deadline_missing_words is None
    # A listed period keeps the calendar's own deadline, and the registry is not asked for it.
    assert targets["390"].deadline == listed.adjusted_closes_on
    assert asked == [("130", unlisted)]


def test_the_list_says_what_it_could_read_and_never_passes_a_partial_read_for_everything() -> None:
    workspace = _zone_stale(_workspace())
    calendar = _calendar(_entry(external=False))
    never = calendar.model_copy(
        update={
            "sources": tuple(
                source.model_copy(
                    update={
                        "availability": HomeAvailability.NEVER_CAPTURED,
                        "observed_at": None,
                        "item_count": None,
                        "reason_code": "home.aeat.never_captured",
                    }
                )
                if source.source is DeclarationsCalendarSource.AEAT_EVIDENCE
                else source
                for source in calendar.sources
            )
        }
    )

    zones = zone_states(workspace, OutputLanguage.EN)
    sources = calendar_sources(never, OutputLanguage.EN)
    notices = source_notices(workspace, never, OutputLanguage.EN)

    assert [zone.zone for zone in zones] == list(DeclarationsWorkspaceZone)
    stale = next(zone for zone in zones if zone.zone is DeclarationsWorkspaceZone.FILING_HISTORY)
    assert stale.availability is DeclarationsWorkspaceAvailability.STALE
    assert stale.words == tr("workspace.declarations.availability.stale", locale="en")
    aeat = next(source for source in sources if source.source is DeclarationsCalendarSource.AEAT_EVIDENCE)
    assert aeat.observed_at is None and tr("workspace.declarations.calendar.never_observed", locale="en") in aeat.words
    assert notices == (aeat.words, tr("workspace.declarations.refusal.source", locale="en"))
    schedule = next(source for source in sources if source.source is DeclarationsCalendarSource.SCHEDULE)
    assert f"Apr 30, {_YEAR} 12:00 UTC" in schedule.words, schedule.words
    fresh = calendar_sources(calendar, OutputLanguage.EN)
    aeat_read = next(item.words for item in fresh if item.source is DeclarationsCalendarSource.AEAT_EVIDENCE)
    assert source_notices(_workspace(), calendar, OutputLanguage.EN) == (aeat_read,)


def test_a_deadline_without_its_holiday_calendar_is_noted_and_a_national_one_is_final() -> None:
    national = _entry(external=False)
    unverified = national.model_copy(update={"holiday_coverage": DeadlineHolidayCoverage.CALENDAR_UNAVAILABLE})

    noted = deadline_note_words(declaration_list_rows(_workspace(), _calendar(unverified)), OutputLanguage.ES)
    final = deadline_note_words(declaration_list_rows(_workspace(), _calendar(national)), OutputLanguage.ES)

    assert noted == holiday_coverage_statement(DeadlineHolidayCoverage.CALENDAR_UNAVAILABLE, OutputLanguage.ES)
    assert noted != holiday_coverage_statement(DeadlineHolidayCoverage.CALENDAR_UNAVAILABLE, OutputLanguage.EN)
    assert final is None


def test_the_public_list_carries_what_it_could_read_and_the_dialogs_addresses_and_round_trips() -> None:
    workspace = _zone_stale(_workspace(_local(DeclarationSummaryState.DRAFT))).model_copy(
        update={"creation_targets": (DeclarationTarget("303", Period.from_year_and_code(_YEAR, "2T")),)}
    )
    request = ModeloDeclarationsListRequest(
        profile_id=UUID("13000000-0000-4000-8000-000000000450"), output_language=OutputLanguage.EN
    )

    unverified = _entry(external=False).model_copy(
        update={"holiday_coverage": DeadlineHolidayCoverage.CALENDAR_UNAVAILABLE}
    )
    projection = project_declarations_list(request, workspace, _calendar(unverified), dated_by_registry=_undated)

    assert [zone.zone for zone in projection.zones] == list(DeclarationsWorkspaceZone)
    assert {source.source for source in projection.sources} == set(DeclarationsCalendarSource)
    assert tr("workspace.declarations.refusal.source", locale="en") in projection.notices
    assert projection.deadline_note_words is not None
    assert [(target.modelo, target.period_code) for target in projection.creation_targets] == [("303", "2T")]
    assert all(row.group_words for row in projection.rows)
    restored = ModeloDeclarationsListProjectionV1.model_validate_json(projection.model_dump_json())
    assert restored == projection


def test_a_return_the_aeat_holds_opens_its_notes_in_the_rows_language_and_no_other_row_does() -> None:
    request = ModeloDeclarationsListRequest(
        profile_id=UUID("13000000-0000-4000-8000-000000000450"), output_language=OutputLanguage.ES
    )
    later = _entry(external=False, period=Period.from_year_and_code(_YEAR, "2T"), close=date(_YEAR, 7, 21))

    projection = project_declarations_list(
        request,
        _workspace(_local(DeclarationSummaryState.DRAFT)),
        _calendar(_entry(external=True), later),
        dated_by_registry=_undated,
    )

    keys = ("confirmed", "no_refile", "unavailable")
    for row in projection.rows:
        if row.opens_aeat_filing:
            assert row.aeat_filing is not None
            assert row.aeat_filing.notes == tuple(
                tr(f"workspace.declarations.list.aeat_unlinked.help.{key}", locale="es") for key in keys
            )
        else:
            assert row.aeat_filing is None, row.key
    assert any(row.opens_aeat_filing for row in projection.rows)
    assert not any(hasattr(row.aeat_filing, "reference_id") for row in projection.rows)


def test_rows_by_state_follow_the_group_work_order_then_the_nearest_deadline() -> None:
    early = _entry(external=False, close=date(_YEAR, 4, 21))
    late = _entry(external=False, close=date(_YEAR, 7, 20), period=Period.from_year_and_code(_YEAR, "2T"))
    recorded = DeclarationListRow("w:1", "111", _PERIOD, "recorded", DeclarationListGroup.RECORDED, calendar=early)
    attention_late = DeclarationListRow(
        "d:2", "303", late.period, "not_started", DeclarationListGroup.ATTENTION, calendar=late
    )
    attention_early = DeclarationListRow(
        "d:1", "303", _PERIOD, "not_started", DeclarationListGroup.ATTENTION, calendar=early
    )
    attention_undated = DeclarationListRow("w:2", "130", _PERIOD, "draft", DeclarationListGroup.ATTENTION)
    ready = DeclarationListRow("w:3", "390", _PERIOD, "checked", DeclarationListGroup.READY)

    rows = [recorded, ready, attention_undated, attention_late, attention_early]

    assert sorted(rows, key=declaration_list_state_order_key) == [
        attention_early,
        attention_late,
        attention_undated,
        ready,
        recorded,
    ]


@pytest.mark.parametrize("language", [OutputLanguage.ES, OutputLanguage.EN])
def test_an_unanswered_alta_is_said_beside_the_rows_and_an_answered_one_is_not(language: OutputLanguage) -> None:
    """DISCRIMINATING: earlier periods are listed because the start date is unanswered, and the list says so."""
    request = ModeloDeclarationsListRequest(
        profile_id=UUID("13000000-0000-4000-8000-000000000450"), output_language=language
    )
    words = tr("workspace.declarations.notice.activity_start_unanswered", locale=language.value)

    unanswered = project_declarations_list(
        request,
        _workspace(),
        _calendar(_entry(external=False)),
        dated_by_registry=_undated,
        activity_start_unanswered=True,
    )
    answered = project_declarations_list(
        request, _workspace(), _calendar(_entry(external=False)), dated_by_registry=_undated
    )

    assert words in unanswered.notices
    assert words not in answered.notices
