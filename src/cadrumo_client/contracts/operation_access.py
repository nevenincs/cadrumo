"""Typed local operation projections over the canonical application services."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, ClassVar, Final, Literal
from uuid import UUID

from pydantic import BaseModel, Field, JsonValue, model_validator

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
from cadrumo.application.operations.persistence.replay import OperationReplayLimit
from cadrumo.application.operations.registry import (
    OperationPublicDefinitionContractV1,
    OperationPublicDefinitionDescriptionV1,
)
from cadrumo.application.operations.secret_reply import MAXIMUM_SECRET_REPLY_BYTES
from cadrumo.application.operations.secret_submission import OperationSecretRequirement
from cadrumo.core.identity.digest import ContentDigest
from cadrumo.core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG

from .access_refusals import AccessDenialCode
from .access_vocabulary import AccessAction
from .automation_codes import AutomationCustodyCode
from .contracts import RefusalCode
from .projection_pages import PROJECTION_DOCUMENT_MAX_BYTES, ProjectionPage, ProjectionPageRequest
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


class OperationSubmitFields(OperationTarget):
    """The registered request one submission carries, whichever exchange carries it."""

    definition_id: OperationDefinitionId
    subject_ref: OperationReference
    payload_json: str = Field(
        min_length=MINIMUM_JSON_DOCUMENT_BYTES, max_length=SUBMISSION_PAYLOAD_MAX_BYTES, repr=False
    )
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=256, repr=False)
    omit_failure_detail: bool = Field(default=False, exclude_if=lambda omit: not omit)


class OperationSubmit(OperationSubmitFields):
    """Private operands decoded only by the worker's current registered owner."""

    action: Literal["operation_submit"] = "operation_submit"


OPERATION_RUN_SETTLE_WAIT_MAX_MS: Final = 10_000
"""The longest a run may ask the runtime to wait for its operation to settle before observing it."""


class OperationRun(OperationSubmitFields):
    """Submit, start and observe one operation in a single exchange.

    It is the same submission, start and observation the separate frames make,
    each authorized as they are, joined so a short operation costs one round
    trip. The runtime waits up to ``settle_wait_ms`` for the operation to settle
    before it observes it. A submission that needs a secret is answered with its
    receipt alone, so the secret keeps its own frame and the start follows it.
    """

    action: Literal["operation_run"] = "operation_run"
    settle_wait_ms: Annotated[int, Field(ge=0, le=OPERATION_RUN_SETTLE_WAIT_MAX_MS)] = 0
    page_limit: OperationReplayLimit = 1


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


OPERATION_CONTRACTS_MAXIMUM_DEFINITIONS: Final = 1024
"""The most definitions one description read names; every registered operation fits within it."""


class OperationContractHeld(BaseModel):
    """A description the asker already holds, named by its definition and its contract digest."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    definition_id: OperationDefinitionId
    definition_contract_digest: ContentDigest


class OperationContracts(OperationTarget):
    """Discover several permitted current registered definitions in one exchange, each as one read would.

    ``held`` names descriptions the asker already has. A permitted definition
    whose current contract digest is the one held is answered as unchanged
    rather than described again; authorization is the same as for a description.
    """

    action: Literal["operation_contracts"] = "operation_contracts"
    definition_ids: tuple[OperationDefinitionId, ...] = Field(
        min_length=1, max_length=OPERATION_CONTRACTS_MAXIMUM_DEFINITIONS
    )
    held: tuple[OperationContractHeld, ...] = Field(default=(), max_length=OPERATION_CONTRACTS_MAXIMUM_DEFINITIONS)

    @model_validator(mode="after")
    def _held_among_asked(self) -> OperationContracts:
        held = [item.definition_id for item in self.held]
        if len(set(held)) != len(held) or not set(held) <= set(self.definition_ids):
            raise ValueError("a held description must name a definition asked for, once")
        return self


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


class OperationResultDocument(OperationTarget):
    """Read an exact settled registered result whole, in one exchange.

    It is the result every page of :class:`OperationResultPage` is sliced
    from, released once under the same disclosure authority a page takes and
    answered by :class:`OperationDocument`.
    """

    action: Literal["operation_result_document"] = "operation_result_document"
    result: OperationResultProjectionRequestV1


class OperationManage(OperationTarget):
    """Address one canonical lifecycle or response control through current authority."""

    action: Literal["operation_manage"] = "operation_manage"
    management: OperationManagementRequest


type OperationRequest = (
    OperationSubmit
    | OperationRun
    | OperationFinancialInput
    | OperationSubmitPayload
    | OperationSecret
    | OperationControl
    | OperationObserve
    | OperationContract
    | OperationContracts
    | OperationResult
    | OperationResultPage
    | OperationResultDocument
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


class OperationRan(OperationReplyIdentity):
    """A run's durable receipt, whether its start was admitted, and its first observation.

    ``start_refusal`` names why a submitted operation was not started; it stays
    submitted, as after a refused start frame. ``observation`` is absent when the
    operation was not started or its observation was not released; the separate
    observe frame then asks again and is answered with its own refusal.
    """

    kind: Literal["operation_ran"] = "operation_ran"
    receipt: OperationSubmissionReceiptV1
    started: bool
    start_refusal: AccessDenialCode | AutomationCustodyCode | RefusalCode | None = None
    observation: OperationObservationResultV1 | None = None

    @model_validator(mode="after")
    def _observed_only_once_started(self) -> OperationRan:
        if self.started and self.start_refusal is not None:
            raise ValueError("a started operation has no start refusal")
        if not self.started and self.observation is not None:
            raise ValueError("only a started operation is observed")
        return self

    def submitted(self) -> OperationSubmitted:
        """The submission's reply, as its own frame answers it."""
        return OperationSubmitted(
            request_id=self.request_id,
            runtime_boot_id=self.runtime_boot_id,
            connection_id=self.connection_id,
            receipt=self.receipt,
        )

    def acknowledged(self) -> OperationAcknowledged | None:
        """The start's acknowledgement, as its own frame answers it; None when it was not started."""
        if not self.started:
            return None
        return OperationAcknowledged(
            request_id=self.request_id,
            runtime_boot_id=self.runtime_boot_id,
            connection_id=self.connection_id,
            operation_id=self.receipt.operation_id,
        )

    def observed(self) -> OperationObserved | None:
        """The first observation, as the observe frame answers it; None when none was released."""
        if self.observation is None:
            return None
        return OperationObserved(
            request_id=self.request_id,
            runtime_boot_id=self.runtime_boot_id,
            connection_id=self.connection_id,
            observation=self.observation,
        )


