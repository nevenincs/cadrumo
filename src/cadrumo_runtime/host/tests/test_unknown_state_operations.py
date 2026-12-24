"""An unsettled record this build cannot vouch for never refuses the profile, only what could conflict with it.

The production worker host runs over the real journal, leases and encrypted
operand store of one stored synthetic profile. Its registry holds one read and
two writes. A record of the first write is left unsettled and then made one
this build cannot read in full: a newer build's unknown member in its history,
or a member of the wrong type. Custody and the native permit are explicit
witnesses: the permit applies each session's own scope ceiling and claims no
native authorization.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import override
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel

from cadrumo.adapters.persistence.operations.durability_router import DurabilityRoutedOperationPersistence
from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository
from cadrumo.adapters.persistence.operations.journal_advance_log import advance_log_path
from cadrumo.adapters.persistence.operations.lease import OperationLeaseFilesystemRepository
from cadrumo.adapters.persistence.operations.run_index import ActiveProfileRunIndexer, OperationRunIndexStore
from cadrumo.adapters.persistence.operations.secure_references import operation_secure_reference_repository
from cadrumo.adapters.persistence.storage.master_key.profile_worker_custody import (
    ProfileWorkerCustody,
    ProfileWorkerCustodySection,
)
from cadrumo.adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.operation_history.list_operation import OperationHistoryResultV1, read_operation_history
from cadrumo.application.operations.access_resolution import (
    LIFECYCLE_PERIOD_INDEPENDENT_REGISTERED_RESULT_PROFILE_VALUES_ACCESS,
    OperationAccessContext,
    ResolvedOperationAccess,
    bind_replayed_period_independent_access,
    require_declared_action,
)
from cadrumo.application.operations.capabilities import (
    RECORDED_IDEMPOTENT_SECURE_STORED_READ_CAPABILITIES,
    RECORDED_IDEMPOTENT_SECURE_STORED_UPDATE_CAPABILITIES,
    OperationCapabilities,
    OperationRequestStoragePolicy,
)
from cadrumo.application.operations.composition import OperationComposedServices, compose_operation_services
from cadrumo.application.operations.frontend_requests import (
    OPERATION_OBSERVATION_PROJECTION_ID,
    OperationObservationRequestV1,
)
from cadrumo.application.operations.models import OperationId, OperationIdentity, OperationRequest
from cadrumo.application.operations.operation_definition import OperationDefinition, build_single_phase_definition
from cadrumo.application.operations.owner import OperationExecutorContext
from cadrumo.application.operations.persistence.events import OperationNoticeEvent
from cadrumo.application.operations.persistence.idempotency import OperationIdempotencyClaim
from cadrumo.application.operations.persistence.journal import OperationPersistedSnapshot, OperationSecureReferenceStore
from cadrumo.application.operations.persistence.leases import (
    OperationLeaseDisposition,
    OperationOwnerLease,
    operation_conflict_scope_reference,
)
from cadrumo.application.operations.person_act_declaration import OperationPersonAct
from cadrumo.application.operations.registry import (
    OperationPublicDefinitionRegistrationV1,
    OperationRegistry,
    OperationSchemaBindingV1,
)
from cadrumo.application.operations.subject_reference import OperationSubjectReferenceV1
from cadrumo.application.user_profile.access_contracts import (
    AccessSession,
    ProfileAccessBinding,
    SessionKind,
    SessionState,
)
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.application.user_profile.operation_access_policy import operation_scope_refusal
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.logging import flush_logging
from cadrumo.core.models import STRICT_FROZEN_CONFIG
from cadrumo.core.operations import (
    OperationEffect,
    OperationFrontendProjection,
    OperationLifecycle,
    OperationTerminalCondition,
    profile_operation_subject,
)
from cadrumo.core.time.clock import now
from cadrumo.entrypoints.operation_history_composition import compose_operation_history_ports
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import (
    AccessAction,
    AccessScope,
    DisclosureCategory,
    DisclosurePermission,
)
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity
from cadrumo_runtime.contracts.worker_authorization import WorkerAuthorityRequest, WorkerAuthorizationRequest

from ...adapters.worker_authorization_client import WorkerAuthorizationClient
from ...adapters.worker_authorization_lease import WorkerAuthorizationLease
from .. import operation_settlement
from ..operation_host import ProfileWorkerOperationHost

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_CLI = OperationFrontendProjection.CLI
_WRITE = "test.unknown-state.write"
_OTHER_WRITE = "test.unknown-state.other-write"
_READ = "test.unknown-state.read"
_DEFINITIONS = (_WRITE, _OTHER_WRITE, _READ)
_UNKNOWN_ID = "a" * 64
_FOREIGN_OWNER = "e" * 64
_LEASE_DURATION = timedelta(minutes=10)
_UNKNOWN_STATE_LOG = "operation of unknown state kept unsettled and unwritten"


class _Request(BaseModel):
    model_config = STRICT_FROZEN_CONFIG

    profile_id: UUID


class _Result(BaseModel):
    model_config = STRICT_FROZEN_CONFIG

    profile_id: UUID


class _Executor:
    async def execute(self, request: OperationRequest[_Request], context: OperationExecutorContext) -> str:
        reference = await context.operands.put(_Result(profile_id=request.payload.profile_id), written_at=now())
        await context.events.effect(OperationEffect.NONE)
        return reference


def _resolve_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    payload = request.payload
    if not isinstance(payload, _Request) or payload.profile_id != context.profile_id:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    access = LIFECYCLE_PERIOD_INDEPENDENT_REGISTERED_RESULT_PROFILE_VALUES_ACCESS
    require_declared_action(context, actions=access.actions)
    return bind_replayed_period_independent_access(context, access, definition_id=request.definition_id)


def _definition(definition_id: str, capabilities: OperationCapabilities) -> OperationDefinition:
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=definition_id,
        request_type=_Request,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=_Result,
        executor_type=_Executor,
        build=_Executor,
        capabilities=capabilities,
        public_error_detail=True,
    )


def _registry() -> OperationRegistry:
    definitions = tuple(
        sorted(
            (
                _definition(_WRITE, RECORDED_IDEMPOTENT_SECURE_STORED_UPDATE_CAPABILITIES),
                _definition(_OTHER_WRITE, RECORDED_IDEMPOTENT_SECURE_STORED_UPDATE_CAPABILITIES),
                _definition(_READ, RECORDED_IDEMPOTENT_SECURE_STORED_READ_CAPABILITIES),
            ),
            key=lambda definition: definition.definition_id,
        )
    )
    registrations = tuple(
        OperationPublicDefinitionRegistrationV1.compose(
            definition=definition,
            request_schema=OperationSchemaBindingV1.bind(
                schema_id=definition.definition_id + ".request", schema_version=1, model_type=_Request
            ),
            result_schema=OperationSchemaBindingV1.bind(
                schema_id=definition.definition_id + ".result", schema_version=1, model_type=_Result
            ),
            access_resolver=_resolve_access,
        )
        for definition in definitions
    )
    return OperationRegistry(definitions=definitions, public_registrations=registrations)


class _SessionsWitness(ProfileWorkerCustody):
    """Hold the live lease of one profile's person without installing or borrowing a key."""

    def __init__(self, identity: ProfileWorkerIdentity, root: Path, session: AccessSession) -> None:
        self.identity, self.root = identity, root
        self._sessions = {session.session_id: session}

    @override
    def require(self, session_id: UUID) -> AccessSession:
        session = self._sessions.get(session_id)
        if session is None:
            raise AutomationCustodyError(AutomationCustodyCode.CREDENTIAL_REJECTED)
        return session

    @override
    def section(self, session_id: UUID) -> ProfileWorkerCustodySection:
        self.require(session_id)
        return ProfileWorkerCustodySection(lambda: None)

    @override
    def retire(self, session_id: UUID) -> frozenset[UUID]:
        retired = self._sessions.pop(session_id, None)
        return frozenset({session_id}) if retired is not None else frozenset[UUID]()


