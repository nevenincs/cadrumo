"""A run joins submission, start and observation, each under its own fence, and always answers its receipt."""

from __future__ import annotations

import time
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Timer
from typing import cast
from uuid import UUID, uuid4

import pytest

from cadrumo.application.operations.frontend_projection import OperationPublicProjectionV1
from cadrumo.application.operations.frontend_requests import (
    OperationObservationSuccessV1,
    OperationPublicEventPageV1,
    OperationSubmissionReceiptV1,
)
from cadrumo.application.operations.secret_submission import OperationSecretRequirement
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.core.operations import OperationFrontendProjection, OperationLifecycle
from cadrumo.domain.calculations.registry.tests.published_authority import published_supported_filing_years
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.contracts import ByteChannel, Peer
from cadrumo_client.contracts.login import LoginEvidence, LoginInventory
from cadrumo_client.contracts.operation_access import (
    OperationAcknowledged,
    OperationControl,
    OperationObserve,
    OperationObserved,
    OperationRan,
    OperationRun,
    OperationSubmit,
    OperationSubmitted,
)
from cadrumo_client.contracts.service_access import PeerClass
from cadrumo_client.contracts.transport import ConnectionContext

from .. import profile_connection_operation_run
from ..profile_connection import ProfileConnection
from ..profile_connections import RuntimeProfileConnections
from ..profile_host import RuntimeProfileHost

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_OPERATION = "a" * 64


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _expires() -> datetime:
    return datetime(_anchor_year(), 12, 11, tzinfo=UTC)


class _Login:
    login_id = "synthetic-native-login"
    logout_pushed = True


class _Worker:
    """Stand in for the worker's replies, recording each step and the fences around it."""

    def __init__(self, profiles: RuntimeProfileConnections, profile_id: UUID) -> None:
        self.profiles = profiles
        self.profile_id = profile_id
        self.steps: list[str] = []
        self.held = False
        self.secret_required = False
        self.refuse_start = False
        self.refuse_observe = False
        self.settle_after: float | None = None
        self.lifecycle = OperationLifecycle.TERMINAL

    @contextmanager
    def fence(self) -> Generator[None]:
        assert not self.held, "a step never runs under an earlier step's fence"
        self.held = True
        try:
            yield
        finally:
            self.held = False

    def prepare(
        self, _host: object, connection: ProfileConnection, request: OperationSubmit
    ) -> tuple[OperationSubmitted, object, str]:
        assert not self.held
        self.steps.append("submit")
        requirement = cast(OperationSecretRequirement, object()) if self.secret_required else None
        receipt = OperationSubmissionReceiptV1.model_construct(operation_id=_OPERATION, secret_requirement=requirement)
        reply = OperationSubmitted.model_construct(
            request_id=request.request_id,
            runtime_boot_id=connection.context.runtime_boot_id,
            connection_id=connection.context.connection_id,
            receipt=receipt,
        )
        return reply, "submission-release", _OPERATION

    def authorize(
        self, _host: object, _connection: object, release: object, guard: ExitStack, fresh: str | None
    ) -> datetime:
        self.steps.append(f"authorize:{release}:{fresh is not None}")
        guard.enter_context(self.fence())
        return _expires()

    def reply(
        self,
        _connection: object,
        _host: object,
        _context: object,
        _channel: object,
        request: object,
        **guards: ExitStack,
    ) -> tuple[object, datetime | None]:
        assert not self.held, "worker callbacks need the profile guard, so no fence is held"
        if isinstance(request, OperationControl):
            self.steps.append("start")
            if self.refuse_start:
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
            if self.settle_after is not None:
                settled = (_OPERATION,)
                Timer(
                    self.settle_after, self.profiles._operations_advanced, (self.profile_id, settled, False, settled)
                ).start()
            guards["release_guard"].enter_context(self.fence())
            return OperationAcknowledged.model_construct(operation_id=_OPERATION), _expires()
        assert isinstance(request, OperationObserve)
        self.steps.append("observe")
        if self.refuse_observe:
            raise ProfileAccessRefusedError(AccessDenialCode.DISCLOSURE_DENIED)
        # Only the lifecycle and the anchor the reply checks are read.
        snapshot = OperationObservationSuccessV1.model_construct(
            projection=OperationPublicProjectionV1.model_construct(
                operation_id=_OPERATION, anchor_cursor=1, revision=1, lifecycle=self.lifecycle
            ),
            event_page=OperationPublicEventPageV1.model_construct(operation_id=_OPERATION, anchor_cursor=1, events=()),
        )
        guards["release_guard"].enter_context(self.fence())
        return OperationObserved.model_construct(observation=snapshot), _expires()


