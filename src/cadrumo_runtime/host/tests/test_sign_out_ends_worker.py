"""Signing out ends the profile's worker and every process it started; an operation in flight keeps it.

The installed runtime server, its connection service, the profile workers and
the profiles' custody are real. The native login the runtime observes and the
native secret store are ports held by the test. Processes are identified by
process id and creation time, so a reused id never counts as the same process.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import psutil
import pytest

from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.user_profile.profile_operation_contracts import ProfileFieldMutationOperationRequest
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.domain.user_profile.setup_answers import PROFILE_OUTPUT_LANGUAGE_PATH

from ...adapters.tests.profile_worker_support import PROFILE_INPUT
from ..profile_connections import RuntimeProfileConnections
from ..profile_host import RuntimeProfileHost
from .test_profile_worker_operations import profile_baseline
from .test_runtime_password_rotation import native_runtime, runtime_password_rotation_fresh_client

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires real native Windows profile workers"),
    pytest.mark.usefixtures("authority_operation"),
]

_ENDED_WITHIN_SECONDS = 30.0

type ProcessIdentity = tuple[int, float]


def _identity(process: psutil.Process) -> ProcessIdentity:
    return int(process.pid), float(process.create_time())


def _alive(identity: ProcessIdentity) -> bool:
    pid, created = identity
    try:
        process = psutil.Process(pid)
        return float(process.create_time()) == created and str(process.status()) != str(psutil.STATUS_ZOMBIE)
    except psutil.NoSuchProcess:
        return False


def _worker_tree(host: RuntimeProfileHost) -> tuple[ProcessIdentity, tuple[ProcessIdentity, ...]]:
    """The signed-in worker and every process under it, waiting for its KDF child to start."""
    worker = psutil.Process(host.owner.operation_worker()._process.pid)
    deadline = time.monotonic() + _ENDED_WITHIN_SECONDS
    while not (children := worker.children(recursive=True)) and time.monotonic() < deadline:
        time.sleep(0.1)
    return _identity(worker), tuple(_identity(child) for child in children)


def _ended(identities: tuple[ProcessIdentity, ...]) -> bool:
    deadline = time.monotonic() + _ENDED_WITHIN_SECONDS
    while any(_alive(identity) for identity in identities):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    return True


@pytest.fixture
def connections(monkeypatch: pytest.MonkeyPatch) -> list[RuntimeProfileConnections]:
    """Hold the connection service the runtime under test composes."""
    held: list[RuntimeProfileConnections] = []
    original = RuntimeProfileConnections.prepare_registry

    def prepare(self: RuntimeProfileConnections) -> object:
        held.append(self)
        return original(self)

    monkeypatch.setattr(RuntimeProfileConnections, "prepare_registry", prepare)
    return held


def test_signing_out_ends_the_worker_and_its_kdf_child_and_the_next_sign_in_starts_fresh(
    tmp_path: Path, connections: list[RuntimeProfileConnections]
) -> None:
    with (
        native_runtime(tmp_path) as (profile_id, _other, launch, _installation_id, _root),
        runtime_password_rotation_fresh_client(launch, profile_id) as person,
    ):
        person.login_password(bytearray(PROFILE_INPUT.encode()))
        host = connections[0]._profiles[profile_id]
        worker, children = _worker_tree(host)
        assert children, "the signed-in worker started no KDF child"

        person.human_sign_out()

        assert _ended((worker, *children)), "the signed-out worker or a process it started is still running"
        # The empty successor holds no worker until a sign-in starts one.
        assert not host.owner.signed_in

        person.login_password(bytearray(PROFILE_INPUT.encode()))
        assert person.status().status.connected
        fresh, _ = _worker_tree(connections[0]._profiles[profile_id])
        assert fresh != worker and _alive(fresh)


def test_an_operation_in_flight_at_sign_out_keeps_its_worker_and_its_open_journal(
    tmp_path: Path, connections: list[RuntimeProfileConnections]
) -> None:
    with native_runtime(tmp_path) as (profile_id, _other, launch, _installation_id, root):
        expected_revision, expected_digest = profile_baseline(profile_id)
        with runtime_password_rotation_fresh_client(launch, profile_id) as person:
            person.login_password(bytearray(PROFILE_INPUT.encode()))
            host = connections[0]._profiles[profile_id]
            worker, _ = _worker_tree(host)
            request = OperationRequest(
                definition_id="user-profile.field-mutation",
                subject_ref=f"profile:{profile_id}",
                payload=ProfileFieldMutationOperationRequest(
                    profile_id=profile_id,
                    expected_revision=expected_revision,
                    expected_content_digest=expected_digest,
                    path=PROFILE_OUTPUT_LANGUAGE_PATH,
                    value="es",
                ),
                idempotency_key="sign-out-in-flight",
            )
            # Submitted and never started: the operation is in flight until something settles it.
            receipt = (
                host.owner.operation_worker()
                .submit(person.session_id, request, frontend=OperationFrontendProjection.CLI)
                .receipt
            )
            owner = host.owner

            person.human_sign_out()

            # Several lifecycle passes run in this time; none may cut the operation short.
            time.sleep(3)
            assert _alive(worker)
            assert host.owner is owner and not owner.lost
            assert owner.in_flight_operation_count(deadline=time.monotonic() + 5) == 1
            snapshot = asyncio.run(OperationJournalRepository(storage_root=root).load(receipt.operation_id))
            assert snapshot.terminal_condition is None
