"""Classify a recorded tax-region token against the dated residence catalogue."""

from __future__ import annotations

import pytest

from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.ccaa_catalogue import resolve_ccaa_catalogue
from ...calculations.registry.tests.fact_scope import outside_governed_fact_validation
from ..tax_residence import ResidenceTerritory, classify_tax_region, parse_tax_region

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.mark.parametrize(
    "recorded",
    [
        "Araba",
        "Álava",
        "alava",
        "Bizkaia",
        "Vizcaya",
        "Gipuzkoa",
        "Guipúzcoa",
        "guipuzcoa",
        "Navarra",
        "pais_vasco",
        "País Vasco",
        "euskadi",
    ],
)
def test_each_foral_territory_and_spelling_is_foral(
    recorded: str,
    operation: PinnedAuthorityOperation,
) -> None:
    with outside_governed_fact_validation():
        assert classify_tax_region(recorded, authority=operation) is ResidenceTerritory.FORAL


def test_every_alias_the_catalogue_declares_foral_is_foral(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        aliases = resolve_ccaa_catalogue(authority=operation).foral_aliases

        assert aliases
        assert {classify_tax_region(alias, authority=operation) for alias in aliases} == {ResidenceTerritory.FORAL}


def test_every_common_territory_the_catalogue_declares_is_common(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        choices = resolve_ccaa_catalogue(authority=operation).choices

        assert choices
        assert {classify_tax_region(str(choice), authority=operation) for choice in choices} == {
            ResidenceTerritory.COMMON
        }


@pytest.mark.parametrize("recorded", ["ceuta", "melilla", "Ceuta", "Melilla", "CEU", "MEL"])
def test_a_ciudad_autonoma_is_a_recorded_common_residence(
    recorded: str,
    operation: PinnedAuthorityOperation,
) -> None:
    """LIRPF DA 32 makes the two cities territorio común, not an unsupported territory.

    Their residents file Modelo 100 and take the artículo 65 autonomic scale, so a
    recorded residence in either city parses and classifies instead of refusing.
    """
    with outside_governed_fact_validation():
        assert classify_tax_region(recorded, authority=operation) is ResidenceTerritory.COMMON


@pytest.mark.parametrize("token", ["ceuta", "melilla"])
def test_a_ciudad_autonoma_parses_to_its_own_catalogue_token(
    token: str,
    operation: PinnedAuthorityOperation,
) -> None:
    with outside_governed_fact_validation():
        assert str(parse_tax_region(token, authority=operation)) == token


def test_neither_city_remains_an_excluded_territory(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        assert {"ceuta", "melilla"}.isdisjoint(resolve_ccaa_catalogue(authority=operation).excluded_territories)


def test_an_absent_reading_is_common(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        assert classify_tax_region(None, authority=operation) is ResidenceTerritory.COMMON


@pytest.mark.parametrize("recorded", ["atlantis", "", "   ", "Bizkaya", "madrid, navarra"])
def test_an_unparseable_reading_is_unresolved_not_common(
    recorded: str,
    operation: PinnedAuthorityOperation,
) -> None:
    with outside_governed_fact_validation():
        assert classify_tax_region(recorded, authority=operation) is ResidenceTerritory.UNRESOLVED
