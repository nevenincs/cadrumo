"""Historical-template Modelo 303 parser boundary corpus tests."""

from __future__ import annotations

import pytest

from .....domain.calculations.registry.authority import bundled_indexed_authority
from .....domain.calculations.registry.schema_references import TemporalProjectionDirection
from .....domain.calculations.registry.tests.authored_editions import revision_covering
from .....domain.calculations.registry.tests.published_authority import (
    assert_projected_outside_support,
    published_snapshot,
)
from .....tests.inventory import FIXTURES_DIR
from ..parser import parse_declaracion
from .parser_boundary_casillas import (
    M303_CASILLA_27,
    M303_CASILLA_29,
    M303_CASILLA_45,
    M303_RESULTADO_REGIMEN_GENERAL_CASILLA,
)
from .parser_boundary_m303_support import (
    M303_C46_ALIAS,
    M303_HISTORICAL_EXPECTED,
    M303_HISTORICAL_IDS,
    M303_HISTORICAL_PARAMS,
    M303_HISTORICAL_PROFILE_CASILLAS,
    M303_HISTORICAL_UNSUPPORTED_IDS,
    M303_HISTORICAL_UNSUPPORTED_PARAMS,
)
from .parser_boundary_support import (
    expected_period,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter, pytest.mark.usefixtures("operation")]


@pytest.mark.parametrize("pdf_stem,year,period", M303_HISTORICAL_PARAMS, ids=M303_HISTORICAL_IDS)
def test_parser_extracts_modelo_303_historical_template_profile_targets_from_corpus(
    pdf_stem: str,
    year: int,
    period: str,
) -> None:
    """Round-trip all 2021-2022 M303 corpus PDFs from the historical printed template."""
    expected = M303_HISTORICAL_EXPECTED[pdf_stem]
    pdf_path = FIXTURES_DIR / "justificantes" / "303" / f"{pdf_stem}.pdf"

    with bundled_indexed_authority().operation() as operation:
        filing = parse_declaracion(
            pdf_path, modelo_override="303", año_override=year, period_override=period, operation=operation
        )

    assert filing.modelo == "303"
    assert filing.period == expected_period(year, period)
    assert filing.tax_id == "Y0001006P"
    assert filing.registry_snapshot_ref is not None
    assert filing.registry_snapshot_ref.modelo == "303"
    assert filing.registry_snapshot_ref.revision_id == str(revision_covering("303", year).id)
    assert filing.registry_snapshot_ref.modelo_year == year

    values = {value.casilla_id: value.printed_value for value in filing.values}
    assert set(values.keys()) == M303_HISTORICAL_PROFILE_CASILLAS

    expected_values = {
        M303_CASILLA_27: expected[M303_CASILLA_27],
        M303_CASILLA_29: expected[M303_CASILLA_29],
        M303_CASILLA_45: expected[M303_CASILLA_45],
        M303_RESULTADO_REGIMEN_GENERAL_CASILLA: expected[M303_C46_ALIAS],
    }
    for casilla_id, expected_value in expected_values.items():
        assert values[casilla_id] == expected_value, (
            f"{pdf_stem}: casilla {casilla_id!r} expected {expected_value!r}, got {values[casilla_id]!r}"
        )


@pytest.mark.parametrize(
    "pdf_stem,year,period", M303_HISTORICAL_UNSUPPORTED_PARAMS, ids=M303_HISTORICAL_UNSUPPORTED_IDS
)
def test_parser_reads_modelo_303_historical_corpus_below_the_supported_floor(
    pdf_stem: str,
    year: int,
    period: str,
) -> None:
    """A historical render for a year below the declared years is read against the nearest edition."""
    pdf_path = FIXTURES_DIR / "justificantes" / "303" / f"{pdf_stem}.pdf"

    with bundled_indexed_authority().operation() as operation:
        filing = parse_declaracion(
            pdf_path, modelo_override="303", año_override=year, period_override=period, operation=operation
        )

    snapshot = published_snapshot("303", filing_year=year, period=period)
    assert_projected_outside_support(snapshot, TemporalProjectionDirection.BACKWARD)
    assert filing.registry_snapshot_ref is not None
    assert filing.registry_snapshot_ref.modelo_year == year
    assert filing.registry_snapshot_ref.revision_id == str(snapshot.revision.id)
