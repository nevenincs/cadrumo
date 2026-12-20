"""The frames between a profile worker and its second process."""

from __future__ import annotations

import io

import pytest

from ..second_process_frames import SecondProcessClosedError, read_frame, read_message, text, write_frame, write_message

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def test_frames_and_messages_round_trip_in_order() -> None:
    stream = io.BytesIO()

    write_message(stream, {"kind": "read", "payload": "{}"})
    write_frame(stream, b"\x00\x01" * 40_000)
    write_frame(stream, b"")
    stream.seek(0)

    message = read_message(stream)
    assert message == {"kind": "read", "payload": "{}"}
    assert text(message, "kind") == "read"
    assert bytes(read_frame(stream)) == b"\x00\x01" * 40_000
    assert bytes(read_frame(stream)) == b""


@pytest.mark.parametrize(
    "received",
    [
        pytest.param(b"", id="closed"),
        pytest.param(b"\x00\x00", id="closed-inside-length"),
        pytest.param(b"\x00\x00\x00\x09short", id="closed-inside-frame"),
    ],
)
def test_a_pipe_closed_before_a_whole_frame_is_refused(received: bytes) -> None:
    with pytest.raises(SecondProcessClosedError):
        read_frame(io.BytesIO(received))


def test_a_frame_over_its_bound_is_refused_before_it_is_read() -> None:
    stream = io.BytesIO()
    write_frame(stream, b"x" * 65)
    stream.seek(0)

    with pytest.raises(SecondProcessClosedError):
        read_frame(stream, maximum=64)


@pytest.mark.parametrize("payload", [b"not json", b"[1]", b'"text"'])
def test_a_message_that_is_not_an_object_is_refused(payload: bytes) -> None:
    stream = io.BytesIO()
    write_frame(stream, payload)
    stream.seek(0)

    with pytest.raises(SecondProcessClosedError):
        read_message(stream)


def test_a_missing_or_non_text_member_is_refused() -> None:
    with pytest.raises(SecondProcessClosedError):
        text({"kind": 1}, "kind")
    with pytest.raises(SecondProcessClosedError):
        text({}, "kind")


def test_writing_to_a_closed_pipe_is_refused() -> None:
    stream = io.BytesIO()
    stream.close()

    with pytest.raises(SecondProcessClosedError):
        write_frame(stream, b"x")
