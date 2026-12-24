"""Every reader of a PDF through PDFium waits its turn, so two threads are never inside it at once."""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import pytest

from ...application.ledger.evidence_page_contracts import EvidencePageMediaType
from ...core.pdfium_turn import PDFIUM_TURN
from ...tests.pdf_fixtures import multi_page_text_pdf_bytes, text_pdf_bytes
from ..inbound.justificante.parsers.pdfium_backend import extract_text_pdfium_bytes
from ..inbound.pdf.page_image import PageImageRenderer
from ..outbound.calculation_summary_pdf.summary_reading import read_calculation_summary_pdf
from ..outbound.llm.pdf_rasterisation import rasterise_pdf_pages_to_base64_png

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]

_IMAGE_BOUND = 8 * 1024 * 1024
_HELD_SECONDS = 0.5
_FINISH_SECONDS = 60.0


def _evidence_page(document: bytes) -> object:
    return (
        PageImageRenderer()
        .render(document, media_type=EvidencePageMediaType.PDF, page=1, max_width=300, max_image_bytes=_IMAGE_BOUND)
        .png
    )


def _summary_text(document: bytes) -> object:
    return read_calculation_summary_pdf(document).page_text


_READERS: dict[str, Callable[[bytes], object]] = {
    "receipt_text": extract_text_pdfium_bytes,
    "evidence_page": _evidence_page,
    "summary_text": _summary_text,
    "model_page_images": rasterise_pdf_pages_to_base64_png,
}


def _receipts() -> tuple[bytes, bytes]:
    return (
        text_pdf_bytes(("SYNTHETIC RECEIPT ONE", "Modelo 303", "Resultado 12,34")),
        multi_page_text_pdf_bytes(("SYNTHETIC RECEIPT TWO", "Modelo 130"), ("Second page", "Resultado 0,00")),
    )


@pytest.mark.parametrize("reader", _READERS.values(), ids=_READERS.keys())
def test_a_reader_stays_out_of_pdfium_while_another_holds_the_turn(reader: Callable[[bytes], object]) -> None:
    receipt, _ = _receipts()
    alone = reader(receipt)
    started = threading.Event()
    finished = threading.Event()
    read: list[object] = []

    def read_in_a_thread() -> None:
        started.set()
        read.append(reader(receipt))
        finished.set()

    thread = threading.Thread(target=read_in_a_thread)
    with PDFIUM_TURN:
        thread.start()
        assert started.wait(_FINISH_SECONDS)
        assert not finished.wait(_HELD_SECONDS)
        assert read == []
    assert finished.wait(_FINISH_SECONDS)
    thread.join()

    assert read == [alone]
    assert not PDFIUM_TURN.locked()


def test_receipts_read_at_once_by_every_reader_read_as_they_do_one_after_another() -> None:
    work = [(reader, receipt) for _ in range(6) for receipt in _receipts() for reader in _READERS.values()]
    one_after_another = [reader(receipt) for reader, receipt in work]

    with ThreadPoolExecutor(max_workers=8) as threads:
        at_once = list(threads.map(lambda item: item[0](item[1]), work))

    assert at_once == one_after_another
    assert not PDFIUM_TURN.locked()
