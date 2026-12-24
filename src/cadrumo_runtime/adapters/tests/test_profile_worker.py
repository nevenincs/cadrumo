"""Real installed workers and synthetic encrypted profiles, without a native key store."""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, suppress
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ConfigDict, TypeAdapter

from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import profile_authority_contexts
from cadrumo.application.operations.frontend_projection import OperationPublicProjectionV1
from cadrumo.application.operations.frontend_requests import (
    OperationObservationRequestV1,
    OperationObservationSuccessV1,
)
from cadrumo.application.operations.models import OperationId, OperationRequest
from cadrumo.application.user_profile.access_contracts import AccessSession, SessionKind, SessionState
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation
from cadrumo.application.user_profile.profile_operation_contracts import (
    PROFILE_COMPLETE_SETUP_OPERATION_DEFINITION_ID,
    ProfileCompleteSetupOperationRequest,
    ProfileFieldMutationOperationRequest,
)
from cadrumo.application.user_profile.profile_pointer import active_profile_pointer_transaction
from cadrumo.application.user_profile.profile_record_repository import ProfileRecordRepository
from cadrumo.application.user_profile.projections import record_to_path_values
from cadrumo.core.async_cleanup import close_async_resources
from cadrumo.core.bucket_pointer import read_pointer
from cadrumo.core.operations import OperationEffect, OperationFrontendProjection, OperationTerminalCondition
from cadrumo.core.time.clock import now
from cadrumo.domain.user_profile.setup_answers import PROFILE_OUTPUT_LANGUAGE_PATH
from cadrumo.tests.hang_guard import HANG_GUARD_SECONDS
from cadrumo.tests.process_support import fixture_arguments, fixture_environment
from cadrumo_client.contracts.access_refusals import AccessAllowed, AccessDenialCode
from cadrumo_client.contracts.automation_codes import AutomationCustodyError
from cadrumo_client.contracts.model_runs import ModelRunOutcome, ModelRunRefusalCode
from cadrumo_runtime.contracts.worker_authorization import (
    WorkerAuthorityRequest,
    WorkerAuthorizationRequest,
    WorkerModelRun,
    WorkerResponseScopeRequest,
)

from ..profile_worker import ProfileWorkerProcess
from .child_markers import published_bytes
from .profile_worker_support import (
    PROFILE_INPUT,
    changed,
    install_lease,
    lease,
    release_worker,
    worker_profiles,
)
from .worker_authority_support import UnavailableApprovalAuthority

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_outbound_adapter,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows worker containment"),
    pytest.mark.usefixtures("authority_operation"),
]


@pytest.fixture
def profiles(tmp_path: Path):
    with worker_profiles(tmp_path) as subjects:
        yield subjects


class AllowWorkerOperations(UnavailableApprovalAuthority):
    """Permit only the operation checks exercised by this installed-worker case."""

    @contextmanager
    def authorize(self, request: WorkerAuthorityRequest) -> Generator[AccessAllowed]:
        if isinstance(request, WorkerResponseScopeRequest):
            raise ProfileAccessRefusedError(AccessDenialCode.RESPONSE_AUTHORITY_REQUIRED)
        yield AccessAllowed(
            profile_id=request.request.profile_id,
            session_id=request.session_id,
            expires_at=now() + timedelta(seconds=20),
        )

    def operations_advanced(
        self,
        operation_ids: tuple[OperationId, ...],
        *,
        records_changed: bool = False,
        settled: tuple[OperationId, ...] = (),
    ) -> None:
        # No observer is connected in these cases, so a progress cue has nobody to wake.
        return

    def model_run(
        self, authority: WorkerAuthorizationRequest, command: WorkerModelRun, body: bytearray
    ) -> tuple[ModelRunOutcome, bytearray]:
        # No agent service is admitted for these profiles, as for a runtime without one.
        body[:] = bytes(len(body))
        return ModelRunOutcome(refusal=ModelRunRefusalCode.SERVICE_UNAVAILABLE), bytearray()


def _login_human(profile_id: UUID) -> None:
    _, decode = profile_authority_contexts()
    authenticate_profile_for_invocation(
        name=str(profile_id),
        passphrase_callback=lambda: PROFILE_INPUT,
        profile_decode_context=decode,
    )


