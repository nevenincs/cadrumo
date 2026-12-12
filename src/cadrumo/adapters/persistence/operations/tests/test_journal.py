"""Real-filesystem contracts for the operation journal adapter."""

from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from multiprocessing.queues import Queue
from multiprocessing.synchronize import Event
from pathlib import Path
from queue import Empty
from types import FrameType
from typing import TYPE_CHECKING, override

import pytest

from cadrumo.tests.process_results import receive_process_result

from .....application.operations.capabilities import OperationRequestStoragePolicy
from .....application.operations.interactions import (
    OperationApplyResponse,
    OperationConsumedInteraction,
    OperationInteractionRequest,
    OperationPendingInteraction,
)
from .....application.operations.models import (
    OperationIdentity,
    OperationTerminalReceipt,
)
from .....application.operations.persistence.events import (
    OperationPhaseEvent,
    OperationProgressEvent,
    OperationTerminalEvent,
)
from .....application.operations.persistence.idempotency import OperationIdempotencyClaim
from .....application.operations.persistence.journal import (
    OperationObservationCursorAheadError,
    OperationObservationMaterialization,
    OperationObservationUnknownOperationError,
    OperationPersistedSnapshot,
)
from .....application.operations.persistence.leases import (
    OperationLeaseDisposition,
    OperationOwnerLease,
    operation_conflict_scope_reference,
)
from .....application.operations.persistence.replay import OperationReplayPage, OperationReplayStatus
from .....core.directory_scan import (
    scan_directory,
)
from .....core.locks import exclusive_file_lock
from .....core.operations import (
    OperationEffect,
    OperationInteractionKind,
    OperationLifecycle,
    OperationTerminalCondition,
)
from .....tests.thread_file_io_probe import recording_file_io
from ...storage.errors import RepositoryError
from .. import journal as journal_module
from ..journal import OperationJournalRepository
from ..journal_advance_log import advance_log_path, fold_advances
from ..journal_validation import OperationJournalRecord
from ..lease import OperationLeaseFilesystemRepository, OperationLeaseStorage

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

if TYPE_CHECKING:
    from _typeshed import TraceFunction


STARTED = datetime(2026, 8, 13, 20, tzinfo=UTC)


def journal_snapshot(*, revision: int, sequence: int) -> OperationPersistedSnapshot:
    identity = OperationIdentity(operation_id="a" * 64, definition_id="test.operation", subject_ref="subject")
    updated_at = STARTED + timedelta(minutes=revision)
    event = OperationPhaseEvent(
        identity=identity,
        revision=revision,
        sequence=sequence,
        timestamp=updated_at,
        code=f"phase.{revision}",
        phase_code=f"phase.{revision}",
    )
    return OperationPersistedSnapshot(
        identity=identity,
        definition_contract_digest="c" * 64,
        request_storage=OperationRequestStoragePolicy.SECURE_REFERENCE,
        request_reference="d" * 64,
        revision=revision,
        lifecycle=OperationLifecycle.RUNNING,
        phase_code=event.phase_code,
        started_at=STARTED,
        updated_at=updated_at,
        execution_deadline=None,
        cleanup_deadline=None,
        cancellation_requested_at=None,
        cancellation_acknowledged_at=None,
        cancellation_deferred=False,
        event_cursor=sequence,
        events=(event,),
    )


def journal_lease(operation_id: str = "a" * 64) -> OperationOwnerLease:
    return OperationOwnerLease(
        operation_id=operation_id,
        scope_ref=operation_conflict_scope_reference(definition_id="test.operation", subject_ref="subject"),
        owner_id="b" * 64,
        token="c" * 64,
        acquired_at=STARTED,
        expires_at=STARTED + timedelta(hours=1),
    )


def _progress_snapshot() -> OperationPersistedSnapshot:
    """Build a successor that retains its phase while publishing progress."""
    identity = OperationIdentity(operation_id="a" * 64, definition_id="test.operation", subject_ref="subject")
    updated_at = STARTED + timedelta(minutes=1)
    event = OperationProgressEvent(
        identity=identity,
        revision=1,
        sequence=2,
        timestamp=updated_at,
        code="progress.1",
        completed=1,
        total=2,
        unit_code="items",
    )
    return OperationPersistedSnapshot(
        identity=identity,
        definition_contract_digest="c" * 64,
        request_storage=OperationRequestStoragePolicy.SECURE_REFERENCE,
        request_reference="d" * 64,
        revision=1,
        lifecycle=OperationLifecycle.RUNNING,
        phase_code="phase.0",
        started_at=STARTED,
        updated_at=updated_at,
        execution_deadline=None,
        cleanup_deadline=None,
        cancellation_requested_at=None,
        cancellation_acknowledged_at=None,
        cancellation_deferred=False,
        event_cursor=event.sequence,
        events=(event,),
    )


def claim_lease(storage_root: Path, lease: OperationOwnerLease) -> None:
    """Acquire the exact durable owner used by one journal writer."""
    result = asyncio.run(
        OperationLeaseFilesystemRepository(storage_root=storage_root).acquire(lease, observed_at=lease.acquired_at)
    )
    assert result.disposition is OperationLeaseDisposition.ACQUIRED


