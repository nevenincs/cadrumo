"""A new boot frees the subjects an earlier boot's unfinished operations held, through the real journal and leases."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository
from cadrumo.adapters.persistence.operations.lease import OperationLeaseFilesystemRepository
from cadrumo.adapters.persistence.operations.tests.supervisor_test_support import (
    IdleExecutor,
    WaitingExecutor,
    close_host_over_live_executor,
    operation_repositories,
    operation_supervisor,
    supervisor_registry,
    supervisor_request,
)
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.operations.errors import OperationSubjectBusyError
from cadrumo.application.operations.models import OperationReconciliationOutcome
from cadrumo.application.operations.persistence.events import OperationReconciliationEvent
from cadrumo.application.operations.persistence.journal import (
    OperationEventStream,
    OperationJournal,
    OperationLeaseRepository,
)
from cadrumo.application.operations.persistence.leases import (
    OperationLeaseDisposition,
    OperationOwnerLease,
    operation_conflict_scope_reference,
)
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.operations.supervisor import OperationSupervisor
from cadrumo.application.operations.terminated_owner import settle_earlier_boot_lease
from cadrumo.application.user_profile.access_contracts import ProfileAccessBinding
from cadrumo.core.logging import flush_logging
from cadrumo.core.operations import OperationEffect, OperationLifecycle, OperationTerminalCondition
from cadrumo.core.time.clock import now
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity

from .. import earlier_boot_settlement
from ..earlier_boot_settlement import settle_earlier_boot_operations
from ..profile_connections import RuntimeProfileConnections
from ..shutdown import RuntimeStop

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_DEFINITION = "operation.supervisor.test"
_RUNNING, _CREATED = "3" * 64, "4" * 64
_RUNNING_SUBJECT, _CREATED_SUBJECT = "subject:running", "subject:created"


def _owner(boot: UUID, binding: ProfileAccessBinding) -> str:
    """The operation owner the runtime names for a worker of ``boot``."""
    return ProfileWorkerIdentity(worker_id=uuid4(), runtime_boot_id=boot, binding=binding).operation_owner_id


def _binding() -> ProfileAccessBinding:
    return ProfileAccessBinding(
        profile_id=uuid4(), installation_id=uuid4(), os_owner_id="test-owner", custody_generation=1, dek_epoch=uuid4()
    )


def _supervisor(
    root: Path,
    profile_objects: SecureObjectRepository,
    registry: OperationRegistry,
    *,
    owner_id: str,
    token: str,
) -> OperationSupervisor:
    journal, leases, operands = operation_repositories(storage_root=root, profile_objects=profile_objects)
    return operation_supervisor(
        registry=registry, journal=journal, leases=leases, operands=operands, owner_id=owner_id, token=token, clock=now
    )


async def _leave_earlier_boot_work(
    root: Path, profile_objects: SecureObjectRepository, registry: OperationRegistry, owner_id: str
) -> None:
    """Boot B: one operation inside its executor and one never started, both still leased when B dies."""
    started = asyncio.Event()
    executor = WaitingExecutor(started=started, release=asyncio.Event())
    running_registry = supervisor_registry(executor_type=WaitingExecutor, build=lambda: executor)
    boot_b = _supervisor(root, profile_objects, running_registry, owner_id=owner_id, token="2" * 64)
    await boot_b.submit(supervisor_request(subject_ref=_RUNNING_SUBJECT), operation_id=_RUNNING)
    abandoned = await close_host_over_live_executor(boot_b, _RUNNING, started)
    assert abandoned.lifecycle is OperationLifecycle.RUNNING
    assert abandoned.executor_entered_at is not None
    unstarted = _supervisor(root, profile_objects, registry, owner_id=owner_id, token="2" * 64)
    await unstarted.submit(supervisor_request(subject_ref=_CREATED_SUBJECT), operation_id=_CREATED)


def test_the_next_boot_settles_an_earlier_boots_unfinished_operations_and_frees_their_subjects(
    tmp_path: Path,
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        root = tmp_path / "runtime"
        root.mkdir()
        registry = supervisor_registry(executor_type=IdleExecutor, build=IdleExecutor)
        binding = _binding()
        asyncio.run(_leave_earlier_boot_work(root, profile.repository, registry, _owner(uuid4(), binding)))
        boot_c_id = uuid4()
        boot_c = _supervisor(root, profile.repository, registry, owner_id=_owner(boot_c_id, binding), token="8" * 64)

        # The live defect: the dead boot's lease still reads active, so the new boot's submission is refused.
        with pytest.raises(OperationSubjectBusyError):
            asyncio.run(boot_c.submit(supervisor_request(subject_ref=_RUNNING_SUBJECT)))

        profiles = RuntimeProfileConnections(
            storage_root=root, storage_identity="test-storage", runtime_boot_id=boot_c_id, stop=RuntimeStop()
        )
        profiles.settle_earlier_boot_operations()

        journal = OperationJournalRepository(storage_root=root)
        interrupted = asyncio.run(journal.load(_RUNNING))
        assert interrupted.lifecycle is OperationLifecycle.TERMINAL
        assert interrupted.terminal_condition is OperationTerminalCondition.INTERRUPTED
        # The executor was entered, so whether it changed anything is not known.
        assert interrupted.effect is OperationEffect.UNKNOWN
        assert isinstance(interrupted.events[0], OperationReconciliationEvent)
        assert interrupted.events[0].outcome is OperationReconciliationOutcome.ORPHANED
        never_started = asyncio.run(journal.load(_CREATED))
        assert never_started.terminal_condition is OperationTerminalCondition.INTERRUPTED
        assert never_started.effect is OperationEffect.NONE
        leases = OperationLeaseFilesystemRepository(storage_root=root)
        for operation_id, subject in ((_RUNNING, _RUNNING_SUBJECT), (_CREATED, _CREATED_SUBJECT)):
            scope = operation_conflict_scope_reference(definition_id=_DEFINITION, subject_ref=subject)
            assert asyncio.run(leases.inspect(scope, operation_id, observed_at=now())).current is None

        resubmitted = asyncio.run(boot_c.submit(supervisor_request(subject_ref=_RUNNING_SUBJECT)))
        assert resubmitted != _RUNNING
        assert asyncio.run(journal.load(resubmitted)).lifecycle is OperationLifecycle.CREATED


def test_a_root_that_never_held_an_operation_stays_untouched(tmp_path: Path) -> None:
    root = tmp_path / "runtime"
    root.mkdir()
    profiles = RuntimeProfileConnections(
        storage_root=root, storage_identity="test-storage", runtime_boot_id=uuid4(), stop=RuntimeStop()
    )

    profiles.settle_earlier_boot_operations()

    assert list(root.iterdir()) == []


_ABANDONED_READS = 12
_SETTLED_SCOPES = 400


def _abandoned_reads(root: Path, profile_objects: SecureObjectRepository, owner_id: str) -> tuple[str, ...]:
    """A stopped boot's dozen unfinished reads, one inside its executor, beside hundreds of released scopes."""
    registry = supervisor_registry(executor_type=IdleExecutor, build=IdleExecutor)
    asyncio.run(_leave_earlier_boot_work(root, profile_objects, registry, owner_id))
    boot_b = _supervisor(root, profile_objects, registry, owner_id=owner_id, token="2" * 64)
    created = tuple(
        asyncio.run(boot_b.submit(supervisor_request(subject_ref=f"subject:read:{index}")))
        for index in range(_ABANDONED_READS - 2)
    )
    leases = OperationLeaseFilesystemRepository(storage_root=root)
    for index in range(_SETTLED_SCOPES):
        acquired_at = now()
        lease = OperationOwnerLease(
            operation_id=f"{index + 1:064x}",
            scope_ref=operation_conflict_scope_reference(
                definition_id=_DEFINITION, subject_ref=f"subject:done:{index}"
            ),
            owner_id=owner_id,
            token="2" * 64,
            acquired_at=acquired_at,
            expires_at=acquired_at + timedelta(minutes=5),
        )
        assert (
            asyncio.run(leases.acquire(lease, observed_at=acquired_at)).disposition
            is OperationLeaseDisposition.ACQUIRED
        )
        assert asyncio.run(leases.release(lease, observed_at=now())).disposition is OperationLeaseDisposition.RELEASED
    return (_RUNNING, _CREATED, *created)