def _select_profile(root: Path, profile_id: UUID) -> None:
    """Move the shared default pointer as a person's profile switch does.

    Signing in binds a profile for the invocation and leaves the pointer
    alone, so the switch this case needs is the selection itself.
    """
    with active_profile_pointer_transaction(root) as pointer:
        pointer.select(str(profile_id))


def _record_snapshot(profile_id: UUID) -> tuple[int, str, dict[str, str]]:
    _, decode = profile_authority_contexts()
    authenticate_profile_for_invocation(
        name=str(profile_id),
        passphrase_callback=lambda: PROFILE_INPUT,
        profile_decode_context=decode,
    )
    try:
        record = ProfileRecordRepository.for_current_session(profile_id, profile_decode_context=decode).load(profile_id)
        return record.record_revision, record.content_digest, record_to_path_values(record)
    finally:
        close_active_bucket_session()


def _wait_for_terminal(
    worker: ProfileWorkerProcess, session_id: UUID, operation_id: OperationId
) -> OperationPublicProjectionV1:
    request = OperationObservationRequestV1(operation_id=operation_id, after_cursor=0, page_limit=32)
    deadline = time.monotonic() + HANG_GUARD_SECONDS
    while True:
        observation = worker.observe(session_id, request).observation
        assert isinstance(observation, OperationObservationSuccessV1), observation
        projection = observation.projection
        if projection.terminal_condition is not None:
            return projection
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"operation {operation_id} did not settle within the {HANG_GUARD_SECONDS:g}s hang guard; "
                + _settlement_diagnostic(projection)
            )
        time.sleep(0.02)


def _settlement_diagnostic(projection: OperationPublicProjectionV1) -> str:
    """Bounded lifecycle metadata, excluding operands and private references."""
    return (
        f"lifecycle={projection.lifecycle}, phase={projection.phase_code}, effect={projection.effect}, "
        f"revision={projection.revision}, cursor={projection.anchor_cursor}, "
        f"terminal={projection.terminal_condition}, failure_code={projection.failure_error_code}, "
        f"started_at={projection.started_at}, updated_at={projection.updated_at}, "
        f"pending_interaction={projection.pending_interaction.disposition}, "
        f"result_present={projection.result_ref is not None}, refusal_present={projection.refusal_ref is not None}"
    )


def _field_request(
    profile_id: UUID, *, revision: int, digest: str, value: str, idempotency_key: str
) -> OperationRequest[ProfileFieldMutationOperationRequest]:
    return OperationRequest(
        definition_id="user-profile.field-mutation",
        subject_ref=f"profile:{profile_id}",
        payload=ProfileFieldMutationOperationRequest(
            profile_id=profile_id,
            expected_revision=revision,
            expected_content_digest=digest,
            path=PROFILE_OUTPUT_LANGUAGE_PATH,
            value=value,
        ),
        idempotency_key=idempotency_key,
    )


def test_concurrent_profiles_never_retarget_and_disconnect_is_isolated(profiles) -> None:
    root, ((first, first_key), (second, second_key)) = profiles
    with ExitStack() as cleanup:
        a = ProfileWorkerProcess(first, storage_root=root)
        cleanup.callback(release_worker, a)
        b = ProfileWorkerProcess(second, storage_root=root)
        cleanup.callback(release_worker, b)
        a_lease, b_lease = lease(first), lease(second)
        a_buffer, b_buffer = bytearray(first_key), bytearray(second_key)
        install_lease(a, a_lease, a_buffer)
        install_lease(b, b_lease, b_buffer)
        assert not any(a_buffer) and not any(b_buffer)
        a_status, b_status = a.status(), b.status()
        assert a_status.sessions == (a_lease.session_id,)
        assert b_status.sessions == (b_lease.session_id,)
        assert a_status.in_flight_operations == b_status.in_flight_operations == 0
        # A foreign profile's valid DEK cannot switch this process to B.
        with pytest.raises(AutomationCustodyError):
            install_lease(a, b_lease, bytearray(second_key))
        assert a.status().sessions == (a_lease.session_id,)
        assert b.status().sessions == (b_lease.session_id,)
        b.retire(b_lease.session_id)
        assert not b.status().sessions
        fresh = lease(second)
        install_lease(b, fresh, bytearray(second_key))
        assert b.status().sessions == (fresh.session_id,)


