"""Direct contract proof for public operation-executor protocols."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from ....core.models import STRICT_FROZEN_CONFIG
from ....core.operations import OperationEffect
from ..capabilities import OperationOwnedResource
from ..events import OperationLogSeverity
from ..models import OperationIdentity
from ..owner import (
    OperationCancellationScope,
    OperationCleanupOwner,
    OperationDeadlineAccess,
    OperationEventEmitter,
    OperationExecutor,
    OperationExecutorContext,
    OperationInteractionAccess,
    OperationSecureOperandLookup,
)
from ..secret_submission import (
    EVIDENCE_DOCUMENT_INPUT_KIND,
    EVIDENCE_STREAM_DEFINITION_ID,
    BoundEphemeralSecretAccess,
    EphemeralSecretBroker,
    OperationEphemeralSecretAccess,
    OperationSecretRequirement,
)
from ..typed_financial_operand_context import BoundTypedFinancialOperandAccess

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


class Operand(BaseModel):
    model_config = STRICT_FROZEN_CONFIG

    value: str


class CancellationScope:
    cancellation_requested = False
    cancellation_acknowledged = False

    async def acknowledge_cancellation(self) -> None:
        self.cancellation_acknowledged = True

    @asynccontextmanager
    async def irreversible_section(self) -> AsyncGenerator[None]:
        yield


class DeadlineAccess:
    execution_deadline = datetime(2026, 8, 13, 19, tzinfo=UTC)
    cleanup_deadline = datetime(2026, 8, 13, 20, tzinfo=UTC)


class EventEmitter:
    async def phase(self, phase_code: str) -> None: ...

    async def progress(
        self,
        *,
        completed: int,
        total: int,
        unit_code: str | None = None,
        subject_code: str | None = None,
    ) -> None: ...

    async def log(
        self,
        *,
        code: str,
        severity: OperationLogSeverity,
        diagnostic_ref: str | None = None,
    ) -> None: ...

    async def effect(self, effect: OperationEffect) -> None: ...

    async def notice(
        self, notice_code: str, *, display_code: str | None = None, expires_at: datetime | None = None
    ) -> None: ...

    async def diagnostic(self, diagnostic_ref: str) -> None: ...


class SecureOperandLookup:
    async def put(self, operand: BaseModel, *, written_at: datetime) -> str:
        del written_at
        return operand.model_dump_json()

    async def resolve(self, reference: str, operand_type: type[Operand]) -> Operand:
        return Operand(value=reference)


class Resource:
    async def close(self) -> None: ...


class CleanupOwner:
    def __init__(self) -> None:
        self.resource: Resource | None = None

    def own(self, resource: Resource, *, family: OperationOwnedResource) -> None:
        assert family is OperationOwnedResource.ASYNC_TASK
        self.resource = resource


class InteractionAccess:
    async def publish_review(
        self,
        *,
        interaction_id: str,
        identity: OperationIdentity,
        revision: int,
        presentation_code: str,
        response_schema_ref: str,
        continuation_digest: str,
        expires_at: datetime | None,
        reviewed_operand: BaseModel,
        baseline_digest: str | None = None,
        proposed_effect_digest: str | None = None,
    ) -> None: ...


class EphemeralSecretAccess:
    requirement = None

    @asynccontextmanager
    async def consume(self) -> AsyncGenerator[memoryview]:
        value = bytearray(b"transient")
        view = memoryview(value)
        try:
            yield view
        finally:
            view.release()
            value[:] = b"\x00" * len(value)

    @asynccontextmanager
    async def consume_document(self) -> AsyncGenerator[bytearray]:
        value = bytearray(b"document")
        try:
            yield value
        finally:
            value[:] = bytes(len(value))


@pytest.mark.asyncio
async def test_protected_document_is_wiped_after_its_active_borrow_finishes_during_drain() -> None:
    observed_at = datetime.now(UTC)
    broker = EphemeralSecretBroker()
    requirement = OperationSecretRequirement(
        identity=OperationIdentity(
            operation_id="1" * 64, definition_id=EVIDENCE_STREAM_DEFINITION_ID, subject_ref="profile:1"
        ),
        interaction_id="2" * 64,
        revision=0,
        secret_kind=EVIDENCE_DOCUMENT_INPUT_KIND,
        expires_at=observed_at + timedelta(seconds=5),
    )
    broker.submit(requirement, bytearray(b"synthetic document"), observed_at=observed_at)
    access = BoundEphemeralSecretAccess(requirement=requirement, broker=broker, clock=lambda: observed_at)
    async with access.consume_document() as document:
        broker.close()
        assert document == b"synthetic document"
    assert document == bytearray(len(document))


class ExecutorContext:
    effect = OperationEffect.NONE

    def __init__(self) -> None:
        self.identity = OperationIdentity(operation_id="a" * 64, definition_id="profile.sync", subject_ref="profile:1")
        self.revision = 0
        self.authority_operation = object()
        self.cancellation = CancellationScope()
        self.deadlines = DeadlineAccess()
        self.events = EventEmitter()
        self.operands = SecureOperandLookup()
        self.ephemeral_secret = EphemeralSecretAccess()
        self.typed_financial_operand = BoundTypedFinancialOperandAccess(broker=None, declaration=None, requirement=None)
        self.cleanup = CleanupOwner()
        self.interactions = InteractionAccess()


class Executor:
    async def execute(self, request: object, context: OperationExecutorContext) -> str | None:
        return context.identity.subject_ref


def test_public_protocols_accept_complete_structural_implementations() -> None:
    context = ExecutorContext()

    assert isinstance(context.cancellation, OperationCancellationScope)
    assert isinstance(context.deadlines, OperationDeadlineAccess)
    assert isinstance(context.events, OperationEventEmitter)
    assert isinstance(context.operands, OperationSecureOperandLookup)
    assert isinstance(context.ephemeral_secret, OperationEphemeralSecretAccess)
    assert isinstance(context.cleanup, OperationCleanupOwner)
    assert isinstance(context.interactions, OperationInteractionAccess)
    assert isinstance(context, OperationExecutorContext)
    assert context.revision == 0
    assert isinstance(Executor(), OperationExecutor)

    asyncio.run(context.cancellation.acknowledge_cancellation())
    operand = asyncio.run(context.operands.resolve("sha256:" + "b" * 64, Operand))
    resource = Resource()
    context.cleanup.own(resource, family=OperationOwnedResource.ASYNC_TASK)
    asyncio.run(context.events.phase("profile.sync.read"))
    asyncio.run(context.events.progress(completed=1, total=1, unit_code="profile"))
    asyncio.run(context.events.log(code="profile.sync.done", severity=OperationLogSeverity.INFO))
    asyncio.run(context.events.effect(OperationEffect.NONE))
    asyncio.run(context.events.notice("profile.sync.done"))
    asyncio.run(context.events.diagnostic("sha256:0123456789ab"))

    assert context.cancellation.cancellation_requested is False
    assert context.cancellation.cancellation_acknowledged is True
    assert operand.value == "sha256:" + "b" * 64
    assert context.cleanup.resource is resource


def test_public_callable_parameters_retain_semantic_keyword_names() -> None:
    assert tuple(inspect.signature(OperationEventEmitter.phase).parameters) == ("self", "phase_code")
    assert tuple(inspect.signature(OperationEventEmitter.progress).parameters) == (
        "self",
        "completed",
        "total",
        "unit_code",
        "subject_code",
    )
    assert tuple(inspect.signature(OperationSecureOperandLookup.resolve).parameters) == (
        "self",
        "reference",
        "operand_type",
    )
    assert tuple(inspect.signature(OperationSecureOperandLookup.put).parameters) == (
        "self",
        "operand",
        "written_at",
    )
    assert tuple(inspect.signature(OperationInteractionAccess.publish_review).parameters) == (
        "self",
        "interaction_id",
        "identity",
        "revision",
        "presentation_code",
        "response_schema_ref",
        "continuation_digest",
        "expires_at",
        "reviewed_operand",
        "baseline_digest",
        "proposed_effect_digest",
    )


def test_runtime_protocols_refuse_each_incomplete_surface() -> None:
    assert not isinstance(SimpleNamespace(), OperationCancellationScope)
    assert not isinstance(SimpleNamespace(execution_deadline=None), OperationDeadlineAccess)
    assert not isinstance(SimpleNamespace(phase=lambda: None), OperationEventEmitter)
    assert not isinstance(SimpleNamespace(), OperationSecureOperandLookup)
    assert not isinstance(SimpleNamespace(), OperationCleanupOwner)
    assert not isinstance(SimpleNamespace(identity=None), OperationExecutorContext)
    assert not isinstance(SimpleNamespace(), OperationExecutor)
