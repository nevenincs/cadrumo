"""A client-held receipt key proves a fresh human session over native transport."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Event
from typing import Any
from uuid import UUID, uuid4

import keyring
import pytest
from keyring.errors import KeyringError, PasswordDeleteError

from cadrumo.adapters.persistence.storage.custody import acceleration_keychain
from cadrumo.adapters.persistence.storage.custody.acceleration_receipt import profile_session_path
from cadrumo.adapters.persistence.storage.custody.acceleration_receipt_crypto import profile_session_login_binding
from cadrumo.adapters.persistence.storage.custody.sign_in_generation import SignInGeneration, SignInGenerationCustody
from cadrumo.adapters.persistence.storage.custody.tests.enrollment_support import (
    PROFILE_INPUT,
    AdministrationSubject,
    administration_subject,
)
from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import profile_authority_contexts
from cadrumo.application.user_profile.access_contracts import AccessSession, LoginEligibility
from cadrumo.application.user_profile.login_session import authenticate_profile_candidate
from cadrumo.application.user_profile.session_retirement import SessionRetirementKind
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.core.profile_session import ProfileSessionRefusalReason
from cadrumo.tests.in_memory_keyring import IN_MEMORY_KEYRING, InMemoryKeyring
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.contracts import RefusalCode
from cadrumo_client.contracts.profile_access import (
    AccessRefusal,
    ProfileLogin,
    ProfileStatus,
    SessionRequest,
    SessionsLocked,
)
from cadrumo_client.contracts.session_events import SessionEvent
from cadrumo_client.contracts.sign_in import HumanSignedOut, SignInPresence, SignInStatusReply, SignInStatusRequest
from cadrumo_client.contracts.sign_in_outcomes import ProfileReceiptRefusedError
from cadrumo_client.transport.framing import VerifiedConnection
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError
from cadrumo_client.transport.installation import installation
from cadrumo_client.transport.receipt_proof import borrow_receipt_proof
from cadrumo_client.transport.windows import WindowsEndpoint

from ...adapters.tests.profile_worker_support import owner_id
from ...adapters.tests.retained_server import RetainedRuntimeTransportServer
from ...adapters.windows_session_notifications import WindowsSessionNotifications
from ..profile_connections import RuntimeProfileConnections
from ..session_owner import ProfileWorkerSessionOwner
from .served_runtime import connect_verified
from .test_profile_connections import LoginObservation

# The message and reason codes Windows sends a window registered for session changes.
_WM_WTSSESSION_CHANGE = 0x02B1
_WTS_SESSION_LOCK = 0x7
_WTS_SESSION_UNLOCK = 0x8

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows worker and protected pipes"),
    pytest.mark.usefixtures("authority_operation"),
]


def _login(
    client: VerifiedConnection,
    profile_id: UUID,
    method: str,
    secret: bytearray,
    *,
    frontend: OperationFrontendProjection = OperationFrontendProjection.CLI,
    persist_receipt: bool = False,
) -> ProfileStatus | AccessRefusal:
    request = ProfileLogin.model_validate(
        {
            "request_id": uuid4(),
            "profile_id": profile_id,
            "method": method,
            "frontend": frontend,
            "persist_receipt": persist_receipt,
        }
    )
    # Match the cold registry-publication budget used by the native admission suite.
    result = client.login(request, secret, deadline=time.monotonic() + 75)
    assert secret == bytes(len(secret))
    return result


def _session(client: VerifiedConnection, profile_id: UUID, session_id: UUID, action: str):
    request = SessionRequest.model_validate(
        {"action": action, "request_id": uuid4(), "profile_id": profile_id, "session_id": session_id}
    )
    return client.session(request, deadline=time.monotonic() + 5)


@dataclass(frozen=True)
class _ReceiptRig:
    endpoint: WindowsEndpoint
    profiles: RuntimeProfileConnections
    profile_id: UUID
    native_login: LoginObservation
    api_credential: bytes
    receipt_path: Path
    original_receipt: bytes
    receipt_metadata: dict[str, Any]
    receipt_expiry: datetime
    clients: list[VerifiedConnection]


@dataclass(frozen=True)
class _Retirement:
    """The retirement events one client receives on its verified stream."""

    delivered: Event
    events: list[SessionEvent]


def _publish_receipt(
    enrollment: AdministrationSubject, root: Path, profile_id: UUID, native_login: LoginObservation
) -> tuple[Path, bytes, dict[str, Any], datetime]:
    # The worker's own publication step, run in this process so the
    # receipt key lands in this process's keyring: it binds the
    # receipt to the native login the runtime observes below.
    _, decode = profile_authority_contexts()
    with authenticate_profile_candidate(
        bucket_id=profile_id, passphrase_callback=lambda: PROFILE_INPUT, profile_decode_context=decode
    ) as candidate:
        assert candidate.persist_acceleration_receipt(
            login_id=native_login.login_id,
            binding=enrollment.store.binding,
            sign_in=SignInGenerationCustody(root=root, binding=enrollment.store.binding).establish().current,
        )
    receipt_path = profile_session_path(storage_root=root, profile_id=profile_id)
    original_receipt = receipt_path.read_bytes()
    receipt_metadata = json.loads(original_receipt)
    assert receipt_metadata["login_binding"] == profile_session_login_binding(
        profile_id=profile_id,
        session_id=UUID(receipt_metadata["session_id"]),
        login_id=native_login.login_id,
    )
    receipt_expiry = min(
        datetime.fromisoformat(receipt_metadata["idle_deadline"]),
        datetime.fromisoformat(receipt_metadata["absolute_deadline"]),
    )
    return receipt_path, original_receipt, receipt_metadata, receipt_expiry


def _admit_api_after_invalid_proofs(
    rig: _ReceiptRig,
    api: VerifiedConnection,
    human: VerifiedConnection,
    invalid_api: VerifiedConnection,
    invalid_receipt: VerifiedConnection,
) -> UUID:
    profile_id = rig.profile_id
    presence = human.sign_in_status(
        SignInStatusRequest(request_id=uuid4(), profile_id=profile_id),
        deadline=time.monotonic() + 5,
    )
    assert isinstance(presence, SignInStatusReply)
    assert presence.status.presence is SignInPresence.PRESENT
    assert not rig.profiles._profiles  # Observation must not start a worker.
    assert rig.receipt_path.read_bytes() == rig.original_receipt
    invalid_api_reply = _login(invalid_api, profile_id, "api_key", bytearray(b"x" * 32), persist_receipt=True)
    invalid_receipt_reply = _login(invalid_receipt, profile_id, "receipt", bytearray(b"x" * 32), persist_receipt=True)
    for denied in (invalid_api_reply, invalid_receipt_reply):
        assert isinstance(denied, AccessRefusal)
        assert denied.code is RefusalCode.INVALID_FRAME
    admitted_api = _login(api, profile_id, "api_key", bytearray(rig.api_credential))
    assert isinstance(admitted_api, ProfileStatus) and admitted_api.status.session_id is not None
    assert admitted_api.human_login is None
    return admitted_api.status.session_id


def _resume_with_receipt_proof(
    rig: _ReceiptRig,
    api: VerifiedConnection,
    human: VerifiedConnection,
    stranger: VerifiedConnection,
    api_id: UUID,
) -> ProfileStatus:
    profile_id, receipt_metadata = rig.profile_id, rig.receipt_metadata
    # A copied session UUID and a frontend label cannot stand in for the receipt key.
    copied = _session(stranger, profile_id, api_id, "session_status")
    assert isinstance(copied, AccessRefusal)
    wrong = bytearray(b"\x00" * 32)
    with borrow_receipt_proof(profile_id=profile_id) as proof:
        assert bytes(proof) != bytes(wrong)
        denied = _login(human, profile_id, "receipt", wrong)
        assert isinstance(denied, AccessRefusal)
        assert rig.receipt_path.read_bytes() == rig.original_receipt
        accepted = _login(human, profile_id, "receipt", proof)
        assert isinstance(accepted, ProfileStatus), accepted
    assert proof == bytes(32)
    first_human_id = accepted.status.session_id
    assert first_human_id is not None and first_human_id != api_id
    assert accepted.status.session_expires_at == rig.receipt_expiry
    assert accepted.human_login is not None
    assert accepted.human_login.resumed and accepted.human_login.session_persisted
    assert accepted.human_login.authenticated_at == datetime.fromisoformat(receipt_metadata["issued_at"])
    assert accepted.human_login.idle_deadline == datetime.fromisoformat(receipt_metadata["idle_deadline"])
    assert accepted.human_login.absolute_deadline == datetime.fromisoformat(receipt_metadata["absolute_deadline"])
    assert rig.receipt_path.read_bytes() == rig.original_receipt
    assert isinstance(_session(api, profile_id, api_id, "session_status"), ProfileStatus)
    return accepted


def _relock_and_resume_again(
    rig: _ReceiptRig,
    api: VerifiedConnection,
    human: VerifiedConnection,
    stranger: VerifiedConnection,
    api_id: UUID,
    accepted: ProfileStatus,
) -> tuple[UUID, _Retirement]:
    profile_id = rig.profile_id
    first_human_id = accepted.status.session_id
    assert first_human_id is not None
    locked = _session(human, profile_id, first_human_id, "session_lock")
    assert isinstance(locked, SessionsLocked) and locked.session_ids == (first_human_id,)
    assert isinstance(_session(stranger, profile_id, first_human_id, "session_status"), AccessRefusal)
    with borrow_receipt_proof(profile_id=profile_id) as fresh_proof:
        second = _login(stranger, profile_id, "receipt", fresh_proof)
        assert isinstance(second, ProfileStatus), second
    assert fresh_proof == bytes(32)
    second_human_id = second.status.session_id
    assert second_human_id is not None and second_human_id != first_human_id
    retirement = _Retirement(Event(), [])

    def observe(event: object) -> None:
        if isinstance(event, SessionEvent) and event.session_id == second_human_id:
            retirement.events.append(event)
            retirement.delivered.set()

    stranger.subscribe_session_events(observe)
    assert second.status.session_expires_at == accepted.status.session_expires_at
    assert second.human_login == accepted.human_login
    assert rig.receipt_path.read_bytes() == rig.original_receipt
    assert isinstance(_session(api, profile_id, api_id, "session_status"), ProfileStatus)
    return second_human_id, retirement


def _observe_logout_without_revocation(
    rig: _ReceiptRig, holder: VerifiedConnection, human_id: UUID, retirement: _Retirement
) -> None:
    host = rig.profiles._profiles[rig.profile_id]
    native_login = rig.native_login
    with host.guard:
        # An unknown state is no evidence of logout.
        native_login.active, native_login.unattended = False, LoginEligibility.UNKNOWN
        assert host.observe_human_logout() == ()
        assert rig.receipt_path.read_bytes() == rig.original_receipt
        native_login.active, native_login.unattended = True, None
        original_logins = host._logins
        unrelated = LoginObservation(owner_id(), login_id="other-login", active=False)
        host._logins = lambda: (unrelated,)
        try:
            assert host.observe_human_logout() == ()
            assert rig.receipt_path.read_bytes() == rig.original_receipt
        finally:
            host._logins = original_logins
    # Neither observation retired the human session or reached its client.
    assert not retirement.delivered.wait(0.5) and retirement.events == []
    status = _session(holder, rig.profile_id, human_id, "session_status")
    assert isinstance(status, ProfileStatus) and status.status.denial is None, status


def _screen_lock_changes_nothing(
    rig: _ReceiptRig, api: VerifiedConnection, holder: VerifiedConnection, api_id: UUID, human_id: UUID
) -> None:
    """Windows reports a lock and an unlock while lifecycle passes run; no session, sign-in or key moves."""
    import win32gui

    changes = rig.profiles._login_changes
    notifications = WindowsSessionNotifications(rig.profiles.os_session_changed)
    assert notifications.start(), "this logon refused session notifications"
    try:
        for reason in (_WTS_SESSION_LOCK, _WTS_SESSION_UNLOCK):
            win32gui.PostMessage(notifications._window, _WM_WTSSESSION_CHANGE, reason, 1)
            rig.profiles.poll()
        time.sleep(0.5)
        rig.profiles.poll()
    finally:
        notifications.close()
    assert rig.profiles._login_changes == changes, "a screen lock or unlock woke a lifecycle pass"
    for client, session_id in ((holder, human_id), (api, api_id)):
        status = _session(client, rig.profile_id, session_id, "session_status")
        assert isinstance(status, ProfileStatus) and status.status.denial is None, status
        assert status.status.session_id == session_id
    assert rig.receipt_path.read_bytes() == rig.original_receipt
    presence = holder.sign_in_status(
        SignInStatusRequest(request_id=uuid4(), profile_id=rig.profile_id), deadline=time.monotonic() + 5
    )
    assert isinstance(presence, SignInStatusReply) and presence.status.presence is SignInPresence.PRESENT


def _revoke_by_sign_out(rig: _ReceiptRig, stranger: VerifiedConnection, second_human_id: UUID) -> None:
    revoked = _session(stranger, rig.profile_id, second_human_id, "human_sign_out")
    assert isinstance(revoked, HumanSignedOut), revoked
    assert second_human_id in revoked.session_ids
    assert revoked.receipt_removed and revoked.keychain_removed
    assert revoked.automation_enabled is True
    # The issued key is not tied to the sign-in, so automation access remains.
    assert revoked.automation_access_remains is True


def _revoke_by_logout(rig: _ReceiptRig, second_human_id: UUID) -> None:
    host = rig.profiles._profiles[rig.profile_id]
    with host.guard:
        rig.native_login.active = False
        retired = host.observe_human_logout()
        assert second_human_id in retired
        assert host.observe_human_logout() == ()
        rig.profiles._retired(retired)
        rig.native_login.active = True


def _lock_down(rig: _ReceiptRig) -> None:
    host = rig.profiles._profiles[rig.profile_id]
    with host.guard:
        current = host.profile_lock_state()
        host.set_profile_lock(generation=current.generation + 1, locked=True)
        assert host.profile_lock_state().globally_locked


def _revoke_and_refuse_stale_proof(
    rig: _ReceiptRig,
    api: VerifiedConnection,
    human: VerifiedConnection,
    stranger: VerifiedConnection,
    api_id: UUID,
    second_human_id: UUID,
    retirement: _Retirement,
    revocation: str,
) -> None:
    profile_id = rig.profile_id
    with borrow_receipt_proof(profile_id=profile_id) as stale_proof:
        if revocation == "sign_out":
            _revoke_by_sign_out(rig, stranger, second_human_id)
        elif revocation == "lock_down":
            _lock_down(rig)
        else:
            _revoke_by_logout(rig, second_human_id)
        assert retirement.delivered.wait(5), "idle client must receive retirement on its verified stream"
        (event,) = retirement.events
        if revocation == "logout":
            # Positive logout evidence revokes, always for the one reason.
            assert event.reason is AccessDenialCode.OS_SESSION_UNAVAILABLE
            assert event.event is SessionRetirementKind.REVOKED
        elif revocation == "lock_down":
            assert event.reason is AccessDenialCode.PROFILE_LOCKED
            assert event.event is SessionRetirementKind.PROFILE_LOCKED
        assert not rig.receipt_path.exists()
        stale = _login(human, profile_id, "receipt", stale_proof)
        assert isinstance(stale, AccessRefusal)
        assert stale.sign_in is not None and stale.sign_in.reason == "absent"
    if revocation != "lock_down":
        # Lock-down is a fence on the whole profile; the other two end only the sign-in.
        assert isinstance(_session(api, profile_id, api_id, "session_status"), ProfileStatus)
    absent = human.sign_in_status(
        SignInStatusRequest(request_id=uuid4(), profile_id=profile_id),
        deadline=time.monotonic() + 5,
    )
    assert isinstance(absent, SignInStatusReply)
    assert absent.status.presence is SignInPresence.ABSENT


def _refuse_retired_and_api_upgrade(
    rig: _ReceiptRig, api: VerifiedConnection, stranger: VerifiedConnection, second_human_id: UUID
) -> None:
    profile_id = rig.profile_id
    stranger.close()
    replacement = connect_verified(rig.endpoint)
    rig.clients.append(replacement)
    assert isinstance(_session(replacement, profile_id, second_human_id, "session_status"), AccessRefusal)
    # An API-authenticated connection has no human upgrade by session identity or frontend alone.
    api_upgrade = _login(api, profile_id, "receipt", bytearray(b"\x00" * 32))
    assert isinstance(api_upgrade, AccessRefusal)


@pytest.mark.parametrize("revocation", ["sign_out", "logout", "lock_down"])
def test_receipt_proof_reenters_without_password_or_api_promotion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, revocation: str
) -> None:
    root = tmp_path / "cadrumo-storage"
    root.mkdir()
    endpoint = WindowsEndpoint(storage_root=root)
    installation_state = installation(
        storage_root=root, os_owner_id=owner_id(), storage_identity=endpoint.storage_identity
    )
    prior_keyring = keyring.get_keyring()
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", IN_MEMORY_KEYRING)
    store = InMemoryKeyring()
    keyring.set_keyring(store)
    # The backend's priority was fixed when collection imported it, before the
    # selection above, so the receipt writer's usability probe would refuse it.
    # Hand the writer the same selected store directly.
    monkeypatch.setattr(
        acceleration_keychain, "acceleration_keychain_keyring", lambda: (store, KeyringError, PasswordDeleteError)
    )
    try:
        with administration_subject(
            tmp_path, os_owner_id=owner_id(), installation_id=installation_state.installation_id
        ) as enrollment:
            request_id = uuid4()
            enrollment.service.request(request_id, enrollment.proposal)
            enrollment.approve(request_id)
            record = enrollment.store.enrollment_state().requests[0]
            api_credential = enrollment.owner.delivery.endpoint.possession(record)
            assert api_credential is not None
            profile_id = enrollment.store.binding.profile_id
            close_active_bucket_session()
            native_login = LoginObservation(owner_id())
            receipt_path, original_receipt, receipt_metadata, receipt_expiry = _publish_receipt(
                enrollment, root, profile_id, native_login
            )

            stop, boot = Event(), uuid4()
            profiles = RuntimeProfileConnections(
                storage_root=root,
                storage_identity=endpoint.storage_identity,
                runtime_boot_id=boot,
                stop=stop,
                capture_login=lambda _channel: native_login,
                secret_store=lambda: enrollment.native,
            )
            profiles.prepare_registry()
            server = RetainedRuntimeTransportServer(
                endpoint, product_version="test", stop=stop, profiles=profiles, boot_id=boot
            )
            clients: list[VerifiedConnection] = []
            rig = _ReceiptRig(
                endpoint,
                profiles,
                profile_id,
                native_login,
                api_credential.get_secret_value(),
                receipt_path,
                original_receipt,
                receipt_metadata,
                receipt_expiry,
                clients,
            )
            with ThreadPoolExecutor(max_workers=1) as pool:
                running = pool.submit(server.serve)
                try:
                    assert server.ready.wait(3)
                    api, human, stranger, invalid_api, invalid_receipt = (connect_verified(endpoint) for _ in range(5))
                    clients.extend((api, human, stranger, invalid_api, invalid_receipt))
                    api_id = _admit_api_after_invalid_proofs(rig, api, human, invalid_api, invalid_receipt)
                    accepted = _resume_with_receipt_proof(rig, api, human, stranger, api_id)
                    second_human_id, retirement = _relock_and_resume_again(rig, api, human, stranger, api_id, accepted)
                    _screen_lock_changes_nothing(rig, api, stranger, api_id, second_human_id)
                    _observe_logout_without_revocation(rig, stranger, second_human_id, retirement)
                    _revoke_and_refuse_stale_proof(
                        rig, api, human, stranger, api_id, second_human_id, retirement, revocation
                    )
                    _refuse_retired_and_api_upgrade(rig, api, stranger, second_human_id)
                finally:
                    for client in clients:
                        client.close()
                    stop.set()
                    running.result(timeout=15)
                    endpoint.close()
    finally:
        keyring.set_keyring(prior_keyring)


_KEYCHAIN_WORKER = """
# The real profile worker, given a usable keychain. The OS credential store
# refuses this logon session, and the worker environment drops PYTHON*
# variables, so the receipt writer is handed an in-process store instead.
from keyring.errors import KeyringError, PasswordDeleteError

