"""Typed local operation projections over the canonical application services."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, Field, JsonValue

from cadrumo.application.operations.frontend_requests import (
    OperationCancellationRequestV1,
    OperationDetachRequestV1,
    OperationObservationRequestV1,
    OperationObservationResultV1,
    OperationResponseApplyRequestV1,
    OperationResponseControlRequestV1,
    OperationResponseRejectRequestV1,
    OperationResultProjectionRequestV1,
    OperationReviewProjectionRequestV1,
    OperationSubmissionReceiptV1,
)
from cadrumo.application.operations.models import OperationDefinitionId, OperationId, OperationReference
from cadrumo.application.operations.registry import OperationPublicDefinitionContractV1
from cadrumo.application.operations.secret_reply import MAXIMUM_SECRET_REPLY_BYTES
from cadrumo.application.operations.secret_submission import OperationSecretRequirement
from cadrumo.core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG

from .access_vocabulary import AccessAction
from .projection_pages import ProjectionPage, ProjectionPageRequest
from .submission_payload import (
    MINIMUM_JSON_DOCUMENT_BYTES,
    SUBMISSION_PAYLOAD_MAX_BYTES,
    FinancialOperandInputDescriptor,
    SubmissionPayloadDescriptor,
)

type OperationManagementRequest = (
    OperationCancellationRequestV1
    | OperationDetachRequestV1
    | OperationResponseApplyRequestV1
    | OperationResponseRejectRequestV1
    | OperationResponseControlRequestV1
)

type OperationSecretInput = bytearray | Callable[[], bytearray]
"""A one-shot buffer or a document reader invoked after authenticated readiness."""


def operation_management_action(request: OperationManagementRequest) -> AccessAction:
    """Map the canonical control request to its independently scoped access door."""
    if isinstance(request, OperationCancellationRequestV1):
        return AccessAction.CANCEL
    if isinstance(request, OperationDetachRequestV1):
        return AccessAction.DETACH
    return AccessAction.RESPOND


class OperationTarget(BaseModel):
    """Exact connection/session coordinates, never a credential or ambient profile."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    request_id: UUID
    profile_id: UUID
    session_id: UUID


class OperationSubmit(OperationTarget):
    """Private operands decoded only by the worker's current registered owner."""

    action: Literal["operation_submit"] = "operation_submit"
    definition_id: OperationDefinitionId
    subject_ref: OperationReference
    payload_json: str = Field(
        min_length=MINIMUM_JSON_DOCUMENT_BYTES, max_length=SUBMISSION_PAYLOAD_MAX_BYTES, repr=False
    )
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=256, repr=False)
    omit_failure_detail: bool = Field(default=False, exclude_if=lambda omit: not omit)


class OperationFinancialInput(OperationTarget):
    """Volatile bounded operator input, distinct from the registered amount-free request."""

    action: Literal["operation_financial_input"] = "operation_financial_input"
    definition_id: OperationDefinitionId
    subject_ref: OperationReference
    payload_json: str = Field(
        min_length=MINIMUM_JSON_DOCUMENT_BYTES, max_length=SUBMISSION_PAYLOAD_MAX_BYTES, repr=False
    )
    idempotency_key: Literal[None] = None


class OperationSubmitPayload(OperationTarget):
    """Begin one non-resumable protected upload before canonical submission."""

    action: Literal["operation_submit_payload"] = "operation_submit_payload"
    definition_id: OperationDefinitionId
    subject_ref: OperationReference
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=256, repr=False)
    descriptor: SubmissionPayloadDescriptor | FinancialOperandInputDescriptor


class OperationControl(OperationTarget):
    """Explicit start or freshly authorized canonical continuation."""

    action: Literal["operation_start", "operation_resume"]
    operation_id: OperationId


class OperationSecret(OperationTarget):
    """Exact nonsecret requirement; bytes follow only a protected readiness reply."""

    action: Literal["operation_secret"] = "operation_secret"
    requirement: OperationSecretRequirement


class OperationObserve(OperationTarget):
    """Bounded canonical observation, requiring separate disclosure permission."""

    action: Literal["operation_observe"] = "operation_observe"
    observation: OperationObservationRequestV1