def test_worker_rejects_wrong_dek_before_acknowledging_custody(profiles) -> None:
    root, ((identity, key), (_other, wrong_key)) = profiles
    worker = ProfileWorkerProcess(identity, storage_root=root)
    try:
        secret = bytearray(wrong_key)
        with pytest.raises(AutomationCustodyError):
            install_lease(worker, lease(identity), secret)
        assert not any(secret)
        admitted = lease(identity)
        install_lease(worker, admitted, bytearray(key))
        assert worker.status().sessions == (admitted.session_id,)
    finally:
        release_worker(worker)


def test_refresh_and_idle_expiry_release_only_the_affected_leases(profiles) -> None:
    root, ((identity, key), _) = profiles
    worker = ProfileWorkerProcess(identity, storage_root=root)
    try:
        # Prepare the cold application graph before starting the expiry clock.
        worker.prepare_api_admission(deadline=time.monotonic() + HANG_GUARD_SECONDS)
        short, independent = lease(identity, seconds=2), lease(identity)
        install_lease(worker, short, bytearray(key))
        install_lease(worker, independent, bytearray(key))
        refreshed = changed(
            short, issued_at=now(), issued_monotonic=time.monotonic(), expires_at=now() + timedelta(seconds=4)
        )
        worker.refresh(refreshed)
        worker.retire(independent.session_id)
        assert worker.status().sessions == (short.session_id,)
        # The lease ends at its own expiry; how soon the worker is seen to have ended it depends
        # on the machine, so this waits for the session to go and bounds only a hang.
        deadline = time.monotonic() + HANG_GUARD_SECONDS
        while worker.status().sessions and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not worker.status().sessions
        # A lease whose lifetime ran out ended its session; nothing it presents is wrong.
        with pytest.raises(ProfileAccessRefusedError) as expired:
            worker.refresh(
                changed(
                    refreshed,
                    issued_at=now(),
                    issued_monotonic=time.monotonic(),
                    expires_at=now() + timedelta(seconds=30),
                )
            )
        assert expired.value.reason is AccessDenialCode.SESSION_EXPIRED
    finally:
        release_worker(worker)


def test_password_candidate_does_not_replace_agents_or_select_another_profile(profiles) -> None:
    root, ((identity, key), _) = profiles
    selected = read_pointer(root)
    worker = ProfileWorkerProcess(identity, storage_root=root)
    try:
        api = lease(identity)
        install_lease(worker, api, bytearray(key))
        password = bytearray(PROFILE_INPUT.encode())
        with worker.authenticate_human(password) as outcome:
            assert outcome.bucket_id == str(identity.binding.profile_id) and not outcome.session_persisted
            assert worker.status().sessions == (api.session_id,)
            human = AccessSession(
                session_id=uuid4(),
                binding=identity.binding,
                profile_lock_generation=0,
                runtime_boot_id=identity.runtime_boot_id,
                connection_id=uuid4(),
                client_id=uuid4(),
                kind=SessionKind.HUMAN,
                originating_login_id="synthetic-login",
                state=SessionState.ACTIVE,
                scope=api.scope,
                issued_at=now(),
                issued_monotonic=time.monotonic(),
                expires_at=min(outcome.idle_deadline, outcome.absolute_deadline),
            )
            worker.bind_human(human)
        assert not any(password)
        assert set(worker.status().sessions) == {api.session_id, human.session_id}
        worker.retire(human.session_id)
        assert worker.status().sessions == (api.session_id,)
        wrong = bytearray(b"wrong-synthetic-worker-input")
        with pytest.raises(ProfileAccessRefusedError) as rejected, worker.authenticate_human(wrong):
            pytest.fail("incorrect password must not create a candidate")
        # A wrong password is the sign-in refusal set's own reason, not a generic custody code.
        assert rejected.value.sign_in is not None and rejected.value.sign_in.reason == "credential_rejected"
        assert not any(wrong)
        assert worker.status().sessions == (api.session_id,)
        assert read_pointer(root) == selected
    finally:
        release_worker(worker)


