"""Receipts read while the AEAT is read are the ones the store pass is answered with."""

from __future__ import annotations

import asyncio
import hashlib
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import cast, override

import pytest
from pydantic import AnyHttpUrl, TypeAdapter

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.justificante.errors import JustificanteParseError
from ....domain.justificante.schema import Justificante
from ....tests.aeat_literal_fixtures import justificante_cotejo_url
from ..filed_receipt_read_ahead import FiledReceiptsReadAhead

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_TAX_ID = "X0001500M"
_UNREADABLE = b"not a receipt"


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as pinned:
        yield pinned


def _receipt(body: bytes) -> Justificante:
    csv = f"RECEIPT{int(hashlib.sha256(body).hexdigest(), 16) % 10_000_000:07d}"
    return Justificante(
        csv=csv,
        modelo="130",
        period=Period.from_year_and_code(_YEAR, "1T"),
        ejercicio=str(_YEAR),
        presented_at=datetime(_YEAR, 4, 15, 9, 30, tzinfo=UTC),
        tax_id=_TAX_ID,
        verification_url=TypeAdapter(AnyHttpUrl).validate_python(justificante_cotejo_url(csv)),
        source_pdf_path=Path("receipt-source.pdf"),
        source_pdf_sha256=hashlib.sha256(body).hexdigest(),
        parsed_at=datetime(_YEAR, 4, 16, 12, 0, tzinfo=UTC),
    )


class _Parser:
    """A receipt parser that records each body it reads and the thread it read it on."""

    def __init__(self) -> None:
        self.read: list[bytes] = []
        self.threads: set[int] = set()
        self.reading = 0
        self.most_at_once = 0
        self._lock = threading.Lock()

    def parse_justificante(self, body: bytes, *, operation: PinnedAuthorityOperation) -> Justificante:
        del operation
        with self._lock:
            self.reading += 1
            self.most_at_once = max(self.most_at_once, self.reading)
        try:
            self.read.append(body)
            self.threads.add(threading.get_ident())
            if body == _UNREADABLE:
                raise JustificanteParseError("no receipt text")
            return _receipt(body)
        finally:
            with self._lock:
                self.reading -= 1

    def csv_from_source_url(self, source_url: str) -> str:
        return source_url.rsplit("=", 1)[-1]


class _Capture:
    """A deferred capture that shows its receipts before they are stored."""

    def __init__(self, *bodies: bytes) -> None:
        self._bodies = bodies

    def receipt_bodies(self) -> tuple[bytes, ...]:
        return self._bodies


def test_a_receipt_read_ahead_is_read_once_off_the_loop_and_answers_the_store_pass(
    operation: PinnedAuthorityOperation,
) -> None:
    parser = _Parser()

    async def run() -> tuple[Justificante, Justificante]:
        receipts = FiledReceiptsReadAhead(parser, operation=operation)
        receipts.begin(_Capture(b"first receipt"))
        receipts.begin(_Capture(b"second receipt", b"first receipt"))
        await receipts.settle()
        return (
            receipts.parse_justificante(b"first receipt", operation=operation),
            receipts.parse_justificante(b"second receipt", operation=operation),
        )

    first, second = asyncio.run(run())

    assert parser.read == [b"first receipt", b"second receipt"]
    assert threading.get_ident() not in parser.threads
    assert parser.most_at_once == 1
    assert first == _receipt(b"first receipt")
    assert second == _receipt(b"second receipt")


def test_a_receipt_that_cannot_be_read_refuses_in_the_store_pass_as_it_refused_ahead(
    operation: PinnedAuthorityOperation,
) -> None:
    parser = _Parser()

    async def run() -> FiledReceiptsReadAhead:
        receipts = FiledReceiptsReadAhead(parser, operation=operation)
        receipts.begin(_Capture(_UNREADABLE, b"readable receipt"))
        await receipts.settle()
        return receipts

    receipts = asyncio.run(run())

    with pytest.raises(JustificanteParseError):
        receipts.parse_justificante(_UNREADABLE, operation=operation)
    assert receipts.parse_justificante(b"readable receipt", operation=operation) == _receipt(b"readable receipt")
    assert parser.read == [_UNREADABLE, b"readable receipt"]


def test_bytes_not_read_ahead_are_read_when_asked(operation: PinnedAuthorityOperation) -> None:
    parser = _Parser()

    async def run() -> FiledReceiptsReadAhead:
        receipts = FiledReceiptsReadAhead(parser, operation=operation)
        # A capture that cannot show its receipts leaves them to the store pass.
        receipts.begin(object())
        receipts.begin(_Capture(b"read ahead"))
        await receipts.settle()
        return receipts

    receipts = asyncio.run(run())
    other_operation = cast("PinnedAuthorityOperation", object())

    assert receipts.parse_justificante(b"held bytes", operation=operation) == _receipt(b"held bytes")
    # A receipt read under one authority does not answer for another.
    assert receipts.parse_justificante(b"read ahead", operation=other_operation) == _receipt(b"read ahead")
    assert parser.read == [b"read ahead", b"held bytes", b"read ahead"]
    assert receipts.csv_from_source_url("https://sede.example/cotejo?CSV=ABC") == "ABC"


def test_a_wait_for_receipts_ends_when_the_capture_is_told_to_stop(operation: PinnedAuthorityOperation) -> None:
    release = threading.Event()

    class _HeldParser(_Parser):
        @override
        def parse_justificante(self, body: bytes, *, operation: PinnedAuthorityOperation) -> Justificante:
            release.wait(timeout=30)
            return super().parse_justificante(body, operation=operation)

    parser = _HeldParser()
    asked: list[bool] = []

    def told_to_stop() -> bool:
        asked.append(True)
        return len(asked) > 1

    async def run() -> None:
        receipts = FiledReceiptsReadAhead(parser, operation=operation)
        receipts.begin(_Capture(b"slow receipt", b"never read"))
        try:
            await receipts.settle(cancelled=told_to_stop)
            assert parser.read == []
        finally:
            await receipts.abandon()
            release.set()

    asyncio.run(run())

    assert len(asked) == 2
    assert b"never read" not in parser.read


def test_an_abandoned_pass_holds_nothing_and_reads_nothing_more(operation: PinnedAuthorityOperation) -> None:
    parser = _Parser()

    async def run() -> FiledReceiptsReadAhead:
        receipts = FiledReceiptsReadAhead(parser, operation=operation)
        receipts.begin(_Capture(*(f"receipt {index}".encode() for index in range(20))))
        await receipts.abandon()
        # The receipt whose reading had begun finishes on its thread.
        await asyncio.sleep(0.05)
        return receipts

    receipts = asyncio.run(run())
    read_ahead = len(parser.read)

    assert read_ahead <= 1
    assert receipts.parse_justificante(b"receipt 0", operation=operation) == _receipt(b"receipt 0")
    assert len(parser.read) == read_ahead + 1