class OperationContract(OperationTarget):
    """Discover one permitted current registered definition."""

    action: Literal["operation_contract"] = "operation_contract"
    definition_id: OperationDefinitionId


class OperationResult(OperationTarget):
    """Request only a registered canonical result projection at its exact revision."""

    action: Literal["operation_result"] = "operation_result"
    result: OperationResultProjectionRequestV1


class OperationReview(OperationTarget):
    """Request a registered review projection, without acquiring response authority."""

    action: Literal["operation_review"] = "operation_review"
    review: OperationReviewProjectionRequestV1


class OperationResultPage(OperationTarget):
    """Read one bounded page of an exact settled registered result."""

    action: Literal["operation_result_page"] = "operation_result_page"
    result: OperationResultProjectionRequestV1
    page: ProjectionPageRequest


class OperationManage(OperationTarget):
    """Address one canonical lifecycle or response control through current authority."""

    action: Literal["operation_manage"] = "operation_manage"
    management: OperationManagementRequest


type OperationRequest = (
    OperationSubmit
    | OperationFinancialInput
    | OperationSubmitPayload
    | OperationSecret
    | OperationControl
    | OperationObserve
    | OperationContract
    | OperationResult
    | OperationResultPage
    | OperationReview
    | OperationManage
)


class OperationReplyIdentity(BaseModel):
    """Correlate a public reply to the verified runtime and its current connection."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    request_id: UUID
    runtime_boot_id: UUID
    connection_id: UUID


class OperationSubmitted(OperationReplyIdentity):
    """Durable submission receipt; no response capability crosses the wire."""

    kind: Literal["operation_submitted"] = "operation_submitted"
    receipt: OperationSubmissionReceiptV1


class OperationPayloadReady(OperationReplyIdentity):
    """Exact bounded upload readiness; it confers no operation or effect authority."""

    kind: Literal["operation_payload_ready"] = "operation_payload_ready"
    descriptor: SubmissionPayloadDescriptor | FinancialOperandInputDescriptor


class OperationAcknowledged(OperationReplyIdentity):
    """Lifecycle admission acknowledgement, never a claim of committed effects."""

    kind: Literal["operation_acknowledged"] = "operation_acknowledged"
    operation_id: OperationId


class OperationObserved(OperationReplyIdentity):
    """Canonical private observation released under current destination consent."""

    kind: Literal["operation_observed"] = "operation_observed"
    observation: OperationObservationResultV1


class OperationContractReply(OperationReplyIdentity):
    """The actual registered public contract, with no backend-readiness assertion."""

    kind: Literal["operation_contract"] = "operation_contract"
    contract: OperationPublicDefinitionContractV1
    request_json_schema: dict[str, JsonValue]


class OperationProjected(OperationReplyIdentity):
    """Canonical projection envelope already validated by its registered owner.

    The JSON object preserves the registered model's complete fields across
    transport. It is never populated from raw secure operands or caller data.
    """

    kind: Literal["operation_projected"] = "operation_projected"
    operation_id: OperationId
    projection_kind: Literal["result", "review"]
    document: dict[str, JsonValue]
    secret_byte_count: Annotated[int, Field(ge=1, le=MAXIMUM_SECRET_REPLY_BYTES)] | None = None
    """Set only on the person's desktop connection, when one secret frame of this many bytes follows.

    The frame is the act's one-shot secret reply: a UTF-8 JSON object whose
    ``kind`` names it, written once and never again for the same result.
    """
    frame_omits_when_unset: ClassVar[frozenset[str]] = frozenset({"secret_byte_count"})


class OperationManaged(OperationReplyIdentity):
    """Canonical validated service outcome released under current policy."""

    kind: Literal["operation_managed"] = "operation_managed"
    operation_id: OperationId
    document: dict[str, JsonValue]


class OperationPage(OperationReplyIdentity):
    """A result page released under newly checked current disclosure authority."""

    kind: Literal["operation_page"] = "operation_page"
    operation_id: OperationId
    page: ProjectionPage


type OperationReply = (
    OperationSubmitted
    | OperationPayloadReady
    | OperationAcknowledged
    | OperationObserved
    | OperationContractReply
    | OperationProjected
    | OperationManaged
    | OperationPage
)
