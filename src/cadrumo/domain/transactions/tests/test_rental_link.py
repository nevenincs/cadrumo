"""A ledger row links to one lease or one property, and names its rental expense concept from the registry."""

from __future__ import annotations

import json
from collections.abc import Iterator

import pytest
from pydantic import ValidationError

from ...calculations.registry.authority import bundled_indexed_authority
from ...calculations.registry.gasto_capital_inmobiliario import resolve_gasto_capital_inmobiliario_catalogue
from ...calculations.registry.governed_fact_scope import GovernedFactSource
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ..models import load_transaction_json
from .rental_link_rows import booked_date, rental_row

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture
def operation() -> Iterator[GovernedFactSource]:
    """Build every row inside one generation-pinned authority operation."""
    with bundled_indexed_authority().operation() as active:
        yield active


def test_a_row_carries_no_rental_link_by_default(operation: GovernedFactSource) -> None:
    row = rental_row(authority=operation)

    assert row.arrendamiento_ref is None
    assert row.inmueble_ref is None
    assert row.gasto_capital_inmobiliario is None


def test_an_income_row_links_to_a_lease(operation: GovernedFactSource) -> None:
    row = rental_row(arrendamiento_ref="  lease-2025-a ", authority=operation)

    assert row.arrendamiento_ref == "lease-2025-a"
    assert row.inmueble_ref is None


def test_an_expense_row_links_to_a_property_with_a_declared_concept(operation: GovernedFactSource) -> None:
    row = rental_row(inmueble_ref="finca-1", gasto_capital_inmobiliario="comunidad", authority=operation)

    assert row.inmueble_ref == "finca-1"
    assert str(row.gasto_capital_inmobiliario) == "comunidad"


def test_the_vocabulary_resolves_in_every_supported_year(operation: GovernedFactSource) -> None:
    envelope = filing_year_envelope()
    for year in range(envelope.floor, envelope.horizon + 1):
        catalogue = resolve_gasto_capital_inmobiliario_catalogue(
            effective_date=booked_date(year),
            authority=operation,
        )
        assert len(catalogue.concepts) == 12


def test_every_declared_concept_is_admitted_and_names_its_casilla(operation: GovernedFactSource) -> None:
    catalogue = resolve_gasto_capital_inmobiliario_catalogue(effective_date=booked_date(), authority=operation)
    casillas = {str(concept.token): concept.casilla_id for concept in catalogue.concepts}

    assert casillas["interes_financiacion"] == "0105"
    assert casillas["reparacion_conservacion"] == "0106"
    assert casillas["otros"] == "0148"
    assert casillas["mejora"] == "0129"
    assert {c.token for c in catalogue.concepts if c.capitalised} == {catalogue.require("mejora")}
    for concept in catalogue.concepts:
        row = rental_row(inmueble_ref="finca-1", gasto_capital_inmobiliario=str(concept.token), authority=operation)
        assert row.gasto_capital_inmobiliario == concept.token


def test_a_row_with_both_references_is_refused(operation: GovernedFactSource) -> None:
    with pytest.raises(ValidationError) as caught:
        rental_row(arrendamiento_ref="lease-1", inmueble_ref="finca-1", authority=operation)

    assert "mutually exclusive" in str(caught.value)


def test_an_undeclared_concept_is_refused_on_its_field(operation: GovernedFactSource) -> None:
    with pytest.raises(ValidationError) as caught:
        rental_row(inmueble_ref="finca-1", gasto_capital_inmobiliario="bogus_concepto", authority=operation)

    errors = caught.value.errors()
    assert len(errors) == 1
    assert errors[0]["loc"] == ("gasto_capital_inmobiliario",)
    assert "bogus_concepto" in errors[0]["msg"]


def test_a_concept_without_a_property_is_refused(operation: GovernedFactSource) -> None:
    with pytest.raises(ValidationError) as caught:
        rental_row(gasto_capital_inmobiliario="comunidad", authority=operation)

    assert "requires inmueble_ref" in str(caught.value)


def test_a_blank_reference_is_refused(operation: GovernedFactSource) -> None:
    with pytest.raises(ValidationError):
        rental_row(inmueble_ref="   ", authority=operation)


def test_the_link_survives_a_json_round_trip(operation: GovernedFactSource) -> None:
    row = rental_row(inmueble_ref="finca-1", gasto_capital_inmobiliario="suministros", authority=operation)

    restored = load_transaction_json(row.model_dump_json(), authority=operation)

    assert restored == row
    assert json.loads(restored.model_dump_json())["gasto_capital_inmobiliario"] == "suministros"