class OperationObserved(OperationReplyIdentity):
    """Canonical private observation released under current destination consent."""

    kind: Literal["operation_observed"] = "operation_observed"
    observation: OperationObservationResultV1


class OperationContractReply(OperationReplyIdentity):
    """The actual registered public contract, with no backend-readiness assertion."""

    kind: Literal["operation_contract"] = "operation_contract"
    contract: OperationPublicDefinitionContractV1
    request_json_schema: dict[str, JsonValue]


class OperationContractWithheld(BaseModel):
    """A definition asked for that this session may not be described, and the reason one read of it gives."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    definition_id: OperationDefinitionId
    code: AccessDenialCode


class OperationContractsReply(OperationReplyIdentity):
    """Every definition asked for: described, or withheld with the reason one read of it gives.

    Each description is the one :class:`OperationContractReply` carries for its
    definition, under the same checks, all observed under one profile fence.
    """

    kind: Literal["operation_contracts"] = "operation_contracts"
    descriptions: tuple[OperationPublicDefinitionDescriptionV1, ...]
    withheld: tuple[OperationContractWithheld, ...]
    unchanged: tuple[OperationDefinitionId, ...] = ()
    """Permitted definitions the asker holds at their current contract digest."""


OPERATION_CONTRACTS_MAXIMUM_BYTES: Final = 8 * 1024 * 1024
"""The bound of one transferred description set; every registered operation's description fits well within it."""


class OperationContractsTransfer(OperationReplyIdentity):
    """Announce an :class:`OperationContractsReply` too large for one frame, correlated before its chunks are read."""

    kind: Literal["operation_contracts_transfer"] = "operation_contracts_transfer"
    byte_count: Annotated[int, Field(ge=MINIMUM_JSON_DOCUMENT_BYTES, le=OPERATION_CONTRACTS_MAXIMUM_BYTES)]
    payload_digest: ContentDigest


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


class OperationDocument(OperationReplyIdentity):
    """A whole result released under newly checked current disclosure authority.

    The canonical document's ``total_bytes`` follow this reply as byte frames
    and reproduce ``document_digest``; nothing else follows it.
    """

    kind: Literal["operation_document"] = "operation_document"
    operation_id: OperationId
    total_bytes: Annotated[int, Field(ge=MINIMUM_JSON_DOCUMENT_BYTES, le=PROJECTION_DOCUMENT_MAX_BYTES)]
    document_digest: ContentDigest


type OperationReply = (
    OperationSubmitted
    | OperationPayloadReady
    | OperationAcknowledged
    | OperationRan
    | OperationObserved
    | OperationContractReply
    | OperationContractsReply
    | OperationContractsTransfer
    | OperationProjected
    | OperationManaged
    | OperationPage
    | OperationDocument
)
