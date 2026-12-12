"""Fresh scope reads yield to control without lending a task's held permit.

These pure tests use the real operation registry, resolver dispatch and worker
authority. The read and custody/client ports are explicit witnesses; they claim
no native permission or encrypted-storage integrity.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, RLock, get_ident
from typing import override
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel

from cadrumo.adapters.persistence.storage.master_key.profile_worker_custody import ProfileWorkerCustody
from cadrumo.application.operations.access_resolution import (
    OperationAccessContext,
    ResolvedOperationAccess,
    bind_operation_access,
)
from cadrumo.application.operations.capabilities import RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES
from cadrumo.application.operations.execution_actor import OperationExecutionCaller
from cadrumo.application.operations.models import (
    CredentialFreeOperationRequest,
    OperationIdentity,
    OperationRequest,
    new_operation_id,
)
from cadrumo.application.operations.operation_definition import build_single_phase_definition
from cadrumo.application.operations.owner import OperationExecutorContext
from cadrumo.application.operations.person_act_declaration import OperationPersonAct
from cadrumo.application.operations.registry import OperationPublicDefinitionRegistrationV1, OperationRegistry
from cadrumo.application.operations.subject_reference import OperationSubjectReferenceV1
from cadrumo.application.user_profile.access_contracts import (
    AccessSession,
    ProfileAccessBinding,
    SessionKind,
    SessionState,
)
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.core.period import Period, PeriodError
from cadrumo.core.request_faults import RequestFault
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from cadrumo.tests.log_records import delivered_records
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import AccessAction, AccessScope, Availability
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_client.contracts.view_stream import SEDE_VIEW_DEFINITION_ID
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity
from cadrumo_runtime.contracts.worker_authorization import WorkerAuthorityRequest, WorkerAuthorizationRequest

from ...adapters.worker_authorization_client import WorkerAuthorizationClient
from ...adapters.worker_authorization_lease import WorkerAuthorizationLease
from .. import operation_authority
from ..operation_authority import ProfileWorkerOperationAuthority
from ..worker_operation_binding import WorkerOperationBinding

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_DEFINITION = "test.scope-read"
_ACTIONS = frozenset({AccessAction.SUBMIT, AccessAction.START, AccessAction.COMMIT})
_CARRIED_CONTEXT: ContextVar[str] = ContextVar("scope_read_test_context", default="absent")


class _ScopeRequest(CredentialFreeOperationRequest):
    profile_id: UUID


class _UnusedExecutor:
    async def execute(self, request: OperationRequest[BaseModel], context: OperationExecutorContext) -> str:
        pytest.fail("Scope resolution must not execute an operation")


class _CustodyWitness(ProfileWorkerCustody):
    """Model a control retirement without installing or borrowing any key."""

    def __init__(self, identity: ProfileWorkerIdentity, root: Path, session: AccessSession) -> None:
        self.identity, self.root = identity, root
        self.session = session
        self.live = True
        self._witness_lock = RLock()
        self.section_tasks: list[asyncio.Task[object] | None] = []

    @override
    def require(self, session_id: UUID) -> AccessSession:
        with self._witness_lock:
            if not self.live or session_id != self.session.session_id:
                raise AutomationCustodyError(AutomationCustodyCode.CREDENTIAL_REJECTED)
            return self.session

    @override
    @asynccontextmanager
    async def section_off_loop(self, session_id: UUID) -> AsyncGenerator[None]:
        self.require(session_id)
        self.section_tasks.append(asyncio.current_task())
        yield

    @override
    def retire(self, session_id: UUID) -> frozenset[UUID]:
        with self._witness_lock:
            assert session_id == self.session.session_id
            retired = frozenset({session_id}) if self.live else frozenset[UUID]()
            self.live = False
            return retired

    @override
    def live_sessions(self) -> tuple[UUID, ...]:
        with self._witness_lock:
            return (self.session.session_id,) if self.live else ()


class _PermitWitness(WorkerAuthorizationClient):
    """Record exact caller tasks without claiming native authorization."""

    def __init__(self, identity: ProfileWorkerIdentity, root: Path) -> None:
        super().__init__(identity=identity, root=root, parent_pid=os.getpid())
        self.requests: list[WorkerAuthorityRequest] = []
        self.tasks: list[asyncio.Task[object] | None] = []
        self.released = 0

    @override
    async def check(self, request: WorkerAuthorityRequest, *, ahead: WorkerAuthorizationRequest | None = None) -> None:
        # This port's guard stands in for the runtime's admission; a check holds it for no body.
        async with self.guard(request):
            pass

    @override
    @asynccontextmanager
    async def guard(self, request: WorkerAuthorityRequest) -> AsyncGenerator[WorkerAuthorizationLease]:
        self.requests.append(request)
        self.tasks.append(asyncio.current_task())
        try:
            yield WorkerAuthorizationLease(connections=self.connections, request=request)
        finally:
            self.released += 1


class _ScopeRead:
    """Hold the registered resolver's read until a control task releases it."""

    def __init__(self, operation: PinnedAuthorityOperation) -> None:
        self.operation = operation
        self.period = Period.from_year_and_code(2026, "1T")
        self.calls: list[AccessAction] = []
        self.contexts: list[str] = []
        self.entered = asyncio.Event()
        self.release = Event()
        self.finished = Event()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.loop_thread: int | None = None
        self.denied = False
        self.failure: ProfileAccessRefusedError | None = None
        self.stopped_by: Exception | None = None

    def hold(self) -> None:
        self.loop, self.loop_thread = asyncio.get_running_loop(), get_ident()

    def resolve(self, request: OperationRequest[BaseModel], context: OperationAccessContext) -> ResolvedOperationAccess:
        assert isinstance(request.payload, _ScopeRequest)
        assert request.payload.profile_id == context.profile_id
        assert context.authority_operation is self.operation
        assert governed_facts_in_scope() is self.operation
        self.calls.append(context.action)
        self.contexts.append(_CARRIED_CONTEXT.get())
        if self.stopped_by is not None:
            raise self.stopped_by
        if self.loop is not None:
            # Refuse a loop-blocking implementation immediately rather than
            # deadlocking the test on a control task it cannot schedule.
            self.loop.call_soon_threadsafe(self.entered.set)
            assert get_ident() != self.loop_thread
            try:
                self.release.wait()
                if self.failure is not None:
                    raise self.failure
            finally:
                self.finished.set()
        if self.denied:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
        return bind_operation_access(
            context,
            profile_id=context.profile_id,
            definition_id=request.definition_id,
            actions=_ACTIONS,
            disclosures=frozenset(),
            periods=frozenset({self.period}),
            period_independent=False,
            requires_all_periods=False,
            requires_human=True,
            provider=Availability.NOT_REQUIRED,
        )