def test_simultaneous_profile_operations_survive_human_switch_and_stale_revision_conflict(profiles) -> None:
    root, ((identity_a, key_a), (identity_b, key_b)) = profiles
    baseline_a = _record_snapshot(identity_a.binding.profile_id)
    baseline_b = _record_snapshot(identity_b.binding.profile_id)
    _select_profile(root, identity_a.binding.profile_id)
    assert read_pointer(root).bucket_id == str(identity_a.binding.profile_id)

    authority = AllowWorkerOperations()
    with ExitStack() as cleanup:
        worker_a = ProfileWorkerProcess(identity_a, storage_root=root, authorization=authority)
        cleanup.callback(release_worker, worker_a)
        worker_b = ProfileWorkerProcess(identity_b, storage_root=root, authorization=authority)
        cleanup.callback(release_worker, worker_b)
        lease_a, lease_b = lease(identity_a), lease(identity_b)
        install_lease(worker_a, lease_a, bytearray(key_a))
        install_lease(worker_b, lease_b, bytearray(key_b))

        # A human switch changes the shared default pointer while both workers retain
        # their immutable bindings and installed custody.
        _select_profile(root, identity_b.binding.profile_id)
        assert read_pointer(root).bucket_id == str(identity_b.binding.profile_id)

        request_a = _field_request(
            identity_a.binding.profile_id,
            revision=baseline_a[0],
            digest=baseline_a[1],
            value="es",
            idempotency_key="agent-a-language-write",
        )
        request_b = _field_request(
            identity_b.binding.profile_id,
            revision=baseline_b[0],
            digest=baseline_b[1],
            value="ca",
            idempotency_key="agent-b-language-write",
        )
        submitted_a = worker_a.submit(
            lease_a.session_id, request_a, frontend=OperationFrontendProjection.EXTERNAL_CLIENT
        )
        submitted_b = worker_b.submit(
            lease_b.session_id, request_b, frontend=OperationFrontendProjection.EXTERNAL_CLIENT
        )
        with ThreadPoolExecutor(max_workers=2) as pool:
            started = (
                pool.submit(worker_a.start, lease_a.session_id, submitted_a.receipt.operation_id),
                pool.submit(worker_b.start, lease_b.session_id, submitted_b.receipt.operation_id),
            )
            for future in started:
                future.result(timeout=HANG_GUARD_SECONDS)

        result_a = _wait_for_terminal(worker_a, lease_a.session_id, submitted_a.receipt.operation_id)
        result_b = _wait_for_terminal(worker_b, lease_b.session_id, submitted_b.receipt.operation_id)
        assert result_a.terminal_condition is OperationTerminalCondition.SUCCEEDED
        assert result_b.terminal_condition is OperationTerminalCondition.SUCCEEDED
        assert read_pointer(root).bucket_id == str(identity_b.binding.profile_id)

        stale_request = _field_request(
            identity_a.binding.profile_id,
            revision=baseline_a[0],
            digest=baseline_a[1],
            value="en",
            idempotency_key="agent-a-stale-language-write",
        )
        stale = worker_a.submit(lease_a.session_id, stale_request, frontend=OperationFrontendProjection.EXTERNAL_CLIENT)
        worker_a.start(lease_a.session_id, stale.receipt.operation_id)
        stale_result = _wait_for_terminal(worker_a, lease_a.session_id, stale.receipt.operation_id)
        assert stale_result.terminal_condition is OperationTerminalCondition.REFUSED
        assert stale_result.refusal_ref == _STALE_REVISION_REFUSAL

    observed_a = _record_snapshot(identity_a.binding.profile_id)
    observed_b = _record_snapshot(identity_b.binding.profile_id)
    assert observed_a[0] > baseline_a[0]
    assert observed_a[2][PROFILE_OUTPUT_LANGUAGE_PATH] == "es"
    assert observed_b[0] > baseline_b[0]
    assert observed_b[2][PROFILE_OUTPUT_LANGUAGE_PATH] == "ca"
    # Signing in after the writes proves the profile still opens, and leaves the selection where it was.
    try:
        _login_human(identity_b.binding.profile_id)
        assert read_pointer(root).bucket_id == str(identity_b.binding.profile_id)
    finally:
        close_active_bucket_session()


_STALE_REVISION_REFUSAL = "REFUSED_PROFILE_STALE_REVISION"


def _complete_setup_request(
    profile_id: UUID, *, revision: int, digest: str, idempotency_key: str
) -> OperationRequest[ProfileCompleteSetupOperationRequest]:
    return OperationRequest(
        definition_id=PROFILE_COMPLETE_SETUP_OPERATION_DEFINITION_ID,
        subject_ref=f"profile:{profile_id}",
        payload=ProfileCompleteSetupOperationRequest(
            profile_id=profile_id, expected_revision=revision, expected_content_digest=digest
        ),
        idempotency_key=idempotency_key,
    )


