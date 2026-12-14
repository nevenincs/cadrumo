"""Modelo 184 synthetic declaration parser fixture tests."""

from __future__ import annotations

import pytest

from .....core.casilla_id import CasillaId, validated_casilla_id
from .....domain.calculations.registry.authority import bundled_indexed_authority
from ..parser import parse_declaracion
from .parser_boundary_support import MODELO_184_SYNTHETIC_FIXTURE, expected_period, specimen_period

pytestmark = [
    pytest.mark.unit,
    pytest.mark.hex_inbound_adapter,
    pytest.mark.usefixtures("operation"),
]

_SPECIMEN_PERIOD = specimen_period(MODELO_184_SYNTHETIC_FIXTURE)

_DECL_EJERCICIO_CASILLA: CasillaId = validated_casilla_id(
    "decl.ejercicio", surface="declaracion_parser_boundary.casilla"
)


def test_parser_extracts_modelo_184_synthetic_fixture_targets() -> None:
    """Round-trip: parse the sanitized M184 synthetic fixture and verify decl.ejercicio.

    Ground truth for the ejercicio label pattern is:
    AEAT-published diseño de registro DR_Modelo_184_2025.pdf, downloaded 2026-05-27
    from the configured AEAT Sede static corpus source.
    Saved at:
      src/cadrumo/_data/corpus/aeat_official/disenos_registro/modelo_184/files/
        01-184-ejercicio-2025-y-siguientes-modificados-p.pdf
    Registro de tipo 1, positions 5-8: "EJERCICIO"
      "Las cuatro cifras del ejercicio fiscal al que corresponde la declaracion"

    The complementaria/sustitutiva field (record-type-1 positions 121-122) is two
    separate single-character flags, NOT a printed label+value pair; it is absent
    from target_casillas and this test confirms only decl.ejercicio is extracted.

    Non-tautological: the label_pattern 'Ejercicio' is grounded against the AEAT DR
    field name. The fixture prints "Ejercicio: 2024" so a pattern requiring any
    longer qualifying phrase will fail to match.
    """
    with bundled_indexed_authority().operation() as operation:
        filing = parse_declaracion(
            MODELO_184_SYNTHETIC_FIXTURE,
            modelo_override="184",
            año_override=_SPECIMEN_PERIOD.filing_year,
            period_override="0A",
            operation=operation,
        )

    assert filing.modelo == "184"
    assert filing.period == expected_period(_SPECIMEN_PERIOD.filing_year, "0A")
    assert filing.tax_id == "Y0001006P"
    assert filing.registry_snapshot_ref is not None
    assert filing.registry_snapshot_ref.modelo == "184"
    assert filing.registry_snapshot_ref.modelo_year == _SPECIMEN_PERIOD.filing_year

    values = {v.casilla_id: v.printed_value for v in filing.values}

    # Only decl.ejercicio is in the extraction profile; decl.tipo-declaracion removed.
    assert set(values.keys()) == {_DECL_EJERCICIO_CASILLA}, (
        f"expected exactly {{decl.ejercicio}}, got {set(values.keys())!r}"
    )

    # Ground truth: DR_Modelo_184_2025.pdf positions 5-8 "EJERCICIO".
    assert values[_DECL_EJERCICIO_CASILLA] == str(_SPECIMEN_PERIOD.filing_year), (
        f"decl.ejercicio: expected {_SPECIMEN_PERIOD.filing_year} from AEAT-grounded fixture, got {values[_DECL_EJERCICIO_CASILLA]!r}"
    )