def _run_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, settle_wait_ms: int = 0, **worker_state: object
) -> tuple[_Worker, OperationRan, float]:
    profiles = RuntimeProfileConnections(
        storage_root=tmp_path,
        storage_identity="a" * 64,
        runtime_boot_id=uuid4(),
        stop=Event(),
        service_descriptors=(),
        login_inventory=lambda: LoginInventory(logins=(cast(LoginEvidence, _Login()),), complete=True),
    )
    profile_id = uuid4()
    context = ConnectionContext(uuid4(), profiles.boot, Peer(os_owner_id="synthetic-owner", process_id=1))
    profiles.connect_events(context)
    connection = ProfileConnection(
        context=context,
        login=cast(LoginEvidence, _Login()),
        client_id=uuid4(),
        profile_id=profile_id,
        frontend=OperationFrontendProjection.DESKTOP,
        session_id=uuid4(),
        peer_class=PeerClass.DESKTOP_APPLICATION,
    )
    profiles._connections[context.connection_id] = connection
    worker = _Worker(profiles, profile_id)
    for name, value in worker_state.items():
        setattr(worker, name, value)
    monkeypatch.setattr(profile_connection_operation_run, "prepare_operation_projection", worker.prepare)
    monkeypatch.setattr(profile_connection_operation_run, "authorize_operation_release", worker.authorize)
    monkeypatch.setattr(profiles, "_operation_reply", worker.reply)
    assert connection.session_id is not None
    run = OperationRun(
        request_id=uuid4(),
        profile_id=profile_id,
        session_id=connection.session_id,
        definition_id="ledger.add",
        subject_ref=f"profile:{profile_id}",
        payload_json="{}",
        settle_wait_ms=settle_wait_ms,
    )
    began = time.monotonic()
    with ExitStack() as guard:
        ran, expires_at = profiles._operation_run_reply(
            connection,
            cast(RuntimeProfileHost, object()),
            context,
            cast(ByteChannel, object()),
            run,
            release_guard=guard,
        )
        assert worker.held, "the reply is written under the fence of its last step"
        assert expires_at == _expires()
    assert not worker.held
    assert ran.request_id == run.request_id
    assert ran.receipt.operation_id == _OPERATION
    return worker, ran, time.monotonic() - began


def test_a_run_starts_and_observes_once_its_settlement_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker, ran, elapsed = _run_once(tmp_path, monkeypatch, settle_wait_ms=10_000, settle_after=0.05)
    assert ran.started
    assert ran.start_refusal is None
    assert isinstance(ran.observation, OperationObservationSuccessV1)
    assert ran.observation.projection.lifecycle is OperationLifecycle.TERMINAL
    # The report ended the wait long before its bound.
    assert elapsed < 5
    assert worker.steps == ["submit", "authorize:submission-release:True", "start", "observe"]


def test_a_run_whose_operation_needs_a_secret_answers_its_receipt_unstarted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker, ran, _elapsed = _run_once(tmp_path, monkeypatch, secret_required=True)
    assert not ran.started
    assert ran.start_refusal is None
    assert ran.observation is None
    assert worker.steps == ["submit", "authorize:submission-release:True"]


def test_a_refused_start_keeps_the_receipt_and_names_the_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker, ran, _elapsed = _run_once(tmp_path, monkeypatch, refuse_start=True)
    assert not ran.started
    assert ran.start_refusal is AccessDenialCode.OPERATION_DENIED
    assert ran.observation is None
    # The receipt is released under a fresh check, which retires the never-started admission if refused.
    assert worker.steps == [
        "submit",
        "authorize:submission-release:True",
        "start",
        "authorize:submission-release:True",
    ]


def test_a_withheld_observation_leaves_a_started_run_without_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker, ran, _elapsed = _run_once(tmp_path, monkeypatch, refuse_observe=True)
    assert ran.started
    assert ran.observation is None
    assert worker.steps == [
        "submit",
        "authorize:submission-release:True",
        "start",
        "observe",
        "authorize:submission-release:False",
    ]


def test_a_run_still_running_is_observed_running_and_watched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worker, ran, _elapsed = _run_once(tmp_path, monkeypatch, lifecycle=OperationLifecycle.RUNNING)
    assert ran.started
    assert isinstance(ran.observation, OperationObservationSuccessV1)
    assert ran.observation.projection.lifecycle is OperationLifecycle.RUNNING
    # A running first read is taken again once its watch is installed, as an observe frame does.
    assert worker.steps == ["submit", "authorize:submission-release:True", "start", "observe", "observe"]
