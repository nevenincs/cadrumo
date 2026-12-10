"""A document with no UTF-8 JSON encoding refuses as an invalid frame before any byte is written."""

from __future__ import annotations

import time
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict

from ...contracts.contracts import ClientHello, RefusalCode, RefusalError, ServerHello
from ..frame_io import (
    DOCUMENT_FRAME_KIND,
    decode_document,
    document_frame,
    read_document,
    read_frame_payload,
    write_document,
)
from ..framing import VerifiedConnection
from .memory_channel import MemoryChannel

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]

_LONE_SURROGATE = "Bego\ud800a"


class _Labelled(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    label: str


def _pair() -> tuple[MemoryChannel, MemoryChannel]:
    writer, reader = MemoryChannel(), MemoryChannel()
    writer.pair(reader)
    return writer, reader


def test_document_frame_refuses_lone_surrogate_as_invalid_frame() -> None:
    with pytest.raises(RefusalError) as refused:
        document_frame(_Labelled(label=_LONE_SURROGATE))

    assert refused.value.reason is RefusalCode.INVALID_FRAME
    assert refused.value.check == "document_not_canonical_json"
    assert refused.value.__cause__ is None
    assert refused.value.__suppress_context__


def test_document_frame_keeps_accented_text_as_utf8() -> None:
    frame = document_frame(_Labelled(label="Begoña"))

    assert "Begoña".encode() in frame
    assert decode_document(frame[5:], _Labelled) == _Labelled(label="Begoña")


def test_write_document_with_lone_surrogate_writes_nothing_and_keeps_channel_usable() -> None:
    writer, reader = _pair()
    deadline = time.monotonic() + 5

    with pytest.raises(RefusalError) as refused:
        write_document(writer, _Labelled(label=_LONE_SURROGATE), deadline=deadline)

    assert refused.value.reason is RefusalCode.INVALID_FRAME
    assert writer.writes == []
    assert not reader.read_ready()

    write_document(writer, _Labelled(label="Begoña"), deadline=deadline)
    assert read_document(reader, _Labelled, deadline=deadline) == _Labelled(label="Begoña")


def test_verified_exchange_surfaces_the_refusal_with_nothing_sent_and_ends_the_connection() -> None:
    server, client = _pair()
    deadline = time.monotonic() + 5
    write_document(
        server,
        ServerHello(product_version="frame-test", storage_identity="a" * 64, boot_id=uuid4()),
        deadline=deadline,
    )
    connection = VerifiedConnection(
        client, expected=ClientHello(product_version="frame-test", storage_identity="a" * 64), deadline=deadline
    )
    read_frame_payload(server, kind=DOCUMENT_FRAME_KIND, deadline=deadline)
    hello_writes = list(client.writes)

    with (
        pytest.raises(RefusalError) as refused,
        connection.held_exchange(_Labelled(label=_LONE_SURROGATE), uuid4(), deadline=deadline),
    ):
        pytest.fail("an unencodable request must not open its exchange")

    assert refused.value.reason is RefusalCode.INVALID_FRAME
    assert client.writes == hello_writes
    assert connection.closed