def _settle(
    worker: ProfileWorkerProcess, session_id: UUID, request: OperationRequest[Any]
) -> OperationPublicProjectionV1:
    submitted = worker.submit(session_id, request, frontend=OperationFrontendProjection.EXTERNAL_CLIENT)
    worker.start(session_id, submitted.receipt.operation_id)
    return _wait_for_terminal(worker, session_id, submitted.receipt.operation_id)


def _assert_stale_revision_refusal(projection: OperationPublicProjectionV1) -> None:
    assert projection.terminal_condition is OperationTerminalCondition.REFUSED, _settlement_diagnostic(projection)
    assert projection.refusal_ref == _STALE_REVISION_REFUSAL
    assert projection.failure_error_code is None
    assert projection.effect is OperationEffect.NONE


def test_two_field_mutations_at_one_revision_leave_the_loser_a_stale_revision_refusal(profiles) -> None:
    root, ((identity, key), _) = profiles
    profile_id = identity.binding.profile_id
    baseline = _record_snapshot(profile_id)
    authority = AllowWorkerOperations()
    with ExitStack() as cleanup:
        worker = ProfileWorkerProcess(identity, storage_root=root, authorization=authority)
        cleanup.callback(release_worker, worker)
        session = lease(
            identity,
            operations=frozenset({"user-profile.field-mutation", PROFILE_COMPLETE_SETUP_OPERATION_DEFINITION_ID}),
        )
        install_lease(worker, session, bytearray(key))

        winner = worker.submit(
            session.session_id,
            _field_request(profile_id, revision=baseline[0], digest=baseline[1], value="es", idempotency_key="winner"),
            frontend=OperationFrontendProjection.EXTERNAL_CLIENT,
        )
        loser = _field_request(
            profile_id, revision=baseline[0], digest=baseline[1], value="ca", idempotency_key="loser"
        )
        # While the winner is in flight nobody can know whether it will commit, so the
        # loser is told the profile is busy and named the operation to wait for.
        with pytest.raises(ProfileAccessRefusedError) as busy:
            worker.submit(session.session_id, loser, frontend=OperationFrontendProjection.EXTERNAL_CLIENT)
        assert busy.value.reason is AccessDenialCode.SUBJECT_BUSY
        assert busy.value.holder_operation_id == winner.receipt.operation_id

        worker.start(session.session_id, winner.receipt.operation_id)
        won = _wait_for_terminal(worker, session.session_id, winner.receipt.operation_id)
        assert won.terminal_condition is OperationTerminalCondition.SUCCEEDED, _settlement_diagnostic(won)
        after_winner = _record_snapshot(profile_id)
        assert after_winner[0] > baseline[0]

        # Once the winner has settled the same request is refused as stale, with nothing written.
        _assert_stale_revision_refusal(_settle(worker, session.session_id, loser))
        _assert_stale_revision_refusal(
            _settle(
                worker,
                session.session_id,
                _complete_setup_request(
                    profile_id, revision=baseline[0], digest=baseline[1], idempotency_key="stale-completion"
                ),
            )
        )
        assert _record_snapshot(profile_id)[:2] == after_winner[:2]

        retried = _settle(
            worker,
            session.session_id,
            _field_request(
                profile_id, revision=after_winner[0], digest=after_winner[1], value="ca", idempotency_key="retry"
            ),
        )
        assert retried.terminal_condition is OperationTerminalCondition.SUCCEEDED, _settlement_diagnostic(retried)

    final = _record_snapshot(profile_id)
    assert final[0] > after_winner[0]
    assert final[2][PROFILE_OUTPUT_LANGUAGE_PATH] == "ca"


class _WindowsBrowserAdmission(BaseModel):
    runtime_pid: int
    worker_pid: int
    session_id: UUID
    buffer_wiped: bool


class _WindowsBrowserParent(BaseModel):
    runtime_pid: int
    created: str


class _WindowsBrowserReady(BaseModel):
    worker_pid: int
    executable: Path
    title: str


class _WindowsJobMember(BaseModel):
    pid: int
    created: str