def _create_history(storage_root: Path) -> tuple[OperationJournalRepository, tuple[OperationPersistedSnapshot, ...]]:
    """Write three real revision transitions with a retained event per revision."""
    repository = OperationJournalRepository(storage_root=storage_root)
    snapshots = tuple(journal_snapshot(revision=revision, sequence=revision + 1) for revision in range(3))
    claim_lease(storage_root, journal_lease())
    asyncio.run(repository.create(snapshots[0], lease=journal_lease()))
    for expected_revision, snapshot in zip((0, 1), snapshots[1:], strict=True):
        asyncio.run(repository.commit(snapshot, expected_revision=expected_revision, lease=journal_lease()))
    return repository, snapshots


def _stored_record_text(path: Path) -> str:
    """Return the record as its readers fold it: its file with every appended advance applied."""
    log = advance_log_path(path)
    return fold_advances(path.read_text(encoding="utf-8"), log.read_bytes() if log.exists() else b"").payload


def _store_whole(path: Path) -> None:
    """Store an advanced record as the one file a settled record is, so a test can alter any part of it."""
    whole = _stored_record_text(path)
    path.write_text(whole, encoding="utf-8")
    advance_log_path(path).unlink(missing_ok=True)


def terminal_event() -> OperationTerminalEvent:
    """Build a valid early terminal event used only to corrupt stored history."""
    identity = OperationIdentity(operation_id="a" * 64, definition_id="test.operation", subject_ref="subject")
    receipt = OperationTerminalReceipt(
        identity=identity,
        revision=0,
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=OperationEffect.NONE,
        settled_at=STARTED,
        result_ref="result:complete",
    )
    return OperationTerminalEvent(
        identity=identity,
        revision=0,
        sequence=1,
        timestamp=STARTED,
        code="operation.terminal",
        receipt=receipt,
    )


def _consumed_interaction() -> OperationConsumedInteraction:
    """Build a complete current-schema continuation through its production binder."""
    identity = OperationIdentity(operation_id="a" * 64, definition_id="test.operation", subject_ref="subject")
    pending = OperationPendingInteraction.bind(
        request=OperationInteractionRequest(
            interaction_id="e" * 64,
            identity=identity,
            revision=3,
            kind=OperationInteractionKind.REVIEW,
            presentation_code="operation.review.ready",
            response_schema_ref="schema:operation-review",
            continuation_digest="1" * 64,
        ),
        response_token="2" * 64,
        reviewed_proposal_digest="3" * 64,
        baseline_digest="4" * 64,
        proposed_effect_digest="5" * 64,
    )
    return pending.consume(
        OperationApplyResponse(
            interaction_id=pending.request.interaction_id,
            operation_id=identity.operation_id,
            revision=pending.request.revision,
            response_token="2" * 64,
            continuation_digest=pending.request.continuation_digest,
            reviewed_proposal_digest=pending.reviewed_proposal_digest,
            actor_ref="operator:persistence-test",
            responded_at=STARTED + timedelta(minutes=3),
            baseline_digest="4" * 64,
            proposed_effect_digest="5" * 64,
        )
    )


def _commit_in_process(
    storage_root: str,
    snapshot_payload: str,
    lease_payload: str,
    attempting: Event,
    results: Queue[str],
) -> None:
    """Advance one real journal transition after announcing the lock attempt."""
    attempting.set()
    snapshot = OperationPersistedSnapshot.model_validate_json(snapshot_payload)
    lease = OperationOwnerLease.model_validate_json(lease_payload)
    try:
        asyncio.run(
            OperationJournalRepository(storage_root=Path(storage_root)).commit(
                snapshot,
                expected_revision=snapshot.revision - 1,
                lease=lease,
            )
        )
    except RepositoryError as exc:
        results.put(f"error:{exc}")
        return
    results.put("committed")


def _observe_in_process(
    storage_root: str,
    operation_id: str,
    after_cursor: int,
    limit: int,
    lock_entered: Event,
    results: Queue[str],
) -> None:
    """Read one real observation and signal entry to its actual lock context.

    The observation read takes the journal lock on a worker thread so its
    caller's event loop never waits, so the probe traces new threads as well
    as this one; it fires only on entry to a real acquisition.
    """
    acquisitions = {"exclusive_file_lock"}

    def trace(frame: FrameType, event: str, argument: object) -> TraceFunction:
        del argument
        code = getattr(frame, "f_code", None)
        if event == "call" and getattr(code, "co_name", None) in acquisitions:
            lock_entered.set()
        return trace

    previous_trace = sys.gettrace()
    previous_thread_trace = threading.gettrace()
    sys.settrace(trace)
    threading.settrace(trace)
    try:
        materialization = asyncio.run(
            OperationJournalRepository(storage_root=Path(storage_root)).read_observation(
                operation_id,
                after_cursor,
                limit=limit,
            )
        )
    finally:
        sys.settrace(previous_trace)
        threading.settrace(previous_thread_trace)
    results.put(materialization.model_dump_json())


