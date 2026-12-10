"""The runtime names every stage at which it closes a worker connection before any reply.

A worker sees such a close only as a lost channel, so the runtime's event is
the one account of where it happened, what bound applied and how long it took.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from cadrumo.application.user_profile.access_contracts import ProfileAccessBinding
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.core.time.clock import now
from cadrumo.tests.log_records import delivered_records
from cadrumo_client.contracts.access_refusals import AccessAllowed, AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import (
    AccessAction,
    Availability,
    OperationAccessPolicy,
    OperationAccessRequest,
)
from cadrumo_client.contracts.model_runs import ModelRunOutcome
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity
from cadrumo_client.transport.windows_process import WindowsProcessScope
from cadrumo_runtime.contracts.worker_authorization import (
    WorkerAuthorityRequest,
    WorkerAuthorizationRequest,
    WorkerModelRun,
)

from .. import worker_authorization
from ..worker_authorization import WorkerAuthorizationServer
from .profile_worker_support import owner_id
from .worker_authority_support import UnavailableApprovalAuthority
from .worker_authorization_close_fixture import CloseSeed, CloseStage

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_inbound_adapter,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native job/pipe effect fencing"),
]

_EVENT = "profile_worker_authority_connection_closed"


class Owner(UnavailableApprovalAuthority):
    """Admits nothing in these tests: every close happens before a request reaches the owner."""

    def __init__(self) -> None:
        self.admitted = 0

    @contextmanager
    def authorize(self, request: WorkerAuthorityRequest) -> Generator[AccessAllowed]:
        self.admitted += 1
        yield AccessAllowed(
            profile_id=request.request.profile_id,
            session_id=request.session_id,
            expires_at=now() + timedelta(seconds=300),
        )

    def operations_advanced(
        self, operation_ids: tuple[str, ...], *, records_changed: bool = False, settled: tuple[str, ...] = ()
    ) -> None:
        return None

    def model_run(
        self, authority: WorkerAuthorizationRequest, command: WorkerModelRun, body: bytearray
    ) -> tuple[ModelRunOutcome, bytearray]:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)


def _seed(stage: CloseStage) -> CloseSeed:
    identity = ProfileWorkerIdentity(
        worker_id=uuid4(),
        runtime_boot_id=uuid4(),
        binding=ProfileAccessBinding(
            profile_id=uuid4(), installation_id=uuid4(), os_owner_id=owner_id(), custody_generation=1, dek_epoch=uuid4()
        ),
    )
    definition_id = "user-profile.field-mutation"
    request = WorkerAuthorizationRequest(
        request_id=uuid4(),
        connection_id=uuid4(),
        session_id=uuid4(),
        operation_id="a" * 64,
        request=OperationAccessRequest(
            profile_id=identity.binding.profile_id,
            definition_id=definition_id,
            action=AccessAction.START,
            frontend=OperationFrontendProjection.CLI,
            periods=frozenset(),
            period_independent=True,
            destination_id=uuid4(),
        ),
        policy=OperationAccessPolicy(
            definition_id=definition_id,
            definition_contract_digest="b" * 64,
            actions=frozenset({AccessAction.START}),
            disclosures=frozenset(),
            periods=None,
            allow_period_independent=True,
            backend=Availability.AVAILABLE,
            published_authority=Availability.AVAILABLE,
            provider=Availability.NOT_REQUIRED,
            transaction_authority_required=False,
        ),
    )
    return CloseSeed(identity=identity, request=request, parent_pid=os.getpid(), stage=stage)


def _wait(path: Path, process_handle: int, timeout: float = 60.0) -> None:
    import win32event

    deadline = time.monotonic() + timeout
    while not path.exists():
        if win32event.WaitForSingleObject(process_handle, 0) == win32event.WAIT_OBJECT_0:
            assert path.exists(), f"child ended before {path.name}"
        assert time.monotonic() < deadline, f"no {path.name}"
        time.sleep(0.01)


@pytest.mark.parametrize(
    ("stage", "budget", "reason"),
    [
        ("slot_wait", 5.0, "runtime_timeout"),
        ("handshake", 5.0, "runtime_timeout"),
        ("incarnation_check", None, "runtime_peer_untrusted"),
        ("envelope_read", 5.0, "runtime_timeout"),
    ],
)
def test_each_unanswered_close_names_its_stage_bound_and_elapsed_time(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, stage: CloseStage, budget: float | None, reason: str
) -> None:
    import win32api

    caplog.set_level(logging.DEBUG, logger=worker_authorization.__name__)
    seed = _seed(stage)
    (tmp_path / "seed.json").write_text(seed.model_dump_json(), encoding="utf-8")
    scope = WindowsProcessScope()
    owner = Owner()
    owned = [True]
    contained: list[int] = []
    handles: list[int] = []
    servers: list[WorkerAuthorizationServer] = []
    try:
        process = scope.launch(
            executable=Path(sys.executable),
            arguments=("-I", "-m", "cadrumo_runtime.adapters.tests.worker_authorization_close_fixture", str(tmp_path)),
            directory=tmp_path,
            environment=os.environ.copy(),
        )
        launcher = win32api.OpenProcess(0x100000 | 0x1000, False, process.pid)
        handles.append(launcher)
        _wait(tmp_path / "worker.pid", launcher)
        worker_pid = int((tmp_path / "worker.pid").read_text(encoding="ascii"))
        worker = win32api.OpenProcess(0x100000 | 0x1000, False, worker_pid)
        handles.append(worker)

        def contain() -> None:
            contained.append(1)
            scope.terminate()

        server = WorkerAuthorizationServer(
            identity=seed.identity,
            root=tmp_path,
            process_id=worker_pid,
            owns_process=lambda pid: owned[0] and pid in scope.active_process_ids(),
            contain=contain,
            owner=owner,
        )
        servers.append(server)
        (tmp_path / "listening").write_text("1", encoding="ascii")
        if stage == "incarnation_check":
            _wait(tmp_path / "connected", worker)
            # The verified worker is no longer the process in the owned job.
            owned[0] = False
            (tmp_path / "changed").write_text("1", encoding="ascii")
        _wait(tmp_path / "closed", worker)

        closes = [record for record in delivered_records(caplog, worker_authorization.__name__) if record.msg == _EVENT]
        assert len(closes) == 1, [record.msg for record in delivered_records(caplog, worker_authorization.__name__)]
        logged = closes[0]
        assert logged.levelno == logging.WARNING
        assert logged.__dict__["stage"] == stage
        assert logged.__dict__["budget_seconds"] == budget
        assert logged.__dict__["reason"] == reason
        elapsed = logged.__dict__["elapsed_seconds"]
        assert isinstance(elapsed, float)
        # A bounded stage closes only once its bound has passed; an unbounded refusal closes at once.
        if budget is None:
            assert elapsed < 5.0
        else:
            assert budget <= elapsed < budget + 5.0
        # Nothing was admitted or outstanding, so nothing was contained and the runtime stays healthy.
        assert owner.admitted == 0
        assert contained == []
        server.require_healthy()
    finally:
        for running in servers:
            running.close()
        scope.terminate()
        for running in servers:
            running.settle()
        for handle in handles:
            win32api.CloseHandle(handle)
