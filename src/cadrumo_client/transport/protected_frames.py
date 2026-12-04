"""Protected documents carried as a run of bounded secret frames.

A model-run body may hold a taxpayer's document, so it never travels as a
document frame. It is split into secret frames no larger than one frame
allows, and the receiver reassembles exactly the declared length.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from cadrumo.application.operations.secret_submission import EVIDENCE_DOCUMENT_MAX_BYTES, OperationSecretRequirement

from ..contracts.contracts import ByteChannel, RefusalCode, RefusalError
from .frame_io import MAXIMUM_SECRET_BYTES, read_secret, write_secret
from .transport_cleanup import close_transport_after_failure

_LENGTH_BYTES = 4


def write_secret_chunks(channel: ByteChannel, data: bytearray, *, deadline: float) -> None:
    """Send ``data`` as consecutive secret frames, then wipe it; an empty buffer sends nothing."""
    try:
        for start in range(0, len(data), MAXIMUM_SECRET_BYTES):
            write_secret(channel, data[start : start + MAXIMUM_SECRET_BYTES], deadline=deadline)
    finally:
        data[:] = bytes(len(data))


def read_secret_chunks(
    channel: ByteChannel, byte_count: int, *, deadline: float, fixed_chunks: bool = False
) -> bytearray:
    """Reassemble exactly ``byte_count`` bytes from secret frames, wiping the result on failure."""
    received = bytearray()
    try:
        while len(received) < byte_count:
            with read_secret(channel, deadline=deadline) as frame:
                if len(received) + len(frame) > byte_count:
                    raise RefusalError(RefusalCode.INVALID_FRAME)
                if fixed_chunks and len(frame) != min(MAXIMUM_SECRET_BYTES, byte_count - len(received)):
                    raise RefusalError(RefusalCode.INVALID_FRAME)
                received.extend(frame)
    except BaseException:
        received[:] = bytes(len(received))
        raise
    return received


def write_evidence_document(channel: ByteChannel, document: bytearray, *, deadline: float) -> None:
    """Write length and content entirely in protected frames after exact admission."""
    try:
        if not 0 < len(document) <= EVIDENCE_DOCUMENT_MAX_BYTES:
            raise RefusalError(RefusalCode.INVALID_FRAME)
        write_secret(channel, bytearray(len(document).to_bytes(_LENGTH_BYTES, "big")), deadline=deadline)
        write_secret_chunks(channel, document, deadline=deadline)
    except BaseException as error:
        close_transport_after_failure(channel, error)
        raise
    finally:
        document[:] = bytes(len(document))


@contextmanager
def read_operation_input(
    channel: ByteChannel, requirement: OperationSecretRequirement, *, deadline: float
) -> Generator[bytearray]:
    """Read exactly the transfer declared by the admitted operation requirement."""
    if not requirement.takes_evidence_document:
        with read_secret(channel, deadline=deadline) as secret:
            yield secret
        return
    try:
        with read_secret(channel, deadline=deadline) as header:
            if len(header) != _LENGTH_BYTES:
                raise RefusalError(RefusalCode.INVALID_FRAME)
            byte_count = int.from_bytes(header, "big")
            if not 0 < byte_count <= EVIDENCE_DOCUMENT_MAX_BYTES:
                raise RefusalError(RefusalCode.INVALID_FRAME)
        document = read_secret_chunks(channel, byte_count, deadline=deadline, fixed_chunks=True)
    except BaseException as error:
        close_transport_after_failure(channel, error)
        raise
    try:
        yield document
    finally:
        document[:] = bytes(len(document))


__all__ = ["read_operation_input", "read_secret_chunks", "write_evidence_document", "write_secret_chunks"]
