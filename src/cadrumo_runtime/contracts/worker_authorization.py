"""Bounded authorization handshakes between an owned worker and its runtime."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, Field, NonNegativeInt, RootModel, SecretBytes, model_validator

from cadrumo.application.operations.models import OperationId
from cadrumo.application.user_profile.automation_enrollment import AutomationInventory, EnrollmentTransition
from cadrumo.application.user_profile.automation_operations import AUTOMATION_INVENTORY_OPERATION_DEFINITION_ID
from cadrumo.core.identity.digest import ContentDigest
from cadrumo.core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from cadrumo.core.time.utc import UtcInstant
from cadrumo_client.contracts.access_refusals import AccessAllowed, OperationResponseScopeAllowed
from cadrumo_client.contracts.access_vocabulary import AccessAction, OperationAccessPolicy, OperationAccessRequest
from cadrumo_client.contracts.model_runs import (
    MODEL_RUN_MAX_BODY_BYTES,
    ModelRunHeader,
    ModelRunOutcome,
    ModelRunTaskKind,
    require_run_carries_a_body,
)
from cadrumo_client.contracts.profile_access import AccessRefusal

from .worker_enrollment import (
    WorkerApprovalPhaseResult,
    WorkerApprovalPublication,
    WorkerApprovalPublished,
    WorkerApprovalReady,
    WorkerApprovalRequest,
)

WORKER_AUTOMATION_INVENTORY_MAX_BYTES = 1024 * 1024
"""Largest complete inventory the runtime releases; its permit travels in bounded chunks."""

WORKER_AUTOMATION_INVENTORY_PERMIT_MAX_BYTES = WORKER_AUTOMATION_INVENTORY_MAX_BYTES + 1024
"""Largest inventory permit: the inventory plus its fixed permit fields."""


class WorkerAuthorizationRequest(BaseModel):
    """Operation-owner coordinates supplied only over a kernel-verified worker connection."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["authorize"] = "authorize"
    request_id: UUID
    connection_id: UUID
    session_id: UUID
    operation_id: OperationId
    request: OperationAccessRequest
    policy: OperationAccessPolicy


class WorkerResponseScopeRequest(BaseModel):
    """Profile scope for a response; no claim about the worker's transaction bearer."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["response_scope"] = "response_scope"
    request_id: UUID
    connection_id: UUID
    session_id: UUID
    operation_id: OperationId
    request: OperationAccessRequest
    policy: OperationAccessPolicy

    @model_validator(mode="after")
    def _require_response(self) -> WorkerResponseScopeRequest:
        if self.request.action is not AccessAction.RESPOND:
            raise ValueError("response scope requires a response action")
        return self


class WorkerAutomationInventoryRequest(BaseModel):
    """Ask the runtime owner for one human-only inventory under a held fence."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["automation_inventory"] = "automation_inventory"
    request_id: UUID
    connection_id: UUID
    session_id: UUID
    operation_id: OperationId
    request: OperationAccessRequest
    policy: OperationAccessPolicy

    @model_validator(mode="after")
    def _require_inventory_start(self) -> WorkerAutomationInventoryRequest:
        if (
            self.request.action is not AccessAction.START
            or self.request.definition_id != AUTOMATION_INVENTORY_OPERATION_DEFINITION_ID
            or self.policy.definition_id != self.request.definition_id
        ):
            raise ValueError("automation inventory requires its registered START action")
        return self


WORKER_OPERATIONS_ADVANCED_MAX = 64
"""Operations one progress report may name; a busier worker sends another."""


class WorkerOperationsAdvanced(BaseModel):
    """Operations whose journal the worker has committed since its last report.

    It names operations only and grants nothing: the runtime cues the
    connections observing them, which then observe again under their own
    authority.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["operations_advanced"] = "operations_advanced"
    request_id: UUID
    # Empty only when no operation moved but the profile's records did, as when a background refresh stored answers.
    operation_ids: Annotated[tuple[OperationId, ...], Field(max_length=WORKER_OPERATIONS_ADVANCED_MAX)]
    records_changed: bool = False
    # Those whose settlement committed, so the runtime's cue diagnostics keep their lines.
    settled: Annotated[tuple[OperationId, ...], Field(max_length=WORKER_OPERATIONS_ADVANCED_MAX)] = ()

    @model_validator(mode="after")
    def _settled_are_reported(self) -> WorkerOperationsAdvanced:
        if not self.operation_ids and not self.records_changed:
            raise ValueError("a report names an operation or says the records changed")
        if not set(self.settled) <= set(self.operation_ids):
            raise ValueError("a settled operation is one of the reported operations")
        return self


type WorkerAuthorityRequest = Annotated[
    WorkerAuthorizationRequest | WorkerResponseScopeRequest, Field(discriminator="kind")
]


class WorkerAuthorityCheck(BaseModel):
    """Ask whether one stage is admitted now, for a caller that runs no body under the answer.

    The runtime evaluates admission and answers at once. It holds no fence and
    issues no permit, so a COMMIT, whose fence is what it asks for, is never
    checked this way.

    ``ahead`` is the same operation's START, which the runtime evaluates in
    the same look when the SUBMIT is admitted, so the worker need not ask
    again while that evaluation is fresh.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["check"] = "check"
    authority: WorkerAuthorityRequest
    ahead: WorkerAuthorizationRequest | None = None

    @model_validator(mode="after")
    def _refuse_commit(self) -> WorkerAuthorityCheck:
        if self.authority.request.action is AccessAction.COMMIT:
            raise ValueError("a COMMIT holds its fence and is never only checked")
        return self

    @model_validator(mode="after")
    def _ahead_is_this_submissions_start(self) -> WorkerAuthorityCheck:
        ahead = self.ahead
        if ahead is not None and (
            self.authority.request.action is not AccessAction.SUBMIT
            or ahead.request.action is not AccessAction.START
            or ahead.connection_id != self.authority.connection_id
            or ahead.session_id != self.authority.session_id
            or ahead.operation_id != self.authority.operation_id
            or ahead.request.definition_id != self.authority.request.definition_id
        ):
            raise ValueError("only a SUBMIT is checked with the START of the same operation and session ahead")
        return self


