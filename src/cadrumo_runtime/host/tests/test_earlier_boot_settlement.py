"""A new boot frees the subjects an earlier boot's unfinished operations held, through the real journal and leases."""

from __future__ import annotations

import asyncio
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
from cadrumo.application.operations.persistence.leases import operation_conflict_scope_reference
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.operations.supervisor import OperationSupervisor
from cadrumo.application.user_profile.access_contracts import ProfileAccessBinding
from cadrumo.core.operations import OperationEffect, OperationLifecycle, OperationTerminalCondition
from cadrumo.core.time.clock import now
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity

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