def test_operation_journal_commits_cas_transitions_and_refuses_mutations(tmp_path: Path) -> None:
    """The on-disk record advances once and all rejected writes leave it intact."""
    repository = OperationJournalRepository(storage_root=tmp_path)
    initial = journal_snapshot(revision=0, sequence=1)
    claim_lease(tmp_path, journal_lease())
    asyncio.run(repository.create(initial, lease=journal_lease()))
    path = tmp_path / "operation-journals" / f"{initial.operation_id}.json"
    original_bytes = path.read_bytes()

    with pytest.raises(RepositoryError, match="successor revision"):
        asyncio.run(repository.commit(initial, expected_revision=0, lease=journal_lease()))
    assert path.read_bytes() == original_bytes

    with pytest.raises(RepositoryError, match="stale"):
        asyncio.run(
            repository.commit(journal_snapshot(revision=1, sequence=2), expected_revision=1, lease=journal_lease())
        )
    assert path.read_bytes() == original_bytes

    with pytest.raises(RepositoryError, match="lease"):
        asyncio.run(
            repository.commit(
                journal_snapshot(revision=1, sequence=2), expected_revision=0, lease=journal_lease("e" * 64)
            )
        )
    assert path.read_bytes() == original_bytes

    future_lease = journal_lease().model_copy(
        update={
            "acquired_at": STARTED + timedelta(minutes=2),
            "expires_at": STARTED + timedelta(minutes=4),
        }
    )
    lease_repository = OperationLeaseFilesystemRepository(storage_root=tmp_path)
    released = asyncio.run(lease_repository.release(journal_lease(), observed_at=STARTED + timedelta(seconds=1)))
    assert released.disposition is OperationLeaseDisposition.RELEASED
    claim_lease(tmp_path, future_lease)
    with pytest.raises(RepositoryError, match="not yet active"):
        asyncio.run(
            repository.commit(journal_snapshot(revision=1, sequence=2), expected_revision=0, lease=future_lease)
        )
    assert path.read_bytes() == original_bytes

    released = asyncio.run(lease_repository.release(future_lease, observed_at=STARTED + timedelta(minutes=2)))
    assert released.disposition is OperationLeaseDisposition.RELEASED
    claim_lease(tmp_path, journal_lease())

    with pytest.raises(RepositoryError, match="cursor"):
        asyncio.run(
            repository.commit(journal_snapshot(revision=1, sequence=3), expected_revision=0, lease=journal_lease())
        )
    assert path.read_bytes() == original_bytes

    changed_contract = journal_snapshot(revision=1, sequence=2).model_copy(
        update={"definition_contract_digest": "f" * 64}
    )
    with pytest.raises(RepositoryError, match="definition contract digest"):
        asyncio.run(repository.commit(changed_contract, expected_revision=0, lease=journal_lease()))
    assert path.read_bytes() == original_bytes

    successor = journal_snapshot(revision=1, sequence=2)
    asyncio.run(repository.commit(successor, expected_revision=0, lease=journal_lease()))
    reloaded = OperationJournalRepository(storage_root=tmp_path)
    assert asyncio.run(reloaded.load(initial.operation_id)) == successor
    raw = _stored_record_text(path)
    assert '"history"' in raw
    assert '"sequence": 1' in raw
    assert '"sequence": 2' in raw
    assert "operand" not in raw


def test_operation_journal_create_requires_coherent_initial_history_and_commit_refuses_creation(
    tmp_path: Path,
) -> None:
    """Only create accepts an initial snapshot and validates its complete history."""
    repository = OperationJournalRepository(storage_root=tmp_path)
    identity = OperationIdentity(operation_id="a" * 64, definition_id="test.operation", subject_ref="subject")
    empty = OperationPersistedSnapshot(
        identity=identity,
        definition_contract_digest="c" * 64,
        request_storage=OperationRequestStoragePolicy.SECURE_REFERENCE,
        request_reference="d" * 64,
        revision=0,
        lifecycle=OperationLifecycle.RUNNING,
        started_at=STARTED,
        updated_at=STARTED,
        execution_deadline=None,
        cleanup_deadline=None,
        cancellation_requested_at=None,
        cancellation_acknowledged_at=None,
        cancellation_deferred=False,
    )
    claim_lease(tmp_path, journal_lease())
    asyncio.run(repository.create(empty, lease=journal_lease()))
    assert (
        asyncio.run(repository.read_after(identity.operation_id, 0, limit=1)).status is OperationReplayStatus.CAUGHT_UP
    )

    malformed_root = tmp_path / "malformed"
    malformed = OperationJournalRepository(storage_root=malformed_root)
    claim_lease(malformed_root, journal_lease())
    with pytest.raises(RepositoryError, match="begin at sequence one"):
        asyncio.run(malformed.create(journal_snapshot(revision=0, sequence=2), lease=journal_lease()))
    commit_only_root = tmp_path / "commit-only"
    commit_only = OperationJournalRepository(storage_root=commit_only_root)
    claim_lease(commit_only_root, journal_lease())
    with pytest.raises(RepositoryError, match="existing snapshot created via create"):
        asyncio.run(
            commit_only.commit(journal_snapshot(revision=0, sequence=1), expected_revision=0, lease=journal_lease())
        )
    assert not (commit_only_root / "operation-journals" / f"{identity.operation_id}.json").exists()


