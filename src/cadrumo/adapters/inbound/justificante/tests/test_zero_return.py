"""A printed page-two zero is evidence; a negative heading alone is not."""

from __future__ import annotations

from decimal import Decimal

import pytest

from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....tests.aeat_literal_fixtures import SEDE_ROOT_URL_FIXTURE
from .....tests.pdf_fixtures import multi_page_text_pdf_bytes
from ..parser import parse_justificante_bytes

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter, pytest.mark.usefixtures("authority_operation")]


@pytest.mark.parametrize(
    ("modelo", "disposition", "result", "expected"),
    [
        ("130", "NEGATIVA", "19 0,00", Decimal("0.00")),
        ("130", "NEGATIVA", "[19] 0,00", Decimal("0.00")),
        ("130", "NEGATIVA", "19", None),
        ("130", "NEGATIVA", "19 -50,00", None),
        ("130", "NEGATIVA", "19 50,00", None),
        ("130", "", "19 0,00", None),
        ("303", "NEGATIVA", "19 0,00", None),
        # Each prints a zero in its own declared result box, but no official
        # receipt layout ties its negative return to that printed zero.
        ("303", "NEGATIVA", "[71] 0,00", None),
        ("123", "NEGATIVA", "[14] 0,00", None),
        ("123", "NEGATIVA", "[08] 0,00", None),
        ("111", "NEGATIVA", "[30] 0,00", None),
        ("100", "NEGATIVA", "[0670] 0,00", None),
    ],
)
def test_zero_requires_the_printed_m130_result_and_negative_disposition(
    modelo: str, disposition: str, result: str, expected: Decimal | None, operation: PinnedAuthorityOperation
) -> None:
    receipt = parse_justificante_bytes(
        multi_page_text_pdf_bytes(
            (
                f"Modelo {modelo}",
                "Ejercicio: 2024 Periodo: 1T",
                "NIF: 00000000T",
                "Fecha y hora de presentacion: 2024-04-20 10:30:00",
                "Codigo Seguro de Verificacion: SYNTHETIC130ZERO1",
                SEDE_ROOT_URL_FIXTURE,
                f"Tipo de declaracion: {disposition}",
            ),
            (f"Resultado de la autoliquidacion ([17] - [18]) ........ {result}",),
        ),
        authority=operation,
    )

    assert receipt.total_a_ingresar == expected
    assert receipt.total_a_devolver is None
