"""A reply that has no canonical encoding is refused, and the profile worker keeps serving.

The operation channel, its request loop, the frame encoder and the refusal
frame are real. The host answers review projections with free text that
holds a lone surrogate, as a stored string might, which no JSON frame can
carry, or stops them with the registered error the real period parser raises
for such text.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections.abc import AsyncGenerator, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import cast, override
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, JsonValue

from cadrumo.adapters.persistence.storage.master_key.profile_worker_custody import ProfileWorkerCustody
from cadrumo.application.operations.frontend_projection import OperationReviewProjectionReferenceV1
from cadrumo.application.operations.frontend_requests import (
    OperationResultProjectionRequestV1,
    OperationReviewProjectionRequestV1,
)
from cadrumo.application.operations.schema_identity import OperationSchemaIdentityV1
from cadrumo.application.user_profile.access_contracts import ProfileAccessBinding
from cadrumo.core.errors.error_codes import build_error_envelope
from cadrumo.core.hashing import sha256_hex
from cadrumo.core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.core.period import Period, PeriodError
from cadrumo.core.request_faults import RequestFault
from cadrumo.core.time.clock import now
from cadrumo.tests.log_records import delivered_records
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import (
    AccessAction,
    Availability,
    OperationAccessPolicy,
    OperationAccessRequest,
)
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity
from cadrumo_client.transport.frame_io import read_document, write_document
from cadrumo_client.transport.windows import WindowsEndpoint
from cadrumo_client.transport.windows_channel import WindowsChannel
from cadrumo_runtime.contracts.profile_worker import (
    ProfileWorkerProjection,
    ProfileWorkerProjectRequest,
    ProfileWorkerRefusal,
    ProfileWorkerReply,
    ProfileWorkerRequest,
    ProfileWorkerSubmissionAbortRequest,
    ProfileWorkerUploadAccepted,
)
from cadrumo_runtime.contracts.profile_worker_channels import takes_read_channel
from cadrumo_runtime.contracts.worker_authorization import WorkerAuthorizationRequest

from .. import worker_operation_requests
from ..operation_host import ProfileWorkerOperationHost
from ..worker_submission_staging import WorkerSubmissionStaging

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires the native Windows transport"),
]

_UNENCODABLE = "synthetic-text-\ud800"
_OPERATION = "a" * 64
_DIGEST = sha256_hex(b"synthetic definition contract")
_DEFINITION_ID = "synthetic.read"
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


class _Synthetic(BaseModel):
    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    member: int


def _release(session_id: UUID) -> WorkerAuthorizationRequest:
    return WorkerAuthorizationRequest(
        request_id=uuid4(),
        connection_id=uuid4(),
        session_id=session_id,
        operation_id=_OPERATION,
        request=OperationAccessRequest(
            profile_id=_IDENTITY.binding.profile_id,
            definition_id=_DEFINITION_ID,
            action=AccessAction.REVIEW,
            frontend=OperationFrontendProjection.EXTERNAL_CLIENT,
            periods=frozenset(),
            period_independent=True,
            destination_id=uuid4(),
        ),
        policy=OperationAccessPolicy(
            definition_id=_DEFINITION_ID,
            definition_contract_digest=_DIGEST,
            actions=frozenset({AccessAction.REVIEW}),
            disclosures=frozenset(),
            periods=None,
            allow_period_independent=True,
            backend=Availability.AVAILABLE,
            published_authority=Availability.AVAILABLE,
            provider=Availability.NOT_REQUIRED,
            transaction_authority_required=False,
        ),
    )


class _FreeTextHost(ProfileWorkerOperationHost):
    """Answer each projection with the next queued document, or stop it on the stored text when none is queued."""

    def __init__(self, documents: list[dict[str, JsonValue] | None]) -> None:
        self.custody = cast("ProfileWorkerCustody", SimpleNamespace(identity=_IDENTITY))
        self._documents = documents

    @override
    @asynccontextmanager
    async def project(
        self,
        session_id: UUID,
        request: OperationResultProjectionRequestV1 | OperationReviewProjectionRequestV1,
        *,
        frontend: OperationFrontendProjection,
    ) -> AsyncGenerator[tuple[dict[str, JsonValue], WorkerAuthorizationRequest]]:
        document = self._documents.pop(0)
        if document is None:
            Period.from_year_and_code(now().year, _UNENCODABLE)
            raise AssertionError("the period parser accepted unencodable text")
        yield document, _release(session_id)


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


def _review() -> ProfileWorkerProjectRequest:
    return ProfileWorkerProjectRequest(
        request_id=uuid4(),
        session_id=uuid4(),
        frontend=OperationFrontendProjection.EXTERNAL_CLIENT,
        projection=OperationReviewProjectionRequestV1(
            reference=OperationReviewProjectionReferenceV1(
                operation_id=_OPERATION,
                interaction_id="b" * 64,
                revision=1,
                review_projection_schema=OperationSchemaIdentityV1.from_model(
                    schema_id=_DEFINITION_ID, schema_version=1, model_type=_Synthetic
                ),
                definition_contract_digest=_DIGEST,
                expires_at=None,
            )
        ),
    )


def test_unencodable_free_text_is_refused_by_code_and_the_worker_keeps_serving(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(PeriodError) as stopped:
        Period.from_year_and_code(now().year, _UNENCODABLE)
    printed = build_error_envelope(stopped.value)
    host = _FreeTextHost([{"note": _UNENCODABLE}, None, {"note": "synthetic-text"}])

    def reply(runtime: WindowsChannel) -> object:
        return read_document(runtime, ProfileWorkerReply, deadline=time.monotonic() + 10).root

    async def exchange(runtimes: tuple[WindowsChannel, WindowsChannel], request: object) -> object:
        runtime = runtimes[takes_read_channel(request)]
        write_document(runtime, ProfileWorkerRequest.model_validate(request), deadline=time.monotonic() + 5)
        return await asyncio.to_thread(reply, runtime)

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
                unencodable_read = _review()
                refused_read = await exchange(runtimes, unencodable_read)
                assert isinstance(refused_read, ProfileWorkerRefusal)
                assert refused_read.request_id == unencodable_read.request_id
                assert refused_read.reason is AccessDenialCode.OPERATION_UNAVAILABLE
                assert refused_read.request_faults == ()
                assert not failed.is_set() and not serving.done() and not reading.done()

                faulted_read = _review()
                refused_fault = await exchange(runtimes, faulted_read)
                assert isinstance(refused_fault, ProfileWorkerRefusal)
                assert refused_fault.request_id == faulted_read.request_id
                assert refused_fault.reason is AutomationCustodyCode.INVALID
                assert refused_fault.request_faults == (
                    RequestFault(location=(), type=printed.code, message=printed.message),
                )
                assert not failed.is_set() and not serving.done() and not reading.done()

                encodable_read = _review()
                projected = await exchange(runtimes, encodable_read)
                assert isinstance(projected, ProfileWorkerProjection)
                assert projected.request_id == encodable_read.request_id
                assert projected.document == {"note": "synthetic-text"}

                other = ProfileWorkerSubmissionAbortRequest(
                    request_id=uuid4(), upload_id=uuid4(), connection_id=uuid4(), session_id=uuid4()
                )
                accepted = await exchange(runtimes, other)
                assert isinstance(accepted, ProfileWorkerUploadAccepted)
                assert accepted.request_id == other.request_id
                assert not failed.is_set() and not serving.done() and not reading.done()
            finally:
                serving.cancel()
                reading.cancel()
                await asyncio.gather(serving, reading, return_exceptions=True)
                uploads.close()

    with (
        caplog.at_level(logging.WARNING),
        _pair(tmp_path, "operation") as (worker, runtime),
        _pair(tmp_path, "read") as (read_worker, read_runtime),
    ):
        asyncio.run(scenario(worker, runtime, read_worker, read_runtime))
    events = [record.getMessage() for record in delivered_records(caplog, worker_operation_requests.__name__)]
    assert "profile_worker_read_reply_unencodable" in events
