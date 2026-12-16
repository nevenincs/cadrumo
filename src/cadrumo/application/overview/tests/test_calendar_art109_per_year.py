"""The calendar judges each year's Modelo 130 on that year's art. 109 answer and names the years left open."""

from __future__ import annotations

from datetime import date

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.invoices.tests.catalogue_support import build_invoice_catalogue
from ....domain.user_profile.setup_answers import ART109_COVERAGE_PROFILE_PATH
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from ...invoices.source_resolver_ports import InvoiceSourceResolverPorts
from ...user_profile.projections import projection_for_taxpayer, record_to_path_values
from ...user_profile.tests.payer_fact_record_support import DECLARED_TAXPAYER_FACTS, PROFILE_ID
from ..applicability_evidence import bind_filing_year_applicability_evidence
from ..calendar import build_overview_calendar
from ..calendar_models import OverviewCalendar, OverviewCalendarRange

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_FIELD = "art109_activity_income_withholding_ge_70pct"


class _NoInvoices:
    def load(self, *, operation: PinnedAuthorityOperation):
        del operation
        return build_invoice_catalogue(())


def _calendar(operation: PinnedAuthorityOperation, *facts: UserProfileFact) -> OverviewCalendar:
    horizon = operation.supported_filing_years().horizon
    today = date(horizon + 1, 3, 1)
    record = create_user_profile_record(
        context=operation.profile_create_context(),
        profile_id=PROFILE_ID,
        facts=(*DECLARED_TAXPAYER_FACTS, *facts),
        setup_state=ProfileSetupState.COMPLETE,
    )
    schema = operation.profile_schema()
    return build_overview_calendar(
        projection_for_taxpayer(record, schema=schema, authority=operation),
        OverviewCalendarRange(from_date=date(horizon - 1, 4, 1), to_date=today),
        today=today,
        operation=operation,
        raw_values=record_to_path_values(record),
        show_suppressed=True,
        applicability_evidence=bind_filing_year_applicability_evidence(
            record=record,
            schema=schema,
            bucket_id=PROFILE_ID,
            invoice_source_ports=InvoiceSourceResolverPorts(catalogue_reader=_NoInvoices()),
            operation=operation,
            today=today,
        ),
    )


def _answer(value: bool, year: int) -> UserProfileFact:
    return UserProfileFact(
        path=ART109_COVERAGE_PROFILE_PATH, value=value, valid_from=date(year, 1, 1), valid_to=date(year, 12, 31)
    )


def _years_with_130(calendar: OverviewCalendar) -> set[int]:
    return {entry.period.filing_year for entry in calendar.entries if entry.modelo == "130"}


def _art109_warnings(calendar: OverviewCalendar) -> list[str]:
    return [warning.code for warning in calendar.warnings if warning.code == _FIELD]


def test_only_the_year_that_owes_130_is_listed_and_nothing_is_warned(operation: PinnedAuthorityOperation) -> None:
    exempt = operation.supported_filing_years().horizon
    calendar = _calendar(operation, _answer(False, exempt - 1), _answer(True, exempt))

    assert _years_with_130(calendar) == {exempt - 1}
    assert _art109_warnings(calendar) == []


def test_a_year_left_unanswered_is_undetermined_and_named_once(operation: PinnedAuthorityOperation) -> None:
    answered = operation.supported_filing_years().horizon - 1
    calendar = _calendar(operation, _answer(False, answered))

    assert _years_with_130(calendar) == {answered}
    assert _art109_warnings(calendar) == [_FIELD]


def test_an_undated_answer_leaves_every_year_undetermined_and_named_once(
    operation: PinnedAuthorityOperation,
) -> None:
    calendar = _calendar(operation, UserProfileFact(path=ART109_COVERAGE_PROFILE_PATH, value=False))

    assert _years_with_130(calendar) == set()
    assert _art109_warnings(calendar) == [_FIELD]
