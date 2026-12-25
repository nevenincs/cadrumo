"""A profile worker's second processes answer its reads as the worker would, beside writes that take turns."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager, suppress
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
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo_client.contracts.operation_access import OperationObserve, OperationObserved, OperationRan, OperationRun
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.installation import installation
from cadrumo_client.transport.windows import WindowsEndpoint
from cadrumo_runtime.adapters.tests.profile_worker_support import PROFILE_INPUT, owner_id, worker_profiles

from ..second_process import SECOND_PROCESS_ARGUMENT
from .served_runtime import SyntheticLogin, serving_runtime

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="real native Windows profile workers"),
]

_ROWS = 300
_LARGER_ROWS = 4000
_BUDGET_SECONDS = 120.0
_STATEMENT_YEAR = filing_year_envelope().horizon - 1


def _start(client: FrontendClient, definition_id: str, payload: dict[str, Any]) -> str:
    """Submit and start one operation, and return its id without waiting for its end."""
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
    return ran.receipt.operation_id


def _observe(client: FrontendClient, operation_id: str) -> OperationPublicProjectionV1:
    observed = client.operation(
        OperationObserve(
            request_id=uuid4(),
            profile_id=client.profile_id,
            session_id=client.session_id,
            observation=OperationObservationRequestV1(operation_id=operation_id, after_cursor=0, page_limit=1),
        ),
        deadline=time.monotonic() + _BUDGET_SECONDS,
    )
    assert isinstance(observed, OperationObserved)
    assert isinstance(observed.observation, OperationObservationSuccessV1)
    return observed.observation.projection


def _settled(client: FrontendClient, operation_id: str) -> OperationPublicProjectionV1:
    deadline = time.monotonic() + _BUDGET_SECONDS
    while True:
        projection = _observe(client, operation_id)
        if projection.terminal_condition is not None:
            return projection
        assert time.monotonic() < deadline
        time.sleep(0.02)


def _run(client: FrontendClient, definition_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Run one operation to its end and return its result document, or ``None`` when it stores none to read."""
    operation_id = _start(client, definition_id, payload)
    projection = _settled(client, operation_id)
    assert projection.terminal_condition is not None
    assert projection.terminal_condition.value == "succeeded"
    if projection.result_ref is None:
        return None
    return client.read_result_document(
        OperationResultProjectionRequestV1(
            operation_id=operation_id,
            terminal_revision=projection.revision,
            definition_contract_digest=projection.definition_contract.definition_contract_digest,
            result_schema=projection.definition_contract.result_schema,
        ),
        timeout=_BUDGET_SECONDS,
    )


def _second_processes() -> list[psutil.Process]:
    found: list[psutil.Process] = []
    for process in psutil.Process().children(recursive=True):
        try:
            if SECOND_PROCESS_ARGUMENT in process.cmdline():
                found.append(process)
        except psutil.Error:
            continue
    return found


def _processor_seconds(processes: list[psutil.Process]) -> float:
    total = 0.0
    for process in processes:
        times = process.cpu_times()
        total += float(times.user) + float(times.system)
    return total


def _switches(processes: list[psutil.Process]) -> int:
    """Count the times the processes' threads were switched in.

    Processor time is charged in whole clock ticks, so a read that costs less
    than one tick can leave it unchanged. A second process waiting on its pipe
    is switched in only when the worker sends it something, and every switch
    is counted.
    """
    total = 0
    for process in processes:
        switches = process.num_ctx_switches()
        total += int(switches.voluntary) + int(switches.involuntary)
    return total


