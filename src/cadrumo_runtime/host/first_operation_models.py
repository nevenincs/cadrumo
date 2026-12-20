"""The message models the runtime builds while relaying a profile's first operation.

Pydantic defers each of these validators to its first use, so the first read
after a sign-in paid their builds inside the request. A runtime preparing a
profile for its sign-in builds them first, while nobody waits.
"""

from __future__ import annotations

from collections.abc import Iterator
from importlib import import_module
from types import ModuleType
from typing import Final

from cadrumo.core.deferred_models import DeferredModels, build_deferred_models

FIRST_OPERATION_MODELS: Final[tuple[DeferredModels, ...]] = (
    DeferredModels(
        "cadrumo.application.operations.frontend_requests",
        (
            "OperationObservationRequestV1",
            "OperationResultProjectionRequestV1",
            "OperationResultProjectionSuccessV1",
        ),
    ),
    DeferredModels("cadrumo.application.operations.registry", ("OperationPublicDefinitionDescriptionV1",)),
    DeferredModels(
        "cadrumo_client.contracts.operation_access",
        (
            "OperationContract",
            "OperationContractReply",
            "OperationSubmit",
            "OperationSubmitted",
            "OperationControl",
            "OperationAcknowledged",
            "OperationObserve",
            "OperationObserved",
            "OperationResultPage",
            "OperationPage",
            "OperationResultDocument",
            "OperationDocument",
        ),
    ),
    DeferredModels("cadrumo_client.contracts.projection_pages", ("ProjectionPageRequest",)),
    DeferredModels("cadrumo_client.contracts.session_events", ("OperationChanged",)),
    DeferredModels(
        "cadrumo_runtime.contracts.profile_worker",
        (
            "ProfileWorkerContractRequest",
            "ProfileWorkerSubmitRequest",
            "ProfileWorkerOperationRequest",
            "ProfileWorkerObserveRequest",
            "ProfileWorkerProjectPageRequest",
            "ProfileWorkerProjectDocumentRequest",
        ),
    ),
    DeferredModels(
        "cadrumo_runtime.contracts.worker_authorization",
        (
            "WorkerAuthorityChecked",
            "WorkerRetirementBeat",
            "WorkerAuthorizationAcknowledgement",
            "WorkerAuthorizationPermit",
            "WorkerAuthorizationRelease",
            "WorkerAuthorizationReleased",
        ),
    ),
)
"""Each defining module and the models in it the runtime builds relaying a first read."""


def imported_models(declarations: tuple[DeferredModels, ...]) -> Iterator[tuple[ModuleType, tuple[str, ...]]]:
    """Import each declared defining module, with the names it declares."""
    return ((import_module(declaration.module), declaration.names) for declaration in declarations)


def prepare_first_operation_models() -> int:
    """Build the first operation's deferred message models now; return how many were deferred."""
    return build_deferred_models(imported_models(FIRST_OPERATION_MODELS))


__all__ = ["FIRST_OPERATION_MODELS", "imported_models", "prepare_first_operation_models"]
