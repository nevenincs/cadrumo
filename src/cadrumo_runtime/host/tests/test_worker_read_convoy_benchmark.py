"""Scale benchmark: a trivial read beside a CPU-bound read in the same profile worker.

A profile worker serves every read of a profile as a thread of one
interpreter. Each time a read's thread blocks in the kernel (a pipe frame, a
SQLite page, a journal sync) it gives the interpreter up and must take it back.
Beside a thread that never blocks, taking it back waits for the switch
interval, and on Windows a wait of a millisecond or more lasts a whole timer
tick (about 15.6 ms): a read making a few hundred such calls took seconds.

The worker is real and separate: a served runtime launches it, two signed-in
connections reach it over native IPC, and every read runs through the composed
supervisor. The CPU-bound neighbour is the first overview calendar of a fresh
worker, which judges every modelo's applicability and deadlines; the trivial
read is ``ledger.prorrata.list`` of an empty register.

The gate: the trivial read's median beside the neighbour stays within twice
its median alone, plus a fixed allowance for one scheduling quantum. The first
read after sign-in, into a worker that started with it and into one a watched
sign-in prepared, that prepared worker's first calendar and the neighbour's own
duration are printed as advisories.
"""

from __future__ import annotations

import asyncio
import statistics
import sys
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from uuid import UUID

import pytest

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
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.installed_client import open_installed_client

from .native_commands.runtime_profile_cli_fixture import native_cli_profile_scope, native_cli_profile_server

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires real native Windows profile workers"),
    pytest.mark.usefixtures("authority_operation"),
]

_ALONE_SAMPLES = 9
_BESIDE_SAMPLES = 15
_LATENCY_RATIO = 2.0
#: One scheduling quantum of a loaded workstation on top of the ratio.
_LATENCY_ALLOWANCE_SECONDS = 0.05
_TIMEOUT_SECONDS = 120
#: How long a watched profile's worker stands ready before its password is typed: enough for its idle imports.
_PREPARED_WORKER_SECONDS = 20.0


def _opened(profile_id: UUID) -> FrontendClient:
    return asyncio.run(open_installed_client(profile_id=profile_id, frontend=OperationFrontendProjection.CLI))


def _signed_in(profile_id: UUID, client: FrontendClient | None = None) -> FrontendClient:
    client = _opened(profile_id) if client is None else client
    proof = bytearray(load_settings().cadrumo_dev_test_database_password.get_secret_value(), "utf-8")
    try:
        admitted = client.login_password(proof)
        assert admitted.status.denial is None
    finally:
        proof[:] = bytes(len(proof))
    return client


def _trivial_read(client: FrontendClient) -> float:
    started = time.perf_counter()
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
    elapsed = time.perf_counter() - started
    assert completed.projection.profile_id == client.profile_id
    return elapsed


def _calendar(client: FrontendClient) -> None:
    """Read the calendar of a profile with no declared taxpayer model over the next quarter."""
    today = date.today()
    request = OverviewReadRequest(
        profile_id=client.profile_id,
        kind=OverviewReadKind.CALENDAR,
        output_language=OutputLanguage.EN,
        from_date=today,
        to_date=today + timedelta(days=90),
    )
    completed = run_registered_operation(
        client,
        request,
        definition_id=OVERVIEW_READ_DEFINITION_IDS[request.kind],
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=OverviewReadProjection,
        request_version=1,
        result_version=1,
        timeout=_TIMEOUT_SECONDS,
    )
    assert completed.projection.profile_id == client.profile_id


@contextmanager
def _served_profile(tmp_path: Path, label: str) -> Generator[UUID]:
    """Register one synthetic profile and serve it from a fresh worker process."""
    from cadrumo.adapters.persistence.profile.tests.profile_registration import register_cli_profile

    with native_cli_profile_scope(tmp_path) as profile:
        profile_id = register_cli_profile(
            label=label,
            facts={
                "identity.name": "Synthetic",
                "identity.surnames": "Convoy Bench",
                "activities.description": "synthetic benchmark profile",
            },
            log_in=False,
        )
        profile.scope.enter_context(native_cli_profile_server(profile.storage_root))
        yield UUID(profile_id)


@contextmanager
def _neighbour(client: FrontendClient) -> Generator[threading.Event]:
    """Run one CPU-bound read in the worker; yield the event set once it ends."""
    done, failures = threading.Event(), list[BaseException]()

    def run() -> None:
        try:
            _calendar(client)
        except BaseException as error:
            failures.append(error)
        finally:
            done.set()

    thread = threading.Thread(target=run, name="convoy-neighbour")
    thread.start()
    try:
        yield done
    finally:
        thread.join(_TIMEOUT_SECONDS)
    assert not failures, failures


@pytest.mark.perf
@pytest.mark.serial
def test_a_trivial_read_beside_a_cpu_bound_read_stays_near_its_own_latency(tmp_path: Path) -> None:
    with _served_profile(tmp_path, "convoy-bench-prepared") as prepared_id:
        # As the desktop does on its sign-in screen: watching the sign-in starts the profile's worker.
        watching = _opened(prepared_id)
        watching.watch_sign_in(lambda: None)
        time.sleep(_PREPARED_WORKER_SECONDS)
        prepared_client = _signed_in(prepared_id, watching)
        prepared_first_read = _trivial_read(prepared_client)
        calendar_started = time.perf_counter()
        _calendar(prepared_client)
        prepared_first_calendar = time.perf_counter() - calendar_started
        prepared_client.close()
    with _served_profile(tmp_path, "convoy-bench") as profile_id:
        first_client = _signed_in(profile_id)
        first_read = _trivial_read(first_client)
        alone = [_trivial_read(first_client) for _ in range(_ALONE_SAMPLES)]
        neighbour_client = _signed_in(profile_id)
        started = time.perf_counter()
        with _neighbour(neighbour_client) as done:
            # Let the neighbour be admitted and start its work before the reads arrive.
            time.sleep(1.0)
            beside: list[float] = []
            while len(beside) < _BESIDE_SAMPLES and not done.is_set():
                sample = _trivial_read(first_client)
                # Only a read the neighbour outlasted was served wholly beside it.
                if not done.is_set():
                    beside.append(sample)
        neighbour_seconds = time.perf_counter() - started
        first_client.close()
        neighbour_client.close()
    assert beside, "the CPU-bound read ended before any trivial read was served beside it"
    alone_median, beside_median = statistics.median(alone), statistics.median(beside)
    ceiling = alone_median * _LATENCY_RATIO + _LATENCY_ALLOWANCE_SECONDS
    print(
        f"\n[bench] worker_read_convoy: first_read_after_sign_in_to_prepared_worker={prepared_first_read:.3f}s "
        f"first_calendar_in_prepared_worker={prepared_first_calendar:.3f}s "
        f"first_read_after_sign_in_to_new_worker={first_read:.3f}s alone_median={alone_median:.3f}s "
        f"beside_median={beside_median:.3f}s beside_samples={[round(sample, 3) for sample in beside]} "
        f"neighbour={neighbour_seconds:.3f}s gate=beside<{ceiling:.3f}s"
    )
    assert beside_median < ceiling, (
        f"a trivial read beside a CPU-bound read took {beside_median:.3f}s, over {ceiling:.3f}s "
        f"(alone {alone_median:.3f}s; beside samples {beside!r})"
    )
