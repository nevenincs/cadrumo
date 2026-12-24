"""The form serves whether its filing year is carried across from another edition.

The expected direction of each year comes from the authored editions the
published registry holds, not from the resolver under test: a year an edition
authors is not projected, a year after the newest edition projects forward and a
year before the oldest supported edition projects backward, also when an edition
of that year exists to read the returns filed in it.
"""

from __future__ import annotations

import pytest

from ....core.authority_grade import RegistryAuthorityGrade
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.schema_references import TemporalProjectionDirection
from ....domain.calculations.registry.tests.authored_editions import (
    authored_revisions,
    filing_year_envelope,
    projected_exercise,
    revision_selected_for,
    supported_authored_exercises,
)
from ..work_form_field_vocabulary import ModeloFormCasillaAddressV1
from .work_form_fixture import built_form

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_MODELO = "100"
_ANNUAL = "0A"
#: The annual period as the operator reads it; the registry's code is never shown.
_ANNUAL_WORDS_LOCALE_KEY = "application.modelo.finding_fact.period.annual"
_GRADE_WORDS_LOCALE_KEYS = {
    RegistryAuthorityGrade.APPLICABILITY: "application.modelo.work_form.authority_grade.applicability",
    RegistryAuthorityGrade.CALCULATION: "application.modelo.work_form.authority_grade.calculation",
    RegistryAuthorityGrade.FILING: "application.modelo.work_form.authority_grade.filing",
}
# Modelo 390 authors editions held at filing grade and one held below it, so its own years
# exercise an edition below filing grade as well as one at it.
_GRADED_MODELO = "390"


def test_an_authored_year_is_served_as_not_projected(operation: PinnedAuthorityOperation) -> None:
    years = supported_authored_exercises(_MODELO)
    assert years, "the registry authors no supported year, so this proves nothing"
    for year in years:
        projection = built_form(operation, _MODELO, year, _ANNUAL).year_projection
        assert projection.direction is TemporalProjectionDirection.AUTHORED, year
        assert projection.authored_filing_year == year
        assert projection.reachable_grade is RegistryAuthorityGrade.FILING, year
        assert projection.words is None, year


def test_a_year_after_the_newest_edition_is_served_as_projected_forward(operation: PinnedAuthorityOperation) -> None:
    year = projected_exercise(_MODELO)
    newest = authored_revisions(_MODELO)[-1]
    projection = built_form(operation, _MODELO, year, _ANNUAL).year_projection
    assert projection.direction is TemporalProjectionDirection.FORWARD
    assert projection.authored_filing_year < year
    assert newest.valid_to is not None
    assert projection.authored_filing_year == newest.valid_to.year
    assert projection.reachable_grade is not RegistryAuthorityGrade.FILING


@pytest.mark.parametrize(("modelo", "period"), [("303", "4T"), ("390", _ANNUAL)])
def test_a_year_whose_edition_only_reads_filed_returns_is_served_as_projected_backward(
    operation: PinnedAuthorityOperation, modelo: str, period: str
) -> None:
    floor = filing_year_envelope().floor
    year = floor - 1
    assert operation.filed_document_snapshot(modelo, filing_year=year, period=period).authored_filing_year == year

    projection = built_form(operation, modelo, year, period).year_projection

    assert projection.direction is TemporalProjectionDirection.BACKWARD
    assert projection.authored_filing_year == floor
    assert projection.reachable_grade is RegistryAuthorityGrade.CALCULATION
    assert projection.words is not None
    assert str(floor) in projection.words


def test_annual_planning_form_places_the_projected_evidence_as_a_working_figure(
    operation: PinnedAuthorityOperation,
) -> None:
    (delta,) = (item for item in operation.snapshot_globals().calculation_deltas if item.modelo_id == _MODELO)
    address = ModeloFormCasillaAddressV1(casilla_id=delta.evidence_casilla_id)

    form = built_form(operation, _MODELO, delta.first_tax_year, delta.period, entered=frozenset())
    (evidence,) = (field for field in form.fields() if field.address == address)
    assert evidence in form.working_figures
    assert form.year_projection.reachable_grade is RegistryAuthorityGrade.CALCULATION

    for year in (form.year_projection.authored_filing_year, delta.last_tax_year + 1):
        ordinary_form = built_form(operation, _MODELO, year, delta.period, entered=frozenset())
        assert all(field.address != address for field in ordinary_form.fields()), year


def test_a_projected_year_says_in_its_header_that_it_cannot_be_filed(operation: PinnedAuthorityOperation) -> None:
    year = projected_exercise(_MODELO)
    projection = built_form(operation, _MODELO, year, _ANNUAL).year_projection

    assert projection.words == tr(
        "application.modelo.findings.registry_filing_year_projected",
        modelo=_MODELO,
        filing_year=year,
        period=tr(_ANNUAL_WORDS_LOCALE_KEY, locale="en"),
        authored_filing_year=projection.authored_filing_year,
        locale="en",
    )
    assert _ANNUAL not in (projection.words or "")


@pytest.mark.parametrize("language", ["en", "es", "ca", "hu"])
def test_every_authored_year_names_the_grade_its_own_edition_reaches(
    operation: PinnedAuthorityOperation, language: str
) -> None:
    years = supported_authored_exercises(_GRADED_MODELO)
    grades = {revision_selected_for(_GRADED_MODELO, year, _ANNUAL).effective_authority_grade for year in years}
    assert RegistryAuthorityGrade.FILING in grades, "no filing-grade edition, so the silent case proves nothing"
    assert grades - {RegistryAuthorityGrade.FILING}, "no edition below filing grade, so this proves nothing"
    for year in years:
        declared = revision_selected_for(_GRADED_MODELO, year, _ANNUAL).effective_authority_grade
        projection = built_form(
            operation, _GRADED_MODELO, year, _ANNUAL, language=OutputLanguage(language)
        ).year_projection
        assert projection.direction is TemporalProjectionDirection.AUTHORED, year
        assert projection.reachable_grade is declared, year
        assert projection.reachable_grade_words == tr(_GRADE_WORDS_LOCALE_KEYS[declared], locale=language), year
        if declared is RegistryAuthorityGrade.FILING:
            assert projection.words is None, year
        else:
            assert projection.words == tr(
                "application.modelo.findings.registry_authority_grade_insufficient",
                modelo=_GRADED_MODELO,
                filing_year=year,
                period=tr(_ANNUAL_WORDS_LOCALE_KEY, locale=language),
                locale=language,
            ), year
            assert _ANNUAL not in (projection.words or ""), year


def test_a_projected_year_names_the_calculation_grade_it_reaches(operation: PinnedAuthorityOperation) -> None:
    projection = built_form(operation, _MODELO, projected_exercise(_MODELO), _ANNUAL).year_projection

    assert projection.reachable_grade_words == tr(_GRADE_WORDS_LOCALE_KEYS[projection.reachable_grade], locale="en")