@dataclass(frozen=True)
class _Harness:
    authority: ProfileWorkerOperationAuthority
    custody: _CustodyWitness
    client: _PermitWitness
    reader: _ScopeRead
    identity: OperationIdentity
    request: OperationRequest[BaseModel]


@pytest.fixture
def harness(authority_operation: PinnedAuthorityOperation, tmp_path: Path) -> _Harness:
    """Compose a real registered scope resolver over explicit pure ports."""
    identity = ProfileWorkerIdentity(
        worker_id=uuid4(),
        runtime_boot_id=uuid4(),
        binding=ProfileAccessBinding(
            profile_id=uuid4(),
            installation_id=uuid4(),
            os_owner_id="synthetic-owner",
            custody_generation=1,
            dek_epoch=uuid4(),
        ),
    )
    instant = datetime(2026, 10, 7, 12, tzinfo=UTC)
    session = AccessSession(
        session_id=uuid4(),
        binding=identity.binding,
        profile_lock_generation=0,
        runtime_boot_id=identity.runtime_boot_id,
        connection_id=uuid4(),
        client_id=uuid4(),
        kind=SessionKind.HUMAN,
        originating_login_id="synthetic-login",
        state=SessionState.ACTIVE,
        scope=AccessScope(
            operations=frozenset({_DEFINITION}),
            actions=_ACTIONS,
            disclosures=frozenset(),
            periods=None,
            allow_period_independent=False,
            allow_delegation=False,
        ),
        issued_at=instant,
        expires_at=instant + timedelta(minutes=2),
        issued_monotonic=0.0,
    )
    custody, client, reader = (
        _CustodyWitness(identity, tmp_path, session),
        _PermitWitness(identity, tmp_path),
        _ScopeRead(authority_operation),
    )
    definition = build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=_DEFINITION,
        request_type=_ScopeRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=None,
        executor_type=_UnusedExecutor,
        build=_UnusedExecutor,
        capabilities=RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES,
    )
    registration = OperationPublicDefinitionRegistrationV1.compose_request_only(
        definition=definition, request_schema_id=_DEFINITION + ".request", access_resolver=reader.resolve
    )
    registry = OperationRegistry(definitions=(definition,), public_registrations=(registration,))
    authority = ProfileWorkerOperationAuthority(
        custody=custody, client=client, registry=registry, authority_operation=authority_operation
    )
    request = OperationRequest[BaseModel](
        definition_id=_DEFINITION,
        subject_ref="synthetic-work-unit",
        payload=_ScopeRequest(profile_id=identity.binding.profile_id),
    )
    operation_identity = OperationIdentity(
        operation_id=new_operation_id(), definition_id=_DEFINITION, subject_ref=request.subject_ref
    )
    asyncio.run(
        authority.bind(
            operation_identity.operation_id,
            WorkerOperationBinding(session.session_id, OperationFrontendProjection.CLI, request),
        )
    )
    return _Harness(authority, custody, client, reader, operation_identity, request)