class _ScopeCeilingPermit(WorkerAuthorizationClient):
    """Hold each request to its session's scope ceiling; no native authorization is claimed."""

    def __init__(self, custody: _SessionsWitness) -> None:
        super().__init__(identity=custody.identity, root=custody.root, parent_pid=os.getpid())
        self._custody = custody

    @override
    async def check(self, request: WorkerAuthorityRequest, *, ahead: WorkerAuthorizationRequest | None = None) -> None:
        async with self.guard(request):
            pass

    @override
    @asynccontextmanager
    async def guard(self, request: WorkerAuthorityRequest) -> AsyncGenerator[WorkerAuthorizationLease]:
        refusal = operation_scope_refusal(
            request=request.request, policy=request.policy, scope=self._custody.require(request.session_id).scope
        )
        if refusal is not None:
            raise ProfileAccessRefusedError(refusal.code)
        yield WorkerAuthorizationLease(connections=self.connections, request=request)


class _Host(ProfileWorkerOperationHost):
    """The production host over the registry of these cases."""

    def __init__(
        self, custody: _SessionsWitness, *, authorization: _ScopeCeilingPermit, operands: OperationSecureReferenceStore
    ) -> None:
        super().__init__(custody, authorization=authorization)
        self._operands = operands

    @override
    def composed(self) -> OperationComposedServices:
        if self.services is None:
            registry = _registry()
            bucket_id = str(self.custody.identity.binding.profile_id)
            journal = OperationJournalRepository(storage_root=self.custody.root)
            leases = OperationLeaseFilesystemRepository(storage_root=self.custody.root)
            persistence = DurabilityRoutedOperationPersistence(
                journal=journal,
                event_stream=journal,
                reader=journal,
                leases=leases,
                operands=self._operands,
                run_index=ActiveProfileRunIndexer(
                    lambda: OperationRunIndexStore(
                        objects=lambda: secure_object_repository_for_bucket(bucket_id), bucket_id=bucket_id
                    )
                ),
            )
            self.services = compose_operation_services(
                registry=registry,
                authority_operation=self.pinned(),
                journal=persistence,
                reader=persistence,
                event_stream=persistence,
                leases=persistence,
                operands=persistence,
                ephemeral=persistence,
                owner_id=self.custody.identity.operation_owner_id,
                lease_token_factory=lambda: secrets.token_hex(32),
                clock=now,
                lease_duration=_LEASE_DURATION,
                execution_timeout=timedelta(minutes=5),
                cleanup_timeout=timedelta(minutes=2),
                execution_authority=self._bind_execution(registry),
            )
        return super().composed()