def test_operation_journal_creates_and_resolves_idempotency_only_from_a_complete_snapshot(tmp_path: Path) -> None:
    """A real retry claim is visible only as part of its durable initial journal."""
    repository = OperationJournalRepository(storage_root=tmp_path)
    initial = journal_snapshot(revision=0, sequence=1)
    claim = OperationIdempotencyClaim.bind(
        identity=initial.identity,
        idempotency_key="retry-once",
        request_reference=initial.request_reference,
    )
    idempotent_initial = initial.model_copy(update={"idempotency_claim": claim})
    claim_lease(tmp_path, journal_lease())

    assert asyncio.run(repository.create(idempotent_initial, lease=journal_lease())) == initial.operation_id
    assert (
        asyncio.run(OperationJournalRepository(storage_root=tmp_path).resolve_idempotency(claim))
        == initial.operation_id
    )
    assert scan_directory(tmp_path / "operation-journals", pattern="claim-*.json") == ()

    conflicting_request = OperationIdempotencyClaim.bind(
        identity=initial.identity,
        idempotency_key="retry-once",
        request_reference="e" * 64,
    )
    with pytest.raises(RepositoryError, match="bound to a different request"):
        asyncio.run(repository.resolve_idempotency(conflicting_request))


def test_operation_journal_replays_full_history_by_exclusive_bounded_cursor(tmp_path: Path) -> None:
    """Retained history supports unknown, page, and caught-up replay without expiry claims."""
    repository, snapshots = _create_history(tmp_path)
    operation_id = snapshots[-1].operation_id

    unknown = asyncio.run(repository.read_after("e" * 64, 0, limit=2))
    assert unknown.status is OperationReplayStatus.UNKNOWN_OPERATION
    assert unknown.events == ()
    assert unknown.next_cursor == 0

    first_page = asyncio.run(repository.read_after(operation_id, 0, limit=2))
    assert first_page.status is OperationReplayStatus.PAGE
    assert tuple(event.sequence for event in first_page.events) == (1, 2)
    assert first_page.next_cursor == 2
    assert asyncio.run(repository.read_after(operation_id, 0, limit=2)) == first_page

    second_page = asyncio.run(repository.read_after(operation_id, first_page.next_cursor, limit=1))
    assert second_page.status is OperationReplayStatus.PAGE
    assert tuple(event.sequence for event in second_page.events) == (3,)
    assert second_page.next_cursor == 3

    caught_up = asyncio.run(repository.read_after(operation_id, second_page.next_cursor, limit=2))
    assert caught_up.status is OperationReplayStatus.CAUGHT_UP
    assert caught_up.events == ()
    assert caught_up.next_cursor == second_page.next_cursor


@pytest.mark.parametrize("read_mode", ["load", "observation", "replay"])
def test_journal_purge_analysis_releases_the_lock_and_keeps_its_captured_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_mode: str
) -> None:
    """A current record's JSON purge inspection cannot exclude an unrelated writer."""
    repository, snapshots = _create_history(tmp_path)
    initial = snapshots[-1]
    successor = journal_snapshot(revision=3, sequence=4)
    entered, release = threading.Event(), threading.Event()
    original_purge = journal_module.purge_legacy_financial_edit_journal

    def paused_purge(raw: str, *, operation_id: str) -> str | None:
        if not entered.is_set():
            entered.set()
            assert release.wait(10), "reader was not released"
        return original_purge(raw, operation_id=operation_id)

    monkeypatch.setattr(journal_module, "purge_legacy_financial_edit_journal", paused_purge)

    async def read() -> OperationPersistedSnapshot:
        if read_mode == "load":
            return await repository.load(initial.operation_id)
        if read_mode == "observation":
            observed = await repository.read_observation(initial.operation_id, 0, limit=10)
            assert observed.anchor_cursor == initial.event_cursor
            return observed.snapshot
        replay = await repository.read_after(initial.operation_id, 0, limit=10)
        assert tuple(event.sequence for event in replay.events) == (1, 2, 3)
        return initial

    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(lambda: asyncio.run(read()))
        try:
            assert entered.wait(10), "reader never reached purge analysis"
            with exclusive_file_lock(repository._repository.lock_target, timeout=0):
                pass
            asyncio.run(repository.commit(successor, expected_revision=initial.revision, lease=journal_lease()))
        finally:
            release.set()
        assert reading.result(timeout=10) == initial
    assert asyncio.run(repository.load(initial.operation_id)) == successor


