"""A real profile worker serves reads on their own channel, beside a long frame of the operation channel.

A served runtime launches the worker and signed-in connections reach it over
native IPC. The worker runs with each overview calendar submission held for
seconds on its operation channel before the real dispatch; descriptions and
observations of the same profile are answered meanwhile. Many submissions
followed at once by their observations and results show that a read on the
read channel never misses what a reply on the operation channel reported.
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from cadrumo.application.operations.frontend_requests import (
    OperationObservationRequestV1,
    OperationObservationSuccessV1,
)
from cadrumo.application.operations.models import OperationId
from cadrumo.application.overview.read_request import (
    OVERVIEW_READ_DEFINITION_IDS,
    OverviewReadKind,
    OverviewReadRequest,
)
from cadrumo.application.overview.read_result import OverviewReadProjection
from cadrumo.application.prorrata_register.operation_requests import (
    PRORRATA_LIST_OPERATION_DEFINITION_ID,
    ProrrataListRequest,
)
from cadrumo.application.prorrata_register.projection_contracts import ProrrataListProjection
from cadrumo.core.config import load_settings
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.operations import OperationFrontendProjection, profile_operation_subject
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.contracts.operation_access import OperationObserve, OperationObserved
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.installed_client import open_installed_client

from ...adapters import profile_worker
from . import slow_submission_worker_entry
from .native_commands.runtime_profile_cli_fixture import native_cli_profile_scope, native_cli_profile_server

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires real native Windows profile workers"),
    pytest.mark.usefixtures("authority_operation"),
]

_TIMEOUT_SECONDS = 120
#: A read answered beside the held frame takes a small part of the hold; one queued behind it takes all of it.
_READ_CEILING_SECONDS = slow_submission_worker_entry.HELD_SECONDS / 3
_ORDERED_RUNS = 20


def _signed_in(profile_id: UUID) -> FrontendClient:
    client = asyncio.run(open_installed_client(profile_id=profile_id, frontend=OperationFrontendProjection.CLI))
    proof = bytearray(load_settings().cadrumo_dev_test_database_password.get_secret_value(), "utf-8")
    try:
        admitted = client.login_password(proof)
        assert admitted.status.denial is None
    finally:
        proof[:] = bytes(len(proof))
    return client


@contextmanager
def _served_profile(tmp_path: Path, held: pytest.MonkeyPatch | None = None) -> Generator[UUID]:
    """Register one synthetic profile and serve it, from a worker that holds calendar submissions when ``held``."""
    from cadrumo.adapters.persistence.profile.tests.profile_registration import register_cli_profile

    if held is not None:
        entry = Path(slow_submission_worker_entry.__file__).resolve(strict=True)
        held.setattr(profile_worker, "_resolve_worker_script", lambda _selected: entry)
    with native_cli_profile_scope(tmp_path) as profile:
        profile_id = register_cli_profile(
            label="read-channel",
            facts={
                "identity.name": "Synthetic",
                "identity.surnames": "Read Channel",
                "activities.description": "synthetic read channel profile",
            },
            log_in=False,
        )
        profile.scope.enter_context(native_cli_profile_server(profile.storage_root))
        yield UUID(profile_id)


def _prorrata_list(client: FrontendClient) -> OperationId:
    completed = run_registered_operation(
        client,
        ProrrataListRequest(profile_id=client.profile_id),
        definition_id=PRORRATA_LIST_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=ProrrataListProjection,
        request_version=1,
        result_version=1,
        timeout=_TIMEOUT_SECONDS,
    )
    assert completed.projection.profile_id == client.profile_id
    return completed.operation_id


def _calendar(client: FrontendClient) -> None:
    today = date.today()
    request = OverviewReadRequest(
        profile_id=client.profile_id,
        kind=OverviewReadKind.CALENDAR,
        output_language=OutputLanguage.EN,
        from_date=today,
        to_date=today + timedelta(days=90),
    )
    assert OVERVIEW_READ_DEFINITION_IDS[request.kind] == slow_submission_worker_entry.HELD_DEFINITION_ID
    completed = run_registered_operation(
        client,
        request,
        definition_id=slow_submission_worker_entry.HELD_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=OverviewReadProjection,
        request_version=1,
        result_version=1,
        timeout=_TIMEOUT_SECONDS,
    )
    assert completed.projection.profile_id == client.profile_id


def _observe(client: FrontendClient, operation_id: OperationId) -> None:
    observed = client.operation(
        OperationObserve(
            request_id=uuid4(),
            profile_id=client.profile_id,
            session_id=client.session_id,
            observation=OperationObservationRequestV1(operation_id=operation_id, after_cursor=0, page_limit=8),
        ),
        deadline=time.monotonic() + _TIMEOUT_SECONDS,
    )
    assert isinstance(observed, OperationObserved), observed
    assert isinstance(observed.observation, OperationObservationSuccessV1)
    assert observed.observation.projection.terminal_condition is not None


def _timed(read: Callable[[], object]) -> float:
    started = time.perf_counter()
    read()
    return time.perf_counter() - started


@pytest.mark.serial
def test_reads_are_answered_while_another_session_holds_a_long_operation_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _served_profile(tmp_path, monkeypatch) as profile_id:
        reader, holder = _signed_in(profile_id), _signed_in(profile_id)
        try:
            settled = _prorrata_list(reader)
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="held-submission") as pool:
                held = pool.submit(_calendar, holder)
                # Let the held submission reach the worker before the reads arrive.
                time.sleep(slow_submission_worker_entry.HELD_SECONDS / 4)
                assert not held.done()
                described = _timed(
                    lambda: reader.contract(
                        PRORRATA_LIST_OPERATION_DEFINITION_ID, deadline=time.monotonic() + _TIMEOUT_SECONDS
                    )
                )
                observed = _timed(lambda: _observe(reader, settled))
                still_held = not held.done()
                held.result(timeout=_TIMEOUT_SECONDS)
        finally:
            reader.close()
            holder.close()
    assert still_held, "the held submission ended before both reads were answered"
    assert described < _READ_CEILING_SECONDS, f"a description waited {described:.3f}s behind the held frame"
    assert observed < _READ_CEILING_SECONDS, f"an observation waited {observed:.3f}s behind the held frame"


@pytest.mark.serial
def test_an_observation_and_result_read_at_once_after_each_reply_never_miss_it(tmp_path: Path) -> None:
    failures: list[BaseException] = []
    with _served_profile(tmp_path) as profile_id:
        clients = (_signed_in(profile_id), _signed_in(profile_id))

        def runs(client: FrontendClient) -> None:
            try:
                for _ in range(_ORDERED_RUNS):
                    # Each run observes right after its start reply and reads its result right after the
                    # terminal observation; a read that missed either reply refuses the run.
                    _observe(client, _prorrata_list(client))
            except BaseException as error:
                failures.append(error)

        threads = [threading.Thread(target=runs, args=(client,), name="ordered-runs") for client in clients]
        try:
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(_TIMEOUT_SECONDS * 2)
        finally:
            for client in clients:
                client.close()
    assert not any(thread.is_alive() for thread in threads)
    assert not failures, failures
