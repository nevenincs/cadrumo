"""Home names the declarations, the next steps and the filing dates the declarations list shows."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID

import pytest

from ...core.i18n.render import tr
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...domain.deadlines.festivos import DeadlineHolidayCoverage
from ...domain.deadlines.models import ObligationStatus
from ...domain.modelos.work_unit import WorkUnit, WorkUnitCatalogue, WorkUnitState
from ..modelo.calculation_screen import calculation_screen_outdated_message_key
from ..modelo.declaration_summary import DeclarationSummary, DeclarationSummaryState
from ..modelo.declarations_calendar import (
    DeclarationsCalendarEntryRefV1,
    DeclarationsCalendarProjectionV1,
    DeclarationsCalendarSource,
    DeclarationsCalendarSourceStateV1,
)
from ..modelo.declarations_list_operation import ModeloDeclarationsListRequest, project_declarations_list
from ..modelo.declarations_workspace_contracts import (
    DeclarationsWorkspaceAvailability,
    DeclarationsWorkspaceDeclarationRefV1,
    DeclarationsWorkspaceProjectionV1,
    DeclarationsWorkspaceSource,
    DeclarationsWorkspaceZone,
    DeclarationsWorkspaceZoneStateV1,
)
from ..operations.error_detail import served_words_language
from ..overview.calendar_models import (
    OverviewAeatSubmissionState,
    OverviewCalendarEntrySource,
    OverviewCalendarRange,
    OverviewLocalFilingState,
    OverviewPeriodState,
)
from ..overview.coverage import ObligationCoverageReport
from ..overview.home import (
    HomeAccountSession,
    HomeAvailability,
    HomeDeclarationState,
    HomeProjectionV1,
    HomeSessionPosture,
    HomeZoneState,
    compose_home_projection,
)
from ..workbench_generation_home import home_declaration_actions, home_declaration_rows, secure_profile_home_input
from ..workbench_generation_home_words import serve_home_projection
from .workbench_generation_support import PROFILE_ID, work_unit

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_AS_OF = date(_YEAR, 12, 1)
_NOW = datetime(_YEAR, 12, 1, 9, tzinfo=UTC)
_AVAILABLE = HomeZoneState(availability=HomeAvailability.AVAILABLE, observed_at=_NOW)


def _undated(_modelo: str, _period: Period) -> date | None:
    """A registry dating no address; Home and the list's rows never read the new-declaration choices."""
    return None


def _entry(modelo: str, code: str, close: date) -> DeclarationsCalendarEntryRefV1:
    overdue = close < _AS_OF
    return DeclarationsCalendarEntryRefV1(
        modelo=modelo,
        filing_year=_YEAR,
        period=Period.from_year_and_code(_YEAR, code),
        opens_on=close.replace(day=1),
        closes_on=close,
        adjusted_closes_on=close,
        shift_reason="unchanged",
        holiday_coverage=DeadlineHolidayCoverage.NATIONAL_ONLY,
        evaluated_on=_AS_OF,
        days_overdue=(_AS_OF - close).days if overdue else None,
        legal_status=ObligationStatus.OVERDUE if overdue else ObligationStatus.UPCOMING,
        user_state=OverviewPeriodState.LATE if overdue else OverviewPeriodState.DUE,
        local_filing_state=OverviewLocalFilingState.NOT_READY_TO_FILE,
        aeat_submission_state=OverviewAeatSubmissionState.NOT_OBSERVED,
        justificante_verified=False,
        evidence_conflicted=False,
        source=OverviewCalendarEntrySource.REGISTRY_DEADLINE,
    )


def _local(unit: WorkUnit, summary: DeclarationSummary) -> DeclarationsWorkspaceDeclarationRefV1:
    return DeclarationsWorkspaceDeclarationRefV1(
        work_unit_id=unit.work_unit_id,
        modelo=unit.modelo,
        filing_year=unit.filing_year,
        period=unit.period,
        state=WorkUnitState.BORRADOR,
        has_current_calculation=True,
        has_current_filing=False,
        summary=summary,
    )


def _workspace(*declarations: DeclarationsWorkspaceDeclarationRefV1) -> DeclarationsWorkspaceProjectionV1:
    return DeclarationsWorkspaceProjectionV1(
        bucket_id=PROFILE_ID,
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


def _calendar(*entries: DeclarationsCalendarEntryRefV1) -> DeclarationsCalendarProjectionV1:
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
        coverage=ObligationCoverageReport(),
    )


@pytest.fixture
def portfolio(
    authority_operation: PinnedAuthorityOperation,
) -> tuple[DeclarationsWorkspaceProjectionV1, DeclarationsCalendarProjectionV1, WorkUnitCatalogue]:
    """Four overdue returns, two with local work, and one still to come.

    The first quarter's calculation predates the checks its figures need, so
    the list offers working it out again; the second is checked.
    """
    first = work_unit(authority_operation, "303", _YEAR, "1T")
    second = work_unit(authority_operation, "303", _YEAR, "2T")
    workspace = _workspace(
        _local(first, DeclarationSummary(state=DeclarationSummaryState.CALCULATED, calculation_outdated=True)),
        _local(second, DeclarationSummary(state=DeclarationSummaryState.CHECKED)),
    )
    calendar = _calendar(
        _entry("303", "1T", date(_YEAR, 4, 20)),
        _entry("303", "2T", date(_YEAR, 7, 20)),
        _entry("303", "3T", date(_YEAR, 10, 20)),
        _entry("130", "3T", date(_YEAR, 10, 20)),
        _entry("303", "4T", date(_YEAR, 12, 30)),
    )
    units = WorkUnitCatalogue(work_units={unit.work_unit_id: unit for unit in (first, second)})
    return workspace, calendar, units