@pytest.mark.parametrize("read_mode", ["load", "observation", "replay"])
def test_journal_decode_releases_the_lock_and_keeps_its_captured_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_mode: str
) -> None:
    repository, snapshots = _create_history(tmp_path)
    initial = snapshots[-1]
    successor = journal_snapshot(revision=3, sequence=4)
    expected = (
        asyncio.run(repository.read_after(initial.operation_id, 0, limit=10)) if read_mode == "replay" else initial
    )
    storage = repository._repository
    entered, release = threading.Event(), threading.Event()
    original_decode = storage._decode_payload

    def paused_decode(operation_id: str, raw: str) -> OperationJournalRecord:
        if not entered.is_set():
            entered.set()
            assert release.wait(10), "reader was not released"
        return original_decode(operation_id, raw)

    monkeypatch.setattr(storage, "_decode_payload", paused_decode)

    async def read() -> OperationPersistedSnapshot | OperationReplayPage:
        if read_mode == "load":
            return await repository.load(initial.operation_id)
        if read_mode == "replay":
            return await repository.read_after(initial.operation_id, 0, limit=10)
        observed = await repository.read_observation(initial.operation_id, 0, limit=10)
        assert observed.anchor_cursor == initial.event_cursor
        assert tuple(event.sequence for event in observed.replay.events) == (1, 2, 3)
        return observed.snapshot

    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(lambda: asyncio.run(read()))
        try:
            assert entered.wait(10), "reader never reached validation"
            # A slow decoder must not exclude another journal writer. The
            # nonblocking probe makes this a lock-ownership proof, not a timing race.
            with exclusive_file_lock(storage.lock_target, timeout=0):
                pass
            asyncio.run(repository.commit(successor, expected_revision=initial.revision, lease=journal_lease()))
        finally:
            release.set()
        assert reading.result(timeout=10) == expected
    assert asyncio.run(repository.load(initial.operation_id)) == successor


@pytest.mark.parametrize("read_mode", ["observation", "replay"])
def test_captured_invalid_json_is_not_hidden_by_deletion_during_purge_analysis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_mode: str
) -> None:
    """Purge analysis reports the captured corruption even if its file disappears."""
    repository, snapshots = _create_history(tmp_path)
    operation_id = snapshots[-1].operation_id
    storage = repository._repository
    path = storage.path_for(operation_id)
    _store_whole(path)
    path.write_text("{", encoding="utf-8")
    entered, release = threading.Event(), threading.Event()
    original_purge = journal_module.purge_legacy_financial_edit_journal

    def paused_purge(raw: str, *, operation_id: str) -> str | None:
        entered.set()
        assert release.wait(10), "reader was not released"
        return original_purge(raw, operation_id=operation_id)

    monkeypatch.setattr(journal_module, "purge_legacy_financial_edit_journal", paused_purge)

    async def read() -> None:
        if read_mode == "replay":
            await repository.read_after(operation_id, 0, limit=10)
        else:
            await repository.read_observation(operation_id, 0, limit=10)

    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(lambda: asyncio.run(read()))
        try:
            assert entered.wait(10), "reader never reached purge analysis"
            with exclusive_file_lock(storage.lock_target, timeout=0):
                path.unlink()
        finally:
            release.set()
        with pytest.raises(RepositoryError, match="invalid operation journal"):
            reading.result(timeout=10)


@pytest.mark.parametrize("read_mode", ["observation", "replay"])
def test_captured_journal_corruption_is_not_hidden_by_a_later_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_mode: str
) -> None:
    repository, snapshots = _create_history(tmp_path)
    operation_id = snapshots[-1].operation_id
    storage = repository._repository
    path = storage.path_for(operation_id)
    _store_whole(path)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["snapshot"]["revision"] = -1
    path.write_text(json.dumps(document), encoding="utf-8")
    entered, release = threading.Event(), threading.Event()
    original_decode = storage._decode_payload

    def paused_decode(selected_id: str, raw: str) -> OperationJournalRecord:
        entered.set()
        assert release.wait(10), "reader was not released"
        return original_decode(selected_id, raw)

    monkeypatch.setattr(storage, "_decode_payload", paused_decode)

    async def read() -> None:
        if read_mode == "replay":
            await repository.read_after(operation_id, 0, limit=10)
        else:
            await repository.read_observation(operation_id, 0, limit=10)

    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(lambda: asyncio.run(read()))
        try:
            assert entered.wait(10), "reader never reached validation"
            with exclusive_file_lock(storage.lock_target, timeout=0):
                path.unlink()
        finally:
            release.set()
        with pytest.raises(RepositoryError, match="invalid operation journal"):
            reading.result(timeout=10)