async def _guard(harness: _Harness) -> None:
    async with harness.authority.guard(harness.identity, AccessAction.SUBMIT):
        pass


async def _require(harness: _Harness) -> None:
    await harness.authority.require(identity=harness.identity, request=harness.request, action=AccessAction.SUBMIT)


@pytest.mark.asyncio
async def test_control_progresses_while_registered_scope_read_is_held(harness: _Harness) -> None:
    harness.reader.hold()
    token = _CARRIED_CONTEXT.set("caller-context")
    pending = asyncio.create_task(_guard(harness))
    try:
        await harness.reader.entered.wait()
        assert not pending.done() and not harness.client.requests
        assert harness.custody.live_sessions() == (harness.custody.session.session_id,)
        harness.reader.release.set()
        await pending
    finally:
        harness.reader.release.set()
        await asyncio.gather(pending, return_exceptions=True)
        _CARRIED_CONTEXT.reset(token)
    # The submission's scope is read, then the scope of the START sent ahead with it.
    assert harness.reader.calls == [AccessAction.SUBMIT, AccessAction.START]
    assert harness.reader.contexts == ["caller-context", "caller-context"]
    assert harness.client.tasks == [pending]
    assert harness.custody.section_tasks == [pending]
    assert harness.client.released == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("require_only", [False, True])
async def test_retirement_during_scope_read_refuses_before_native_guard(harness: _Harness, require_only: bool) -> None:
    harness.reader.hold()
    pending = asyncio.create_task(_require(harness) if require_only else _guard(harness))
    try:
        await harness.reader.entered.wait()
        harness.custody.retire(harness.custody.session.session_id)
        assert not harness.custody.live_sessions()
        harness.reader.release.set()
        with pytest.raises(AutomationCustodyError) as refused:
            await pending
    finally:
        harness.reader.release.set()
        await asyncio.gather(pending, return_exceptions=True)
    assert refused.value.reason is AutomationCustodyCode.CREDENTIAL_REJECTED
    assert harness.reader.finished.is_set()
    assert not harness.client.requests and not harness.custody.section_tasks


