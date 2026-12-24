"""A receipt reads the same whichever text source reads it, and PDFium is the one used."""

from __future__ import annotations

from pathlib import Path

import pytest

from .....core.config import Settings
from .....core.hashing import sha256_hex
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.justificante.errors import JustificanteParseError
from .....domain.justificante.schema import JustificanteParserBackend
from .....tests.inventory import FIXTURES_DIR
from ..extract import extract_justificante_from_digest
from ..parser import parse_justificante_bytes
from ..parsers.pdfium_backend import extract_text_pdfium_bytes

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]

_RECEIPTS = tuple(sorted((FIXTURES_DIR / "justificantes").rglob("*.pdf")))


def test_the_committed_corpus_carries_receipts_of_more_than_one_page() -> None:
    # The comparison below means little on single-page receipts alone.
    assert len(_RECEIPTS) > 1
    assert any(extract_text_pdfium_bytes(path.read_bytes()).count("\n") > 0 for path in _RECEIPTS)


@pytest.mark.parametrize("receipt", _RECEIPTS, ids=lambda path: f"{path.parent.name}/{path.stem}")
def test_a_committed_receipt_reads_the_same_from_pdfium_as_from_its_layout(
    receipt: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    body = receipt.read_bytes()

    from_layout = parse_justificante_bytes(
        body, authority=authority_operation, backend=JustificanteParserBackend.PDFPLUMBER
    )
    # Read past the entry point, which reads a receipt PDFium's text refuses a second time from its layout.
    text = extract_text_pdfium_bytes(body)
    from_pdfium = extract_justificante_from_digest(
        text, source_pdf_sha256=sha256_hex(body), authority=authority_operation
    )

    assert text.strip()
    assert "\r" not in text
    assert from_pdfium.model_dump(exclude={"parsed_at"}) == from_layout.model_dump(exclude={"parsed_at"})


def test_receipts_are_read_with_pdfium_unless_the_setting_says_otherwise() -> None:
    declared = Settings.model_fields["cadrumo_justificante_parser_backend"].default

    assert JustificanteParserBackend(declared.name) is JustificanteParserBackend.PDFIUM


def test_bytes_neither_reader_can_open_are_refused_as_a_receipt(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    with pytest.raises(JustificanteParseError):
        extract_text_pdfium_bytes(b"not a PDF")
    with pytest.raises(JustificanteParseError):
        parse_justificante_bytes(b"not a PDF", authority=authority_operation)