def test_operation_observation_is_one_locked_record_under_a_real_interleaved_transition(tmp_path: Path) -> None:
    """Snapshot, page, and progress input are all one complete journal generation."""
    _repository, snapshots = _create_history(tmp_path)
    initial = snapshots[-1]
    successor = journal_snapshot(revision=3, sequence=4)
    storage = OperationLeaseStorage(storage_root=tmp_path)
    assert storage.lock_target == tmp_path / "operation-journals" / ".repository"

    context = multiprocessing.get_context("spawn")
    commit_attempting = context.Event()
    observe_lock_entered = context.Event()
    commit_results: Queue[str] = Queue(ctx=context.get_context())
    observe_results: Queue[str] = Queue(ctx=context.get_context())
    committer = context.Process(
        target=_commit_in_process,
        args=(
            str(tmp_path),
            successor.model_dump_json(),
            journal_lease().model_dump_json(),
            commit_attempting,
            commit_results,
        ),
    )
    observer = context.Process(
        target=_observe_in_process,
        args=(str(tmp_path), initial.operation_id, 1, 3, observe_lock_entered, observe_results),
    )
    try:
        with exclusive_file_lock(storage.lock_target):
            committer.start()
            assert commit_attempting.wait(timeout=15)
            observer.start()
            assert observe_lock_entered.wait(timeout=15)
            with pytest.raises(Empty):
                commit_results.get(timeout=0.3)
            with pytest.raises(Empty):
                observe_results.get(timeout=0.3)

        assert receive_process_result(commit_results, owners=(committer, observer)) == "committed"
        materialization = OperationObservationMaterialization.model_validate_json(
            receive_process_result(observe_results, owners=(committer, observer))
        )
        for process in (committer, observer):
            process.join(timeout=None)
            assert process.exitcode == 0
    finally:
        for child_owner in (committer, observer):
            if child_owner.is_alive():
                child_owner.kill()
            if child_owner.pid is not None:
                child_owner.join(timeout=30)

    observation_shape = (
        materialization.snapshot.revision,
        materialization.anchor_cursor,
        tuple(event.sequence for event in materialization.replay.events),
        tuple(event.sequence for event in materialization.progress_fold.events),
    )
    assert observation_shape in {
        (initial.revision, initial.event_cursor, (2, 3), (1, 2, 3)),
        (successor.revision, successor.event_cursor, (2, 3, 4), (1, 2, 3, 4)),
    }
    assert materialization.anchor_cursor == materialization.snapshot.event_cursor
    assert materialization.replay.status is OperationReplayStatus.PAGE
    assert materialization.replay.requested_cursor == 1
    assert materialization.replay.next_cursor == materialization.anchor_cursor


def test_operation_observation_has_exact_unknown_and_cursor_ahead_dispositions(tmp_path: Path) -> None:
    """The success-only materialization refuses both states before public projection."""
    repository, snapshots = _create_history(tmp_path)
    operation_id = snapshots[-1].operation_id

    with pytest.raises(OperationObservationUnknownOperationError) as unknown:
        asyncio.run(repository.read_observation("e" * 64, 0, limit=2))
    assert unknown.value.operation_id == "e" * 64

    with pytest.raises(OperationObservationCursorAheadError) as ahead:
        asyncio.run(repository.read_observation(operation_id, snapshots[-1].event_cursor + 1, limit=2))
    assert ahead.value.requested_cursor == snapshots[-1].event_cursor + 1
    assert ahead.value.anchor_cursor == snapshots[-1].event_cursor


def test_operation_observation_refuses_absent_or_linked_roots_without_creating_storage(tmp_path: Path) -> None:
    """Unknown and redirected roots cannot create a journal directory or lock sidecar."""
    repository = OperationJournalRepository(storage_root=tmp_path)
    journal_root = tmp_path / "operation-journals"

    with pytest.raises(OperationObservationUnknownOperationError):
        asyncio.run(repository.read_observation("e" * 64, 0, limit=1))
    assert not journal_root.exists()

    redirected_root = tmp_path / "redirected-operation-journals"
    redirected_root.mkdir()
    journal_root.symlink_to(redirected_root, target_is_directory=True)
    with pytest.raises(RepositoryError, match="symlink or junction"):
        asyncio.run(repository.read_observation("e" * 64, 0, limit=1))
    assert not (redirected_root / ".repository.lock").exists()


def test_operation_observation_carries_the_complete_progress_fold_separately_from_its_bounded_page(
    tmp_path: Path,
) -> None:
    """A bounded replay never truncates the progress fold needed through the anchor."""
    repository = OperationJournalRepository(storage_root=tmp_path)
    initial = journal_snapshot(revision=0, sequence=1)
    successor = _progress_snapshot()
    claim_lease(tmp_path, journal_lease())
    asyncio.run(repository.create(initial, lease=journal_lease()))
    asyncio.run(repository.commit(successor, expected_revision=0, lease=journal_lease()))

    materialization = asyncio.run(repository.read_observation(initial.operation_id, 0, limit=1))

    assert materialization.snapshot == successor
    assert materialization.anchor_cursor == successor.event_cursor
    assert materialization.replay.events == (initial.events[0],)
    assert materialization.progress_fold.checkpoint is None
    assert materialization.progress_fold.events == (initial.events[0], successor.events[0])
    assert isinstance(materialization.progress_fold.events[-1], OperationProgressEvent)


