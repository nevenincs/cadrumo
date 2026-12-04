"""A model-run body crosses as consecutive secret frames and is reassembled exactly."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import pytest

from cadrumo.application.operations.models import OperationIdentity
from cadrumo.application.operations.secret_submission import (
    EVIDENCE_DOCUMENT_INPUT_KIND,
    EVIDENCE_STREAM_DEFINITION_ID,
    LEDGER_IMPORT_STREAM_OPERATION_DEFINITION_ID,
    LEDGER_STATEMENT_INPUT_KIND,
    PROTECTED_DOCUMENT_MAX_BYTES,
    OperationSecretRequirement,
)

from ...contracts.contracts import RefusalError
from ..frame_io import MAXIMUM_SECRET_BYTES, write_secret
from ..protected_frames import read_operation_input, read_secret_chunks, write_protected_document, write_secret_chunks
from .memory_channel import MemoryChannel

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]


def _pair() -> tuple[MemoryChannel, MemoryChannel]:
    left, right = MemoryChannel(), MemoryChannel()
    left.pair(right)
    return left, right


@pytest.mark.parametrize("size", [0, 1, MAXIMUM_SECRET_BYTES, MAXIMUM_SECRET_BYTES * 2 + 17])
def test_a_body_of_any_size_up_to_its_bound_round_trips_and_the_sent_copy_is_wiped(size: int) -> None:
    sender, receiver = _pair()
    original = bytes((index * 7) % 251 for index in range(size))
    outgoing = bytearray(original)

    write_secret_chunks(sender, outgoing, deadline=time.monotonic() + 5)
    received = read_secret_chunks(receiver, size, deadline=time.monotonic() + 5)

    assert bytes(received) == original
    assert outgoing == bytearray(size)
    assert all(len(frame) <= MAXIMUM_SECRET_BYTES + 5 for frame in sender.writes)


def test_more_bytes_than_declared_is_refused() -> None:
    sender, receiver = _pair()
    write_secret(sender, bytearray(b"twelve bytes"), deadline=time.monotonic() + 5)

    with pytest.raises(RefusalError):
        read_secret_chunks(receiver, 4, deadline=time.monotonic() + 5)


def _document_requirement(
    definition_id: str = EVIDENCE_STREAM_DEFINITION_ID, secret_kind: str = EVIDENCE_DOCUMENT_INPUT_KIND
) -> OperationSecretRequirement:
    return OperationSecretRequirement(
        identity=OperationIdentity(
            operation_id="1" * 64, definition_id=definition_id, subject_ref="test-evidence-subject"
        ),
        interaction_id="2" * 64,
        revision=0,
        secret_kind=secret_kind,
        expires_at=datetime.now(UTC) + timedelta(seconds=5),
    )


@pytest.mark.parametrize(
    ("definition_id", "secret_kind"),
    [
        (EVIDENCE_STREAM_DEFINITION_ID, EVIDENCE_DOCUMENT_INPUT_KIND),
        ("ledger.invoice.import-stream", "ledger.invoice.workbook"),
        (LEDGER_IMPORT_STREAM_OPERATION_DEFINITION_ID, LEDGER_STATEMENT_INPUT_KIND),
    ],
)
def test_document_stream_uses_only_protected_frames_and_wipes_the_buffers(definition_id: str, secret_kind: str) -> None:
    sender, receiver = _pair()
    original = b"%PDF-1.7\x00\xff" * 10_000
    outgoing = bytearray(original)
    deadline = time.monotonic() + 5

    write_protected_document(sender, outgoing, deadline=deadline)
    with read_operation_input(
        receiver, _document_requirement(definition_id, secret_kind), deadline=deadline
    ) as received:
        assert received == original
    assert outgoing == received == bytearray(len(original))
    assert len(sender.writes) == 6  # Three pairs of protected frame headers and payloads.
    assert all(header.startswith(b"S") for header in sender.writes[::2])


@pytest.mark.parametrize("declared", [0, PROTECTED_DOCUMENT_MAX_BYTES + 1, MAXIMUM_SECRET_BYTES + 1])
def test_malformed_evidence_stream_refuses_and_closes_channel(declared: int) -> None:
    sender, receiver = _pair()
    deadline = time.monotonic() + 5
    write_secret(sender, bytearray(declared.to_bytes(4)), deadline=deadline)
    write_secret(sender, bytearray(b"short frame"), deadline=deadline)

    with pytest.raises(RefusalError), read_operation_input(receiver, _document_requirement(), deadline=deadline):
        pytest.fail("malformed evidence stream was accepted")
    with pytest.raises(RefusalError):
        write_secret(sender, bytearray(b"next request"), deadline=deadline)


def test_unrelated_operation_cannot_claim_document_framing_by_naming_the_workbook_kind() -> None:
    assert not _document_requirement(EVIDENCE_STREAM_DEFINITION_ID, "ledger.invoice.workbook").takes_protected_document