from cadrumo.adapters.persistence.storage.custody import acceleration_keychain
from cadrumo_runtime.host.worker import run
from cadrumo.tests.in_memory_keyring import InMemoryKeyring

_store = InMemoryKeyring()
acceleration_keychain.acceleration_keychain_keyring = lambda: (_store, KeyringError, PasswordDeleteError)
raise SystemExit(run())
"""


def test_password_login_mints_its_receipt_only_after_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "cadrumo-storage"
    root.mkdir()
    worker_script = tmp_path / "keychain_worker.py"
    worker_script.write_text(_KEYCHAIN_WORKER, encoding="utf-8")
    endpoint = WindowsEndpoint(storage_root=root)
    installation_state = installation(
        storage_root=root, os_owner_id=owner_id(), storage_identity=endpoint.storage_identity
    )
    store = InMemoryKeyring()
    # Storage teardown deletes receipts through this process's writer.
    monkeypatch.setattr(
        acceleration_keychain, "acceleration_keychain_keyring", lambda: (store, KeyringError, PasswordDeleteError)
    )
    after_bind: list[Callable[[], None]] = []
    after_capture: list[Callable[[], object]] = []
    captured: list[SignInGeneration | None] = []
    bind_human = ProfileWorkerSessionOwner.bind_human
    capture_human_sign_in = ProfileWorkerSessionOwner.capture_human_sign_in

    def bind_then_fault(owner: ProfileWorkerSessionOwner, session: AccessSession) -> None:
        bind_human(owner, session)
        while after_bind:
            after_bind.pop()()

    with administration_subject(
        tmp_path, os_owner_id=owner_id(), installation_id=installation_state.installation_id
    ) as enrollment:
        profile_id = enrollment.store.binding.profile_id
        sign_in = SignInGenerationCustody(root=root, binding=enrollment.store.binding)
        receipt_path = profile_session_path(storage_root=root, profile_id=profile_id)

        def capture_then_fault(owner: ProfileWorkerSessionOwner, session_id: UUID) -> bool:
            # Publication precedes the capture, and nothing is minted before either.
            assert not receipt_path.exists()
            pending = capture_human_sign_in(owner, session_id)
            captured.append(sign_in.observe().current)
            while after_capture:
                after_capture.pop()()
            return pending

        monkeypatch.setattr(ProfileWorkerSessionOwner, "bind_human", bind_then_fault)
        monkeypatch.setattr(ProfileWorkerSessionOwner, "capture_human_sign_in", capture_then_fault)
        close_active_bucket_session()
        native_login = LoginObservation(owner_id())

        def log_out() -> None:
            native_login.active = False

        stop, boot = Event(), uuid4()
        profiles = RuntimeProfileConnections(
            storage_root=root,
            storage_identity=endpoint.storage_identity,
            runtime_boot_id=boot,
            stop=stop,
            capture_login=lambda _channel: native_login,
            secret_store=lambda: enrollment.native,
            worker_script=worker_script,
        )
        profiles.prepare_registry()
        server = RetainedRuntimeTransportServer(
            endpoint, product_version="test", stop=stop, profiles=profiles, boot_id=boot
        )
        clients: list[VerifiedConnection] = []

        def password_login() -> ProfileStatus | AccessRefusal:
            client = connect_verified(endpoint)
            clients.append(client)
            return _login(client, profile_id, "password", bytearray(PROFILE_INPUT.encode()), persist_receipt=True)

        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(server.serve)
            try:
                assert server.ready.wait(3)

                # Publication refused after binding: no capture, no receipt.
                after_bind.append(log_out)
                refused = password_login()
                assert isinstance(refused, AccessRefusal), refused
                assert captured == [] and not receipt_path.exists()
                assert sign_in.observe().current is None
                native_login.active = True

                # Retired between publication and mint: the generation exists, the receipt does not.
                after_capture.append(log_out)
                retired = password_login()
                assert isinstance(retired, AccessRefusal), retired
                assert len(captured) == 1 and captured[0] is not None
                assert not receipt_path.exists()
                native_login.active = True

                # A sign-out generation advance between publication and mint: the session
                # stays published, but no receipt carries the revoked generation.
                after_capture.append(sign_in.advance)
                advanced = password_login()
                assert isinstance(advanced, ProfileStatus), advanced
                assert advanced.human_login is not None and not advanced.human_login.session_persisted
                assert not receipt_path.exists()
                assert sign_in.observe().current != captured[-1]

                minted = password_login()
                assert isinstance(minted, ProfileStatus), minted
                assert minted.human_login is not None and minted.human_login.session_persisted
                stamped = captured[-1]
                assert stamped is not None and sign_in.observe().current == stamped
                metadata = json.loads(receipt_path.read_bytes())
                assert metadata["sign_in_lineage"] == str(stamped.lineage)
                assert metadata["sign_in_generation"] == stamped.generation
                assert metadata["login_binding"] == profile_session_login_binding(
                    profile_id=profile_id,
                    session_id=UUID(metadata["session_id"]),
                    login_id=native_login.login_id,
                )
                session_id = minted.status.session_id
                assert session_id is not None
                assert isinstance(_session(clients[-1], profile_id, session_id, "session_status"), ProfileStatus)
            finally:
                for client in clients:
                    client.close()
                stop.set()
                running.result(timeout=15)
                endpoint.close()


@pytest.mark.parametrize("case", ["login_mismatch", "generation_changed"])
def test_a_receipt_bound_elsewhere_is_refused_typed_and_deleted_by_the_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    root = tmp_path / "cadrumo-storage"
    root.mkdir()
    worker_script = tmp_path / "keychain_worker.py"
    worker_script.write_text(_KEYCHAIN_WORKER, encoding="utf-8")
    endpoint = WindowsEndpoint(storage_root=root)
    installation_state = installation(
        storage_root=root, os_owner_id=owner_id(), storage_identity=endpoint.storage_identity
    )
    # The client's proof store. The worker runs with its own, so a keychain
    # half that survives here shows this process deleted nothing.
    store = InMemoryKeyring()
    monkeypatch.setattr(
        acceleration_keychain, "acceleration_keychain_keyring", lambda: (store, KeyringError, PasswordDeleteError)
    )
    with administration_subject(
        tmp_path, os_owner_id=owner_id(), installation_id=installation_state.installation_id
    ) as enrollment:
        profile_id = enrollment.store.binding.profile_id
        sign_in = SignInGenerationCustody(root=root, binding=enrollment.store.binding)
        close_active_bucket_session()
        native_login = LoginObservation(owner_id())
        _, decode = profile_authority_contexts()
        with authenticate_profile_candidate(
            bucket_id=profile_id, passphrase_callback=lambda: PROFILE_INPUT, profile_decode_context=decode
        ) as candidate:
            assert candidate.persist_acceleration_receipt(
                login_id="another-desktop-login" if case == "login_mismatch" else native_login.login_id,
                binding=enrollment.store.binding,
                sign_in=sign_in.establish().current,
            )
        if case == "generation_changed":
            sign_in.advance()
        receipt_path = profile_session_path(storage_root=root, profile_id=profile_id)
        session_id = json.loads(receipt_path.read_bytes())["session_id"]
        account = (acceleration_keychain.PROFILE_SESSION_KEYCHAIN_SERVICE, f"{profile_id}:{session_id}")
        assert store.get_password(*account) is not None

        stop, boot = Event(), uuid4()
        profiles = RuntimeProfileConnections(
            storage_root=root,
            storage_identity=endpoint.storage_identity,
            runtime_boot_id=boot,
            stop=stop,
            capture_login=lambda _channel: native_login,
            secret_store=lambda: enrollment.native,
            worker_script=worker_script,
        )
        profiles.prepare_registry()
        server = RetainedRuntimeTransportServer(
            endpoint, product_version="test", stop=stop, profiles=profiles, boot_id=boot
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(server.serve)
            clients: list[FrontendClient] = []
            try:
                assert server.ready.wait(3)
                client = FrontendClient(
                    connect_verified(endpoint), profile_id=profile_id, frontend=OperationFrontendProjection.CLI
                )
                clients.append(client)
                with pytest.raises(ProfileReceiptRefusedError) as refused:
                    client.resume_receipt()
                # The runtime's typed denial reaches the client as a receipt refusal.
                assert refused.value.reason is ProfileSessionRefusalReason.ABSENT
                assert refused.value.binding is not None and refused.value.binding.value == case
                cause = refused.value.__cause__
                assert isinstance(cause, FrontendRefusedError)
                assert cause.reason == AccessDenialCode.AUTHENTICATION_REQUIRED.value
                # The worker deleted the receipt; the client deleted nothing.
                assert not receipt_path.exists()
                assert store.get_password(*account) is not None
            finally:
                for opened in clients:
                    opened.close()
                stop.set()
                running.result(timeout=15)
                endpoint.close()
