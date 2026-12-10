"""Real-filesystem contracts for appended operation journal advances."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import timedelta
from pathlib import Path

import pytest

from .....application.operations.models import OperationTerminalReceipt
from .....application.operations.persistence.events import OperationTerminalEvent
from .....application.operations.persistence.journal import OperationPersistedSnapshot
from .....core.operations import OperationEffect, OperationLifecycle, OperationTerminalCondition
from ...storage.errors import RepositoryError
from ..journal import OperationJournalRepository
from ..journal_advance_log import advance_line, advance_log_path, fold_advances
from .test_journal import STARTED, claim_lease, journal_lease, journal_snapshot

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]


def _created(storage_root: Path) -> tuple[OperationJournalRepository, Path]:
    repository = OperationJournalRepository(storage_root=storage_root)
    initial = journal_snapshot(revision=0, sequence=1)
    claim_lease(storage_root, journal_lease())
    asyncio.run(repository.create(initial, lease=journal_lease()))
    return repository, storage_root / "operation-journals" / f"{initial.operation_id}.json"


def _cancellation_requested(*, revision: int, sequence: int) -> OperationPersistedSnapshot:
    """Build the successor in which the running operation one revision below is asked to stop."""
    running = journal_snapshot(revision=revision, sequence=sequence)
    return OperationPersistedSnapshot.model_validate(
        running.model_dump()
        | {
            "lifecycle": OperationLifecycle.CANCELLATION_REQUESTED,
            "cancellation_requested_at": STARTED + timedelta(minutes=revision),
            "cleanup_deadline": STARTED + timedelta(minutes=revision + 5),
        }
    )


def _settled(*, revision: int, sequence: int) -> OperationPersistedSnapshot:
    """Build the terminal successor of the running snapshot one revision below."""
    running = journal_snapshot(revision=revision, sequence=sequence)
    settled_at = STARTED + timedelta(minutes=revision)
    receipt = OperationTerminalReceipt(
        identity=running.identity,
        revision=revision,
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=OperationEffect.NONE,
        settled_at=settled_at,
        result_ref="result:complete",
    )
    event = OperationTerminalEvent(
        identity=running.identity,
        revision=revision,
        sequence=sequence,
        timestamp=settled_at,
        code="operation.terminal",
        receipt=receipt,
    )
    return OperationPersistedSnapshot.model_validate(
        running.model_dump()
        | {
            "lifecycle": OperationLifecycle.TERMINAL,
            "terminal_condition": OperationTerminalCondition.SUCCEEDED,
            "terminal_receipt": receipt,
            "phase_code": None,
            "events": (event,),
        }
    )


class _FlushCount:
    """Count device flushes while every one of them still reaches the device."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.count = 0
        flush = os.fsync

        def counted(descriptor: int) -> None:
            self.count += 1
            flush(descriptor)

        monkeypatch.setattr(os, "fsync", counted)


def test_an_advance_is_appended_and_the_created_record_is_not_rewritten(tmp_path: Path) -> None:
    """Advancing costs one appended line; the record reads with its whole history."""
    repository, path = _created(tmp_path)
    created_bytes = path.read_bytes()
    first, second = journal_snapshot(revision=1, sequence=2), journal_snapshot(revision=2, sequence=3)

    asyncio.run(repository.commit(first, expected_revision=0, lease=journal_lease()))
    asyncio.run(repository.commit(second, expected_revision=1, lease=journal_lease()))

    assert path.read_bytes() == created_bytes
    assert advance_log_path(path).read_bytes().count(b"\n") == 2
    assert asyncio.run(repository.load(second.operation_id)) == second
    page = asyncio.run(repository.read_after(second.operation_id, cursor=0, limit=10))
    assert [event.sequence for event in page.events] == [1, 2, 3]


