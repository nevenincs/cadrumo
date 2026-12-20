"""Frames a profile worker and its second process exchange over the pipes that join them.

A message is a small JSON object. The lent key and a read's result travel as
bytes in a frame of their own, never inside a message.
"""

from __future__ import annotations

import json
from typing import BinaryIO, cast

from cadrumo_client.contracts.projection_pages import PROJECTION_DOCUMENT_MAX_BYTES

_MESSAGE_MAX_BYTES = 1 << 20
_LENGTH_BYTES = 4


class SecondProcessClosedError(Exception):
    """The other end closed its pipe, or sent what is not a frame."""


def write_frame(stream: BinaryIO, payload: bytes) -> None:
    """Write one length-prefixed frame and flush it."""
    try:
        stream.write(len(payload).to_bytes(_LENGTH_BYTES, "big"))
        stream.write(payload)
        stream.flush()
    except (OSError, ValueError) as error:
        raise SecondProcessClosedError from error


def read_frame(stream: BinaryIO, *, maximum: int = PROJECTION_DOCUMENT_MAX_BYTES) -> bytearray:
    """Read one frame of at most ``maximum`` bytes into a buffer the caller owns."""
    length = int.from_bytes(_read_exact(stream, _LENGTH_BYTES), "big")
    if length > maximum:
        raise SecondProcessClosedError
    return _read_exact(stream, length)


def write_message(stream: BinaryIO, message: dict[str, object]) -> None:
    """Write one message frame."""
    write_frame(stream, json.dumps(message, separators=(",", ":")).encode())


def read_message(stream: BinaryIO) -> dict[str, object]:
    """Read one message frame."""
    try:
        message: object = json.loads(read_frame(stream, maximum=_MESSAGE_MAX_BYTES))
    except ValueError as error:
        raise SecondProcessClosedError from error
    if type(message) is not dict:
        raise SecondProcessClosedError
    return cast(dict[str, object], message)


def text(message: dict[str, object], name: str) -> str:
    """Return the text member ``name`` of a message."""
    value = message.get(name)
    if type(value) is not str:
        raise SecondProcessClosedError
    return value


def _read_exact(stream: BinaryIO, count: int) -> bytearray:
    received = bytearray()
    while len(received) < count:
        try:
            chunk = stream.read(count - len(received))
        except (OSError, ValueError) as error:
            raise SecondProcessClosedError from error
        if not chunk:
            raise SecondProcessClosedError
        received += chunk
    return received