@pytest.mark.asyncio
@pytest.mark.parametrize("read_fails", [False, True])
async def test_cancellation_waits_for_scope_read_and_retains_failure(harness: _Harness, read_fails: bool) -> None:
    harness.reader.hold()
    if read_fails:
        harness.reader.failure = ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
    pending = asyncio.create_task(_guard(harness))
    try:
        await harness.reader.entered.wait()
        pending.cancel()
        await asyncio.sleep(0)
        pending.cancel()
        await asyncio.sleep(0)
        assert not pending.done() and not harness.reader.finished.is_set()
        assert not harness.client.requests
        harness.reader.release.set()
        with pytest.raises(asyncio.CancelledError) as cancelled:
            await pending
    finally:
        harness.reader.release.set()
        await asyncio.gather(pending, return_exceptions=True)
    assert harness.reader.finished.is_set()
    if read_fails:
        assert cancelled.value.__dict__.get("cleanup_error") is harness.reader.failure
    assert not harness.client.requests and not harness.custody.section_tasks


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [AccessAction.SUBMIT, AccessAction.START, AccessAction.COMMIT])
async def test_every_action_and_held_require_resolves_freshly_without_lending_permit(
    harness: _Harness, action: AccessAction
) -> None:
    async with harness.authority.guard(harness.identity, AccessAction.SUBMIT):
        await harness.authority.capture_provenance(harness.identity)
    caller = asyncio.current_task()
    async with harness.authority.guard(harness.identity, action):
        await harness.authority.require(identity=harness.identity, request=harness.request, action=action)
        assert len(harness.client.requests) == 2
        child = asyncio.create_task(
            harness.authority.require(identity=harness.identity, request=harness.request, action=action)
        )
        await child
        assert harness.client.tasks == [caller, caller, child]
        harness.reader.denied = True
        with pytest.raises(ProfileAccessRefusedError) as refused:
            await harness.authority.require(identity=harness.identity, request=harness.request, action=action)
        assert refused.value.reason is AccessDenialCode.OPERATION_DENIED
        assert len(harness.client.requests) == 3
    # Each submission reads its own scope and that of the START sent ahead with it.
    submitted = [AccessAction.SUBMIT, AccessAction.START]
    guarded = submitted if action is AccessAction.SUBMIT else [action]
    assert harness.reader.calls == [*submitted, *guarded, action, action, action]
    assert harness.custody.section_tasks == [caller, caller]
    assert harness.client.released == 3


_PRIVATE_TEXT = "synthetic-private-text-41c7"


@pytest.mark.asyncio
@pytest.mark.parametrize("require_only", [False, True])
@pytest.mark.parametrize("fault_type", [ValueError, KeyError, LookupError, TypeError])
async def test_an_unregistered_fault_of_a_fresh_submissions_resolver_refuses_the_request_without_its_text(
    harness: _Harness, fault_type: type[Exception], require_only: bool, caplog: pytest.LogCaptureFixture
) -> None:
    harness.reader.stopped_by = fault_type(_PRIVATE_TEXT)

    with caplog.at_level(logging.ERROR), pytest.raises(AutomationCustodyError) as refused:
        await (_require(harness) if require_only else _guard(harness))

    assert (refused.value.reason, refused.value.request_faults) == (AutomationCustodyCode.INVALID, ())
    assert refused.value.__cause__ is None and refused.value.__suppress_context__
    logged = [record.getMessage() for record in delivered_records(caplog, operation_authority.__name__)]
    assert logged == [f"fresh submission stopped by an unexpected fault exception_type={fault_type.__name__}"]
    assert not harness.client.requests and not harness.custody.section_tasks


@pytest.mark.asyncio
async def test_a_registered_error_of_a_fresh_submissions_resolver_refuses_the_request_with_its_code_and_message(
    harness: _Harness,
) -> None:
    harness.reader.stopped_by = PeriodError("a synthetic period refusal with its guidance")

    with pytest.raises(AutomationCustodyError) as refused:
        await _guard(harness)

    assert refused.value.reason is AutomationCustodyCode.INVALID
    assert refused.value.request_faults == (
        RequestFault(location=(), type="INTEGRITY_PERIOD", message="a synthetic period refusal with its guidance"),
    )
    assert not harness.client.requests


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [AccessAction.START, AccessAction.COMMIT])
@pytest.mark.parametrize("fault", [KeyError(_PRIVATE_TEXT), PeriodError("a synthetic period refusal")])
async def test_a_fault_of_an_admitted_operations_resolver_is_not_answered_as_a_refused_request(
    harness: _Harness, action: AccessAction, fault: Exception
) -> None:
    """Once admitted, an act may already have taken effect, so its fault is never turned into a refusal here."""
    async with harness.authority.guard(harness.identity, AccessAction.SUBMIT):
        await harness.authority.capture_provenance(harness.identity)
    harness.reader.stopped_by = fault

    with pytest.raises(type(fault)) as raised:
        async with harness.authority.guard(harness.identity, action):
            pytest.fail("the guard must not be entered")

    assert raised.value is fault
    assert len(harness.client.requests) == 1