def test_progress_of_a_running_operation_waits_for_no_device_and_a_cancellation_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only an advance that recovery decides by is flushed before its writer continues."""
    repository, _path = _created(tmp_path)
    flushes = _FlushCount(monkeypatch)

    asyncio.run(repository.commit(journal_snapshot(revision=1, sequence=2), expected_revision=0, lease=journal_lease()))
    assert flushes.count == 0

    requested = _cancellation_requested(revision=2, sequence=3)
    asyncio.run(repository.commit(requested, expected_revision=1, lease=journal_lease()))
    assert flushes.count == 1
    assert asyncio.run(repository.load(requested.operation_id)) == requested


def test_an_append_cut_short_reads_as_never_written_and_the_next_advance_succeeds(tmp_path: Path) -> None:
    """A torn last line is the state its writer was never told was durable."""
    repository, path = _created(tmp_path)
    first, second = journal_snapshot(revision=1, sequence=2), journal_snapshot(revision=2, sequence=3)
    asyncio.run(repository.commit(first, expected_revision=0, lease=journal_lease()))
    log = advance_log_path(path)
    with log.open("ab") as handle:
        handle.write(advance_line(second.model_dump_json())[:-40])

    assert asyncio.run(repository.load(first.operation_id)) == first

    asyncio.run(repository.commit(second, expected_revision=1, lease=journal_lease()))

    assert asyncio.run(repository.load(second.operation_id)) == second
    assert json.loads(path.read_text(encoding="utf-8"))["snapshot"]["revision"] == 1
    assert log.read_bytes() == advance_line(second.model_dump_json())


def test_a_damaged_advance_before_the_last_one_refuses_the_record(tmp_path: Path) -> None:
    """Damage that a later complete append follows cannot be an unfinished write."""
    repository, path = _created(tmp_path)
    first, second = journal_snapshot(revision=1, sequence=2), journal_snapshot(revision=2, sequence=3)
    asyncio.run(repository.commit(first, expected_revision=0, lease=journal_lease()))
    asyncio.run(repository.commit(second, expected_revision=1, lease=journal_lease()))
    log = advance_log_path(path)
    damaged = bytearray(log.read_bytes())
    damaged[80] ^= 1
    log.write_bytes(bytes(damaged))

    with pytest.raises(RepositoryError, match="invalid operation journal"):
        asyncio.run(repository.load(first.operation_id))


def test_a_record_rewritten_whole_reads_the_same_beside_the_advances_it_absorbed(tmp_path: Path) -> None:
    """A process that dies after the rewrite and before dropping the log loses nothing."""
    repository, path = _created(tmp_path)
    first, second = journal_snapshot(revision=1, sequence=2), journal_snapshot(revision=2, sequence=3)
    asyncio.run(repository.commit(first, expected_revision=0, lease=journal_lease()))
    asyncio.run(repository.commit(second, expected_revision=1, lease=journal_lease()))
    log = advance_log_path(path).read_bytes()
    whole = fold_advances(path.read_text(encoding="utf-8"), log)
    assert whole.applied == 2 and not whole.unfinished_tail

    absorbed = fold_advances(whole.payload, log)

    assert absorbed.applied == 0
    assert absorbed.payload == whole.payload


def test_a_settled_record_is_one_whole_file_with_no_advances_beside_it(tmp_path: Path) -> None:
    """What is kept for as long as the profile is reads with one open, as a record never advanced does."""
    repository, path = _created(tmp_path)
    asyncio.run(repository.commit(journal_snapshot(revision=1, sequence=2), expected_revision=0, lease=journal_lease()))
    settled = _settled(revision=2, sequence=3)

    asyncio.run(repository.commit_settlement(settled, expected_revision=1, lease=journal_lease()))

    assert not advance_log_path(path).exists()
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["snapshot"]["lifecycle"] == "terminal"
    assert [event["sequence"] for event in stored["history"]] == [1, 2, 3]
    assert asyncio.run(repository.load(settled.operation_id)) == settled