def _home(
    workspace: DeclarationsWorkspaceProjectionV1,
    calendar: DeclarationsCalendarProjectionV1,
    units: WorkUnitCatalogue,
) -> HomeProjectionV1:
    language = served_words_language()
    source = secure_profile_home_input(
        observed_at=_NOW,
        account_session=HomeAccountSession(posture=HomeSessionPosture.ACTIVE, profile_label="Local profile"),
        agenda_evidence_state=_AVAILABLE,
        ledger=None,
        declarations=home_declaration_rows(workspace, calendar, units, language),
    )
    return serve_home_projection(compose_home_projection(source), language)


def test_home_lists_every_filing_date_the_declarations_list_counts(
    portfolio: tuple[DeclarationsWorkspaceProjectionV1, DeclarationsCalendarProjectionV1, WorkUnitCatalogue],
) -> None:
    workspace, calendar, units = portfolio
    home = _home(workspace, calendar, units)
    listed = project_declarations_list(
        ModeloDeclarationsListRequest(profile_id=UUID(PROFILE_ID), output_language=served_words_language()),
        workspace,
        calendar,
        dated_by_registry=_undated,
    )

    dated = {
        (row.modelo, row.period_code): row
        for row in listed.rows
        if row.days_overdue is not None or row.days_remaining is not None
    }
    agenda = {(item.modelo, str(item.period.code)): item for item in home.agenda}
    assert agenda.keys() == dated.keys(), "Home's filing dates differ from the dates the declarations list counts"
    assert sum(1 for row in dated.values() if row.days_overdue is not None) == 4
    for address, item in agenda.items():
        row = dated[address]
        assert item.due_on == row.deadline
        assert item.due_words == row.due_words
        assert item.modelo_words == row.modelo_title
        assert item.state_words == row.state_words
        assert item.work_unit_id == row.work_unit_id
    assert [item.due_on for item in home.agenda] == sorted(item.due_on for item in home.agenda)


def test_home_says_each_declaration_as_the_declarations_list_says_it(
    portfolio: tuple[DeclarationsWorkspaceProjectionV1, DeclarationsCalendarProjectionV1, WorkUnitCatalogue],
) -> None:
    workspace, calendar, units = portfolio
    home = _home(workspace, calendar, units)
    listed = project_declarations_list(
        ModeloDeclarationsListRequest(profile_id=UUID(PROFILE_ID), output_language=served_words_language()),
        workspace,
        calendar,
        dated_by_registry=_undated,
    )
    by_unit = {row.work_unit_id: row for row in listed.rows if row.work_unit_id is not None}

    assert {str(item.work_unit_id) for item in home.declarations} == by_unit.keys()
    for item in home.declarations:
        row = by_unit[str(item.work_unit_id)]
        assert item.state_words == row.state_words
        assert item.period_words == row.period_words
        assert item.modelo_words == row.modelo_title
        assert units.work_units[item.work_unit_id].name not in (item.modelo_words or "")
    states = {str(item.period.code): item.state for item in home.declarations}
    assert states == {"1T": HomeDeclarationState.NEEDS_REVIEW, "2T": HomeDeclarationState.READY}


def test_a_stale_calculation_is_offered_its_recalculation_naming_the_modelo_and_why(
    portfolio: tuple[DeclarationsWorkspaceProjectionV1, DeclarationsCalendarProjectionV1, WorkUnitCatalogue],
) -> None:
    workspace, calendar, units = portfolio
    language = served_words_language()
    actions = home_declaration_actions(home_declaration_rows(workspace, calendar, units, language))
    listed = project_declarations_list(
        ModeloDeclarationsListRequest(profile_id=UUID(PROFILE_ID), output_language=language),
        workspace,
        calendar,
        dated_by_registry=_undated,
    )
    stale = next(row for row in listed.rows if row.period_code == "1T")

    assert len(actions) == 2, "each declaration with open work offers its step"
    first = actions[0]
    assert first.action.action.action_id == "operator.modelo.work.calculate"
    assert first.work_unit_id is not None and str(first.work_unit_id) == stale.work_unit_id
    assert first.action_words == stale.next_step_words
    assert first.modelo_words == stale.modelo_title
    assert first.period_words == stale.period_words
    assert first.reason_words == tr(calculation_screen_outdated_message_key(), locale=language.value)
    for action in actions:
        assert action.modelo_words is not None and action.reason_words is not None


def test_an_unread_declarations_workspace_leaves_home_unavailable_never_empty(
    portfolio: tuple[DeclarationsWorkspaceProjectionV1, DeclarationsCalendarProjectionV1, WorkUnitCatalogue],
) -> None:
    _, calendar, units = portfolio
    source = secure_profile_home_input(
        observed_at=_NOW,
        account_session=HomeAccountSession(posture=HomeSessionPosture.ACTIVE, profile_label="Local profile"),
        agenda_evidence_state=_AVAILABLE,
        ledger=None,
        declarations=home_declaration_rows(None, calendar, units, served_words_language()),
    )

    assert source.declarations_state.availability is HomeAvailability.UNAVAILABLE
    assert source.agenda_state.availability is HomeAvailability.UNAVAILABLE
    assert (source.declarations, source.agenda) == ((), ())
