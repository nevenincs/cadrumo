"""A profile's writes take turns in arrival order, and one that ends badly never holds the next."""

from __future__ import annotations

import asyncio

import pytest

from ....core.operations import OperationCancellation
from ..capabilities import (
    EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES,
    RECORDED_IDEMPOTENT_JOURNALED_UPDATE_CAPABILITIES,
    OperationCapabilities,
)
from ..models import CredentialFreeOperationRequest, OperationRequest
from ..operation_definition import OperationDefinition, build_single_phase_definition
from ..owner import OperationExecutorContext
from ..person_act_declaration import OperationPersonAct
from ..subject_reference import OperationSubjectReferenceV1
from ..write_turn import WriteTurns, WriteTurnScope, write_turn_scope

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


class _Payload(CredentialFreeOperationRequest):
    value: int


class _Executor:
    """Never run: only its definition is read."""

    async def execute(self, request: OperationRequest[_Payload], context: OperationExecutorContext) -> str:
        raise AssertionError("not run")


def _definition(capabilities: OperationCapabilities) -> OperationDefinition:
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id="test.write",
        request_type=_Payload,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=_Payload,
        executor_type=_Executor,
        build=_Executor,
        capabilities=capabilities,
    )


def test_a_read_takes_no_turn_a_local_write_one_for_its_run_and_a_stoppable_write_one_per_section() -> None:
    update = _definition(RECORDED_IDEMPOTENT_JOURNALED_UPDATE_CAPABILITIES)
    stoppable = update.model_copy(
        update={
            "capabilities": update.capabilities.model_copy(update={"cancellation": OperationCancellation.COOPERATIVE})
        }
    )

    assert write_turn_scope(_definition(EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES)) is WriteTurnScope.NONE
    assert write_turn_scope(update) is WriteTurnScope.EXECUTION
    assert write_turn_scope(stoppable) is WriteTurnScope.SECTION


def test_writes_run_one_at_a_time_in_the_order_they_arrived() -> None:
    async def scenario() -> tuple[list[str], int]:
        turns = WriteTurns()
        ran: list[str] = []
        together = 0
        most = 0

        async def write(name: str, ticks: int) -> None:
            nonlocal together, most
            together += 1
            most = max(most, together)
            for _ in range(ticks):
                await asyncio.sleep(0)
            ran.append(name)
            together -= 1

        # The first is the slowest: without turns the others would finish before it.
        await asyncio.gather(
            *(turns.run(WriteTurnScope.EXECUTION, write(name, ticks)) for name, ticks in (("a", 9), ("b", 3), ("c", 0)))
        )
        assert not turns.writing()
        return ran, most

    assert asyncio.run(scenario()) == (["a", "b", "c"], 1)


def test_a_write_that_fails_or_is_cancelled_gives_the_turn_to_the_next() -> None:
    async def scenario() -> list[str]:
        turns = WriteTurns()
        ran: list[str] = []
        entered = asyncio.Event()

        async def failing() -> None:
            raise ValueError("refused")

        async def stuck() -> None:
            entered.set()
            await asyncio.Event().wait()

        async def write(name: str) -> None:
            ran.append(name)

        failed = asyncio.create_task(turns.run(WriteTurnScope.EXECUTION, failing()))
        holder = asyncio.create_task(turns.run(WriteTurnScope.EXECUTION, stuck()))
        never_started = write("cancelled-while-queued")
        queued = asyncio.create_task(turns.run(WriteTurnScope.EXECUTION, never_started))
        last = asyncio.create_task(turns.run(WriteTurnScope.EXECUTION, write("last")))
        with pytest.raises(ValueError, match="refused"):
            await failed
        await entered.wait()
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await queued
        assert not last.done()
        holder.cancel()
        with pytest.raises(asyncio.CancelledError):
            await holder
        await last
        assert not turns.writing()
        return ran

    assert asyncio.run(scenario()) == ["last"]


def test_a_write_held_past_the_bound_no_longer_keeps_the_next_waiting() -> None:
    async def scenario() -> list[str]:
        turns = WriteTurns(hold_seconds=0.05)
        ran: list[str] = []
        release = asyncio.Event()

        async def slow() -> None:
            await release.wait()
            ran.append("slow")

        async def write(name: str) -> None:
            ran.append(name)

        holder = asyncio.create_task(turns.run(WriteTurnScope.EXECUTION, slow()))
        await asyncio.sleep(0)
        await asyncio.wait_for(turns.run(WriteTurnScope.EXECUTION, write("next")), timeout=5)
        release.set()
        await holder
        # The overtaken write gave back a turn that was no longer its own; the turn is still free.
        await asyncio.wait_for(turns.run(WriteTurnScope.EXECUTION, write("after")), timeout=5)
        return ran

    assert asyncio.run(scenario()) == ["next", "slow", "after"]


def test_a_stoppable_write_runs_at_once_and_takes_the_turn_for_its_section_only() -> None:
    async def scenario() -> list[str]:
        turns = WriteTurns()
        ran: list[str] = []
        in_section = asyncio.Event()
        leave = asyncio.Event()

        async def capture() -> None:
            ran.append("capture-started")
            token = await turns.take()
            in_section.set()
            await leave.wait()
            ran.append("capture-wrote")
            turns.give_back(token)

        async def write(name: str) -> None:
            ran.append(name)

        await turns.run(WriteTurnScope.EXECUTION, write("before"))
        capturing = asyncio.create_task(turns.run(WriteTurnScope.SECTION, capture()))
        await in_section.wait()
        assert turns.writing()
        queued = asyncio.create_task(turns.run(WriteTurnScope.EXECUTION, write("after")))
        await asyncio.sleep(0)
        assert not queued.done()
        leave.set()
        await asyncio.gather(capturing, queued)
        return ran

    assert asyncio.run(scenario()) == ["before", "capture-started", "capture-wrote", "after"]
