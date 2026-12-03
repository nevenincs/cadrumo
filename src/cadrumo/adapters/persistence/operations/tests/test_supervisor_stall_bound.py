"""A hung executor stops holding its subject: it settles interrupted, effect unknown, and the subject is free.

The real journal, lease and operand repositories carry every case; the executor
stalls on an event no one sets, as a thread blocked in a write would.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import BaseModel

from cadrumo.adapters.persistence.storage.namespace_registry import STORAGE_NAMESPACE_REGISTRY
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_ephemeral_secure_sql
from cadrumo.application.operations.errors import OperationSubjectBusyError
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.owner import OperationExecutorContext
from cadrumo.application.operations.persistence.journal import OperationPersistedSnapshot
from cadrumo.core.operations import OperationEffect, OperationLifecycle, OperationTerminalCondition

from .supervision_support import run_to_settlement
from .supervisor_test_support import (
    SHARED_SUBJECT,
    ImmediateResultExecutor,
    operation_repositories,
    operation_supervisor,
    supervisor_registry,
    supervisor_request,
)

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]


class _StallingExecutor:
    """Reports an ambiguous effect, then never returns."""

    def __init__(self, *, entered: asyncio.Event) -> None:
        self.entered = entered
        self.never_released = asyncio.Event()

    async def execute(self, request: OperationRequest[BaseModel], context: OperationExecutorContext) -> str | None:
        del request
        await context.events.effect(OperationEffect.UNKNOWN)
        self.entered.set()
        await self.never_released.wait()
        return "result:too-late"


def test_a_stalled_executor_settles_interrupted_with_unknown_effect_and_frees_its_subject(tmp_path: Path) -> None:
    with isolated_ephemeral_secure_sql(tmp_path=tmp_path):
        journal, leases, operands = operation_repositories(
            storage_root=tmp_path / "durable-state",
            profile_objects=SecureObjectRepository(namespace_registry=STORAGE_NAMESPACE_REGISTRY),
        )
        entered = asyncio.Event()
        stalling = _StallingExecutor(entered=entered)
        stalled_registry = supervisor_registry(
            executor_type=_StallingExecutor, build=lambda: stalling, stall_bound=timedelta(milliseconds=150)
        )
        supervisor = operation_supervisor(
            registry=stalled_registry,
            journal=journal,
            leases=leases,
            operands=operands,
            owner_id="1" * 64,
            token="2" * 64,
        )

        async def scenario() -> tuple[OperationPersistedSnapshot, OperationPersistedSnapshot]:
            first = await supervisor.submit(supervisor_request(subject_ref=SHARED_SUBJECT), operation_id="3" * 64)
            settled = await run_to_settlement(supervisor, first)
            # The abandoned executor finishing later changes nothing that was settled.
            stalling.never_released.set()
            await asyncio.sleep(0.05)
            return settled, await journal.load(first)

        settled, after_late_finish = asyncio.run(scenario())

        assert settled.lifecycle is OperationLifecycle.TERMINAL
        assert settled.terminal_condition is OperationTerminalCondition.INTERRUPTED
        assert settled.terminal_receipt is not None
        assert settled.terminal_receipt.effect is OperationEffect.UNKNOWN
        assert settled.terminal_receipt.result_ref is None
        assert after_late_finish.terminal_condition is OperationTerminalCondition.INTERRUPTED

        # A second submission for the same subject is admitted now, not refused as busy.
        second_registry = supervisor_registry(executor_type=ImmediateResultExecutor, build=ImmediateResultExecutor)
        successor = operation_supervisor(
            registry=second_registry,
            journal=journal,
            leases=leases,
            operands=operands,
            owner_id="4" * 64,
            token="5" * 64,
        )
        resubmitted = asyncio.run(
            successor.submit(supervisor_request(subject_ref=SHARED_SUBJECT), operation_id="6" * 64)
        )
        assert resubmitted == "6" * 64


def test_an_executor_that_finishes_inside_its_bound_settles_as_succeeded(tmp_path: Path) -> None:
    with isolated_ephemeral_secure_sql(tmp_path=tmp_path):
        journal, leases, operands = operation_repositories(
            storage_root=tmp_path / "durable-state",
            profile_objects=SecureObjectRepository(namespace_registry=STORAGE_NAMESPACE_REGISTRY),
        )
        supervisor = operation_supervisor(
            registry=supervisor_registry(
                executor_type=ImmediateResultExecutor,
                build=ImmediateResultExecutor,
                stall_bound=timedelta(seconds=30),
            ),
            journal=journal,
            leases=leases,
            operands=operands,
            owner_id="1" * 64,
            token="2" * 64,
        )

        async def scenario() -> OperationPersistedSnapshot:
            operation_id = await supervisor.submit(supervisor_request(), operation_id="3" * 64)
            return await run_to_settlement(supervisor, operation_id)

        settled = asyncio.run(scenario())
        assert settled.terminal_condition is OperationTerminalCondition.SUCCEEDED


def test_a_busy_refusal_names_when_the_holder_began_and_when_its_bound_frees_the_subject(tmp_path: Path) -> None:
    with isolated_ephemeral_secure_sql(tmp_path=tmp_path):
        journal, leases, operands = operation_repositories(
            storage_root=tmp_path / "durable-state",
            profile_objects=SecureObjectRepository(namespace_registry=STORAGE_NAMESPACE_REGISTRY),
        )
        entered = asyncio.Event()
        stalling = _StallingExecutor(entered=entered)
        bound = timedelta(minutes=4)
        registry = supervisor_registry(executor_type=_StallingExecutor, build=lambda: stalling, stall_bound=bound)
        holder = operation_supervisor(
            registry=registry, journal=journal, leases=leases, operands=operands, owner_id="1" * 64, token="2" * 64
        )
        contender = operation_supervisor(
            registry=registry, journal=journal, leases=leases, operands=operands, owner_id="4" * 64, token="5" * 64
        )

        async def scenario() -> tuple[OperationSubjectBusyError, OperationPersistedSnapshot]:
            held = await holder.submit(supervisor_request(subject_ref=SHARED_SUBJECT), operation_id="3" * 64)
            await holder.start(held)
            await entered.wait()
            with pytest.raises(OperationSubjectBusyError) as refused:
                await contender.submit(supervisor_request(subject_ref=SHARED_SUBJECT), operation_id="6" * 64)
            running = await journal.load(held)
            stalling.never_released.set()
            await holder.shutdown()
            return refused.value, running

        busy, running = asyncio.run(scenario())

        assert busy.holder_operation_id == "3" * 64
        assert busy.holder_started_at == running.started_at
        assert running.executor_entered_at is not None
        assert busy.holder_releases_by == running.executor_entered_at + bound
