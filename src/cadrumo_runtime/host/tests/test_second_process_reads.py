"""A profile worker's second process answers ledger reads with what the worker itself would answer."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psutil
import pytest

from cadrumo.adapters.persistence.storage.custody.tests.automation_support import MemoryNativePort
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
_BUDGET_SECONDS = 120.0
_STATEMENT_YEAR = filing_year_envelope().horizon - 1


def _run(client: FrontendClient, definition_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Run one operation to its end and return its result document, or ``None`` when it stores none to read."""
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
            settle_wait_ms=10_000,
        ),
        deadline=deadline,
    )
    assert isinstance(ran, OperationRan)
    assert ran.started, ran.start_refusal
    observation = ran.observation
    while not (
        isinstance(observation, OperationObservationSuccessV1) and observation.projection.terminal_condition is not None
    ):
        assert time.monotonic() < deadline
        time.sleep(0.02)
        observed = client.operation(
            OperationObserve(
                request_id=uuid4(),
                profile_id=client.profile_id,
                session_id=client.session_id,
                observation=OperationObservationRequestV1(
                    operation_id=ran.receipt.operation_id, after_cursor=0, page_limit=1
                ),
            ),
            deadline=deadline,
        )
        assert isinstance(observed, OperationObserved)
        observation = observed.observation
    projection = observation.projection
    assert projection.terminal_condition is not None
    assert projection.terminal_condition.value == "succeeded"
    if projection.result_ref is None:
        return None
    return client.read_result_document(
        OperationResultProjectionRequestV1(
            operation_id=ran.receipt.operation_id,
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


def _statement(path: Path) -> None:
    lines = ["date,payee,reference,amount,currency,memo"]
    lines.extend(
        f"{_STATEMENT_YEAR}-03-{1 + n % 28:02d},Payee {n},Ref {n},-{n + 1}.00,EUR,row-{n}" for n in range(_ROWS)
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")


def _rows(document: dict[str, Any] | None) -> list[dict[str, Any]]:
    assert document is not None
    projection = document.get("projection", document)
    return list(projection["items"])


def test_reads_in_the_second_process_match_the_worker_and_follow_its_writes(tmp_path: Path) -> None:
    with worker_profiles(tmp_path) as (root, targets):
        profile_id: UUID = targets[0][0].binding.profile_id
        endpoint = WindowsEndpoint(storage_root=root)
        installation(storage_root=root, os_owner_id=owner_id(), storage_identity=endpoint.storage_identity)
        native = MemoryNativePort()
        with serving_runtime(
            endpoint,
            root,
            capture_login=lambda _channel: SyntheticLogin("second-process-reads"),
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
                listing = {"profile_id": str(profile_id), "limit": _ROWS}

                # No second process exists yet, so the worker answers this one itself and starts one.
                assert _second_processes() == []
                from_worker = _rows(_run(client, "ledger.list", listing))
                assert len(from_worker) == _ROWS

                # An idle second process whose processor time grows across a read is the one that ran it.
                deadline = time.monotonic() + _BUDGET_SECONDS
                while True:
                    assert time.monotonic() < deadline, "no read ran in a second process"
                    assert _rows(_run(client, "ledger.list", listing)) == from_worker
                    second = _second_processes()
                    if not second:
                        continue
                    settled = _processor_seconds(second)
                    time.sleep(0.5)
                    if _processor_seconds(second) != settled:
                        continue
                    assert _rows(_run(client, "ledger.list", listing)) == from_worker
                    if _processor_seconds(second) > settled:
                        break

                changed = from_worker[0]["transaction"]["transaction_id"]
                _run(
                    client,
                    "ledger.exclude",
                    {"profile_id": str(profile_id), "transaction_id": changed, "reason": "second process read"},
                )
                after_write = _rows(_run(client, "ledger.list", listing))
                assert after_write != from_worker
                assert [row for row in after_write if row["transaction"]["transaction_id"] != changed] == [
                    row for row in from_worker if row["transaction"]["transaction_id"] != changed
                ]

                check = _run(client, "ledger.check", {"profile_id": str(profile_id), "every_period": True})
                assert check is not None
                started = _second_processes()
                assert started
            finally:
                client.close()
        deadline = time.monotonic() + 30
        while any(process.is_running() for process in started):
            assert time.monotonic() < deadline, "a second process outlived its worker"
            time.sleep(0.1)
