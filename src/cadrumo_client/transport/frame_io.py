"""Strict bounded document and secret frames with complete projection transfers.

Every runtime peer frames through this module, the profile worker included, so
it imports only the frame contracts. The runtime's request and reply documents
are imported by the transfers that carry them.
"""

from __future__ import annotations

import base64
import json
import struct
from collections.abc import Generator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from pydantic import BaseModel, ValidationError

from cadrumo.core.hashing import canonical_json_bytes, reject_duplicate_json_members, reject_json_constant, sha256_hex

from ..contracts.contracts import ByteChannel, RefusalCode, RefusalError
from ..contracts.session_events import ConnectionEvent, EventFrame
from ..contracts.submission_payload import (
    SUBMISSION_PAYLOAD_CHUNK_BYTES,
    SubmissionPayloadBuffer,
    SubmissionPayloadChunk,
    SubmissionPayloadDescriptor,
)
from .transport_cleanup import close_transport_after_failure

if TYPE_CHECKING:
    from ..contracts.access_management import ProfileResume, SessionInventoryReply, SessionInventoryTransfer
    from ..contracts.bootstrap import PasswordReset
    from ..contracts.enrollment_access import EnrollmentSubmit
    from ..contracts.operation_access import (
        OperationContractsReply,
        OperationContractsTransfer,
        OperationSecret,
    )
    from ..contracts.profile_access import ProfileLogin, ProfileStatus, ProfileStatusTransfer

MAXIMUM_FRAME_BYTES = 64 * 1024


MAXIMUM_SECRET_BYTES = 64 * 1024


DOCUMENT_FRAME_KIND = b"J"
SESSION_EVENT_FRAME_KIND = b"E"


_SECRET = b"S"


DOCUMENT_BYTES_FRAME_KIND = b"B"
"""A run of an announced document's bytes: never a document, a secret or an event on its own."""


_REPLY_OR_EVENT_KINDS = frozenset({DOCUMENT_FRAME_KIND, SESSION_EVENT_FRAME_KIND})


type SecretBearingRequest = ProfileLogin | ProfileResume | PasswordReset | OperationSecret | EnrollmentSubmit


def read_frame_payload(channel: ByteChannel, *, kind: bytes, deadline: float) -> bytes:
    """Read exactly one kind-checked bounded frame before interpreting its content."""
    return read_frame_of_kinds(channel, kinds=frozenset({kind}), deadline=deadline)[1]


def read_frame_of_kinds(channel: ByteChannel, *, kinds: frozenset[bytes], deadline: float) -> tuple[bytes, bytes]:
    """Read one bounded frame whose kind the caller's connection admits, returning kind and payload.

    The kind and size are checked before any payload byte is read. The caller
    owns closing the channel when this refuses.
    """
    header = channel.read_exact(5, deadline=deadline)
    kind = header[:1]
    size = struct.unpack("!I", header[1:])[0]
    if kind not in kinds or not 0 < size <= MAXIMUM_FRAME_BYTES:
        raise RefusalError(RefusalCode.INVALID_FRAME)
    return kind, channel.read_exact(size, deadline=deadline)


def encode_frame(kind: bytes, payload: bytes) -> bytes:
    """Frame one bounded payload under a one-byte kind and its network-order size."""
    if len(kind) != 1 or not 0 < len(payload) <= MAXIMUM_FRAME_BYTES:
        raise RefusalError(RefusalCode.INVALID_FRAME)
    return kind + struct.pack("!I", len(payload)) + payload


def _read_frame(channel: ByteChannel, *, kind: bytes, deadline: float) -> bytes:
    try:
        return read_frame_payload(channel, kind=kind, deadline=deadline)
    except BaseException as error:
        # A partial frame cannot be safely resumed as another document.
        close_transport_after_failure(channel, error)
        raise


def decode_document[Model: BaseModel](payload: bytes, model: type[Model]) -> Model:
    """Decode strict canonical JSON without retaining rejected document bytes."""
    try:
        document = json.loads(
            payload, object_pairs_hook=reject_duplicate_json_members, parse_constant=reject_json_constant
        )
        return model.model_validate_json(canonical_json_bytes(document))
    except (ValueError, TypeError, RecursionError, ValidationError):
        raise RefusalError(RefusalCode.INVALID_FRAME) from None


