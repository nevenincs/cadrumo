"""Selected rectifications cannot silently become original declarations."""

from __future__ import annotations

import pytest

from .....domain.calculations.registry.authority import bundled_indexed_authority
from .....tests.pdf_fixtures import text_pdf_bytes
from ..errors import DeclaracionParseError
from ..parser import parse_declaracion_bytes

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]


@pytest.mark.parametrize("marker", ["Autoliquidacion rectificativa X", "X Declaracion rectificativa"])
def test_selected_rectification_refuses_before_reading_original_boxes(marker: str) -> None:
    with pytest.raises(DeclaracionParseError) as refusal, bundled_indexed_authority().operation() as operation:
        parse_declaracion_bytes(text_pdf_bytes(("Modelo 303", marker, "Resultado 71 500,00")), operation=operation)

    assert refusal.value.malformed == ("declaration_kind",)


def test_blank_rectification_label_does_not_assert_a_rectification() -> None:
    with pytest.raises(DeclaracionParseError) as refusal, bundled_indexed_authority().operation() as operation:
        parse_declaracion_bytes(text_pdf_bytes(("Modelo 303", "Autoliquidacion rectificativa")), operation=operation)

    assert "declaration_kind" not in refusal.value.malformed
