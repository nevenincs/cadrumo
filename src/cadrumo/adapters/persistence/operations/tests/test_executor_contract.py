"""Production-supervisor contracts for definition-bound executor mutations."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import BaseModel, Field, ValidationError

from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository
from cadrumo.adapters.persistence.operations.lease import OperationLeaseFilesystemRepository
from cadrumo.adapters.persistence.operations.secure_references import (
    OperationSecureReferenceRepository,
)
from cadrumo.adapters.persistence.storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from cadrumo.application.operations.capabilities import (
    OperationOwnedResource,
)
from cadrumo.application.operations.errors import OperationDeclarationError
from cadrumo.application.operations.frontend_requests import (
    OperationObservationRequestV1,
    OperationObservationSuccessV1,
    OperationPublicNoticeEventV1,
    OperationPublicPhaseEventV1,
)
from cadrumo.application.operations.models import (
    OperationRequest,
    OperationTerminalReceipt,
)
from cadrumo.application.operations.observation import OperationObservationService
from cadrumo.application.operations.operation_definition import OperationDefinition, OperationExecutorFactory
from cadrumo.application.operations.owner import OperationExecutorContext
from cadrumo.application.operations.persistence.events import OperationNoticeEvent
from cadrumo.application.operations.persistence.journal import OperationPersistedSnapshot
from cadrumo.application.operations.registry import (
    OperationPublicDefinitionRegistrationV1,
    OperationReconciliationPolicy,
    OperationRegistry,
    OperationSchemaBindingV1,
)
from cadrumo.application.operations.subject_reference import OperationSubjectReferenceV1
from cadrumo.application.operations.supervisor import OperationSupervisor
from cadrumo.application.operations.supervisor_context import SupervisorExecutorContext
from cadrumo.application.operations.tests.authority_test_support import unread_authority_operation
from cadrumo.core.models import STRICT_FROZEN_CONFIG
from cadrumo.core.operations import (
    OperationEffect,
    OperationLifecycle,
    OperationTerminalCondition,
)
from cadrumo.core.operator_progress import AEAT_SIGN_IN_PHASE_CODE, OperatorProgress, emit_operator_progress

from .....application.operations.person_act_declaration import OperationPersonAct
from .supervision_support import run_to_settlement
from .supervisor_test_support import operation_repositories, supervisor_capabilities

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_NOW = datetime(2026, 8, 14, 16, tzinfo=UTC)
_DEFINITION_ID = "operation.executor.contract"


class ExecutorContractRequest(BaseModel):
    """Concrete secure operand submitted to the production supervisor."""

    model_config = STRICT_FROZEN_CONFIG

    value: str = Field(min_length=1)


class IdleExecutor:
    """Concrete executor used only to form a valid registered definition."""

    async def execute(
        self,
        request: OperationRequest[BaseModel],
        context: OperationExecutorContext,
    ) -> None:
        del request, context


class UndeclaredPhaseExecutor:
    """Concrete executor that claims a phase omitted from its definition."""

    def __init__(self) -> None:
        self.snapshot_before_attempt: OperationPersistedSnapshot | None = None

    async def execute(
        self,
        request: OperationRequest[BaseModel],
        context: OperationExecutorContext,
    ) -> None:
        del request
        assert isinstance(context, SupervisorExecutorContext)
        self.snapshot_before_attempt = context.snapshot
        await context.events.phase("operation.phase.undeclared")


class UndeclaredEffectExecutor:
    """Concrete executor that claims an effect omitted from its definition."""

    def __init__(self) -> None:
        self.snapshot_before_attempt: OperationPersistedSnapshot | None = None

    async def execute(
        self,
        request: OperationRequest[BaseModel],
        context: OperationExecutorContext,
    ) -> None:
        del request
        assert isinstance(context, SupervisorExecutorContext)
        self.snapshot_before_attempt = context.snapshot
        await context.events.effect(OperationEffect.UPDATED)


class CloseProbe:
    """Concrete asynchronous resource whose close call is observable after settlement."""

    def __init__(self) -> None:
        self.close_calls = 0

    async def close(self) -> None:
        self.close_calls += 1


class UndeclaredResourceExecutor:
    """Concrete executor that transfers an undeclared resource family."""

    def __init__(self) -> None:
        self.snapshot_before_attempt: OperationPersistedSnapshot | None = None
        self.resource: CloseProbe | None = None

    async def execute(
        self,
        request: OperationRequest[BaseModel],
        context: OperationExecutorContext,
    ) -> None:
        del request
        assert isinstance(context, SupervisorExecutorContext)
        self.snapshot_before_attempt = context.snapshot
        self.resource = CloseProbe()
        context.cleanup.own(self.resource, family=OperationOwnedResource.ASYNC_TASK)


_PROGRESS_MESSAGE = "Free progress text that must stay with the emitter"


class OperatorProgressExecutor:
    """Concrete executor whose adapter-level code reports operator progress without frontend wiring."""

    async def execute(
        self,
        request: OperationRequest[BaseModel],
        context: OperationExecutorContext,
    ) -> None:
        del request, context
        await emit_operator_progress(
            OperatorProgress(
                notice_code="auth.clave-movil.approval-pending",
                display_code="YLL",
                message=_PROGRESS_MESSAGE,
                timeout_seconds=120,
            )
        )
        await emit_operator_progress(
            OperatorProgress(notice_code="auth.clave-movil.qr-scan-pending", message=_PROGRESS_MESSAGE)
        )


def _definition(
    *,
    executor_type: type[object],
    build: Callable[[], object],
    phase_codes: tuple[str, ...] = ("operation.phase.declared",),
) -> OperationDefinition:
    """Build one public registered operation definition with narrow declarations."""
    return OperationDefinition(
        person_act=OperationPersonAct.NONE,
        definition_id=_DEFINITION_ID,
        request_type=ExecutorContractRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=None,
        executor_factory=OperationExecutorFactory(
            request_type=ExecutorContractRequest,
            executor_type=executor_type,
            build=build,
        ),
        phase_codes=phase_codes,
        interaction_kinds=frozenset(),
        capabilities=supervisor_capabilities(),
        reconciliation_policy=OperationReconciliationPolicy.INTERRUPT,
    )


def _registry(
    *,
    executor_type: type[object],
    build: Callable[[], object],
    phase_codes: tuple[str, ...] = ("operation.phase.declared",),
) -> OperationRegistry:
    definition = _definition(executor_type=executor_type, build=build, phase_codes=phase_codes)
    registration = OperationPublicDefinitionRegistrationV1.compose(
        definition=definition,
        request_schema=OperationSchemaBindingV1.bind(
            schema_id="operation.executor.contract.request",
            schema_version=1,
            model_type=ExecutorContractRequest,
        ),
    )
    return OperationRegistry(definitions=(definition,), public_registrations=(registration,))


def _supervisor(
    *,
    registry: OperationRegistry,
    journal: OperationJournalRepository,
    leases: OperationLeaseFilesystemRepository,
    operands: OperationSecureReferenceRepository,
) -> OperationSupervisor:
    """Construct the public supervisor over the real persistence adapters."""
    return OperationSupervisor(
        authority_operation=unread_authority_operation(),
        registry=registry,
        journal=journal,
        event_stream=journal,
        leases=leases,
        operands=operands,
        owner_id="1" * 64,
        lease_token_factory=lambda: "2" * 64,
        clock=lambda: _NOW,
        lease_duration=timedelta(minutes=10),
    )


def _request() -> OperationRequest[BaseModel]:
    """Create one real encrypted operand submission."""
    return OperationRequest[BaseModel](
        definition_id=_DEFINITION_ID,
        subject_ref="subject:executor-contract",
        payload=ExecutorContractRequest(value="encrypted-operation-input"),
        idempotency_key=None,
    )


def _submit_with_executor(tmp_path: Path, profile: TestRuntimeProfile, executor: object):
    """Submit one operation to a supervisor whose registry builds ``executor``."""
    journal, leases, operands = operation_repositories(
        storage_root=tmp_path / "durable-state", profile_objects=profile.repository
    )
    supervisor = _supervisor(
        registry=_registry(executor_type=type(executor), build=lambda: executor),
        journal=journal,
        leases=leases,
        operands=operands,
    )
    return supervisor, asyncio.run(supervisor.submit(_request(), operation_id="3" * 64))


@pytest.mark.parametrize(
    "executor",
    (UndeclaredPhaseExecutor(), UndeclaredEffectExecutor()),
    ids=("phase", "effect"),
)
def test_supervisor_context_refuses_undeclared_event_claims_without_journal_mutation(
    tmp_path: Path,
    executor: UndeclaredPhaseExecutor | UndeclaredEffectExecutor,
) -> None:
    """Phase and effect refusals retain the exact pre-attempt persisted history."""
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        supervisor, operation_id = _submit_with_executor(tmp_path, profile, executor)

        with pytest.raises(OperationDeclarationError, match="not declared"):
            asyncio.run(run_to_settlement(supervisor, operation_id))

        after_refusal = asyncio.run(supervisor.inspect(operation_id))
        assert executor.snapshot_before_attempt is not None
        assert after_refusal == executor.snapshot_before_attempt
        assert after_refusal.lifecycle is OperationLifecycle.RUNNING
        assert after_refusal.event_cursor == 1
        assert len(after_refusal.events) == 1
        assert isinstance(after_refusal.events[0], OperationNoticeEvent)
        assert after_refusal.events[0].notice_code == "operation.started"


def test_supervisor_context_refuses_undeclared_resource_ownership_without_journal_mutation(tmp_path: Path) -> None:
    """A refused resource-family handoff neither persists nor reaches settlement cleanup."""
    executor = UndeclaredResourceExecutor()
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        supervisor, operation_id = _submit_with_executor(tmp_path, profile, executor)

        with pytest.raises(OperationDeclarationError, match="not declared"):
            asyncio.run(run_to_settlement(supervisor, operation_id))

        after_refusal = asyncio.run(supervisor.inspect(operation_id))
        assert executor.snapshot_before_attempt is not None
        assert after_refusal == executor.snapshot_before_attempt
        assert executor.resource is not None

        terminal = asyncio.run(
            supervisor.settle(
                operation_id,
                OperationTerminalReceipt(
                    identity=after_refusal.identity,
                    revision=after_refusal.revision + 1,
                    condition=OperationTerminalCondition.FAILED,
                    effect=OperationEffect.NONE,
                    settled_at=_NOW,
                ),
            )
        )
        assert terminal.lifecycle is OperationLifecycle.TERMINAL
        assert executor.resource.close_calls == 0


def test_supervisor_journals_executor_operator_progress_as_public_notice_events(tmp_path: Path) -> None:
    """Progress emitted inside the worker reaches the public event page as notice code and display code only."""
    executor = OperatorProgressExecutor()
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        storage_root = tmp_path / "durable-state"
        journal, leases, operands = operation_repositories(
            storage_root=storage_root, profile_objects=profile.repository
        )
        registry = _registry(executor_type=type(executor), build=lambda: executor)
        supervisor = _supervisor(registry=registry, journal=journal, leases=leases, operands=operands)
        operation_id = asyncio.run(supervisor.submit(_request(), operation_id="3" * 64))

        settled = asyncio.run(run_to_settlement(supervisor, operation_id))
        assert settled.lifecycle is OperationLifecycle.TERMINAL

        observed = asyncio.run(
            OperationObservationService(reader=journal, registry=registry).observe(
                OperationObservationRequestV1(operation_id=operation_id, after_cursor=0, page_limit=50)
            )
        )
        assert isinstance(observed, OperationObservationSuccessV1)
        public_notices = [
            (event.notice_code, event.display_code)
            for event in observed.event_page.events
            if isinstance(event, OperationPublicNoticeEventV1)
        ]
        assert public_notices == [
            ("operation.started", None),
            ("auth.clave-movil.approval-pending", "YLL"),
            ("auth.clave-movil.qr-scan-pending", None),
        ]
        journal_files = list(storage_root.rglob(f"{operation_id}*"))
        assert journal_files
        assert all(_PROGRESS_MESSAGE.encode() not in path.read_bytes() for path in journal_files if path.is_file())
    # Outside the supervised run no sink is armed, so emitting is a silent no-op.
    asyncio.run(emit_operator_progress(OperatorProgress(notice_code="auth.clave-movil.approval-pending", message="x")))


class AeatSignInExecutor:
    """Executor whose session acquisition signs in to AEAT between two of its own phases."""

    async def execute(
        self,
        request: OperationRequest[BaseModel],
        context: OperationExecutorContext,
    ) -> None:
        del request
        await context.events.phase("operation.phase.declared")
        await emit_operator_progress(
            OperatorProgress(
                notice_code="auth.clave-movil.sign-in-started", message=_PROGRESS_MESSAGE, aeat_sign_in="started"
            )
        )
        await emit_operator_progress(
            OperatorProgress(
                notice_code="auth.clave-movil.approval-pending", display_code="YLL", message=_PROGRESS_MESSAGE
            )
        )
        await emit_operator_progress(
            OperatorProgress(
                notice_code="auth.clave-movil.sign-in-finished", message=_PROGRESS_MESSAGE, aeat_sign_in="finished"
            )
        )


def test_an_aeat_sign_in_holds_the_sign_in_phase_and_then_returns_to_the_running_phase(tmp_path: Path) -> None:
    """While the sign-in waits the operation's phase names it; afterwards the run's own phase is back."""
    executor = AeatSignInExecutor()
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        journal, leases, operands = operation_repositories(
            storage_root=tmp_path / "durable-state", profile_objects=profile.repository
        )
        registry = _registry(
            executor_type=type(executor),
            build=lambda: executor,
            phase_codes=("operation.phase.declared", AEAT_SIGN_IN_PHASE_CODE),
        )
        supervisor = _supervisor(registry=registry, journal=journal, leases=leases, operands=operands)
        operation_id = asyncio.run(supervisor.submit(_request(), operation_id="4" * 64))

        settled = asyncio.run(run_to_settlement(supervisor, operation_id))
        assert settled.lifecycle is OperationLifecycle.TERMINAL

        observed = asyncio.run(
            OperationObservationService(reader=journal, registry=registry).observe(
                OperationObservationRequestV1(operation_id=operation_id, after_cursor=0, page_limit=50)
            )
        )
        assert isinstance(observed, OperationObservationSuccessV1)
        steps = [
            ("phase", event.phase_code)
            if isinstance(event, OperationPublicPhaseEventV1)
            else ("notice", event.notice_code)
            for event in observed.event_page.events
            if isinstance(event, OperationPublicPhaseEventV1 | OperationPublicNoticeEventV1)
        ]
        assert steps[-6:] == [
            ("phase", "operation.phase.declared"),
            ("phase", AEAT_SIGN_IN_PHASE_CODE),
            ("notice", "auth.clave-movil.sign-in-started"),
            ("notice", "auth.clave-movil.approval-pending"),
            ("notice", "auth.clave-movil.sign-in-finished"),
            ("phase", "operation.phase.declared"),
        ]


def test_an_operation_without_the_sign_in_phase_keeps_its_phase_through_a_sign_in(tmp_path: Path) -> None:
    """A definition that never declared the sign-in phase still journals the notices and nothing else."""
    executor = AeatSignInExecutor()
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        journal, leases, operands = operation_repositories(
            storage_root=tmp_path / "durable-state", profile_objects=profile.repository
        )
        registry = _registry(executor_type=type(executor), build=lambda: executor)
        supervisor = _supervisor(registry=registry, journal=journal, leases=leases, operands=operands)
        operation_id = asyncio.run(supervisor.submit(_request(), operation_id="5" * 64))

        settled = asyncio.run(run_to_settlement(supervisor, operation_id))
        assert settled.lifecycle is OperationLifecycle.TERMINAL
        observed = asyncio.run(
            OperationObservationService(reader=journal, registry=registry).observe(
                OperationObservationRequestV1(operation_id=operation_id, after_cursor=0, page_limit=50)
            )
        )
        assert isinstance(observed, OperationObservationSuccessV1)
        phases = [
            event.phase_code for event in observed.event_page.events if isinstance(event, OperationPublicPhaseEventV1)
        ]
        assert AEAT_SIGN_IN_PHASE_CODE not in phases


@pytest.mark.parametrize("display_code", ("yll", "AB", "ABCDEFGHI", "Y L L", "code YLL"))
def test_operator_display_code_refuses_anything_but_a_short_comparison_code(display_code: str) -> None:
    with pytest.raises(ValidationError):
        OperatorProgress(notice_code="auth.clave-movil.approval-pending", display_code=display_code, message="x")
    with pytest.raises(ValidationError):
        OperationPublicNoticeEventV1(
            revision=1,
            sequence=1,
            timestamp=_NOW,
            code="auth.clave-movil.approval-pending",
            notice_code="auth.clave-movil.approval-pending",
            display_code=display_code,
        )
