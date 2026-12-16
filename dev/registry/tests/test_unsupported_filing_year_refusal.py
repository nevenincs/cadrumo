"""A filing year outside the declared span is projected onto it, never refused for the year.

The declaration states the span the corpus authors for filing. A year below the
floor is keyed to the floor, a year above the horizon projects from the horizon,
and a declared hard ceiling pins later years to itself. The corpus also ships
historical revisions outside the span, and inspecting those stays possible.
"""

from __future__ import annotations

import pytest

from cadrumo.domain.calculations.registry.tests.filing_year_projection import project_filing_year

from ..compiler.authority import compiled_bundled_authority

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _declared_years() -> tuple[int, ...]:
    declaration = compiled_bundled_authority().catalogues.supported_filing_years
    assert declaration is not None, "the bundled registry declares no supported filing years"
    return tuple(declaration.years)


def test_every_declared_year_is_admitted() -> None:
    """Anti-tautology: a guard that refused everything would pass the refusal proof below."""
    for year in _declared_years():
        assert project_filing_year(compiled_bundled_authority(), year) == year


def test_filing_year_projection_delegates_to_the_declaration() -> None:
    """The projection carries no span of its own: every answer is the declaration's."""
    authority = compiled_bundled_authority()
    declaration = authority.catalogues.supported_filing_years
    assert declaration is not None, "the bundled registry declares no supported filing years"

    ceiling = declaration.hard_ceiling if declaration.hard_ceiling is not None else declaration.horizon
    probed = range(declaration.floor - 2, ceiling + 3)

    assert {year: project_filing_year(authority, year) for year in probed} == {
        year: declaration.projection_coordinate(year) for year in probed
    }


def test_a_year_below_the_declared_window_is_projected_onto_the_floor() -> None:
    floor = min(_declared_years())

    assert project_filing_year(compiled_bundled_authority(), floor - 1) == floor


def test_a_year_above_the_horizon_is_projected_from_the_horizon() -> None:
    """No revision names such a year; the newest declared one carries forward into it."""
    declaration = compiled_bundled_authority().catalogues.supported_filing_years
    assert declaration is not None
    assert declaration.hard_ceiling is None, "this proof assumes the bundled span is open above its horizon"

    assert project_filing_year(compiled_bundled_authority(), declaration.horizon + 1) == declaration.horizon


def test_a_declared_hard_ceiling_pins_later_years_to_itself() -> None:
    declaration = compiled_bundled_authority().catalogues.supported_filing_years
    assert declaration is not None
    closed = declaration.model_copy(update={"hard_ceiling": declaration.horizon + 1})

    assert closed.clamp_coordinate(closed.horizon + 1) == closed.horizon + 1
    assert closed.clamp_coordinate(closed.horizon + 2) == closed.horizon + 1


def test_registry_inspection_of_an_undeclared_year_is_untouched() -> None:
    """The guard must not reach revisions the corpus legitimately ships for older years.

    This is the failure mode of the earlier placement: Modelo 100 ships 2020 and
    2021 revisions that structural tests read. Loading and inspecting them must
    stay possible, because the guard governs FILING, not reading.
    """
    modelo_100 = compiled_bundled_authority().modelo("100")
    declared = set(_declared_years())

    historical = [revision for revision in modelo_100.revisions.values() if revision.valid_from.year not in declared]

    assert historical, "Modelo 100 ships no revision outside the declared window; the case is unproven"
    for revision in historical:
        assert revision.casillas, f"revision {revision.id} inspected empty; the guard reached the read path"
