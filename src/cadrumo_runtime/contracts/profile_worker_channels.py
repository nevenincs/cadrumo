"""Which of a profile worker's execution channels serves each operation request.

The runtime chooses the channel from a request's class with these predicates
and the worker refuses a request on the other one, so both sides apply one
classification.
"""

from __future__ import annotations

from typing import TypeGuard

from cadrumo.application.operations.frontend_requests import OperationResponseControlRequestV1

from .profile_worker import (
    ProfileWorkerContractRequest,
    ProfileWorkerManageRequest,
    ProfileWorkerObserveRequest,
    ProfileWorkerProjectDocumentRequest,
    ProfileWorkerProjectPageRequest,
    ProfileWorkerProjectRequest,
)

type ProfileWorkerReadRequest = (
    ProfileWorkerObserveRequest
    | ProfileWorkerProjectRequest
    | ProfileWorkerProjectPageRequest
    | ProfileWorkerProjectDocumentRequest
    | ProfileWorkerManageRequest
)


def is_read(request: object) -> TypeGuard[ProfileWorkerReadRequest]:
    """Tell whether a request only reads: an observation, a projection, a result page or document, or a review."""
    if isinstance(request, ProfileWorkerManageRequest):
        # Applying and rejecting a review extend this request type; only the type itself inspects.
        return type(request.management) is OperationResponseControlRequestV1
    return isinstance(
        request,
        ProfileWorkerObserveRequest
        | ProfileWorkerProjectRequest
        | ProfileWorkerProjectPageRequest
        | ProfileWorkerProjectDocumentRequest,
    )


def takes_read_channel(request: object) -> bool:
    """Tell whether a request is served on the read channel: a read, or a contract description.

    Every other request, including each step of a submitted run, is served on
    the operation channel.
    """
    return is_read(request) or isinstance(request, ProfileWorkerContractRequest)