class _WindowsBrowserFixture:
    """Keep the expendable owner and observation handles through failed assertions."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self.process = process
        self.handles: dict[int, int] = {}
        self.stderr: bytes | None = None
        self.runtime_pid: int | None = None

    async def close(self) -> None:
        import win32api
        import win32event

        if self.stderr is None:
            if self.runtime_pid is not None:
                handle = self.handles[self.runtime_pid]
                if win32event.WaitForSingleObject(handle, 0) == win32event.WAIT_TIMEOUT:
                    win32api.TerminateProcess(handle, 124)
            if self.process.returncode is None:
                self.process.kill()
            _, self.stderr = await asyncio.wait_for(self.process.communicate(), timeout=HANG_GUARD_SECONDS)
        for pid, handle in tuple(self.handles.items()):
            win32api.CloseHandle(handle)
            del self.handles[pid]


async def _windows_fixture_record[T: BaseModel](path: Path, model: type[T], owner: _WindowsBrowserFixture) -> T:
    deadline = time.monotonic() + HANG_GUARD_SECONDS
    failure = path.parent / "windows-worker-browser-failure.json"
    while (encoded := published_bytes(path)) is None:
        assert not failure.exists(), "post-admission browser fixture reported failure"
        assert owner.process.returncode is None, "profile worker owner exited before its browser became ready"
        assert time.monotonic() < deadline, "post-admission browser fixture did not publish its record"
        await asyncio.sleep(0.05)
    assert len(encoded) <= 4096
    return model.model_validate_json(encoded)


async def _windows_job_members(owner: _WindowsBrowserFixture) -> dict[int, str]:
    assert owner.process.stdin is not None and owner.process.stdout is not None
    owner.process.stdin.write(b"members\n")
    await owner.process.stdin.drain()
    encoded = await asyncio.wait_for(owner.process.stdout.readline(), timeout=HANG_GUARD_SECONDS)
    assert 0 < len(encoded) <= 65536
    members = TypeAdapter(list[_WindowsJobMember]).validate_json(encoded)
    assert 4 <= len(members) <= 4096
    assert len({member.pid for member in members}) == len(members)
    assert all(member.pid > 0 for member in members)
    return {member.pid: member.created for member in members}


async def _launch_browser_owner(tmp_path: Path, mode: str) -> _WindowsBrowserFixture:
    return _WindowsBrowserFixture(
        await asyncio.create_subprocess_exec(
            sys.executable,
            *fixture_arguments("cadrumo_runtime.host.tests.windows_worker_parent_fixture", mode, str(tmp_path)),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=fixture_environment(),
        )
    )


async def _hold_runtime_parent(owner: _WindowsBrowserFixture) -> tuple[_WindowsBrowserParent, int, int]:
    """Open the runtime parent and return it, the shared access rights and its held handle."""
    import psutil
    import win32api
    import win32con
    import win32event
    import win32process

    assert owner.process.stdout is not None
    encoded = await asyncio.wait_for(owner.process.stdout.readline(), timeout=40)
    assert 0 < len(encoded) <= 4096
    parent = _WindowsBrowserParent.model_validate_json(encoded)
    assert parent.runtime_pid > 0
    assert parent.runtime_pid == owner.process.pid or psutil.Process(parent.runtime_pid).ppid() == owner.process.pid
    rights = win32con.SYNCHRONIZE | win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ
    owner.handles[parent.runtime_pid] = win32api.OpenProcess(
        rights | win32con.PROCESS_TERMINATE, False, parent.runtime_pid
    )
    owner.runtime_pid = parent.runtime_pid
    parent_handle = owner.handles[parent.runtime_pid]
    assert win32event.WaitForSingleObject(parent_handle, 0) == win32event.WAIT_TIMEOUT
    assert win32process.GetProcessTimes(parent_handle)["CreationTime"].isoformat() == parent.created
    return parent, rights, parent_handle


async def _await_lease_acknowledgement(owner: _WindowsBrowserFixture) -> None:
    assert owner.process.stdout is not None
    ready = await asyncio.wait_for(owner.process.stdout.readline(), timeout=100)
    if ready not in (b"ready\n", b"ready\r\n"):
        with suppress(TimeoutError):
            await asyncio.wait_for(owner.process.wait(), timeout=5)
        if owner.process.returncode is not None and owner.process.stderr is not None:
            owner.stderr = await owner.process.stderr.read()
        assert ready in (b"ready\n", b"ready\r\n"), (
            f"real profile lease was not acknowledged: {ready!r}; "
            f"child returncode={owner.process.returncode}; stderr={owner.stderr!r}"
        )


async def _hold_admitted_worker(
    owner: _WindowsBrowserFixture, tmp_path: Path, parent: _WindowsBrowserParent, rights: int, worker_extra_rights: int
) -> _WindowsBrowserAdmission:
    import win32api
    import win32event

    admission = await _windows_fixture_record(
        tmp_path / "windows-worker-admitted.json", _WindowsBrowserAdmission, owner
    )
    # Keep the selected installed interpreter even when its Windows venv
    # launcher retains an intermediate parent. Base Python would discard
    # the isolated private worker's installed environment.
    assert admission.runtime_pid == parent.runtime_pid
    assert admission.worker_pid > 0 and admission.worker_pid != admission.runtime_pid
    assert admission.buffer_wiped is True
    for pid in (admission.runtime_pid, admission.worker_pid):
        if pid not in owner.handles:
            owner.handles[pid] = win32api.OpenProcess(
                rights | (worker_extra_rights if pid == admission.worker_pid else 0), False, pid
            )
        assert win32event.WaitForSingleObject(owner.handles[pid], 0) == win32event.WAIT_TIMEOUT
    return admission


def _browser_role(pid: int, executable: Path, selected_executable: Path) -> str | None:
    import psutil

    if executable != selected_executable:
        return None
    arguments = psutil.Process(pid).cmdline()
    if "--type=renderer" in arguments:
        return "renderer"
    if "--remote-debugging-pipe" in arguments and not any(argument.startswith("--type=") for argument in arguments):
        return "browser"
    return None


async def _hold_settled_browser_members(
    owner: _WindowsBrowserFixture, admission: _WindowsBrowserAdmission, rights: int, selected_executable: Path
) -> bool:
    """Hold every process of the Job, or hold none of them and answer false when one ended meanwhile.

    A launched browser starts helpers that end by themselves, so only two equal
    observations around the held handles name the processes to be retired.
    """
    import psutil
    import pywintypes
    import win32api
    import win32event
    import win32process

    members = await _windows_job_members(owner)
    assert admission.worker_pid in members and admission.runtime_pid not in members
    added = [pid for pid in members if pid not in owner.handles]
    browser_roles: set[str] = set()
    settled = False
    try:
        for pid, created in members.items():
            if pid not in owner.handles:
                owner.handles[pid] = win32api.OpenProcess(rights, False, pid)
            handle = owner.handles[pid]
            if win32process.GetProcessTimes(handle)["CreationTime"].isoformat() != created:
                return False
            executable = Path(win32process.GetModuleFileNameEx(handle, 0)).resolve(strict=True)
            role = _browser_role(pid, executable, selected_executable)
            if role is not None:
                browser_roles.add(role)
        # A second exact-Job observation ties the held, live objects and their
        # native creation times to the owner rather than trusting reused PIDs.
        settled = (
            await _windows_job_members(owner) == members
            and all(win32event.WaitForSingleObject(owner.handles[pid], 0) == win32event.WAIT_TIMEOUT for pid in members)
            and browser_roles == {"browser", "renderer"}
        )
        return settled
    except (pywintypes.error, psutil.NoSuchProcess):
        # An ending process refuses these reads; one that keeps refusing them runs into the caller's deadline.
        return False
    finally:
        if not settled:
            for pid in added:
                if (held := owner.handles.pop(pid, None)) is not None:
                    win32api.CloseHandle(held)


async def _hold_browser_job(
    owner: _WindowsBrowserFixture, tmp_path: Path, admission: _WindowsBrowserAdmission, rights: int
) -> None:
    import win32event

    # The owner acknowledges custody first; this explicit test barrier then
    # allows its already-contained worker to create real browser descendants.
    (tmp_path / "windows-start-browser").write_text("start", encoding="ascii")
    browser = await _windows_fixture_record(tmp_path / "windows-worker-browser.json", _WindowsBrowserReady, owner)
    assert browser.worker_pid == admission.worker_pid and browser.title == "synthetic containment"
    selected_executable = browser.executable.resolve(strict=True)
    assert selected_executable.is_file()
    deadline = time.monotonic() + HANG_GUARD_SECONDS
    while not await _hold_settled_browser_members(owner, admission, rights, selected_executable):
        assert time.monotonic() < deadline, "the browser's processes never held still for one whole observation"
        await asyncio.sleep(0.05)
    for handle in owner.handles.values():
        assert win32event.WaitForSingleObject(handle, 0) == win32event.WAIT_TIMEOUT


@pytest.mark.asyncio
async def test_admitted_worker_browser_descendants_end_on_owner_death(tmp_path: Path) -> None:
    """Real private admission precedes Chromium; native object identities prove the observed cut."""
    import win32api
    import win32event

    owner = await _launch_browser_owner(tmp_path, "admitted-browser-owner")
    try:
        parent, rights, _ = await _hold_runtime_parent(owner)
        await _await_lease_acknowledgement(owner)
        admission = await _hold_admitted_worker(owner, tmp_path, parent, rights, 0)
        await _hold_browser_job(owner, tmp_path, admission, rights)
        win32api.TerminateProcess(owner.handles[admission.runtime_pid], 23)
        await asyncio.wait_for(owner.process.wait(), timeout=HANG_GUARD_SECONDS)
        # These are the same held native objects, observed dead before the
        # cleanup owner can issue a graceful worker close or release a handle.
        for handle in owner.handles.values():
            assert win32event.WaitForSingleObject(handle, 5000) == win32event.WAIT_OBJECT_0
    finally:
        await close_async_resources(
            owner, task_name="windows-admitted-browser-fixture-close", primary_error=sys.exception()
        )
    assert owner.stderr == b""


class _WindowsHostRetirement(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    runtime_pid: int
    worker_pid: int
    owner_lost: bool
    replacement_started: bool
    lease_suspended: bool
    profile_retained: bool
    server_running: bool
    stop_requested: bool


async def _await_descendant_retirement(
    owner: _WindowsBrowserFixture, admission: _WindowsBrowserAdmission, parent_handle: int
) -> list[int]:
    import win32event

    deadline = time.monotonic() + HANG_GUARD_SECONDS
    descendant_handles = [handle for pid, handle in owner.handles.items() if pid != admission.runtime_pid]
    while any(win32event.WaitForSingleObject(handle, 0) != win32event.WAIT_OBJECT_0 for handle in descendant_handles):
        assert time.monotonic() < deadline, "idle worker death did not retire its observed descendants"
        assert win32event.WaitForSingleObject(parent_handle, 0) == win32event.WAIT_TIMEOUT
        await asyncio.sleep(0.02)
    return descendant_handles


@pytest.mark.asyncio
async def test_idle_admitted_worker_death_retires_browser_without_frontend_request(tmp_path: Path) -> None:
    """The real host poll retires an idle lost worker; native objects die before cleanup."""
    import win32api
    import win32con
    import win32event

    owner = await _launch_browser_owner(tmp_path, "host-browser-owner")
    primary: BaseException | None = None
    try:
        parent, rights, parent_handle = await _hold_runtime_parent(owner)
        await _await_lease_acknowledgement(owner)
        admission = await _hold_admitted_worker(owner, tmp_path, parent, rights, win32con.PROCESS_TERMINATE)
        await _hold_browser_job(owner, tmp_path, admission, rights)
        win32api.TerminateProcess(owner.handles[admission.worker_pid], 23)
        # No command or frontend request follows the kill. The original host's
        # independent poll must contain the scope while its native parent lives.
        descendant_handles = await _await_descendant_retirement(owner, admission, parent_handle)
        retired = await _windows_fixture_record(tmp_path / "windows-host-retired.json", _WindowsHostRetirement, owner)
        assert retired.runtime_pid == admission.runtime_pid and retired.worker_pid == admission.worker_pid
        # A lost worker suspends its profile's leases under a keyless replacement; the profile stays hosted.
        assert retired.owner_lost and retired.replacement_started and retired.lease_suspended
        assert retired.profile_retained and retired.server_running and not retired.stop_requested
        assert win32event.WaitForSingleObject(parent_handle, 0) == win32event.WAIT_TIMEOUT
        assert owner.process.returncode is None
        assert all(
            win32event.WaitForSingleObject(handle, 0) == win32event.WAIT_OBJECT_0 for handle in descendant_handles
        )
    except BaseException as error:
        primary = error
        raise
    finally:
        await close_async_resources(owner, task_name="windows-admitted-browser-fixture-close", primary_error=primary)
    assert owner.stderr == b""
