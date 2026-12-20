"""An announced document's bytes cross the channel only as exact frames that reproduce its count and digest."""

from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from cadrumo.core.hashing import sha256_hex

from ...contracts.contracts import RefusalCode, RefusalError
from ..frame_io import read_document_bytes, write_document_bytes
from .memory_channel import MemoryChannel

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]

_MAXIMUM = 16_777_216


def _pair() -> tuple[MemoryChannel, MemoryChannel]:
    writer, reader = MemoryChannel(), MemoryChannel()
    writer.pair(reader)
    return writer, reader


@pytest.mark.parametrize("size", [1, 65_535, 65_536, 65_537, 200_000])
def test_document_bytes_round_trip_and_are_wiped_after_the_lend(size: int) -> None:
    payload = os.urandom(size)
    writer, reader = _pair()
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            writing = pool.submit(write_document_bytes, writer, payload, deadline=time.monotonic() + 5)
            with read_document_bytes(
                reader,
                byte_count=len(payload),
                digest=sha256_hex(payload),
                maximum=_MAXIMUM,
                deadline=time.monotonic() + 5,
            ) as lent:
                assert lent == payload
                lent_buffer = lent
            writing.result(timeout=5)
        assert len(lent_buffer) == size
        assert lent_buffer == bytes(size)
    finally:
        writer.close()
        reader.close()


def test_document_bytes_with_a_foreign_digest_are_refused() -> None:
    payload = os.urandom(1_000)
    writer, reader = _pair()
    try:
        write_document_bytes(writer, payload, deadline=time.monotonic() + 5)
        with (
            pytest.raises(RefusalError) as refused,
            read_document_bytes(
                reader,
                byte_count=len(payload),
                digest=sha256_hex(os.urandom(1_000)),
                maximum=_MAXIMUM,
                deadline=time.monotonic() + 5,
            ),
        ):
            raise AssertionError("bytes that do not reproduce the digest must not be lent")
        assert refused.value.reason is RefusalCode.INVALID_FRAME
    finally:
        writer.close()
        reader.close()


def test_document_bytes_longer_than_announced_are_refused() -> None:
    payload = os.urandom(100)
    writer, reader = _pair()
    try:
        write_document_bytes(writer, payload, deadline=time.monotonic() + 5)
        with (
            pytest.raises(RefusalError) as refused,
            read_document_bytes(
                reader,
                byte_count=99,
                digest=sha256_hex(payload[:99]),
                maximum=_MAXIMUM,
                deadline=time.monotonic() + 5,
            ),
        ):
            raise AssertionError("a frame longer than the announced count must not be lent")
        assert refused.value.reason is RefusalCode.INVALID_FRAME
    finally:
        writer.close()
        reader.close()


@pytest.mark.parametrize("byte_count", [0, _MAXIMUM + 1])
def test_document_bytes_count_outside_the_bound_is_refused_without_reading(byte_count: int) -> None:
    writer, reader = _pair()
    try:
        with (
            pytest.raises(RefusalError) as refused,
            read_document_bytes(
                reader,
                byte_count=byte_count,
                digest=sha256_hex(b"x"),
                maximum=_MAXIMUM,
                deadline=time.monotonic() + 5,
            ),
        ):
            raise AssertionError("a count outside the bound must not be lent")
        # Nothing was written, so any attempt to read would have ended in a timeout instead.
        assert refused.value.reason is RefusalCode.INVALID_FRAME
    finally:
        writer.close()
        reader.close()


def test_empty_document_bytes_are_refused_before_any_frame_is_written() -> None:
    writer, reader = _pair()
    try:
        with pytest.raises(RefusalError) as refused:
            write_document_bytes(writer, b"", deadline=time.monotonic() + 5)
        assert refused.value.reason is RefusalCode.INVALID_FRAME
        assert writer.writes == []
    finally:
        writer.close()
        reader.close()
