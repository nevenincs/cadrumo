"""A Modelo 130 box read from an earlier return points at that return only where there is one to open.

A carry read from earlier returns is put right in them, so the form serves the
declarations as the place to correct it. A first quarter reads no earlier quarter
of its ejercicio (the 130 instructions' "autoliquidaciones anteriores [...] del
mismo ejercicio"), and a carry whose earlier returns the application does not hold
takes the filer's own figure instead: neither has a declaration to open, so the
form serves no area for them rather than a door that leads nowhere. Built by the
real form builder over the published registry, for every envelope year that files
the 130.
"""

from __future__ import annotations

import pytest

from ....core.external_constants import OutputLanguage
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.errors import EjercicioOrdenNotYetPublishedError, NoRevisionForPeriodError
from ....domain.modelos.codes import ModeloCode
from ..edit_admission import permitted_binding_entry
from ..row_filled_bindings import row_filled_binding_ids
from ..source_policy import SourceSurface
from ..work_form import build_modelo_work_form
from ..work_form_models import ModeloWorkForm
from ..work_form_service import modelo_form_snapshot
from .work_form_fixture import uncalculated_review

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_PREVIOUS_YEAR_INCOME = "irpf.previous_year_economic_activity_net_income"
_EARLIER_QUARTER_CARRIES = ("modelo-130-pagos-fraccionados-anteriores", "modelo-130-resultados-negativos-anteriores")
_FIRST_QUARTER = "1T"
_SECOND_QUARTER = "2T"


def _envelope_years_filing_the_130(operation: PinnedAuthorityOperation) -> tuple[int, ...]:
    years: list[int] = []
    for year in operation.supported_filing_years().years:
        try:
            for code in (_FIRST_QUARTER, _SECOND_QUARTER):
                operation.revision_for_context("130", filing_year=year, period=code)
        except (NoRevisionForPeriodError, EjercicioOrdenNotYetPublishedError):
            continue
        years.append(year)
    return tuple(years)


def _form(
    operation: PinnedAuthorityOperation, year: int, code: str, *, held_none_of: frozenset[str] | None
) -> ModeloWorkForm:
    """The 130 form of ``year`` and ``code``; ``held_none_of`` names the carries whose earlier returns are not held.

    ``None`` builds the form of a declaration whose edit was not admitted.
    """
    period = Period.from_year_and_code(year, code)
    revision_id = str(operation.revision_for_context("130", filing_year=year, period=code).id)
    snapshot = modelo_form_snapshot(operation, ModeloCode("130"), year, period, revision_id)
    revision = snapshot.revision
    layout = operation.form_layout("130", revision.id)
    surface = (
        None
        if held_none_of is None
        else tuple(
            permitted_binding_entry(
                binding,
                revision=revision,
                period=code,
                row_filled=row_filled_binding_ids(revision, layout),
                attestable_binding_ids=held_none_of,
            )
            for binding in revision.bindings
        )
    )
    return build_modelo_work_form(
        review=uncalculated_review(snapshot, operation, modelo="130", filing_year=year, period=period),
        snapshot=snapshot,
        layout=layout,
        revision=None,
        permitted_surface=surface,
        entered_casilla_ids=frozenset(),
        overridden_binding_ids=frozenset(),
        language=OutputLanguage.ES,
        authority=operation,
    )


def _surfaces(form: ModeloWorkForm) -> dict[str, set[SourceSurface]]:
    """Every area the form serves for each binding, over every field it feeds."""
    surfaces: dict[str, set[SourceSurface]] = {}
    for field in form.fields():
        for binding in field.bindings:
            surfaces.setdefault(str(binding.binding_id), set()).add(binding.policy.surface)
    return surfaces


def test_a_first_quarter_points_at_no_earlier_quarter_in_any_envelope_year(operation: PinnedAuthorityOperation) -> None:
    years = _envelope_years_filing_the_130(operation)
    assert years, "the support envelope files no 130 quarter, so this proves nothing"

    for year in years:
        surfaces = _surfaces(_form(operation, year, _FIRST_QUARTER, held_none_of=frozenset()))
        # Box 05 still shows its proven zero; it must not send the filer to an earlier quarter.
        assert _EARLIER_QUARTER_CARRIES[0] in surfaces, year
        for binding_id in _EARLIER_QUARTER_CARRIES:
            assert surfaces.get(binding_id, {SourceSurface.NONE}) == {SourceSurface.NONE}, (year, binding_id)


def test_a_later_quarter_points_at_its_earlier_quarters_in_every_envelope_year(
    operation: PinnedAuthorityOperation,
) -> None:
    years = _envelope_years_filing_the_130(operation)
    assert years, "the support envelope files no 130 quarter, so this proves nothing"

    for year in years:
        surfaces = _surfaces(_form(operation, year, _SECOND_QUARTER, held_none_of=frozenset()))
        assert surfaces["modelo-130-pagos-fraccionados-anteriores"] == {SourceSurface.DECLARATIONS}, year


def test_a_carry_the_filer_states_for_an_unheld_return_points_at_no_declaration(
    operation: PinnedAuthorityOperation,
) -> None:
    years = _envelope_years_filing_the_130(operation)
    assert years, "the support envelope files no 130 quarter, so this proves nothing"

    for year in years:
        unheld = _surfaces(_form(operation, year, _SECOND_QUARTER, held_none_of=frozenset({_PREVIOUS_YEAR_INCOME})))
        held = _surfaces(_form(operation, year, _SECOND_QUARTER, held_none_of=frozenset()))
        unadmitted = _surfaces(_form(operation, year, _SECOND_QUARTER, held_none_of=None))

        assert unheld[_PREVIOUS_YEAR_INCOME] == {SourceSurface.NONE}, year
        assert held[_PREVIOUS_YEAR_INCOME] == {SourceSurface.DECLARATIONS}, year
        # Without an admitted edit the form cannot tell, so it keeps the door the registry declares.
        assert unadmitted[_PREVIOUS_YEAR_INCOME] == {SourceSurface.DECLARATIONS}, year
