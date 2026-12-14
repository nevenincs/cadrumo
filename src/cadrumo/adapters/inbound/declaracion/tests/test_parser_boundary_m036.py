"""Modelo 036 parser boundary synthetic fixture tests."""

from __future__ import annotations

import pytest

from .....core.casilla_id import CasillaId
from .....domain.calculations.registry.authority import bundled_indexed_authority
from ..parser import parse_declaracion
from .parser_boundary_casillas import M036_EVENT_KIND_CASILLA
from .parser_boundary_support import (
    MODELO_036_SYNTHETIC_FIXTURE,
    expected_period,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter, pytest.mark.usefixtures("operation")]

_M036_EXPECTED_VALUES: dict[CasillaId, str] = {
    M036_EVENT_KIND_CASILLA: "Alta",
}


def test_parser_extracts_modelo_036_synthetic_fixture_targets() -> None:
    """Round-trip the sanitized M036 synthetic fixture through the parser.

    Ground truth is the AEAT-published practical guide for Modelo 036, PAGINA 1,
    section heading "Causas de presentacion de la declaracion". The fixture uses
    that source heading with the enum value on the same line.
    """
    # The fixture is filed under its own ejercicio.
    year = int(MODELO_036_SYNTHETIC_FIXTURE.stem.split("-")[0])
    with bundled_indexed_authority().operation() as operation:
        filing = parse_declaracion(
            MODELO_036_SYNTHETIC_FIXTURE,
            modelo_override="036",
            año_override=year,
            period_override="alta",
            operation=operation,
        )

    assert filing.modelo == "036"
    assert filing.period == expected_period(year, "0A")
    assert filing.tax_id == "Y0001006P"
    assert filing.registry_snapshot_ref is not None
    assert filing.registry_snapshot_ref.modelo == "036"
    assert filing.registry_snapshot_ref.modelo_year == year
    assert filing.registry_snapshot_ref.period == "ALTA"

    assert {value.casilla_id: value.printed_value for value in filing.values} == _M036_EXPECTED_VALUES
