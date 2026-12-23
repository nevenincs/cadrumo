"""A fault nobody typed, met before a submission is admitted, refuses it and leaves the profile worker serving.

The operation channel, its request loop, the submission entry point and the
refusal frame are real. The host stands in for composition and custody and
raises the injected fault where a first submission meets it: composing the
operations, or looking up the contract the payload is decoded through.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Literal, cast, override
from uuid import UUID, uuid4

import pytest

from cadrumo.adapters.persistence.storage.master_key.profile_worker_custody import ProfileWorkerCustody
from cadrumo.application.operations.composition import OperationComposedServices
from cadrumo.application.operations.registry import (
    OperationPublicDefinitionContractV1,
    OperationPublicDefinitionDescriptionV1,
)
from cadrumo.application.user_profile.access_contracts import ProfileAccessBinding
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.tests.log_records import delivered_records
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity
from cadrumo_client.transport.frame_io import read_document, write_document
from cadrumo_client.transport.windows import WindowsEndpoint
from cadrumo_client.transport.windows_channel import WindowsChannel
from cadrumo_runtime.contracts.profile_worker import (
    ProfileWorkerContractRequest,
    ProfileWorkerRefusal,
    ProfileWorkerReply,
    ProfileWorkerRequest,
    ProfileWorkerSubmissionAbortRequest,
    ProfileWorkerSubmitRequest,
    ProfileWorkerUploadAccepted,
)
from cadrumo_runtime.contracts.profile_worker_channels import takes_read_channel

from .. import operation_input_admission, worker_operation_requests
from ..operation_host import ProfileWorkerOperationHost
from ..operation_input_admission import refusing_unexpected_faults_before_admission
from ..worker_submission_staging import WorkerSubmissionStaging

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_DEFINITION_ID = "synthetic.submit"
_PRIVATE_TEXT = "synthetic-private-text-51c7"
_IDENTITY = ProfileWorkerIdentity(
    worker_id=uuid4(),
    runtime_boot_id=uuid4(),
    binding=ProfileAccessBinding(
        profile_id=uuid4(),
        installation_id=uuid4(),
        os_owner_id="synthetic-owner",
        custody_generation=1,
        dek_epoch=uuid4(),
    ),
)

type _Stage = Literal["composition", "contract"]


class _FaultingHost(ProfileWorkerOperationHost):
    """Raise one import fault, as a module that cannot load does, at the chosen stage."""

    def __init__(self, stage: _Stage) -> None:
        self.custody = cast("ProfileWorkerCustody", SimpleNamespace(identity=_IDENTITY))
        self._stage = stage

    @override
    async def composed_off_loop(self) -> OperationComposedServices:
        if self._stage == "composition":
            raise ImportError(_PRIVATE_TEXT)
        return cast(OperationComposedServices, object())

    @override
    def contract(self, session_id: UUID, definition_id: str) -> OperationPublicDefinitionContractV1:
        raise ImportError(_PRIVATE_TEXT)

    @override
    def describe(self, session_id: UUID, definition_id: str) -> OperationPublicDefinitionDescriptionV1:
        raise ImportError(_PRIVATE_TEXT)


@contextmanager
def _pair(tmp_path: Path, role: str) -> Generator[tuple[WindowsChannel, WindowsChannel]]:
    root = tmp_path / role / "cadrumo-storage"
    root.mkdir(parents=True)
    endpoint = WindowsEndpoint(storage_root=root)
    endpoint.listen()
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            accepted = pool.submit(endpoint.accept, timeout=5)
            worker = endpoint.connect(timeout=5)
            runtime = accepted.result(timeout=5)
        try:
            yield worker, runtime
        finally:
            worker.close()
            runtime.close()
    finally:
        endpoint.close()


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires the native Windows transport")
@pytest.mark.parametrize("stage", ["composition", "contract"])
def test_an_untyped_fault_before_admission_is_refused_and_the_worker_keeps_serving(
    tmp_path: Path, stage: _Stage, caplog: pytest.LogCaptureFixture
) -> None:
    host = _FaultingHost(stage)

    def exchange(
        runtimes: tuple[WindowsChannel, WindowsChannel],
        request: ProfileWorkerSubmitRequest | ProfileWorkerContractRequest | ProfileWorkerSubmissionAbortRequest,
    ) -> object:
        runtime = runtimes[takes_read_channel(request)]
        write_document(runtime, ProfileWorkerRequest(request), deadline=time.monotonic() + 5)
        return read_document(runtime, ProfileWorkerReply, deadline=time.monotonic() + 10).root

    async def scenario(
        worker: WindowsChannel, runtime: WindowsChannel, read_worker: WindowsChannel, read_runtime: WindowsChannel
    ) -> None:
        failed, changed = asyncio.Event(), asyncio.Event()
        uploads = WorkerSubmissionStaging()
        runtimes = (runtime, read_runtime)
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="profile-worker-input") as input_executor:
            serving = asyncio.create_task(
                worker_operation_requests.operate(worker, host, failed, uploads, changed, input_executor, reads=False)
            )
            reading = asyncio.create_task(
                worker_operation_requests.operate(
                    read_worker, host, failed, uploads, changed, input_executor, reads=True
                )
            )
            try:
                faulting = (
                    ProfileWorkerSubmitRequest(
                        request_id=uuid4(),
                        session_id=uuid4(),
                        frontend=OperationFrontendProjection.EXTERNAL_CLIENT,
                        definition_id=_DEFINITION_ID,
                        subject_ref="profile:synthetic",
                        payload_json="{}",
                    ),
                    ProfileWorkerContractRequest(request_id=uuid4(), session_id=uuid4(), definition_id=_DEFINITION_ID),
                )
                for request in faulting:
                    refusal = await asyncio.to_thread(exchange, runtimes, request)
                    assert isinstance(refusal, ProfileWorkerRefusal)
                    assert refusal.request_id == request.request_id
                    assert refusal.reason is AccessDenialCode.OPERATION_UNAVAILABLE
                    assert not failed.is_set() and not serving.done() and not reading.done()
                other = ProfileWorkerSubmissionAbortRequest(
                    request_id=uuid4(), upload_id=uuid4(), connection_id=uuid4(), session_id=uuid4()
                )
                accepted = await asyncio.to_thread(exchange, runtimes, other)
                assert isinstance(accepted, ProfileWorkerUploadAccepted)
                assert accepted.request_id == other.request_id
            finally:
                serving.cancel()
                reading.cancel()
                await asyncio.gather(serving, reading, return_exceptions=True)
                uploads.close()

    with (
        caplog.at_level(logging.ERROR),
        _pair(tmp_path, "operation") as (worker, runtime),
        _pair(tmp_path, "read") as (read_worker, read_runtime),
    ):
        asyncio.run(scenario(worker, runtime, read_worker, read_runtime))

    logged = delivered_records(caplog, operation_input_admission.__name__)
    assert [record.getMessage() for record in logged] == ["profile_worker_submission_fault_refused"] * 2
    assert [vars(record)["error_type"] for record in logged] == ["ImportError"] * 2
    assert all(_PRIVATE_TEXT not in str(vars(record)) for record in logged)


def test_a_fault_of_the_worker_channel_is_not_answered_as_an_unavailable_operation() -> None:
    lost = RefusalError(RefusalCode.CONNECTION_CLOSED)

    with pytest.raises(RefusalError) as raised, refusing_unexpected_faults_before_admission(_DEFINITION_ID):
        raise lost

    assert raised.value is lost
