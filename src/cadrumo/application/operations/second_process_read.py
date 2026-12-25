"""Run a pure read in a second process beside the one that serves the profile's operations.

One interpreter runs one thread at a time. A read that decodes a few hundred
rows shares it with every write and every other read of the profile, so each
waits for the others. A host that owns a second process hands it the reads
named here; the supervisor keeps admission, authority, the journal and
disclosure, and stores the answer exactly as the executor would have.

A read runs there when its definition declares a plain read with no effect,
unless its executor is marked as needing the process that serves the
profile. While a write runs in this process the read waits a moment for the
second process rather than share the interpreter with the write. The second
process declines whatever it cannot answer, and the read then runs in this
process as before, so a refusal or a failure is always this process's own.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from pydantic import BaseModel

from ...core.async_cleanup import await_cancellation_complete
from ...core.identity.digest import ContentDigest
from ...core.operations import OperationEffect
from ...core.time.clock import now
from .models import OperationIdentity, OperationRequest
from .operation_definition import OperationDefinition
from .owner import OperationExecutor, OperationExecutorContext
from .refusal_evidence import OperationExecutorResult

_SERVING_PROCESS_EXECUTORS: set[type] = set()
# A read permits no effect, or an unknown one when it is interrupted.
_READ_EFFECTS = frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})


def reads_in_serving_process[ExecutorT](executor_type: type[ExecutorT]) -> type[ExecutorT]:
    """Mark an executor whose read needs the process that serves the profile's operations.

    Such a read uses something only that process holds or may do: what it
    keeps in memory, a model run, a browser, or the upkeep of the operation
    records it reads. Every other plain read needs nothing of its process but
    the profile's unlocked store and may run in a second process.
    """
    _SERVING_PROCESS_EXECUTORS.add(executor_type)
    return executor_type


@dataclass(frozen=True, slots=True)
class SecondProcessAnswer:
    """What the second process's run of an executor published."""

    phases: tuple[str, ...]
    #: Whether the executor declared that it had no effect.
    declared_no_effect: bool
    #: The result exactly as the operand store serializes it.
    result: bytes


class SecondProcessReads(Protocol):
    """A host's second process for reads."""

    async def read[RequestPayloadT: BaseModel](
        self, request: OperationRequest[RequestPayloadT], identity: OperationIdentity, *, beside_writes: bool
    ) -> SecondProcessAnswer | None:
        """Answer ``request`` from the second process, or ``None`` when this process must run it.

        ``beside_writes`` says a write is running in this process: the read
        then waits a moment for a second process that is busy or starting.
        """
        ...


@runtime_checkable
class SerializedOperandStore(Protocol):
    """An operand store that takes an operand already in its stored form."""

    async def put_serialized(self, payload: bytes, *, written_at: datetime) -> ContentDigest:
        """Keep ``payload`` under the digest that names it."""
        ...


def reads_elsewhere(definition: OperationDefinition, executor: object) -> bool:
    """Whether ``definition`` declares a plain read with no effect that ``executor`` can run anywhere.

    A definition that owns a process or a task, takes a secret or a financial
    operand, or asks the person something is run only where it is supervised.
    """
    capabilities = definition.capabilities
    return (
        type(executor) not in _SERVING_PROCESS_EXECUTORS
        and capabilities.permitted_effects <= _READ_EFFECTS
        and not capabilities.owned_resources
        and not definition.interaction_kinds
        and not definition.aeat_sign_in
        and definition.ephemeral_secret is None
        and definition.transient_financial_operand is None
    )


async def execute_read[RequestPayloadT: BaseModel](
    reads: SecondProcessReads | None,
    definition: OperationDefinition,
    executor: OperationExecutor[RequestPayloadT],
    request: OperationRequest[RequestPayloadT],
    context: OperationExecutorContext,
    *,
    beside_writes: bool,
) -> OperationExecutorResult:
    """Run ``executor`` in the second process when it may and can, otherwise here."""
    if reads is None or not reads_elsewhere(definition, executor):
        return await executor.execute(request, context)
    operands = context.operands
    if not isinstance(operands, SerializedOperandStore):
        return await executor.execute(request, context)
    answer = await reads.read(request, context.identity, beside_writes=beside_writes)
    if answer is None:
        return await executor.execute(request, context)

    async def capture() -> str:
        for phase in answer.phases:
            await context.events.phase(phase)
        reference = await operands.put_serialized(answer.result, written_at=now())
        if answer.declared_no_effect:
            await context.events.effect(OperationEffect.NONE)
        return reference

    return await await_cancellation_complete(capture(), task_name="operation-second-process-read")
