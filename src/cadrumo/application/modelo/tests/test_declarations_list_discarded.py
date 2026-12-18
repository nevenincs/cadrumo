"""A discarded declaration stays in the list as history and never stands for the period it was started for."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from ....core.period import Period
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.deadlines.festivos import DeadlineHolidayCoverage
from ....domain.deadlines.models import ObligationStatus
from ....domain.modelos.work_unit import WorkUnitState
from ...overview.calendar_models import (
    OverviewAeatSubmissionState,
    OverviewCalendarEntrySource,
    OverviewCalendarRange,
    OverviewLocalFilingState,
    OverviewPeriodState,
)
from ...overview.coverage import ObligationCoverageReport
from ...overview.home import HomeAvailability
from ..declaration_summary import DeclarationSummary, DeclarationSummaryState
from ..declaration_targets import DeclarationTarget
from ..declarations_calendar import (
    DeclarationsCalendarEntryRefV1,
    DeclarationsCalendarProjectionV1,
    DeclarationsCalendarSource,
    DeclarationsCalendarSourceStateV1,
)
from ..declarations_list import declaration_list_rows, existing_declaration
from ..declarations_workspace_contracts import (
    DeclarationsWorkspaceAvailability,
    DeclarationsWorkspaceDeclarationRefV1,
    DeclarationsWorkspaceProjectionV1,
    DeclarationsWorkspaceSource,
    DeclarationsWorkspaceZone,
    DeclarationsWorkspaceZoneStateV1,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_PERIOD = Period.from_year_and_code(_YEAR, "1T")
_NOW = datetime(_YEAR, 4, 10, 12, tzinfo=UTC)
_TARGET = DeclarationTarget("303", _PERIOD)


def _declaration(work_unit_id: str, *, discarded: bool) -> DeclarationsWorkspaceDeclarationRefV1:
    return DeclarationsWorkspaceDeclarationRefV1(
        work_unit_id=work_unit_id,
        modelo="303",
        filing_year=_YEAR,
        period=_PERIOD,
        state=WorkUnitState.DESCARTADO if discarded else WorkUnitState.BORRADOR,
        has_current_calculation=False,
        has_current_filing=False,
        summary=DeclarationSummary(
            state=DeclarationSummaryState.DISCARDED if discarded else DeclarationSummaryState.DRAFT
        ),
    )


def _workspace(*declarations: DeclarationsWorkspaceDeclarationRefV1) -> DeclarationsWorkspaceProjectionV1:
    return DeclarationsWorkspaceProjectionV1(
        bucket_id="13000000-0000-4000-8000-000000000451",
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


def _calendar() -> DeclarationsCalendarProjectionV1:
    """The quarter's return, due and not started."""
    close = date(_YEAR, 4, 20)
    entry = DeclarationsCalendarEntryRefV1(
        modelo="303",
        filing_year=_YEAR,
        period=_PERIOD,
        opens_on=date(_YEAR, 4, 1),
        closes_on=close,
        adjusted_closes_on=close,
        shift_reason="unchanged",
        holiday_coverage=DeadlineHolidayCoverage.NATIONAL_ONLY,
        evaluated_on=_NOW.date(),
        days_overdue=None,
        legal_status=ObligationStatus.UPCOMING,
        user_state=OverviewPeriodState.DUE,
        local_filing_state=OverviewLocalFilingState.NOT_READY_TO_FILE,
        aeat_submission_state=OverviewAeatSubmissionState.NOT_OBSERVED,
        justificante_verified=False,
        evidence_conflicted=False,
        source=OverviewCalendarEntrySource.REGISTRY_DEADLINE,
    )
    return DeclarationsCalendarProjectionV1(
        as_of=_NOW.date(),
        generated_at=_NOW,
        query_range=OverviewCalendarRange(from_date=date(_YEAR, 1, 1), to_date=date(_YEAR, 12, 31)),
        sources=tuple(
            DeclarationsCalendarSourceStateV1(
                source=source, availability=HomeAvailability.AVAILABLE, observed_at=_NOW, item_count=1
            )
            for source in DeclarationsCalendarSource
        ),
        entries=(entry,),
        coverage=ObligationCoverageReport(advised=()),
    )


def test_a_period_whose_declaration_was_discarded_is_listed_as_due_again() -> None:
    discarded = _declaration("a" * 64, discarded=True)

    rows = declaration_list_rows(_workspace(discarded), _calendar())

    assert [row.state for row in rows if row.declaration is discarded] == ["discarded"]
    assert [row.state for row in rows if row.declaration is None] == ["not_started"]
    assert existing_declaration(rows, _TARGET) is None


def test_the_declaration_in_use_is_the_one_opened_for_the_period() -> None:
    discarded = _declaration("a" * 64, discarded=True)
    replacement = _declaration("b" * 64, discarded=False)

    rows = declaration_list_rows(_workspace(discarded, replacement), _calendar())

    assert existing_declaration(rows, _TARGET) is replacement
    assert all(row.declaration is not None for row in rows)