def _session(identity: ProfileWorkerIdentity) -> AccessSession:
    client_id = uuid4()
    instant = now()
    disclosures = frozenset(
        {
            DisclosurePermission(
                destination_id=client_id,
                projection_id=OPERATION_OBSERVATION_PROJECTION_ID,
                category=DisclosureCategory.OPERATION_METADATA,
            ),
            *(
                DisclosurePermission(
                    destination_id=client_id,
                    projection_id=definition_id + ".result",
                    category=DisclosureCategory.PROFILE_VALUES,
                )
                for definition_id in _DEFINITIONS
            ),
        }
    )
    return AccessSession(
        session_id=uuid4(),
        binding=identity.binding,
        profile_lock_generation=0,
        runtime_boot_id=identity.runtime_boot_id,
        connection_id=uuid4(),
        client_id=client_id,
        kind=SessionKind.HUMAN,
        originating_login_id="synthetic-login",
        state=SessionState.ACTIVE,
        scope=AccessScope(
            operations=frozenset(_DEFINITIONS),
            actions=frozenset(AccessAction),
            disclosures=disclosures,
            periods=None,
            allow_period_independent=True,
            allow_delegation=False,
        ),
        grant_id=None,
        grant_generation=None,
        key_id=None,
        key_generation=None,
        issued_at=instant,
        expires_at=instant + timedelta(minutes=2),
        issued_monotonic=0.0,
    )


async def _leave_unsettled(root: Path, subject_ref: str) -> Path:
    """Record one running write through the real journal, then free its subject's lease as a lost owner would."""
    started = now()
    identity = OperationIdentity(operation_id=_UNKNOWN_ID, definition_id=_WRITE, subject_ref=subject_ref)
    notice = OperationNoticeEvent(
        identity=identity, revision=0, sequence=1, timestamp=started, code="notice.0", notice_code="notice.0"
    )
    snapshot = OperationPersistedSnapshot(
        identity=identity,
        definition_contract_digest="c" * 64,
        request_storage=OperationRequestStoragePolicy.SECURE_REFERENCE,
        request_reference="d" * 64,
        revision=0,
        lifecycle=OperationLifecycle.RUNNING,
        started_at=started,
        updated_at=started,
        execution_deadline=None,
        cleanup_deadline=None,
        cancellation_requested_at=None,
        cancellation_acknowledged_at=None,
        cancellation_deferred=False,
        event_cursor=1,
        events=(notice,),
    )
    owned = OperationOwnerLease(
        operation_id=_UNKNOWN_ID,
        scope_ref=operation_conflict_scope_reference(definition_id=_WRITE, subject_ref=subject_ref),
        owner_id=_FOREIGN_OWNER,
        token="f" * 64,
        acquired_at=started,
        expires_at=started + timedelta(hours=1),
    )
    leases = OperationLeaseFilesystemRepository(storage_root=root)
    assert (await leases.acquire(owned, observed_at=started)).disposition is OperationLeaseDisposition.ACQUIRED
    await OperationJournalRepository(storage_root=root).create(snapshot, lease=owned)
    # Without the lease, only the host's own record of the unknown state keeps the subject from a second write.
    assert (await leases.release(owned, observed_at=now())).disposition is OperationLeaseDisposition.RELEASED
    return root / "operation-journals" / f"{_UNKNOWN_ID}.json"


