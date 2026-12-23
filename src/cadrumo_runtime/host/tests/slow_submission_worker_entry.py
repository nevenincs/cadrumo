"""Run the real profile worker with each submission of one definition held on its execution channel.

The hold is an asynchronous wait before the real dispatch, so the worker's
event loop stays free and only that one frame of the operation channel lasts
long: the shape of a submission that spends seconds admitting its request.
"""

from __future__ import annotations

import asyncio

import pytest

from cadrumo.application.overview.read_request import OVERVIEW_READ_DEFINITION_IDS, OverviewReadKind
from cadrumo_runtime.adapters.worker_transport import WorkerChannel
from cadrumo_runtime.contracts.profile_worker import ProfileWorkerSubmitRequest
from cadrumo_runtime.host import worker_operation_requests
from cadrumo_runtime.host.operation_host import ProfileWorkerOperationHost
from cadrumo_runtime.host.worker import run
from cadrumo_runtime.host.worker_submission_staging import WorkerSubmissionStaging

HELD_DEFINITION_ID = OVERVIEW_READ_DEFINITION_IDS[OverviewReadKind.CALENDAR]
HELD_SECONDS = 6.0

_dispatch = worker_operation_requests.dispatch_request


async def _held_dispatch(
    channel: WorkerChannel,
    operations: ProfileWorkerOperationHost,
    request: object,
    uploads: WorkerSubmissionStaging,
) -> None:
    if isinstance(request, ProfileWorkerSubmitRequest) and request.definition_id == HELD_DEFINITION_ID:
        await asyncio.sleep(HELD_SECONDS)
    await _dispatch(channel, operations, request, uploads)


if __name__ == "__main__":
    pytest.MonkeyPatch().setattr(worker_operation_requests, "dispatch_request", _held_dispatch)
    raise SystemExit(run())