def _statement(path: Path, *, rows: int = _ROWS, month: int = 3) -> None:
    lines = ["date,payee,reference,amount,currency,memo"]
    lines.extend(
        f"{_STATEMENT_YEAR}-{month:02d}-{1 + n % 28:02d},Payee {month}-{n},Ref {month}-{n},-{n + 1}.00,EUR,row-{month}-{n}"
        for n in range(rows)
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")


def _rows(document: dict[str, Any] | None) -> list[dict[str, Any]]:
    assert document is not None
    projection = document.get("projection", document)
    return list(projection["items"])


@contextmanager
def _signed_in(tmp_path: Path, name: str) -> Generator[tuple[FrontendClient, str]]:
    """Serve one synthetic profile from a real runtime and worker, signed in, with one statement imported."""
    with worker_profiles(tmp_path) as (root, targets):
        profile_id: UUID = targets[0][0].binding.profile_id
        endpoint = WindowsEndpoint(storage_root=root)
        installation(storage_root=root, os_owner_id=owner_id(), storage_identity=endpoint.storage_identity)
        native = MemoryNativePort()
        with serving_runtime(
            endpoint,
            root,
            capture_login=lambda _channel: SyntheticLogin(name),
            secret_store=lambda: native,
            workers=4,
            drain_seconds=60,
        ) as served:
            client = asyncio.run(
                FrontendClient.open(served.launch, profile_id=profile_id, frontend=OperationFrontendProjection.CLI)
            )
            try:
                client.login_password(bytearray(PROFILE_INPUT.encode()))
                statement = tmp_path / "statement.csv"
                _statement(statement)
                _run(
                    client,
                    "ledger.import",
                    {"profile_id": str(profile_id), "files": [str(statement)], "provider": "csv"},
                )
                yield client, str(profile_id)
            finally:
                client.close()


def _quiet_second_processes() -> list[psutil.Process]:
    """Wait until a second process has started and none is using the processor or switched in, and return them."""
    deadline = time.monotonic() + _BUDGET_SECONDS
    while True:
        assert time.monotonic() < deadline, "no second process became ready"
        second = _second_processes()
        if second:
            settled = (_processor_seconds(second), _switches(second))
            time.sleep(0.5)
            if (_processor_seconds(second), _switches(second)) == settled:
                return second
        time.sleep(0.1)


def _read_in_second_process(client: FrontendClient, definition_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Run one read and require that a second process, idle before it, answered it."""
    deadline = time.monotonic() + _BUDGET_SECONDS
    while True:
        assert time.monotonic() < deadline, f"{definition_id} never ran in a second process"
        second = _quiet_second_processes()
        settled = _switches(second)
        document = _run(client, definition_id, payload)
        assert document is not None
        if _switches(second) > settled:
            return document


def _read_in_worker(client: FrontendClient, definition_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Run one read with every second process stopped, so the worker answers it itself."""
    for process in _second_processes():
        with suppress(psutil.Error):
            process.kill()
            process.wait(timeout=30)
    document = _run(client, definition_id, payload)
    assert document is not None
    return document


def test_reads_in_a_second_process_match_the_worker_and_see_every_acknowledged_write(tmp_path: Path) -> None:
    with _signed_in(tmp_path, "second-process-reads") as (client, profile_id):
        period = {"filing_year": _STATEMENT_YEAR, "code": "1T"}
        listing = {"profile_id": profile_id, "limit": _ROWS}
        reads: dict[str, tuple[str, dict[str, Any]]] = {
            "list": ("ledger.list", listing),
            "check": ("ledger.check", {"profile_id": profile_id, "period": period}),
            "check-all": ("ledger.check", {"profile_id": profile_id, "every_period": True}),
            "preflight": ("ledger.preflight", {"profile_id": profile_id, "period": period}),
            "status": ("ledger.status", {"profile_id": profile_id, "period": period}),
        }
        before = _rows(_read_in_second_process(client, "ledger.list", listing))
        assert len(before) == _ROWS

        # The write is acknowledged by the worker; the read that follows runs in another process.
        changed = before[0]["transaction"]["transaction_id"]
        _run(
            client, "ledger.exclude", {"profile_id": profile_id, "transaction_id": changed, "reason": "second process"}
        )
        after = _rows(_read_in_second_process(client, "ledger.list", listing))
        assert after != before
        assert [row for row in after if row["transaction"]["transaction_id"] != changed] == [
            row for row in before if row["transaction"]["transaction_id"] != changed
        ]

        elsewhere = {name: _read_in_second_process(client, *read) for name, read in reads.items()}
        in_worker = {name: _read_in_worker(client, *read) for name, read in reads.items()}
        assert in_worker == elsewhere


def test_reads_are_served_beside_a_running_write_and_writes_take_turns_in_arrival_order(tmp_path: Path) -> None:
    with _signed_in(tmp_path, "write-turns") as (client, profile_id):
        listing = {"profile_id": profile_id, "limit": _ROWS}
        period = {"profile_id": profile_id, "period": {"filing_year": _STATEMENT_YEAR, "code": "1T"}}
        reads = (
            ("ledger.list", listing),
            ("ledger.check", period),
            ("ledger.preflight", period),
            ("ledger.status", period),
        )
        answered = [_read_in_second_process(client, *read) for read in reads]
        before = _rows(answered[0])
        larger = tmp_path / "larger.csv"
        _statement(larger, rows=_LARGER_ROWS, month=4)

        first = _start(client, "ledger.import", {"profile_id": profile_id, "files": [str(larger)], "provider": "csv"})
        refused = _start(
            client,
            "ledger.exclude",
            {"profile_id": profile_id, "transaction_id": "0" * 64, "reason": "names no stored row"},
        )
        kept = before[0]["transaction"]
        last = _start(
            client,
            "ledger.exclude.batch",
            {
                "profile_id": profile_id,
                "rows": [{"transaction_id": kept["transaction_id"], "expected_modified_at": kept["modified_at"]}],
                "reason": "queued behind the import",
            },
        )

        # Each read is answered while the first write still runs and the others wait their turn behind it.
        second = _quiet_second_processes()
        for read, unchanged in zip(reads, answered, strict=True):
            settled = _switches(second)
            during = _run(client, *read)
            waiting = [_observe(client, operation_id).terminal_condition for operation_id in (first, refused, last)]
            assert waiting == [None, None, None], read[0]
            assert _switches(second) > settled, read[0]
            # The import adds another quarter's rows, so what these reads answer for the first quarter stands.
            assert during == unchanged, read[0]

        ended: dict[str, float] = {}
        deadline = time.monotonic() + _BUDGET_SECONDS
        while len(ended) < 3:
            assert time.monotonic() < deadline
            for operation_id in (first, refused, last):
                if operation_id not in ended and _observe(client, operation_id).terminal_condition is not None:
                    ended[operation_id] = time.monotonic()
            time.sleep(0.01)
        assert list(ended) == [first, refused, last]
        conditions = [_settled(client, operation_id).terminal_condition for operation_id in (first, refused, last)]
        assert [None if condition is None else condition.value == "succeeded" for condition in conditions] == [
            True,
            False,
            True,
        ]

        # Each write was acknowledged before this read began, and a second process shows them all.
        everything = _read_in_second_process(client, "ledger.list", listing)
        assert everything.get("projection", everything)["total"] == _ROWS + _LARGER_ROWS
        assert _rows(everything) != before
        started = _second_processes()
        assert started
    deadline = time.monotonic() + 30
    while any(process.is_running() for process in started):
        assert time.monotonic() < deadline, "a second process outlived its worker"
        time.sleep(0.1)
