"""A profile worker's key-free warm-up runs ahead of a person's first reads and never stands in their way.

A worker whose profile is watched before sign-in imports its operation families
and builds the models first reads build before the password is typed, so those
reads find them ready. A person admitted before that is done is answered at
once, and what is left goes on once their acts fall quiet. A worker stopped
meanwhile stops cleanly. The proof is the order of the stages in the worker's
own log, not wall-clock thresholds a loaded machine would break.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psutil
import pytest

from cadrumo.adapters.persistence.storage.custody.tests.automation_support import MemoryNativePort
from cadrumo.application.operations.frontend_projection import OperationPublicProjectionV1
from cadrumo.application.operations.frontend_requests import (
    OperationObservationRequestV1,
    OperationObservationSuccessV1,
    OperationResultProjectionRequestV1,
)
from cadrumo.application.operations.subject_reference import expected_operation_subject
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo_client.contracts.operation_access import OperationObserve, OperationObserved, OperationRan, OperationRun
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.installation import installation
from cadrumo_client.transport.windows import WindowsEndpoint
from cadrumo_runtime.adapters.tests.profile_worker_support import PROFILE_INPUT, owner_id, worker_profiles

from .served_runtime import SyntheticLogin, serving_runtime
from .test_supervised_runtime import log_text

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="real native Windows profile workers"),
]

_BUDGET_SECONDS = 120.0
_LINE = re.compile(r"^(\S+Z) \[[A-Z]+\] (\S+): (.*)$")
# The warm-up steps a person's reads would otherwise pay for, in the order the worker takes them.
_WARM_UP_STEPS = ("worker_operation_family_imports", "worker_first_read_models")
_FAILED_STEPS = (
    "worker_operation_family_import_failed",
    "worker_first_read_models_failed",
    "worker_public_calendar_facts_failed",
)


def _run(client: FrontendClient, definition_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Run one read to its end and return its result document."""
    deadline = time.monotonic() + _BUDGET_SECONDS
    contract = client.contract(definition_id, deadline=deadline)
    subject = expected_operation_subject(contract.subject_reference, profile_id=client.profile_id, payload=payload)
    assert subject is not None
    ran = client.operation(
        OperationRun(
            request_id=uuid4(),
            profile_id=client.profile_id,
            session_id=client.session_id,
            definition_id=definition_id,
            subject_ref=subject,
            payload_json=json.dumps(payload),
        ),
        deadline=deadline,
    )
    assert isinstance(ran, OperationRan)
    assert ran.started, ran.start_refusal
    projection = _settled(client, ran.receipt.operation_id)
    assert projection.terminal_condition is not None
    assert projection.terminal_condition.value == "succeeded"
    assert projection.result_ref is not None
    return client.read_result_document(
        OperationResultProjectionRequestV1(
            operation_id=ran.receipt.operation_id,
            terminal_revision=projection.revision,
            definition_contract_digest=projection.definition_contract.definition_contract_digest,
            result_schema=projection.definition_contract.result_schema,
        ),
        timeout=_BUDGET_SECONDS,
    )


def _settled(client: FrontendClient, operation_id: str) -> OperationPublicProjectionV1:
    deadline = time.monotonic() + _BUDGET_SECONDS
    while True:
        observed = client.operation(
            OperationObserve(
                request_id=uuid4(),
                profile_id=client.profile_id,
                session_id=client.session_id,
                observation=OperationObservationRequestV1(operation_id=operation_id, after_cursor=0, page_limit=1),
            ),
            deadline=deadline,
        )
        assert isinstance(observed, OperationObserved)
        assert isinstance(observed.observation, OperationObservationSuccessV1)
        if observed.observation.projection.terminal_condition is not None:
            return observed.observation.projection
        assert time.monotonic() < deadline
        time.sleep(0.02)


def _events(root: Path) -> list[tuple[datetime, str]]:
    """Every logged line's instant and text, in the order they were written."""
    found: list[tuple[datetime, str]] = []
    for line in log_text(root).splitlines():
        matched = _LINE.match(line)
        if matched is not None:
            found.append((datetime.fromisoformat(matched.group(1)), matched.group(3)))
    return sorted(found, key=lambda event: event[0])


def _first(events: list[tuple[datetime, str]], *needles: str) -> datetime | None:
    return next((at for at, text in events if all(needle in text for needle in needles)), None)


def _step_left(events: list[tuple[datetime, str]], step: str) -> datetime | None:
    return _first(events, f"phase={step} ", "transition=leave")


