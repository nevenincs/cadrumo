"""The runtime announces a sign-out by time to the person's window and service, and says afterwards why it happened."""

from __future__ import annotations

import sys
import time
from datetime import timedelta
from pathlib import Path
from queue import Queue
from threading import Event
from uuid import UUID, uuid4

import pytest

from cadrumo.core.config import load_settings
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.tests.hang_guard import HANG_GUARD_SECONDS
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.profile_access import (
    AccessRefusal,
    HeldWork,
    HeldWorkPhase,
    HeldWorkReport,
    ProfileStatus,
    SessionRequest,
)
from cadrumo_client.contracts.service_access import PeerClass, ServiceConnected
from cadrumo_client.contracts.session_events import ConnectionEvent, SessionEvent, SignInChanged
from cadrumo_client.contracts.sign_in import SignInPresence, SignInStatusRequest
from cadrumo_client.contracts.sign_out_signal import (
    SIGN_OUT_LEAD_SECONDS,
    SignInExpiry,
    SignOutReason,
    SignOutSignal,
)
from cadrumo_client.transport.framing import VerifiedConnection

from ..profile_connections import RuntimeProfileConnections
from .stored_sign_in_runtime import RuntimeWallClock, StoredSignInRuntime, stored_sign_in_runtime
from .test_service_records import service_record_runtime

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows transport and workers"),
    pytest.mark.usefixtures("authority_operation"),
]


def _idle() -> timedelta:
    return timedelta(minutes=load_settings().cadrumo_bucket_default_idle_lock_minutes)


def _pass(profiles: RuntimeProfileConnections) -> None:
    profiles.lifecycle_changed()
    profiles.poll()


def _report(
    connection: VerifiedConnection,
    profile_id: UUID,
    session_id: UUID,
    phase: HeldWorkPhase,
    work: HeldWork = HeldWork.AGENT_RUN,
) -> object:
    return connection.session(
        HeldWorkReport(
            request_id=uuid4(),
            profile_id=profile_id,
            session_id=session_id,
            work=work,
            work_id="synthetic-work",
            phase=phase,
        ),
        deadline=time.monotonic() + HANG_GUARD_SECONDS,
    )


def _signed_in(runtime: StoredSignInRuntime) -> tuple[VerifiedConnection, UUID]:
    connection = runtime.connect()
    admitted = runtime.resume(connection, OperationFrontendProjection.TUI)
    assert isinstance(admitted, ProfileStatus) and admitted.status.session_id is not None, admitted
    return connection, admitted.status.session_id


def _hold_as_desktop(profiles: RuntimeProfileConnections, session_id: UUID) -> None:
    """Give the session's connection the verified class; its evidence has tests of its own.

    The class is written past the connection's own refusal of a second write,
    since only a packaged application can present the evidence that sets it.
    """
    [connection] = [held for held in profiles._connections.values() if held.session_id == session_id]
    connection.__dict__["peer_class"] = PeerClass.DESKTOP_APPLICATION


@pytest.mark.parametrize("work", HeldWork)
def test_only_the_proven_application_reports_held_work_and_its_report_is_no_persons_activity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, work: HeldWork
) -> None:
    with stored_sign_in_runtime(tmp_path, monkeypatch) as runtime:
        connection, session_id = _signed_in(runtime)
        runtime.clock.ahead += _idle() / 2
        before = runtime.lease(session_id).expires_at
        refused = _report(connection, runtime.profile_id, session_id, HeldWorkPhase.STARTED, work)
        assert isinstance(refused, AccessRefusal) and refused.code is AccessDenialCode.PERSON_ACT_REQUIRED
        assert runtime.lease(session_id).expires_at == before

        _hold_as_desktop(runtime.profiles, session_id)
        started = _report(connection, runtime.profile_id, session_id, HeldWorkPhase.STARTED, work)
        assert isinstance(started, ProfileStatus) and started.status.denial is None
        renewed = runtime.lease(session_id).expires_at
        assert renewed > before
        # The stored sign-in follows, as it does for the person's input.
        assert runtime.sign_in(connection).idle_deadline == renewed
        [held] = [item for item in runtime.profiles._connections.values() if item.session_id == session_id]
        assert held.attended_session_id is None
        # Another session's name on this connection is refused.
        stranger = _report(connection, runtime.profile_id, uuid4(), HeldWorkPhase.RUNNING, work)
        assert isinstance(stranger, AccessRefusal) and stranger.code is AccessDenialCode.CONNECTION_MISMATCH