def test_the_execution_caller_is_the_frontend_and_live_session_that_admitted_the_invocation(harness: _Harness) -> None:
    """An executor learns who admitted its invocation from the worker's binding, never from the request."""
    session = harness.custody.session

    assert harness.authority.execution_caller(harness.identity) == OperationExecutionCaller(
        frontend=OperationFrontendProjection.CLI, session_kind=session.kind, client_id=session.client_id
    )

    agent_identity = OperationIdentity(
        operation_id=new_operation_id(), definition_id=_DEFINITION, subject_ref=harness.request.subject_ref
    )
    asyncio.run(
        harness.authority.bind(
            agent_identity.operation_id,
            WorkerOperationBinding(session.session_id, OperationFrontendProjection.EXTERNAL_CLIENT, harness.request),
        )
    )

    assert harness.authority.execution_caller(agent_identity) == OperationExecutionCaller(
        frontend=OperationFrontendProjection.EXTERNAL_CLIENT, session_kind=session.kind, client_id=session.client_id
    )
    assert harness.authority.execution_caller(harness.identity).frontend is OperationFrontendProjection.CLI


def test_the_execution_caller_refuses_an_invocation_this_worker_did_not_admit(harness: _Harness) -> None:
    """An unbound id, an altered subject and a retired session each get no answer."""
    unbound = OperationIdentity(
        operation_id=new_operation_id(), definition_id=_DEFINITION, subject_ref=harness.request.subject_ref
    )
    with pytest.raises(ProfileAccessRefusedError) as unauthenticated:
        harness.authority.execution_caller(unbound)
    assert unauthenticated.value.reason is AccessDenialCode.AUTHENTICATION_REQUIRED

    altered = harness.identity.model_copy(update={"subject_ref": "another-work-unit"})
    with pytest.raises(ProfileAccessRefusedError) as denied:
        harness.authority.execution_caller(altered)
    assert denied.value.reason is AccessDenialCode.OPERATION_DENIED

    harness.custody.retire(harness.custody.session.session_id)
    with pytest.raises(AutomationCustodyError) as retired:
        harness.authority.execution_caller(harness.identity)
    assert retired.value.reason is AutomationCustodyCode.CREDENTIAL_REJECTED


def test_the_sede_view_stream_binds_only_to_the_desktop_session_that_admitted_the_view(harness: _Harness) -> None:
    """The view stream follows the person's desktop session; any other admission gets no stream."""
    session = harness.custody.session
    request = harness.request.model_copy(update={"definition_id": SEDE_VIEW_DEFINITION_ID})

    def bound(frontend: OperationFrontendProjection) -> OperationIdentity:
        identity = OperationIdentity(
            operation_id=new_operation_id(), definition_id=SEDE_VIEW_DEFINITION_ID, subject_ref=request.subject_ref
        )
        asyncio.run(
            harness.authority.bind(identity.operation_id, WorkerOperationBinding(session.session_id, frontend, request))
        )
        return identity

    assert harness.authority.sede_view_session(bound(OperationFrontendProjection.DESKTOP)) == session.session_id
    for frontend in (OperationFrontendProjection.CLI, OperationFrontendProjection.EXTERNAL_CLIENT):
        with pytest.raises(ProfileAccessRefusedError) as refused:
            harness.authority.sede_view_session(bound(frontend))
        assert refused.value.reason is AccessDenialCode.FRONTEND_DENIED
    # An invocation of another definition, or one this worker never bound, opens no view stream.
    with pytest.raises(ProfileAccessRefusedError):
        harness.authority.sede_view_session(harness.identity)
    unbound = OperationIdentity(
        operation_id=new_operation_id(), definition_id=SEDE_VIEW_DEFINITION_ID, subject_ref=request.subject_ref
    )
    with pytest.raises(ProfileAccessRefusedError):
        harness.authority.sede_view_session(unbound)