def read_document[Model: BaseModel](channel: ByteChannel, model: type[Model], *, deadline: float) -> Model:
    """Validate strict typed JSON without copying rejected input into errors."""
    payload = _read_frame(channel, kind=DOCUMENT_FRAME_KIND, deadline=deadline)
    try:
        return decode_document(payload, model)
    except RefusalError as error:
        close_transport_after_failure(channel, error)
        raise


def read_reply_or_event[Model: BaseModel](
    channel: ByteChannel, model: type[Model], *, deadline: float
) -> Model | ConnectionEvent:
    """Demultiplex only at a complete reply boundary, never inside a secret or transfer."""
    try:
        kind, payload = read_frame_of_kinds(channel, kinds=_REPLY_OR_EVENT_KINDS, deadline=deadline)
        if kind == SESSION_EVENT_FRAME_KIND:
            return decode_document(payload, EventFrame).root
        return decode_document(payload, model)
    except BaseException as error:
        close_transport_after_failure(channel, error)
        raise


def write_session_event(channel: ByteChannel, event: ConnectionEvent, *, deadline: float) -> None:
    """Write a bounded event using the connection's existing sole writer."""
    frame = SESSION_EVENT_FRAME_KIND + document_frame(event)[1:]
    try:
        channel.write_all(frame, deadline=deadline)
    except BaseException as error:
        close_transport_after_failure(channel, error)
        raise


def _unnamed_optional_members(document: BaseModel) -> set[str]:
    """Name the members a document leaves out while they are unset.

    A peer built before such a member existed refuses a document that carries
    it, so the member travels only when it says something. The document's
    model declares those members as ``frame_omits_when_unset``.
    """
    omitted: object = getattr(type(document), "frame_omits_when_unset", frozenset())
    if not isinstance(omitted, frozenset):
        return set()
    return {name for name in omitted if isinstance(name, str) and getattr(document, name) is None}


def encode_canonical_document(document: BaseModel, *, exclude: set[str] | None = None) -> bytes:
    """Encode a document as canonical UTF-8 JSON, refusing one that has no such encoding.

    A lone surrogate in a string member, a non-finite number or a value JSON
    cannot carry refuses as an invalid frame, the same refusal a peer reading
    such bytes would answer, and no frame byte exists yet to be written.
    """
    dumped = document.model_dump(mode="json", exclude=exclude)
    try:
        return canonical_json_bytes(dumped)
    except (ValueError, TypeError, RecursionError):
        raise RefusalError(RefusalCode.INVALID_FRAME, check="document_not_canonical_json") from None


def document_frame(document: BaseModel) -> bytes:
    """Build one bounded credential-free JSON frame before channel ownership changes.

    The whole frame is encoded before any caller writes it, so a document that
    cannot be framed refuses with nothing sent.
    """
    payload = encode_canonical_document(document, exclude=_unnamed_optional_members(document))
    if not 0 < len(payload) <= MAXIMUM_FRAME_BYTES:
        raise RefusalError(RefusalCode.INVALID_FRAME)
    return encode_frame(DOCUMENT_FRAME_KIND, payload)


def write_document(channel: ByteChannel, document: BaseModel, *, deadline: float) -> None:
    """Write one credential-free typed document through the bounded protocol."""
    frame = document_frame(document)
    try:
        channel.write_all(frame, deadline=deadline)
    except BaseException as error:
        close_transport_after_failure(channel, error)
        raise


def write_profile_status(channel: ByteChannel, status: ProfileStatus, *, deadline: float) -> None:
    """Retain the complete effective scope while every individual frame stays bounded."""
    from ..contracts.profile_access import ProfileStatusTransfer

    _write_bounded_reply(channel, status, ProfileStatusTransfer, deadline=deadline)


def write_session_inventory(channel: ByteChannel, inventory: SessionInventoryReply, *, deadline: float) -> None:
    """Retain every session and scope fact through the existing bounded transfer."""
    from ..contracts.access_management import SessionInventoryTransfer

    _write_bounded_reply(channel, inventory, SessionInventoryTransfer, deadline=deadline)