@pytest.mark.parametrize(
    "field",
    ("intent", "response_digest", "consumed_at", "checkpoint", "continuation_proof_digest"),
)
def test_operation_journal_refuses_rewriting_full_consumed_interaction_evidence(tmp_path: Path, field: str) -> None:
    """A real CAS keeps every consumed response fact immutable, not only its ID."""
    repository, snapshots = _create_history(tmp_path)
    accepted_consumption = _consumed_interaction()
    accepted = journal_snapshot(revision=3, sequence=4).model_copy(
        update={"consumed_interactions": (accepted_consumption,)}
    )
    asyncio.run(repository.commit(accepted, expected_revision=snapshots[-1].revision, lease=journal_lease()))

    changed_values = {
        "intent": "reject",
        "response_digest": "9" * 64,
        "consumed_at": STARTED + timedelta(minutes=4),
        "checkpoint": accepted_consumption.checkpoint.model_copy(update={"reviewed_proposal_digest": "8" * 64}),
        "continuation_proof_digest": "7" * 64,
    }
    changed_value = changed_values[field]
    planted = accepted_consumption.model_copy(update={field: changed_value})
    tampered = journal_snapshot(revision=4, sequence=5).model_copy(update={"consumed_interactions": (planted,)})
    path = tmp_path / "operation-journals" / f"{accepted.operation_id}.json"
    stable_bytes = path.read_bytes()

    with pytest.raises(RepositoryError, match="cannot rewrite consumed interaction history"):
        asyncio.run(repository.commit(tampered, expected_revision=accepted.revision, lease=journal_lease()))
    assert path.read_bytes() == stable_bytes


def test_operation_journal_refuses_intent_only_tamper_during_strict_hydration(tmp_path: Path) -> None:
    """A changed durable intent cannot reach dispatch with its original continuation proof."""
    repository, snapshots = _create_history(tmp_path)
    consumed = _consumed_interaction()
    accepted = journal_snapshot(revision=3, sequence=4).model_copy(update={"consumed_interactions": (consumed,)})
    asyncio.run(repository.commit(accepted, expected_revision=snapshots[-1].revision, lease=journal_lease()))
    path = tmp_path / "operation-journals" / f"{accepted.operation_id}.json"
    _store_whole(path)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["snapshot"]["consumed_interactions"][0]["intent"] = "reject"
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(RepositoryError, match="invalid operation journal"):
        asyncio.run(repository.load(accepted.operation_id))


@pytest.mark.parametrize(
    "schema_version", tuple(range(1, OperationPersistedSnapshot.model_fields["schema_version"].default))
)
def test_operation_journal_refuses_every_superseded_snapshot_schema_without_byte_mutation(
    tmp_path: Path, schema_version: int
) -> None:
    """The filesystem reader rejects every superseded journal schema without rewriting bytes."""
    repository, snapshots = _create_history(tmp_path)
    path = tmp_path / "operation-journals" / f"{snapshots[-1].operation_id}.json"
    _store_whole(path)
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["snapshot"]["schema_version"] == 9
    document["snapshot"]["schema_version"] = schema_version
    path.write_text(json.dumps(document), encoding="utf-8")
    original_bytes = path.read_bytes()

    with pytest.raises(RepositoryError, match="invalid operation journal"):
        asyncio.run(repository.load(snapshots[-1].operation_id))
    with pytest.raises(RepositoryError, match="invalid operation journal"):
        asyncio.run(repository.read_after(snapshots[-1].operation_id, 0, limit=1))
    assert path.read_bytes() == original_bytes


@pytest.mark.parametrize(
    "corruption",
    ("identity", "sequence", "timestamp", "revision", "terminal", "snapshot_tail"),
)
def test_operation_journal_refuses_raw_history_corruption(tmp_path: Path, corruption: str) -> None:
    """A load rejects every cross-revision history invariant broken on disk."""
    repository, snapshots = _create_history(tmp_path)
    path = tmp_path / "operation-journals" / f"{snapshots[-1].operation_id}.json"
    _store_whole(path)
    document = json.loads(path.read_text(encoding="utf-8"))
    history = document["history"]
    assert isinstance(history, list)

    match corruption:
        case "identity":
            history[-1]["identity"]["subject_ref"] = "other-subject"
        case "sequence":
            history[0]["sequence"] = 2
        case "timestamp":
            history[0]["timestamp"] = "2026-08-13T20:03:00Z"
        case "revision":
            history[1]["revision"] = 3
        case "terminal":
            history[0] = terminal_event().model_dump(mode="json")
        case "snapshot_tail":
            history[-1]["code"] = "phase.altered"
        case _:
            raise AssertionError(f"unexpected corruption case: {corruption}")
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(RepositoryError, match="invalid operation journal"):
        asyncio.run(repository.load(snapshots[-1].operation_id))


class _JournalOnTheLoop(OperationJournalRepository):
    """The defect the gate below must catch: substrate I/O on the awaiting thread."""

    @override
    async def load(self, operation_id: str) -> OperationPersistedSnapshot:
        return self._repository.load(operation_id).snapshot


