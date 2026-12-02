"""A Modelo 303 form shows its own exercise and period before any calculation, and no unplaced boxes.

Every edition the support envelope reaches is built through the real form
assembly, before anything is calculated. The identification boxes take the
work's own exercise and period, say that the value comes from the declaration
itself and name the period in words; the form keeps no list of boxes it could
not place, which a person cannot act on.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from ....core.external_constants import OutputLanguage
from ....core.period import Period, accepted_filing_period_codes
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.errors import EjercicioOrdenNotYetPublishedError, NoRevisionForPeriodError
from ..source_policy import SourceFamily
from ..work_form_field_vocabulary import ModeloFormOrigin
from ..work_form_models import ModeloFormField, ModeloFormOutlineKind, ModeloWorkForm
from ..work_form_wording import field_value_text, origin_words, period_words, worded_form
from .work_form_fixture import built_form, form_casilla

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_MODELO = "303"


def _contexts(operation: PinnedAuthorityOperation) -> dict[str, list[tuple[int, str]]]:
    """Every filing context of the modelo the support envelope reaches, by the edition that governs it."""
    contexts: dict[str, list[tuple[int, str]]] = {}
    for year in operation.supported_filing_years().years:
        for code in accepted_filing_period_codes():
            try:
                revision = operation.revision_for_context(_MODELO, filing_year=year, period=code)
            except (NoRevisionForPeriodError, EjercicioOrdenNotYetPublishedError):
                continue
            contexts.setdefault(str(revision.id), []).append((year, code))
    return contexts


def _role_casilla(form: ModeloWorkForm, operation: PinnedAuthorityOperation, role: str) -> str:
    """The one casilla of the form's edition that carries ``role``."""
    revision = operation.revision(_MODELO, str(form.registry_revision_id))
    (casilla_id,) = (str(casilla.id) for casilla in revision.casillas if casilla.semantic_role == role)
    return casilla_id


def _role_field(form: ModeloWorkForm, operation: PinnedAuthorityOperation, role: str) -> ModeloFormField:
    return form_casilla(form, _role_casilla(form, operation, role))


def test_no_edition_presents_a_list_of_unplaced_boxes(operation: PinnedAuthorityOperation) -> None:
    contexts = _contexts(operation)
    assert contexts, "the support envelope reaches no Modelo 303 edition, so this proves nothing"
    kept_apart = {
        revision_id: [str(field.address) for field in form.other_boxes]
        for revision_id, coordinates in contexts.items()
        for form in (built_form(operation, _MODELO, *coordinates[0]),)
        if form.other_boxes
    }
    assert kept_apart == {}
    for coordinates in contexts.values():
        outline = built_form(operation, _MODELO, *coordinates[0]).outline
        assert all(group.kind is not ModeloFormOutlineKind.OTHER_BOXES for group in outline)


@pytest.mark.parametrize("language", [OutputLanguage.ES, OutputLanguage.EN])
def test_every_edition_shows_its_exercise_and_period_before_calculation(
    operation: PinnedAuthorityOperation, language: OutputLanguage
) -> None:
    expected_words = {OutputLanguage.ES: "De esta declaración", OutputLanguage.EN: "From this declaration"}[language]
    for coordinates in _contexts(operation).values():
        for year, code in coordinates:
            form = worded_form(built_form(operation, _MODELO, year, code, language=language))
            assert form.calculation_revision_id is None
            period = Period.from_year_and_code(year, code)
            exercise = _role_field(form, operation, "filing_year")
            named_period = _role_field(form, operation, "filing_period")
            assert exercise.value == Decimal(year)
            assert exercise.value_text == str(year)
            assert named_period.value == period.registry_token
            assert named_period.value_text == period_words(period, language)
            for field in (exercise, named_period):
                assert field.origin is ModeloFormOrigin.INFORMATIONAL
                assert field.source is not None
                assert field.source.family is SourceFamily.THIS_DECLARATION
                assert field.origin_words == expected_words


def test_a_calculated_period_is_still_named_in_words(operation: PinnedAuthorityOperation) -> None:
    """After a calculation the boxes hold the values it projected, and still say where they come from."""
    for coordinates in _contexts(operation).values():
        year, code = coordinates[-1]
        period = Period.from_year_and_code(year, code)
        blank = built_form(operation, _MODELO, year, code)
        held = {
            _role_casilla(blank, operation, "filing_year"): Decimal(year),
            _role_casilla(blank, operation, "filing_period"): period.registry_token,
        }
        form = worded_form(built_form(operation, _MODELO, year, code, held=held, calculated=True))
        named = _role_field(form, operation, "filing_period")
        assert named.value_text == period_words(period, OutputLanguage.EN)
        assert named.origin_words == "From this declaration"
        assert _role_field(form, operation, "filing_year").value_text == str(year)


def test_an_empty_reference_box_says_it_has_no_value_yet(operation: PinnedAuthorityOperation) -> None:
    """A reference box that holds nothing never reads as a reference value next to an empty figure."""
    year, code = next(iter(_contexts(operation).values()))[0]
    form = built_form(operation, _MODELO, year, code, language=OutputLanguage.ES)
    held = _role_field(form, operation, "filing_year")
    empty = held.model_copy(update={"value": None, "source": None})
    words = origin_words(empty, language=OutputLanguage.ES, calculated=False)
    assert words == "Aún sin valor"
    assert words != origin_words(held.model_copy(update={"source": None}), language=OutputLanguage.ES)
    assert field_value_text(empty, OutputLanguage.ES) is None
