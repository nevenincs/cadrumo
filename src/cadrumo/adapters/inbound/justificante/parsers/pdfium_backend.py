"""pypdfium2-backed text extraction for justificante PDFs.

Implements the ``PDFIUM`` branch of
:class:`~domain.justificante.schema.JustificanteParserBackend`. A receipt is
read for a handful of labelled facts, and PDFium hands over a page's text in a
small fraction of the time a layout reader takes to rebuild it from character
positions. The text is given the shape the regex extractor already reads: each
page stripped, pages joined by newlines, and PDFium's carriage-return line
ends written as plain newlines.

Failures are normalised as
:class:`~domain.justificante.errors.JustificanteParseError`; the bytes are read
in memory and nothing is written to disk.
"""

from __future__ import annotations

from pathlib import Path

import pypdfium2

from .....core.pdfium_turn import PDFIUM_TURN
from .....domain.justificante.errors import JustificanteParseError
from ...pdf.redaction import INPUT_PDF_SOURCE_LABEL


def extract_text_pdfium_bytes(pdf_bytes: bytes, *, source_label: str = "in-memory justificante PDF") -> str:
    """Return the concatenated text of in-memory PDF bytes using PDFium.

    Raises:
        JustificanteParseError: If PDFium cannot open the document or no page carries text.
    """
    with PDFIUM_TURN:
        try:
            document = pypdfium2.PdfDocument(pdf_bytes)
        except pypdfium2.PdfiumError as exc:
            raise JustificanteParseError(f"PDFium could not open {source_label}: {type(exc).__name__}") from exc
        try:
            pages: list[str] = []
            for index in range(len(document)):
                page = document[index]
                try:
                    text_page = page.get_textpage()
                    try:
                        pages.append(text_page.get_text_range().replace("\r\n", "\n").replace("\r", "\n").strip())
                    finally:
                        text_page.close()
                finally:
                    page.close()
        except pypdfium2.PdfiumError as exc:
            raise JustificanteParseError(f"PDFium could not read {source_label}: {type(exc).__name__}") from exc
        finally:
            document.close()
    if not any(pages):
        raise JustificanteParseError(f"no text extracted from {source_label}; PDF may be scan-only or XFA")
    return "\n".join(pages)


def extract_text_pdfium(pdf_path: Path) -> str:
    """Return the concatenated text of ``pdf_path`` using PDFium.

    Raises:
        JustificanteParseError: If the file cannot be read or PDFium reads no text from it.
    """
    try:
        pdf_bytes = pdf_path.read_bytes()
    except OSError as exc:
        raise JustificanteParseError(
            f"justificante PDF could not be read: {INPUT_PDF_SOURCE_LABEL}",
            context={"path": INPUT_PDF_SOURCE_LABEL},
            translated_message="adapters.inbound.justificante.errors.parse_failed",
            missing=("source_pdf",),
        ) from exc
    return extract_text_pdfium_bytes(pdf_bytes, source_label=INPUT_PDF_SOURCE_LABEL)
