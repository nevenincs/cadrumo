"""The notification document reader names a refusal by code, never by the document's text."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import pytest

from .....application.live.notification_ports import NotificationParseRefusal
from .....core.hashing import sha256_hex
from .....domain.calculations.registry.authority import bundled_indexed_authority
from .....tests.pdf_fixtures import text_pdf_bytes
from ..document_reader import NotificationDocumentReader

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]

SANCION_TEXT_LINES = (
    "Clave de liquidacion: A2860024500012345",
    "Referencia: 2024/0001234",
    "N.I.F.: 12345678Z",
    "Base sobre la que se liquida la sancion 3.687,12euros",
    "Porcentaje minimo de sancion 50,00%",
    "Sancion resultante 1.843,56euros",
    "Reduccion del 30% 553,07euros",
    "Reduccion del 40% 516,20euros",
    "Diferencia 774,29euros",
)


@dataclass(frozen=True)
class _ServedDocument:
    pdf_bytes: bytes
    certificado_id: str = "2699101808461"
    source_url: str = "https://example.invalid/notificacion"

    @property
    def pdf_sha256(self) -> str:
        return sha256_hex(self.pdf_bytes)


def served_document(*, data: bytes | None = None) -> _ServedDocument:
    return _ServedDocument(pdf_bytes=data if data is not None else text_pdf_bytes(SANCION_TEXT_LINES))


def sancion_pdf_bytes(lines: tuple[str, ...]) -> bytes:
    return text_pdf_bytes(lines)


def _with_line(index: int, line: str) -> tuple[str, ...]:
    lines = list(SANCION_TEXT_LINES)
    lines[index] = line
    return tuple(lines)


def test_a_complete_sancion_reads_with_no_refusal() -> None:
    with bundled_indexed_authority().operation() as operation:
        reading, refusal = NotificationDocumentReader().read(served_document(), operation=operation)

    assert reading is not None
    assert refusal is None


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        pytest.param(SANCION_TEXT_LINES[:2], NotificationParseRefusal.FIGURES_MISSING, id="missing"),
        pytest.param(
            _with_line(4, "Porcentaje minimo de sancion 5Q7,00%"),
            NotificationParseRefusal.FIGURES_MALFORMED,
            id="malformed",
        ),
        pytest.param(
            (*SANCION_TEXT_LINES, "Sancion resultante 9.999,99euros"),
            NotificationParseRefusal.FIGURES_AMBIGUOUS,
            id="ambiguous",
        ),
        pytest.param(
            _with_line(8, "Diferencia 74,29euros"),
            NotificationParseRefusal.FIGURES_INCONSISTENT,
            id="inconsistent",
        ),
    ],
)
def test_each_failing_step_has_its_own_code_and_none_repeats_the_document(
    lines: tuple[str, ...],
    expected: NotificationParseRefusal,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)

    with bundled_indexed_authority().operation() as operation:
        reading, refusal = NotificationDocumentReader().read(
            served_document(data=sancion_pdf_bytes(lines)), operation=operation
        )

    assert reading is None
    assert refusal is expected
    for token in ("5Q7", "9.999,99", "74,29", "A2860024500012345", "12345678Z"):
        assert token not in caplog.text


def test_bytes_that_are_not_a_readable_pdf_are_refused_as_unreadable() -> None:
    with bundled_indexed_authority().operation() as operation:
        reading, refusal = NotificationDocumentReader().read(
            served_document(data=b"%PDF-1.4 not a document"), operation=operation
        )

    assert reading is None
    assert refusal is NotificationParseRefusal.DOCUMENT_UNREADABLE