def _await_steps(root: Path, steps: tuple[str, ...]) -> list[tuple[datetime, str]]:
    """Wait until the worker logged the end of every step in ``steps``, and return the log."""
    deadline = time.monotonic() + _BUDGET_SECONDS
    while True:
        events = _events(root)
        if all(_step_left(events, step) is not None for step in steps):
            return events
        assert time.monotonic() < deadline, f"the worker never finished {steps}"
        time.sleep(0.2)


def _worker_processes() -> list[psutil.Process]:
    found: list[psutil.Process] = []
    for process in psutil.Process().children(recursive=True):
        try:
            if any("cadrumo_runtime.host.worker" in part for part in process.cmdline()):
                found.append(process)
        except psutil.Error:
            continue
    return found


@contextmanager
def _served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[tuple[Path, FrontendClient]]:
    """Serve one synthetic profile from a real runtime that starts real workers logging their startup stages."""
    # The stages are logged at debug level, and the workers take their log levels from the runtime.
    monkeypatch.setenv("CADRUMO_LOG_FILE_LEVEL", "DEBUG")
    monkeypatch.setenv("CADRUMO_LOG_ROOT_LEVEL", "DEBUG")
    with worker_profiles(tmp_path) as (root, targets):
        profile_id: UUID = targets[0][0].binding.profile_id
        endpoint = WindowsEndpoint(storage_root=root)
        installation(storage_root=root, os_owner_id=owner_id(), storage_identity=endpoint.storage_identity)
        native = MemoryNativePort()
        with serving_runtime(
            endpoint,
            root,
            capture_login=lambda _channel: SyntheticLogin("worker-warm-up"),
            secret_store=lambda: native,
            workers=4,
            drain_seconds=60,
        ) as served:
            client = asyncio.run(
                FrontendClient.open(served.launch, profile_id=profile_id, frontend=OperationFrontendProjection.CLI)
            )
            try:
                yield root, client
            finally:
                client.close()


def test_a_watched_worker_is_warm_before_the_password_and_its_first_read_matches_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _served(tmp_path, monkeypatch) as (root, client):
        # Watching a signed-out profile starts its worker, as the desktop's sign-in screen does.
        client.watch_sign_in(lambda: None)
        _await_steps(root, _WARM_UP_STEPS)
        client.login_password(bytearray(PROFILE_INPUT.encode()))
        listing = {"profile_id": str(client.profile_id), "limit": 50}
        first = _run(client, "ledger.list", listing)
        second = _run(client, "ledger.list", listing)
        events = _events(root)

    assert first == second
    asked = _first(events, "profile_worker_operation_request_started", '"definition_id":"ledger.list"')
    assert asked is not None
    for step in _WARM_UP_STEPS:
        left = _step_left(events, step)
        assert left is not None
        assert left < asked, f"{step} was still under way when the first read was asked"
    assert not [text for _at, text in events if any(failed in text for failed in _FAILED_STEPS)]


def test_a_read_during_the_warm_up_is_answered_and_the_warm_up_resumes_once_reads_fall_quiet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _served(tmp_path, monkeypatch) as (root, client):
        # Signing in at once starts the worker with the person: they are admitted while it still imports.
        client.login_password(bytearray(PROFILE_INPUT.encode()))
        listing = {"profile_id": str(client.profile_id), "limit": 50}
        first = _run(client, "ledger.list", listing)
        second = _run(client, "ledger.list", listing)
        events = _await_steps(root, _WARM_UP_STEPS)

    assert first == second
    asked = _first(events, "profile_worker_operation_request_started", '"definition_id":"ledger.list"')
    admitted = _first(events, "phase=worker_human_proof ", "transition=leave")
    built = _step_left(events, "worker_first_read_models")
    assert asked is not None
    assert admitted is not None
    assert built is not None
    # The person was admitted, and asked, before the warm-up was done; it finished after their reads.
    assert admitted < built
    assert asked < built
    assert not [text for _at, text in events if any(failed in text for failed in _FAILED_STEPS)]


def test_a_worker_stopped_during_its_warm_up_stops_cleanly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _served(tmp_path, monkeypatch) as (root, client):
        client.login_password(bytearray(PROFILE_INPUT.encode()))
        _run(client, "ledger.list", {"profile_id": str(client.profile_id), "limit": 50})
        workers = _worker_processes()
        assert workers
        # The runtime stops here, while the warm-up waits for the read to fall quiet or takes a step.
        events = _events(root)
        assert _step_left(events, "worker_first_read_models") is None

    # Every worker process ended with the runtime that stopped it, and no warm-up step failed on the way.
    for worker in workers:
        worker.wait(timeout=_BUDGET_SECONDS)
        assert not worker.is_running()
    events = _events(root)
    assert not [text for _at, text in events if any(failed in text for failed in _FAILED_STEPS)]