def _foreign(document: dict[str, object]) -> None:
    """What a newer build writes: a member of the history's notice this build's model does not know."""
    history = document["history"]
    snapshot = document["snapshot"]
    assert isinstance(history, list) and isinstance(snapshot, dict)
    for event in (history[0], snapshot["events"][0]):
        assert isinstance(event, dict) and event["kind"] == "notice"
        event["acknowledged_by"] = "later-build"


def _wrong_type(document: dict[str, object]) -> None:
    """A record damaged in a member this build knows, while its identity still reads."""
    snapshot = document["snapshot"]
    assert isinstance(snapshot, dict)
    snapshot["revision"] = "0"


_DAMAGES: dict[str, Callable[[dict[str, object]], None]] = {"foreign": _foreign, "wrong_type": _wrong_type}


def _exercise(
    tmp_path: Path,
    damage: str,
    scenario: Callable[[_Host, AccessSession, UUID, Path], Awaitable[None]],
    *,
    claims_indexed: bool = False,
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        profile_id = UUID(profile.bucket_id)
        identity = ProfileWorkerIdentity(
            worker_id=uuid4(),
            runtime_boot_id=uuid4(),
            binding=ProfileAccessBinding(
                profile_id=profile_id,
                installation_id=uuid4(),
                os_owner_id="synthetic-owner",
                custody_generation=1,
                dek_epoch=uuid4(),
            ),
        )
        person = _session(identity)
        custody = _SessionsWitness(identity, profile.storage_root, person)
        host = _Host(
            custody,
            authorization=_ScopeCeilingPermit(custody),
            operands=operation_secure_reference_repository(objects=profile.repository),
        )

        async def body() -> None:
            record = await _leave_unsettled(profile.storage_root, profile_operation_subject(str(profile_id)))
            if claims_indexed:
                await _index_claims(profile.storage_root)
            document = json.loads(record.read_text(encoding="utf-8"))
            _DAMAGES[damage](document)
            record.write_text(json.dumps(document), encoding="utf-8")
            try:
                await scenario(host, person, profile_id, record)
            finally:
                await host.close()

        asyncio.run(body())


async def _index_claims(root: Path) -> None:
    """Look up a retry key no operation holds, as an earlier keyed request would have, so the claim index is built."""
    unclaimed = OperationIdempotencyClaim(
        operation_id="1" * 64,
        definition_id=_READ,
        subject_ref="subject:none",
        key_digest="2" * 64,
        request_reference="3" * 64,
    )
    assert await OperationJournalRepository(storage_root=root).resolve_idempotency(unclaimed) is None


async def _submit(
    host: _Host, session: AccessSession, definition_id: str, profile_id: UUID, *, idempotency_key: str | None = None
) -> OperationId:
    request = OperationRequest[BaseModel](
        definition_id=definition_id,
        subject_ref=profile_operation_subject(str(profile_id)),
        payload=_Request(profile_id=profile_id),
        idempotency_key=idempotency_key,
    )
    submitted = await host.submit(session_id=session.session_id, frontend=_CLI, request=request)
    return submitted.receipt.operation_id


async def _run(
    host: _Host, session: AccessSession, definition_id: str, profile_id: UUID, *, idempotency_key: str | None = None
) -> OperationId:
    """Submit through the production host and wait until the operation has settled as succeeded."""
    operation_id = await _submit(host, session, definition_id, profile_id, idempotency_key=idempotency_key)
    await host.start(operation_id, session.session_id)
    async with asyncio.timeout(30):
        settled = await host.composed().submission.supervisor.await_terminal(operation_id)
    assert settled.terminal_condition is OperationTerminalCondition.SUCCEEDED
    return operation_id


async def _history(profile_id: UUID) -> OperationHistoryResultV1:
    return await read_operation_history(
        compose_operation_history_ports(str(profile_id)),
        profile_id=profile_id,
        language=OutputLanguage.EN,
        limit=100,
        after=None,
        observed_at=now(),
    )


async def _refusal(attempt: Awaitable[object]) -> ProfileAccessRefusedError:
    with pytest.raises(ProfileAccessRefusedError) as refused:
        await attempt
    return refused.value


@pytest.mark.parametrize("damage", sorted(_DAMAGES))
def test_an_operation_of_unknown_state_refuses_only_the_writes_that_could_conflict_with_it(
    tmp_path: Path, damage: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario(host: _Host, person: AccessSession, profile_id: UUID, record: Path) -> None:
        stored = record.read_bytes()
        await host.require_current_inventory()
        assert host.inventory_verified
        (unknown,) = host.unknown_state.values()
        assert unknown.operation_id == _UNKNOWN_ID
        assert unknown.definition_id == _WRITE
        assert unknown.subject_ref == profile_operation_subject(str(profile_id))
        assert unknown.foreign is (damage == "foreign")
        assert _UNKNOWN_ID not in host.unsettled, "the lapse sweep never settles it"

        read = await _submit(host, person, _READ, profile_id)
        other_write = await _submit(host, person, _OTHER_WRITE, profile_id)
        assert read != _UNKNOWN_ID and other_write != _UNKNOWN_ID

        busy = await _refusal(_submit(host, person, _WRITE, profile_id))
        assert busy.reason is AccessDenialCode.SUBJECT_BUSY
        assert busy.holder_operation_id == _UNKNOWN_ID

        observation = OperationObservationRequestV1(operation_id=_UNKNOWN_ID, after_cursor=0, page_limit=32)

        async def observe() -> None:
            async with host.observe(person.session_id, observation, frontend=_CLI):
                pass

        assert (await _refusal(observe())).reason is AccessDenialCode.OPERATION_UNAVAILABLE
        assert (
            await _refusal(host.resume(_UNKNOWN_ID, person.session_id, frontend=_CLI))
        ).reason is AccessDenialCode.OPERATION_UNAVAILABLE

        host.lapse_checked_at = None
        await host.require_current_inventory()
        assert record.read_bytes() == stored, "this build never rewrites, settles or removes the record"
        assert not advance_log_path(record).exists(), "nor appends an advance to it"

    with caplog.at_level(logging.WARNING, logger=operation_settlement.__name__):
        _exercise(tmp_path, damage, scenario)
        assert flush_logging()
    named = [entry for entry in caplog.records if entry.getMessage().startswith(_UNKNOWN_STATE_LOG)]
    assert len(named) == 1, "named once per verification, not once per request"


@pytest.mark.parametrize("damage", sorted(_DAMAGES))
def test_a_read_and_a_write_run_to_success_beside_the_record_and_the_history_lists_only_them(
    tmp_path: Path, damage: str
) -> None:
    async def scenario(host: _Host, person: AccessSession, profile_id: UUID, record: Path) -> None:
        stored = record.read_bytes()
        ran = {
            await _run(host, person, _READ, profile_id),
            await _run(host, person, _OTHER_WRITE, profile_id),
        }

        history = await _history(profile_id)

        assert {row.operation_id for row in history.runs} == ran
        assert (history.unreadable_records, history.unverifiable_records) == (1, 0)
        assert record.read_bytes() == stored
        assert not advance_log_path(record).exists()

    _exercise(tmp_path, damage, scenario)


@pytest.mark.parametrize("damage", sorted(_DAMAGES))
def test_the_history_names_the_record_it_leaves_out(tmp_path: Path, damage: str) -> None:
    async def scenario(host: _Host, person: AccessSession, profile_id: UUID, record: Path) -> None:
        del host, person, record
        assert (await _history(profile_id)).unreadable_operation_ids == (_UNKNOWN_ID,)

    _exercise(tmp_path, damage, scenario)


@pytest.mark.parametrize("claims_indexed", [True, False], ids=["claims_indexed", "claims_not_indexed"])
@pytest.mark.parametrize("damage", sorted(_DAMAGES))
def test_a_request_carrying_a_retry_key_runs_beside_the_record(
    tmp_path: Path, damage: str, claims_indexed: bool
) -> None:
    """The key's first lookup reads the whole journal to build the claim index; the record does not refuse it."""

    async def scenario(host: _Host, person: AccessSession, profile_id: UUID, record: Path) -> None:
        stored = record.read_bytes()

        for definition_id in (_READ, _OTHER_WRITE):
            key = f"synthetic-key-{definition_id}"
            ran = await _run(host, person, definition_id, profile_id, idempotency_key=key)
            assert await _submit(host, person, definition_id, profile_id, idempotency_key=key) == ran

        assert record.read_bytes() == stored

    _exercise(tmp_path, damage, scenario, claims_indexed=claims_indexed)