def _held_leases(root: Path) -> tuple[OperationOwnerLease, ...]:
    return asyncio.run(OperationLeaseFilesystemRepository(storage_root=root).held())


def test_the_pass_opens_lease_records_for_the_held_leases_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        root = tmp_path / "runtime"
        root.mkdir()
        abandoned = _abandoned_reads(root, profile.repository, _owner(uuid4(), _binding()))
        assert len(_held_leases(root)) == _ABANDONED_READS
        opened: list[str] = []
        read_bytes = Path.read_bytes

        def counted(path: Path) -> bytes:
            opened.append(path.name)
            return read_bytes(path)

        monkeypatch.setattr(Path, "read_bytes", counted)

        released = settle_earlier_boot_operations(root)

        monkeypatch.undo()
        assert released == _ABANDONED_READS
        assert _held_leases(root) == ()
        journal = OperationJournalRepository(storage_root=root)
        for operation_id in abandoned:
            settled = asyncio.run(journal.load(operation_id))
            assert settled.terminal_condition is OperationTerminalCondition.INTERRUPTED
        # Listing, inspection and the settlement commit each open a held lease's record; released ones stay shut.
        assert len([name for name in opened if name.endswith(".lease.json")]) <= 4 * _ABANDONED_READS


def test_the_budget_ends_a_pass_inside_a_step_that_does_not_return(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        root = tmp_path / "runtime"
        root.mkdir()
        _abandoned_reads(root, profile.repository, _owner(uuid4(), _binding()))
        unblocked = threading.Event()

        async def stalled(**_: object) -> bool:
            # A journal read held up by another handle, which no lease check between steps can interrupt.
            return await asyncio.to_thread(unblocked.wait, 5.0)

        monkeypatch.setattr(earlier_boot_settlement, "EARLIER_BOOT_SETTLEMENT_SECONDS", 0.5)
        monkeypatch.setattr(earlier_boot_settlement, "settle_earlier_boot_lease", stalled)
        started = time.monotonic()
        try:
            with caplog.at_level(logging.WARNING, logger=earlier_boot_settlement.__name__):
                released = settle_earlier_boot_operations(root)
            elapsed = time.monotonic() - started
        finally:
            unblocked.set()

        assert released is None
        assert elapsed < 2.0
        (record,) = [entry for entry in caplog.records if entry.getMessage() == "earlier_boot_operations_unsettled"]
        assert record.__dict__["error_type"] == "TimeoutError"
        assert record.__dict__["lease_count"] == _ABANDONED_READS
        assert record.__dict__["examined_count"] == 1
        assert record.__dict__["item_count"] == 0
        # Nothing the cut-short pass did not settle is released; ordinary lapse reconciliation keeps it.
        assert len(_held_leases(root)) == _ABANDONED_READS


def test_a_lease_a_live_owner_renewed_after_the_listing_is_never_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        root = tmp_path / "runtime"
        root.mkdir()
        _abandoned_reads(root, profile.repository, _owner(uuid4(), _binding()))
        repository = OperationLeaseFilesystemRepository(storage_root=root)
        renewed: list[OperationOwnerLease] = []

        async def renewed_first(
            *,
            lease: OperationOwnerLease,
            journal: OperationJournal,
            events: OperationEventStream,
            leases: OperationLeaseRepository,
            observed_at: datetime,
        ) -> bool:
            if not renewed:
                successor = lease.model_copy(update={"expires_at": lease.expires_at + timedelta(minutes=10)})
                result = await repository.compare_and_swap(lease, successor, observed_at=now())
                assert result.disposition is OperationLeaseDisposition.RENEWED
                renewed.append(successor)
            return await settle_earlier_boot_lease(
                lease=lease, journal=journal, events=events, leases=leases, observed_at=observed_at
            )

        monkeypatch.setattr(earlier_boot_settlement, "settle_earlier_boot_lease", renewed_first)

        released = settle_earlier_boot_operations(root)

        assert released == _ABANDONED_READS - 1
        assert _held_leases(root) == tuple(renewed)


@pytest.mark.parametrize("damage", ["foreign", "wrong_type"])
def test_the_pass_skips_a_record_it_cannot_vouch_for_keeps_its_lease_and_counts_it(
    tmp_path: Path, damage: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A record a newer build wrote, or one damaged, is never settled from here: its subject stays held."""
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        root = tmp_path / "runtime"
        root.mkdir()
        registry = supervisor_registry(executor_type=IdleExecutor, build=IdleExecutor)
        asyncio.run(_leave_earlier_boot_work(root, profile.repository, registry, _owner(uuid4(), _binding())))
        record = root / "operation-journals" / f"{_CREATED}.json"
        document = json.loads(record.read_text(encoding="utf-8"))
        if damage == "foreign":
            # An unstarted admission has no history yet; a newer build's member then sits in its snapshot.
            document["snapshot"]["acknowledged_by"] = "later-build"
        else:
            document["snapshot"]["revision"] = "0"
        record.write_text(json.dumps(document), encoding="utf-8")
        stored = record.read_bytes()
        (unvouched,) = [lease for lease in _held_leases(root) if lease.operation_id == _CREATED]

        with caplog.at_level(logging.INFO, logger=earlier_boot_settlement.__name__):
            released = settle_earlier_boot_operations(root)
            assert flush_logging()

        assert released == 1
        (settled,) = [entry for entry in caplog.records if entry.getMessage() == "earlier_boot_operations_settled"]
        assert settled.__dict__["skipped_count"] == 1
        assert settled.__dict__["item_count"] == 1
        assert record.read_bytes() == stored
        assert _held_leases(root) == (unvouched,)
        journal = OperationJournalRepository(storage_root=root)
        assert asyncio.run(journal.load(_RUNNING)).terminal_condition is OperationTerminalCondition.INTERRUPTED