WORKER_RETIREMENT_BEAT_SECONDS = 0.05
"""How often the runtime states its retirement sequence to a watching worker."""

WORKER_RETIREMENT_STALL_SECONDS = 0.25
"""The silence after which a worker holds its retirement watch stalled, and so every session retired."""

WORKER_START_EVALUATION_SECONDS = 0.25
"""How long a runtime evaluation of one START lets the worker begin that START without asking again."""


class WorkerRetirementWatch(BaseModel):
    """Ask the runtime to state its retirement sequence on this connection until it closes.

    The connection then carries nothing else. It grants nothing: it only lets
    the worker learn, in order, that the runtime ended a session.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["retirement_watch"] = "retirement_watch"
    request_id: UUID


class WorkerRetirementBeat(BaseModel):
    """The runtime's retirement sequence now; it rises by one each time the runtime ends sessions."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["retirement_beat"] = "retirement_beat"
    request_id: UUID
    runtime_boot_id: UUID
    retirement_sequence: NonNegativeInt


type WorkerAuthorityEnvelopeRequest = Annotated[
    WorkerAuthorizationRequest
    | WorkerResponseScopeRequest
    | WorkerAutomationInventoryRequest
    | WorkerApprovalRequest
    | WorkerOperationsAdvanced
    | WorkerAuthorityCheck
    | WorkerRetirementWatch,
    Field(discriminator="kind"),
]


class WorkerAuthorityEnvelope(RootModel[WorkerAuthorityEnvelopeRequest]):
    """Closed internal admission requests, accepted only from the owned worker."""


class WorkerAuthorizationPermit(BaseModel):
    """One held fence on this native connection, never a transferable capability."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["authorized"] = "authorized"
    request_id: UUID
    runtime_boot_id: UUID
    permit_id: UUID
    expires_at: UtcInstant


class WorkerResponseScopePermit(BaseModel):
    """Held profile scope only; never a response capability or an effect permit."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["response_scope_held"] = "response_scope_held"
    request_id: UUID
    runtime_boot_id: UUID
    permit_id: UUID
    expires_at: UtcInstant


class WorkerAuthorityChecked(BaseModel):
    """Admission held when the runtime answered; nothing is held once this is sent."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["checked"] = "checked"
    request_id: UUID
    runtime_boot_id: UUID
    expires_at: UtcInstant
    # The runtime's retirement sequence when it evaluated; a later retirement carries a higher one.
    retirement_sequence: NonNegativeInt
    # Whether the START sent ahead was admitted in the same look.
    ahead_admitted: bool = False


class WorkerAutomationInventoryPermit(BaseModel):
    """Human inventory released only while this native authorization is held."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["automation_inventory_held"] = "automation_inventory_held"
    request_id: UUID
    runtime_boot_id: UUID
    permit_id: UUID
    expires_at: UtcInstant
    inventory: AutomationInventory


class WorkerAutomationInventoryTransfer(BaseModel):
    """Announce one inventory permit, which follows as ordered chunks of its canonical JSON.

    The worker accepts the permit only when the chunks reproduce this byte
    count and digest and the permit names this request, boot and permit.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["automation_inventory_transfer"] = "automation_inventory_transfer"
    request_id: UUID
    runtime_boot_id: UUID
    permit_id: UUID
    byte_count: Annotated[int, Field(ge=2, le=WORKER_AUTOMATION_INVENTORY_PERMIT_MAX_BYTES)]
    payload_digest: ContentDigest


@dataclass(frozen=True, slots=True)
class WorkerAutomationInventoryAllowed:
    """Trusted parent result, scoped to one connection's live human authority."""

    expires_at: UtcInstant
    inventory: AutomationInventory


