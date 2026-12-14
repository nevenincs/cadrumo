"""Modelo 100 casilla 0512: the mínimo del contribuyente of the gravamen autonómico.

Each comunidad may approve its own mínimo del contribuyente and age increments for
the gravamen autonómico (Ley 22/2009 art. 46.1.a); where it approves none, the
state amounts of LIRPF art. 57 apply. The expected amounts below are transcribed
from the AEAT Renta manuals' chapter on the mínimo personal y familiar, section
"Importes del mínimo personal y familiar aprobados por las Comunidades Autónomas
para el cálculo del gravamen autonómico" (Renta 2022 manual, parte 1, pp. 936-944;
Renta 2023, pp. 1108-1115; Renta 2024, pp. 1200-1206; Renta 2025, same section),
not from the registry parameters. The 2022 and 2023 manuals list Andalucía,
Galicia, Madrid and the Comunitat Valenciana; Madrid's amounts rise for 2023 (Ley
13/2023, applicable from 1 January 2023); the 2024 manual adds Canarias (Ley
5/2024, effects from 1 January 2024) and the 2025 manual the Principado de
Asturias (Ley 3/2025, in force 3 December 2025).

The Comunitat Valenciana's amounts start on 28 October 2022, when Decreto-ley
14/2022 added them without earlier effect, so they reach the devengo of 31
December 2022 but no date before the decreto-ley's entry into force.

The territories walked here come from the residence catalogue, so Ceuta and
Melilla are covered as soon as the fact declares them. Neither city approves a
mínimo of its own, so both fall to the state amounts like the comunidades absent
from the manual's table.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.core.casilla_id import validated_casilla_id
from cadrumo.domain.calculations.registry.errors import RegistryError
from cadrumo.domain.calculations.registry.formula_expression import evaluate_expression
from cadrumo.domain.calculations.registry.schema import ModeloRevision
from cadrumo.domain.calculations.registry.tests.authored_editions import supported_authored_exercises

from .modelo_100_registry_support import authored_ccaa_choices, loaded_registry

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_CASILLA = validated_casilla_id("0512", surface="test_modelo_100_minimo_contribuyente_autonomico")
_CCAA_BINDING = "renta-profile-tax-residence-ccaa"
_BIRTH_DATE_BINDING = "renta-profile-taxpayer-birth-date"

#: LIRPF art. 57: general amount, increment from 65, further increment from 75.
_STATE = (Decimal("5550"), Decimal("1150"), Decimal("1400"))
_OWN_AMOUNTS_LATER = {
    "andalucia": (Decimal("5790"), Decimal("1200"), Decimal("1460")),
    "canarias": (Decimal("5606"), Decimal("1162"), Decimal("1414")),
    "galicia": (Decimal("5789"), Decimal("1199"), Decimal("1460")),
    "madrid": (Decimal("5956.65"), Decimal("1234.26"), Decimal("1502.58")),
    "comunidad_valenciana": (Decimal("6105"), Decimal("1265"), Decimal("1540")),
}
_OWN_AMOUNTS_FIRST = {
    "andalucia": (Decimal("5790"), Decimal("1200"), Decimal("1460")),
    "galicia": (Decimal("5789"), Decimal("1199"), Decimal("1460")),
    "madrid": (Decimal("5777.55"), Decimal("1197.15"), Decimal("1457.40")),
    "comunidad_valenciana": (Decimal("6105"), Decimal("1265"), Decimal("1540")),
}
#: The four supported editions in order: Madrid rises in the second, Canarias joins in the third and
#: Asturias in the fourth (see the module docstring).
_OWN_AMOUNTS = dict(
    zip(
        supported_authored_exercises("100"),
        (
            _OWN_AMOUNTS_FIRST,
            {**_OWN_AMOUNTS_FIRST, "madrid": (Decimal("5956.65"), Decimal("1234.26"), Decimal("1502.58"))},
            _OWN_AMOUNTS_LATER,
            {**_OWN_AMOUNTS_LATER, "asturias": (Decimal("6105"), Decimal("1265"), Decimal("1540"))},
        ),
        strict=True,
    )
)
#: Decreto-ley 14/2022 (Comunitat Valenciana) enters into force on this date, with no earlier effect.
_VALENCIA_MINIMO_IN_FORCE = loaded_registry()[1].legal["valenciana-ley-13-1997:art-2-bis"].effective_from
_CCAA = tuple(str(token) for token in authored_ccaa_choices())
#: Ages at the end of the tax period, including both increment boundaries.
_AGES = (40, 64, 65, 74, 75, 90)


def _revisions() -> dict[int, ModeloRevision]:
    return {int(revision_id): revision for revision_id, revision in loaded_registry()[0]["100"].revisions.items()}


def _computed_years() -> tuple[int, ...]:
    return tuple(
        sorted(
            year
            for year, revision in _revisions().items()
            if any(formula.target_casilla_id == _CASILLA for formula in revision.formulas)
        )
    )


def _expected(year: int, ccaa: str, age: int) -> Decimal:
    base, from_65, from_75 = _OWN_AMOUNTS[year].get(ccaa, _STATE)
    return base + (from_65 if age >= 65 else Decimal(0)) + (from_75 if age >= 75 else Decimal(0))


def _computed(year: int, ccaa: str, age: int, *, on: date | None = None) -> Decimal:
    revision = _revisions()[year]
    (formula,) = (formula for formula in revision.formulas if formula.target_casilla_id == _CASILLA)
    return evaluate_expression(
        formula.expression,
        operation=pinned_operation_for_tests(),
        values={},
        binding_values={},
        parameters={parameter.id: parameter for parameter in revision.parameters},
        date_context={"filing_period": on or date(year, 12, 31)},
        relation_values={},
        unresolved_relation_ids=frozenset(),
        unresolved_casilla_ids=set(),
        operand_refs=[],
        operand_casilla_refs=[],
        operand_values=[],
        enum_binding_values={_CCAA_BINDING: ccaa},
        date_binding_values={_BIRTH_DATE_BINDING: date(year - age, 12, 31)},
        filing_year=year,
    )


def test_0512_is_computed_exactly_in_the_editions_the_manual_amounts_cover() -> None:
    assert _computed_years() == tuple(sorted(_OWN_AMOUNTS))


@pytest.mark.parametrize("year", sorted(_OWN_AMOUNTS))
@pytest.mark.parametrize("ccaa", _CCAA)
def test_0512_takes_the_comunidad_amounts_and_age_increments(year: int, ccaa: str) -> None:
    for age in _AGES:
        assert _computed(year, ccaa, age) == _expected(year, ccaa, age), (year, ccaa, age)


def test_valencia_amounts_start_when_decreto_ley_14_2022_enters_into_force() -> None:
    assert _computed(
        _VALENCIA_MINIMO_IN_FORCE.year, "comunidad_valenciana", 40, on=_VALENCIA_MINIMO_IN_FORCE
    ) == Decimal("6105")
    with pytest.raises(RegistryError):
        _computed(
            _VALENCIA_MINIMO_IN_FORCE.year, "comunidad_valenciana", 40, on=_VALENCIA_MINIMO_IN_FORCE - timedelta(days=1)
        )