async def _exercise_operation_ports(journal: OperationJournalRepository, storage_root: Path) -> list[str]:
    """Drive every journal and lease port call once and return the loop thread's file access."""
    leases = OperationLeaseFilesystemRepository(storage_root=storage_root)
    lease = journal_lease()
    scope_ref = lease.scope_ref
    first = journal_snapshot(revision=0, sequence=1)
    second = journal_snapshot(revision=1, sequence=2)
    loop_thread = threading.get_ident()
    with recording_file_io(loop_thread) as loop_io:
        assert (await leases.acquire(lease, observed_at=STARTED)).disposition is OperationLeaseDisposition.ACQUIRED
        await leases.inspect(scope_ref, lease.operation_id, observed_at=STARTED)
        await journal.create(first, lease=lease)
        await journal.commit(second, expected_revision=0, lease=lease)
        assert (await journal.load(first.operation_id)) == second
        await journal.read_after(first.operation_id, 0, limit=10)
        await journal.read_observation(first.operation_id, 0, limit=10)
        renewed = lease.model_copy(update={"expires_at": lease.expires_at + timedelta(minutes=1)})
        await leases.compare_and_swap(lease, renewed, observed_at=STARTED)
        await leases.release(renewed, observed_at=STARTED)
    return list(loop_io)


def test_operation_ports_do_no_file_io_on_the_awaiting_event_loop(tmp_path: Path) -> None:
    """A frontend loop awaiting the journal and lease ports never touches a file itself."""
    storage_root = tmp_path / "state"
    loop_io = asyncio.run(
        _exercise_operation_ports(OperationJournalRepository(storage_root=storage_root), storage_root)
    )

    assert loop_io == []
    # The work did happen -- on worker threads.
    assert (storage_root / "operation-journals" / f"{'a' * 64}.json").is_file()


def test_the_event_loop_file_io_gate_detects_a_port_that_reads_on_the_loop(tmp_path: Path) -> None:
    """Detector teeth: the same drive over an inline load is caught by name."""
    storage_root = tmp_path / "state"
    loop_io = asyncio.run(_exercise_operation_ports(_JournalOnTheLoop(storage_root=storage_root), storage_root))

    assert any(access.startswith("open:") and access.endswith(f"{'a' * 64}.json") for access in loop_io), loop_io


class _RootPreparationRecorder:
    """An audit hook recording directory creation and mode changes while its test runs.

    An audit hook cannot be removed: Python keeps calling it until the
    interpreter has gone, including while module globals are being cleared at
    shutdown. So it reads only its own attributes, and once its test has ended
    it returns before reading anything else.
    """

    def __init__(self) -> None:
        self.active = True
        self.calls: list[tuple[str, str]] = []

    def __call__(self, event: str, arguments: object) -> None:
        if not self.active or event not in {"os.mkdir", "os.chmod"}:
            return
        if not isinstance(arguments, tuple) or not arguments:
            return
        target = arguments[0]
        if isinstance(target, (str, os.PathLike)):
            self.calls.append((event, os.path.normcase(os.fspath(target))))


@pytest.fixture(name="root_preparation")
def _root_preparation() -> Iterator[_RootPreparationRecorder]:
    """A recorder installed for one test and made inert when it ends."""
    recorder = _RootPreparationRecorder()
    sys.addaudithook(recorder)
    try:
        yield recorder
    finally:
        recorder.active = False


def test_journal_and_lease_transitions_prepare_the_shared_root_once_per_repository(
    tmp_path: Path, root_preparation: _RootPreparationRecorder
) -> None:
    """Many transitions create and restrict the operation-journal root once, not once per call."""
    storage_root = tmp_path / "state"
    journal_root = os.path.normcase(os.fspath(storage_root / "operation-journals"))
    journal = OperationJournalRepository(storage_root=storage_root)
    leases = OperationLeaseFilesystemRepository(storage_root=storage_root)
    lease = journal_lease()
    snapshots = tuple(journal_snapshot(revision=revision, sequence=revision + 1) for revision in range(8))

    async def transitions() -> None:
        await leases.inspect(lease.scope_ref, lease.operation_id, observed_at=STARTED)
        await leases.acquire(lease, observed_at=STARTED)
        await journal.create(snapshots[0], lease=lease)
        for expected_revision, snapshot in enumerate(snapshots[1:]):
            await journal.commit(snapshot, expected_revision=expected_revision, lease=lease)
        renewed = lease.model_copy(update={"expires_at": lease.expires_at + timedelta(minutes=1)})
        await leases.compare_and_swap(lease, renewed, observed_at=STARTED)
        await leases.release(renewed, observed_at=STARTED)

    asyncio.run(transitions())
    root_preparation.active = False
    recorded = root_preparation.calls

    storage_root_key = os.path.normcase(os.fspath(storage_root))
    # One preparation each for the lease port and the journal port.
    assert recorded.count(("os.chmod", journal_root)) == 2
    assert recorded.count(("os.mkdir", storage_root_key)) == 2
    assert asyncio.run(journal.load(snapshots[0].operation_id)) == snapshots[-1]