def write_operation_contracts(channel: ByteChannel, reply: OperationContractsReply, *, deadline: float) -> None:
    """Write a description set in one frame when it fits, else announced and chunked."""
    from ..contracts.operation_access import OperationContractsTransfer

    _write_bounded_reply(channel, reply, OperationContractsTransfer, deadline=deadline)


def _write_bounded_reply(
    channel: ByteChannel,
    reply: ProfileStatus | SessionInventoryReply | OperationContractsReply,
    transfer_type: type[ProfileStatusTransfer] | type[SessionInventoryTransfer] | type[OperationContractsTransfer],
    *,
    deadline: float,
) -> None:
    payload = encode_canonical_document(reply)
    if len(payload) <= MAXIMUM_FRAME_BYTES:
        write_document(channel, reply, deadline=deadline)
        return
    try:
        header = transfer_type(
            request_id=reply.request_id,
            runtime_boot_id=reply.runtime_boot_id,
            connection_id=reply.connection_id,
            byte_count=len(payload),
            payload_digest=sha256_hex(payload),
        )
        write_document(channel, header, deadline=deadline)
    except (ValueError, TypeError) as failure:
        raise _invalid_transfer(channel, failure) from None
    except BaseException as error:
        close_transport_after_failure(channel, error)
        raise
    write_document_transfer(channel, payload, deadline=deadline)


def write_document_transfer(channel: ByteChannel, payload: bytes, *, deadline: float) -> None:
    """Write one canonical document as ordered bounded chunks after the header announcing it."""
    try:
        for offset in range(0, len(payload), SUBMISSION_PAYLOAD_CHUNK_BYTES):
            write_document(
                channel,
                SubmissionPayloadChunk(
                    offset=offset,
                    encoded=base64.b64encode(payload[offset : offset + SUBMISSION_PAYLOAD_CHUNK_BYTES]).decode("ascii"),
                ),
                deadline=deadline,
            )
    except (ValueError, TypeError) as failure:
        raise _invalid_transfer(channel, failure) from None
    except BaseException as error:
        close_transport_after_failure(channel, error)
        raise


def read_document_transfer[Model: BaseModel](
    channel: ByteChannel, descriptor: SubmissionPayloadDescriptor, model: type[Model], *, deadline: float
) -> Model:
    """Release one strictly decoded document only once its chunks reproduce the announced bytes.

    A missing, reordered or resized chunk, a digest mismatch or an invalid
    document refuses as an invalid frame and closes the transport.
    """
    buffer = SubmissionPayloadBuffer(descriptor)
    try:
        for _ in range(0, descriptor.byte_count, SUBMISSION_PAYLOAD_CHUNK_BYTES):
            buffer.append(read_document(channel, SubmissionPayloadChunk, deadline=deadline))
        document = json.loads(
            buffer.finish(), object_pairs_hook=reject_duplicate_json_members, parse_constant=reject_json_constant
        )
        return model.model_validate_json(canonical_json_bytes(document))
    except (ValueError, TypeError, RecursionError) as failure:
        raise _invalid_transfer(channel, failure) from None
    except BaseException as error:
        close_transport_after_failure(channel, error)
        raise
    finally:
        buffer.close()


def _invalid_transfer(channel: ByteChannel, failure: BaseException) -> RefusalError:
    """Close the transport for a refused transfer, keeping any cleanup failure it carried."""
    error = RefusalError(RefusalCode.INVALID_FRAME)
    for name in ("_transport_cleanup", "async_cleanup_error"):
        if name in failure.__dict__:
            error.__dict__[name] = failure.__dict__[name]
    close_transport_after_failure(channel, error)
    return error


def read_profile_status(channel: ByteChannel, header: ProfileStatusTransfer, *, deadline: float) -> ProfileStatus:
    """Release only a complete, strictly decoded status matching its transfer identity."""
    from ..contracts.profile_access import ProfileStatus

    return _read_bounded_reply(channel, header, ProfileStatus, deadline=deadline)


def read_session_inventory(
    channel: ByteChannel, header: SessionInventoryTransfer, *, deadline: float
) -> SessionInventoryReply:
    """Release only a complete inventory matching the admitted native reply identity."""
    from ..contracts.access_management import SessionInventoryReply

    return _read_bounded_reply(channel, header, SessionInventoryReply, deadline=deadline)


