"""Parser boundary error-path tests."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from .....domain.calculations.registry.authority import bundled_indexed_authority
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....tests.pdf_fixtures import multi_page_text_pdf_bytes
from ..errors import DeclaracionParseError
from ..parser import parse_declaracion, parse_declaracion_bytes
from .parser_boundary_support import (
    MODELO_130_SYNTHETIC_FIXTURE,
    modelo_130_snapshot,
    specimen_period,
    write_declaration_pdf,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter, pytest.mark.usefixtures("operation")]


def test_parser_requires_a_known_registry_model_after_template_resolution(tmp_path: Path) -> None:
    pdf_path = tmp_path / "modelo-999.pdf"
    exercise = filing_year_envelope().horizon
    write_declaration_pdf(pdf_path, modelo="999", ejercicio=str(exercise), values={"01": Decimal("1.00")})

    with pytest.raises(DeclaracionParseError) as excinfo, bundled_indexed_authority().operation() as operation:
        parse_declaracion(
            pdf_path, modelo_override="999", año_override=exercise, period_override="1T", operation=operation
        )
    assert excinfo.value.translated_message == "adapters.inbound.declaracion.errors.registry_snapshot_required"
    assert excinfo.value.context is not None
    assert excinfo.value.context.get("modelo") == "999"
    error = excinfo.value.context.get("error", "")
    assert isinstance(error, str)
    assert "is not present in the calculation registry" in error


def test_parser_contains_an_invalid_period_override_as_a_parse_failure() -> None:
    """A malformed caller override must not leak the core period family."""
    pdf_path = MODELO_130_SYNTHETIC_FIXTURE

    with pytest.raises(DeclaracionParseError) as excinfo, bundled_indexed_authority().operation() as operation:
        parse_declaracion(
            pdf_path,
            modelo_override="130",
            año_override=specimen_period(MODELO_130_SYNTHETIC_FIXTURE).filing_year,
            period_override="NOT-A-PERIOD",
            registry_snapshot=modelo_130_snapshot(),
            operation=operation,
        )

    assert excinfo.value.translated_message == "adapters.inbound.declaracion.errors.period_unresolved"


def test_an_extraction_below_coverage_names_each_unread_box_by_its_printed_number() -> None:
    """A blank box is named by the number the form prints for it, including semantically named casillas.

    The compensation boxes are declared under semantic casilla ids; the refusal
    must name them 110, 78 and 87, the numbers a person finds on the page.
    """
    exercise = filing_year_envelope().horizon
    pdf = multi_page_text_pdf_bytes(
        (
            "Modelo 303 Autoliquidacion",
            "NIF: Y0001006P",
            f"Ejercicio {exercise} Periodo 1T",
            "Total cuota devengada ........ 27 2.100,00",
            "Por cuotas soportadas en operaciones interiores corrientes ........ 28 5.000,00 29 1.050,00",
            "En adquisiciones intracomunitarias de bienes y servicios corrientes ........ 36 0,00 37 0,00",
            "Total a deducir ........ 45 1.050,00",
            "Resultado regimen general (27 - 45) ........ 46 1.050,00",
        ),
        (
            "Suma de resultados (46 + 58 + 76) ........ 64 1.050,00",
            "Atribuible a la Administracion del Estado ........ 66 1.050,00",
            "Cuotas a compensar pendientes de periodos anteriores ........ 110",
            "Cuotas a compensar de periodos anteriores aplicadas en este periodo ........ 78",
            "Cuotas a compensar de periodos previos pendientes para periodos posteriores (110 - 78) ........ 87",
            "Resultado de la autoliquidacion (66 + 77 - 78 + 68 + 108) ........ 69 1.050,00",
            "Resultado (69 - 70 + 109) ........ 71 1.050,00",
        ),
    )

    with pytest.raises(DeclaracionParseError) as excinfo, bundled_indexed_authority().operation() as operation:
        parse_declaracion_bytes(
            pdf, modelo_override="303", año_override=exercise, period_override="1T", operation=operation
        )

    assert excinfo.value.translated_message == "adapters.inbound.declaracion.errors.extraction_failed"
    assert excinfo.value.context is not None
    assert excinfo.value.context.get("unreadable_boxes") == "110,78,87"
