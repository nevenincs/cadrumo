"""A professional in estimación directa is never left without Modelo 130 while the RIRPF art. 109 answer is open.

RIRPF art. 109.1 obliges every taxpayer carrying on an economic activity to
make the pago fraccionado; apartado 2 exempts a professional activity only when
at least 70 per cent of its income bore retención or ingreso a cuenta, judged on
the previous year or, in the year the activity starts, on the period of the
payment itself (apartado 5). The profile states that coverage as a yes/no fact.
While it is unanswered each quarter of Modelo 130 is undecided rather than
dropped, so the calendar holds every quarter with the question that decides it,
the coverage advises the modelo as undetermined, and a declaration the filer
started by hand for one quarter does not settle the others. A stated "no" puts
every quarter on the calendar, a stated "yes" leaves none.

Each supported year is checked through the real calendar build, with the
activity starting on the first day of that year.
"""

from datetime import UTC, date, datetime

import pytest

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.deadlines.profiles import taxpayer_profile_from_mapping
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from ..calendar import build_overview_calendar
from ..calendar_models import OverviewCalendar, OverviewCalendarRange
from ..coverage import CoverageAdviceReason

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_M130 = "130"
_ART109 = "art109_activity_income_withholding_ge_70pct"
_QUARTERS = {"1T", "2T", "3T", "4T"}
_BUCKET_ID = "5d0b8b0e-2f7a-4c55-9a43-0f1b6c3e9a21"
_SUPPORTED_YEARS = tuple(range(filing_year_envelope().floor, filing_year_envelope().horizon + 1))


def _facts(year: int) -> dict[str, object]:
    return {
        "identity.tax_id": "12345678Z",
        "activities.description": "consultoría",
        "taxpayer_type.entity_type": "natural_person",
        "taxpayer_type.irpf_income_categories": "actividad_economica",
        "taxpayer_type.fiscal_residency": "resident_irpf",
        "irpf.estimation_regime": "directa_simplificada",
        "censo.activity_start_date": date(year, 1, 1).isoformat(),
        "tax_residence.jurisdiction_scope": "common_regime",
        "iva.regime": "GENERAL",
        "iva.m303_regime_composition": "general",
        "iva.roi_enrolled": "false",
        "iva.redeme_enrolled": "false",
        "iva.cash_accounting_regime_enrolled": "false",
        "iva.voluntary_sii_enrolled": "false",
        "iva.hydrocarbon_deposit_advance_payment_deduction_entitled": "false",
        "censo.large_company": "false",
    }


def _work_unit(year: int, code: str) -> WorkUnit:
    period = Period.from_year_and_code(year, code)
    created_at = datetime(year, 1, 2, tzinfo=UTC)
    return WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=_BUCKET_ID,
            modelo=ModeloCode(_M130),
            filing_year=year,
            period=period,
            revision_id="art109-unanswered",
        ),
        bucket_id=_BUCKET_ID,
        modelo=ModeloCode(_M130),
        filing_year=year,
        period=period,
        revision_id="art109-unanswered",
        name=f"m130-{year}-{code}",
        created_at=created_at,
        updated_at=created_at,
    )


def _calendar(
    year: int,
    operation: PinnedAuthorityOperation,
    *,
    work_units: tuple[WorkUnit, ...] = (),
    answers: dict[str, object] | None = None,
) -> OverviewCalendar:
    values = {**_facts(year), **(answers or {})}
    return build_overview_calendar(
        taxpayer_profile_from_mapping(values, tax_id_default="12345678Z", authority=operation),
        OverviewCalendarRange(from_date=date(year, 1, 1), to_date=date(year + 1, 1, 31)),
        operation=operation,
        today=date(year, 12, 1),
        raw_values=values,
        show_suppressed=True,
        work_units=work_units,
    )


def _advice(calendar: OverviewCalendar) -> CoverageAdviceReason | None:
    return next((item.reason for item in calendar.coverage.advised if item.modelo == _M130), None)


def _scheduled_quarters(calendar: OverviewCalendar, year: int) -> set[str]:
    return {
        entry.period.registry_token
        for entry in calendar.entries
        if entry.modelo == _M130 and entry.period.filing_year == year
    }


@pytest.mark.parametrize("year", _SUPPORTED_YEARS)
def test_unanswered_coverage_holds_every_quarter_undecided_with_its_question(
    year: int, authority_operation: PinnedAuthorityOperation
) -> None:
    calendar = _calendar(year, authority_operation)

    held = {
        entry.period.registry_token: entry.reason
        for entry in calendar.suppressed_entries
        if entry.modelo == _M130 and entry.period.filing_year == year
    }
    assert set(held) == _QUARTERS
    question = next(warning for warning in calendar.warnings if warning.code == _ART109)
    assert _M130 in question.affected_modelos
    assert question.profile_field_path == f"irpf.{_ART109}"
    assert _advice(calendar) is CoverageAdviceReason.APPLICABILITY_UNDETERMINED
    assert _M130 not in calendar.coverage.surfaced


@pytest.mark.parametrize("year", _SUPPORTED_YEARS)
def test_a_quarter_started_by_hand_leaves_the_others_undetermined(
    year: int, authority_operation: PinnedAuthorityOperation
) -> None:
    calendar = _calendar(year, authority_operation, work_units=(_work_unit(year, "3T"),))

    assert _advice(calendar) is CoverageAdviceReason.APPLICABILITY_UNDETERMINED
    assert _M130 not in calendar.coverage.surfaced


@pytest.mark.parametrize("year", _SUPPORTED_YEARS)
def test_a_stated_no_schedules_every_quarter(year: int, authority_operation: PinnedAuthorityOperation) -> None:
    calendar = _calendar(year, authority_operation, answers={_ART109: "false"})

    assert _scheduled_quarters(calendar, year) == _QUARTERS
    assert _M130 in calendar.coverage.surfaced
    assert _advice(calendar) is None


@pytest.mark.parametrize("year", _SUPPORTED_YEARS)
def test_a_stated_yes_excludes_every_quarter(year: int, authority_operation: PinnedAuthorityOperation) -> None:
    calendar = _calendar(year, authority_operation, answers={_ART109: "true"})

    assert _scheduled_quarters(calendar, year) == set()
    assert _M130 in calendar.coverage.confidently_excluded