def read_operation_contracts(
    channel: ByteChannel, header: OperationContractsTransfer, *, deadline: float
) -> OperationContractsReply:
    """Release only a complete description set matching its transfer identity."""
    from ..contracts.operation_access import OperationContractsReply

    return _read_bounded_reply(channel, header, OperationContractsReply, deadline=deadline)


def _read_bounded_reply[Reply: ProfileStatus | SessionInventoryReply | OperationContractsReply](
    channel: ByteChannel,
    header: ProfileStatusTransfer | SessionInventoryTransfer | OperationContractsTransfer,
    reply_type: type[Reply],
    *,
    deadline: float,
) -> Reply:
    reply = read_document_transfer(
        channel,
        SubmissionPayloadDescriptor(byte_count=header.byte_count, payload_digest=header.payload_digest),
        reply_type,
        deadline=deadline,
    )
    if (reply.request_id, reply.runtime_boot_id, reply.connection_id) != (
        header.request_id,
        header.runtime_boot_id,
        header.connection_id,
    ):
        error = RefusalError(RefusalCode.INVALID_FRAME)
        close_transport_after_failure(channel, error)
        raise error
    return reply


def write_document_bytes(channel: ByteChannel, payload: bytes | bytearray, *, deadline: float) -> None:
    """Write the bytes of one document its header already announced, as ordered full byte frames.

    The reader knows the count and digest from the header, so the frames carry
    nothing but the bytes. A failure closes the transport: a partly written
    document is never followed by another frame.
    """
    try:
        if not payload:
            raise RefusalError(RefusalCode.INVALID_FRAME)
        view = memoryview(payload)
        for offset in range(0, len(view), MAXIMUM_FRAME_BYTES):
            run = view[offset : offset + MAXIMUM_FRAME_BYTES]
            channel.write_all(DOCUMENT_BYTES_FRAME_KIND + struct.pack("!I", len(run)) + bytes(run), deadline=deadline)
    except BaseException as error:
        close_transport_after_failure(channel, error)
        raise


@contextmanager
def read_document_bytes(
    channel: ByteChannel, *, byte_count: int, digest: str, maximum: int, deadline: float
) -> Generator[bytearray]:
    """Lend the announced document once its byte frames reproduce its count and digest, wiped on every exit.

    Each frame but the last is full and the last holds the rest, so a short,
    long, missing or foreign frame refuses as an invalid frame and closes the
    transport, as a digest mismatch does.
    """
    collected = bytearray()
    try:
        try:
            if not 0 < byte_count <= maximum:
                raise RefusalError(RefusalCode.INVALID_FRAME)
            while len(collected) < byte_count:
                run = read_frame_payload(channel, kind=DOCUMENT_BYTES_FRAME_KIND, deadline=deadline)
                if len(run) != min(MAXIMUM_FRAME_BYTES, byte_count - len(collected)):
                    raise RefusalError(RefusalCode.INVALID_FRAME)
                collected.extend(run)
            if sha256_hex(collected) != digest:
                raise RefusalError(RefusalCode.INVALID_FRAME)
        except BaseException as error:
            close_transport_after_failure(channel, error)
            raise
        yield collected
    finally:
        collected[:] = bytes(len(collected))


def write_secret(channel: ByteChannel, secret: bytearray, *, deadline: float) -> None:
    """Consume a borrowed buffer on an already authenticated internal channel."""
    try:
        if not 0 < len(secret) <= MAXIMUM_SECRET_BYTES:
            raise RefusalError(RefusalCode.INVALID_FRAME)
        channel.write_all(_SECRET + struct.pack("!I", len(secret)), deadline=deadline)
        channel.write_all(secret, deadline=deadline)
    except BaseException as error:
        close_transport_after_failure(channel, error)
        raise
    finally:
        secret[:] = bytes(len(secret))


@contextmanager
def read_secret(channel: ByteChannel, *, deadline: float) -> Generator[bytearray]:
    """Lend one bounded secret frame and wipe its mutable copy on every exit."""
    secret = bytearray(_read_frame(channel, kind=_SECRET, deadline=deadline))
    try:
        yield secret
    finally:
        secret[:] = bytes(len(secret))