class WorkerAuthorizationRelease(BaseModel):
    """Release one exact held fence; this says nothing about rollback or domain outcome."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["release"] = "release"
    request_id: UUID
    permit_id: UUID


class WorkerAuthorizationReleased(BaseModel):
    """Acknowledge release only after the authority guard has exited."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["released"] = "released"
    request_id: UUID
    permit_id: UUID


class WorkerModelRun(BaseModel):
    """Ask the runtime to have the profile's agent service answer one lookup or run.

    Sent under a held START permit. A lookup names its role and task kind and carries no
    header and no body; a run's body follows on secret frames. Nothing here, and nothing in the
    reply, is a credential.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["model_run"] = "model_run"
    request_id: UUID
    permit_id: UUID
    command_id: UUID
    role: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
    task_kind: ModelRunTaskKind | None = None
    header: ModelRunHeader | None = None
    body_byte_count: Annotated[NonNegativeInt, Field(le=MODEL_RUN_MAX_BODY_BYTES)] = 0

    @model_validator(mode="after")
    def _run_carries_a_body(self) -> WorkerModelRun:
        require_run_carries_a_body(
            header=self.header, role=self.role, task_kind=self.task_kind, body_byte_count=self.body_byte_count
        )
        return self


class WorkerModelRunResult(BaseModel):
    """The service's answer to one model-run instruction; served reply text follows on secret frames."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["model_run_result"] = "model_run_result"
    request_id: UUID
    permit_id: UUID
    command_id: UUID
    runtime_boot_id: UUID
    outcome: ModelRunOutcome


class WorkerAuthorizationInstruction(
    RootModel[
        Annotated[
            WorkerAuthorizationRelease | WorkerApprovalPublication | WorkerModelRun,
            Field(discriminator="kind"),
        ]
    ]
):
    """Only explicit release, an approval phase or a model run may use a held fence."""


class WorkerAuthorizationAcknowledgement(BaseModel):
    """Confirm consumption before a native pipe server closes its reply buffer."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["acknowledge"] = "acknowledge"
    request_id: UUID


class WorkerAuthorizationReply(
    RootModel[
        Annotated[
            WorkerAuthorizationPermit
            | WorkerResponseScopePermit
            | WorkerAutomationInventoryTransfer
            | WorkerAuthorityChecked
            | WorkerAuthorizationReleased
            | WorkerApprovalReady
            | WorkerApprovalPhaseResult
            | WorkerApprovalPublished
            | AccessRefusal,
            Field(discriminator="kind"),
        ]
    ]
):
    """The closed internal reply union for authorization, refusal and release."""


class WorkerAuthorizationOwner(Protocol):
    """Thread-affine application guard called only for the exact owned worker."""

    def authorize(
        self, request: WorkerAuthorityRequest
    ) -> AbstractContextManager[AccessAllowed | OperationResponseScopeAllowed]:
        """Evaluate current authority, holding the profile's admission guard while the caller is inside."""
        ...

    def commit_body(self) -> AbstractContextManager[None]:
        """Hold the profile's commit hold for one commit body, from before its admission to its release.

        Entering waits for another commit body and for a revocation under way.
        While it is held no revocation releases a session's custody; admission
        checks of the profile are not held up.
        """
        ...

    def automation_inventory(
        self, request: WorkerAutomationInventoryRequest
    ) -> AbstractContextManager[WorkerAutomationInventoryAllowed]:
        """Read inventory for the original human session while its fence is held."""
        ...

    def retirement_sequence(self) -> int:
        """Return how many times this profile's sessions have been ended; never blocks."""
        ...

    def operations_advanced(
        self,
        operation_ids: tuple[OperationId, ...],
        *,
        records_changed: bool = False,
        settled: tuple[OperationId, ...] = (),
    ) -> None:
        """Cue the connections observing these operations of the worker's profile; never blocks.

        ``settled`` names those whose settlement committed, for diagnostics only.
        """
        ...

    def approval_preflight(self, request: WorkerApprovalRequest) -> None:
        """Validate current human authority before accepting any protected proof."""
        ...

    def approval_phase(self, request: WorkerApprovalRequest, password: SecretBytes | None) -> bool | None:
        """Run proof or delivery without holding the profile publication fence."""
        ...

    def approval_publication(
        self, authority: WorkerAuthorizationRequest, command: WorkerApprovalPublication
    ) -> EnrollmentTransition | None:
        """Run one canonical phase on the thread already holding COMMIT authority."""
        ...

    def model_run(
        self, authority: WorkerAuthorizationRequest, command: WorkerModelRun, body: bytearray
    ) -> tuple[ModelRunOutcome, bytearray]:
        """Have the profile's admitted agent service answer one lookup or run; blocks until it does."""
        ...