def test_the_window_reads_the_approaching_sign_out_and_then_why_it_happened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with stored_sign_in_runtime(tmp_path, monkeypatch) as runtime:
        connection, session_id = _signed_in(runtime)
        watcher = runtime.connect()
        cued = Event()

        def changed(event: ConnectionEvent) -> None:
            if isinstance(event, SignInChanged):
                cued.set()

        watcher.subscribe_session_events(changed)
        watcher.sign_in_status(
            SignInStatusRequest(request_id=uuid4(), profile_id=runtime.profile_id, watch=True),
            deadline=time.monotonic() + HANG_GUARD_SECONDS,
        )
        assert runtime.sign_in(watcher).sign_out is None
        cued.clear()
        runtime.clock.ahead += (
            runtime.lease(session_id).expires_at - runtime.clock() - timedelta(seconds=SIGN_OUT_LEAD_SECONDS / 2)
        )
        _pass(runtime.profiles)
        assert cued.wait(HANG_GUARD_SECONDS)
        status = runtime.sign_in(watcher)
        assert status.presence is SignInPresence.PRESENT and status.expired is None
        assert status.sign_out is not None and status.sign_out.reason is SignOutReason.IDLE
        assert status.sign_out.deadline == status.idle_deadline

        cued.clear()
        connection.session(
            SessionRequest(
                action="session_activity", request_id=uuid4(), profile_id=runtime.profile_id, session_id=session_id
            ),
            deadline=time.monotonic() + HANG_GUARD_SECONDS,
        )
        assert cued.wait(HANG_GUARD_SECONDS)
        assert runtime.sign_in(watcher).sign_out is None

        ended_session = Event()
        connection.subscribe_session_events(
            lambda event: ended_session.set() if isinstance(event, SessionEvent) else None
        )
        runtime.clock.ahead += _idle() + timedelta(seconds=1)
        _pass(runtime.profiles)
        assert ended_session.wait(HANG_GUARD_SECONDS)
        ended = runtime.sign_in(watcher)
        assert ended.presence is SignInPresence.ABSENT and ended.sign_out is None
        limit = load_settings().cadrumo_bucket_default_idle_lock_minutes
        assert ended.expired == SignInExpiry(reason=SignOutReason.IDLE, limit_minutes=limit)
        # Later passes, which end the signed-out worker, do not forget it.
        _pass(runtime.profiles)
        assert runtime.sign_in(watcher).expired == ended.expired


def test_a_sign_out_the_person_asked_for_names_no_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with stored_sign_in_runtime(tmp_path, monkeypatch) as runtime:
        connection, session_id = _signed_in(runtime)
        runtime.session(connection, session_id, "human_sign_out")
        status = runtime.sign_in(runtime.connect())
        assert status.presence is SignInPresence.ABSENT and status.expired is None


def test_the_attended_service_hears_the_signal_and_its_withdrawal(tmp_path: Path) -> None:
    clock = RuntimeWallClock()
    with service_record_runtime(tmp_path, wall_clock=clock) as runtime:
        service = runtime.connect_service()
        assert isinstance(runtime.admit(service), ServiceConnected)
        assert service.claim() is not None
        signals: Queue[SignOutSignal] = Queue()
        woken = Event()
        service.subscribe_sign_out(signals.put)
        service.subscribe_changes(woken.set)

        # A service can never hold the person's sign-in with a report of its own.
        assert service.lease is not None
        for work in HeldWork:
            refused = _report(
                service.connection, runtime.profile_id, service.lease.session_id, HeldWorkPhase.STARTED, work
            )
            assert isinstance(refused, AccessRefusal) and refused.code is AccessDenialCode.PERSON_ACT_REQUIRED

        clock.ahead += _idle() - timedelta(seconds=SIGN_OUT_LEAD_SECONDS / 2)
        _pass(runtime.profiles)
        approaching = signals.get(timeout=HANG_GUARD_SECONDS)
        assert (approaching.kind, approaching.reason) == ("approaching", SignOutReason.IDLE)
        assert 0 < approaching.seconds_left <= SIGN_OUT_LEAD_SECONDS

        noted = runtime.human.session(
            SessionRequest(
                action="session_activity",
                request_id=uuid4(),
                profile_id=runtime.profile_id,
                session_id=runtime.person_session_id,
            ),
            deadline=time.monotonic() + HANG_GUARD_SECONDS,
        )
        assert isinstance(noted, ProfileStatus) and noted.status.denial is None
        withdrawn = signals.get(timeout=HANG_GUARD_SECONDS)
        assert (withdrawn.kind, withdrawn.signal_id) == ("withdrawn", approaching.signal_id)
