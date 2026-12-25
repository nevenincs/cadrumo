"""Closed local profile-admission messages; credentials use separate bounded frames."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, RootModel, model_validator

from cadrumo.application.operations.models import OperationId
from cadrumo.application.user_profile.proof_cancellation import ProfileProofCancellation
from cadrumo.core.identity.digest import ContentDigest
from cadrumo.core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from cadrumo.core.operations import OperationEffect, OperationFrontendProjection
from cadrumo.core.profile_session import ProfileHumanLoginReceipt
from cadrumo.core.request_faults import MAX_REQUEST_FAULTS, RequestFault

from .access_management import (
    AccessManagementReply,
    AccessManagementRequest,
    SessionInventoryTransfer,
)
from .access_refusals import AccessDenialCode, ProfileAccessStatus
from .access_vocabulary import (
    AccessScope,
    AuthorityState,
    DisclosurePage,
    DisclosurePageRequest,
)
from .attendance import AttendanceAsk, AttendanceDecide, AttendanceDecided, AttendanceInventory, AttendancePending
from .automation_codes import AutomationCustodyCode
from .bootstrap import (
    PasswordReset,
    PasswordResetCompleted,
    PasswordResetPrepare,
    PasswordResetPrepared,
    PasswordResetRefused,
)
from .bootstrap_delete import (
    ProfileDelete,
    ProfileDeleted,
    ProfileDeletePrepare,
    ProfileDeletePrepared,
    ProfileDeleteRefused,
)
from .contracts import RefusalCode
from .enrollment_access import EnrollmentReply, EnrollmentRequest
from .extension_records import ExtensionRecordReply, ExtensionRecordRequest
from .installation_requests import InstallationActRequest, InstallationReply, InstallationReplyTransfer
from .model_runs import ModelRunCompleted, ModelRunCompleteRequest, ModelRunFetched, ModelRunFetchRequest
from .operation_access import OperationReply, OperationRequest
from .profile_selection import (
    ActiveProfileReply,
    ActiveProfileRequest,
    LoginTargetReply,
    LoginTargetRequest,
    ProfileListingReply,
    ProfileListingRequest,
)
from .service_access import (
    ApplicationAttach,
    ApplicationAttached,
    DoorConnect,
    DoorConnected,
    DoorRegistered,
    DoorRegistration,
    DoorSwitchOff,
    DoorSwitchState,
    DoorTicketIssued,
    DoorTicketRequest,
    KeyVerification,
    KeyVerified,
    ServiceAdmission,
    ServiceAdmissionPending,
    ServiceAdmissionStatusQuery,
    ServiceConnect,
    ServiceConnected,
)
from .sign_in import HumanSignedOut, SignInStatusReply, SignInStatusRequest
from .sign_in_outcomes import SignInRefusal
from .submission_payload import MINIMUM_JSON_DOCUMENT_BYTES
from .view_stream import ViewAttachRequest, ViewConnect

type HumanProofMethod = Literal["password", "receipt"]


_SIGN_IN_FRONTENDS = frozenset(
    {OperationFrontendProjection.CLI, OperationFrontendProjection.TUI, OperationFrontendProjection.DESKTOP}
)


@dataclass(frozen=True, slots=True)
class HumanProof:
    """Borrowed secret and native login context, never a serialized credential."""

    method: HumanProofMethod
    secret: bytearray = field(repr=False)
    originating_login_id: str
    persist_receipt: bool = False
    timeout_deadline: float | None = None
    attempt_id: UUID | None = None
    cancellation: ProfileProofCancellation | None = field(default=None, repr=False)


class ProfileLogin(BaseModel):
    """Name an exact profile and credential class, without asserting native identity."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    action: Literal["profile_login"] = "profile_login"
    request_id: UUID
    profile_id: UUID
    method: Literal["password", "receipt", "api_key"]
    frontend: OperationFrontendProjection
    scope: AccessScope | None = None
    persist_receipt: bool = False
    #: The person signs in to this profile with its saved sign-in, which hands the
    #: profile over as a password does. Omit the unset intent so the ordinary
    #: resume frame stays unchanged.
    hand_over: bool = Field(default=False, exclude_if=lambda value: value is False)

    @model_validator(mode="after")
    def _handover_is_a_person_resuming(self) -> ProfileLogin:
        # A password always hands over and a key never does; no agent frontend signs a person in.
        if self.hand_over and (self.method != "receipt" or self.frontend not in _SIGN_IN_FRONTENDS):
            raise ValueError("a handover resumes a saved sign-in at a person's frontend")
        return self


class ProfileLoginStatusQuery(BaseModel):
    """Claim or cancel only this verified connection's exact pending login."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    action: Literal["profile_login_status", "profile_login_cancel"]
    request_id: UUID
    profile_id: UUID
    login_request_id: UUID


class ProfileLoginPending(BaseModel):
    """The runtime owns this proof attempt; this handle grants no session."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["profile_login_pending"] = "profile_login_pending"
    request_id: UUID
    runtime_boot_id: UUID
    connection_id: UUID
    profile_id: UUID
    login_request_id: UUID


class SessionRequest(BaseModel):
    """Address one connection-bound lease; its identifier is never a bearer."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    action: Literal["session_status", "session_refresh", "session_activity", "session_lock", "human_sign_out"]
    request_id: UUID
    profile_id: UUID
    session_id: UUID
    target_session_id: UUID | None = None


class HeldWork(StrEnum):
    """What the person can start in the signed-in application that holds their sign-in until it ends."""

    AGENT_RUN = "agent_run"
    PROVIDER_SIGN_IN = "provider_sign_in"
    """A sign-in at an AI provider, which the person finishes in their browser, outside the application."""


class HeldWorkPhase(StrEnum):
    """What the work the person started is doing now, as its own owner says."""

    STARTED = "started"
    RUNNING = "running"
    WAITING = "waiting"
    """An agent run waits for the person: a permission or any other pending interaction."""
    ENDED = "ended"


class HeldWorkReport(BaseModel):
    """Report work the person started, under the person's own session.

    It is a record of its own because it is not the person's activity: work
    under way holds the sign-in, within its absolute limit, and attends nothing.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    action: Literal["held_work_report"] = "held_work_report"
    request_id: UUID
    profile_id: UUID
    session_id: UUID
    work: HeldWork
    work_id: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,127}$")
    phase: HeldWorkPhase


class ProfileDisclosurePageRequest(BaseModel):
    """Read one page of the disclosures the caller's own status counts.

    It is a record of its own, apart from the session requests, because it
    reads and never changes a session.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    action: Literal["session_disclosures"] = "session_disclosures"
    request_id: UUID
    profile_id: UUID
    session_id: UUID
    page: DisclosurePageRequest


class Request(
    RootModel[
        Annotated[
            ProfileLogin
            | ProfileLoginStatusQuery
            | ProfileDeletePrepare
            | ProfileDelete
            | PasswordResetPrepare
            | PasswordReset
            | SignInStatusRequest
            | ActiveProfileRequest
            | LoginTargetRequest
            | ProfileListingRequest
            | SessionRequest
            | ProfileDisclosurePageRequest
            | HeldWorkReport
            | AttendanceAsk
            | AttendanceDecide
            | OperationRequest
            | EnrollmentRequest
            | AccessManagementRequest
            | InstallationActRequest
            | ServiceConnect
            | ServiceAdmission
            | ServiceAdmissionStatusQuery
            | ExtensionRecordRequest
            | ModelRunFetchRequest
            | ModelRunCompleteRequest
            | ViewAttachRequest
            | ViewConnect
            | ApplicationAttach
            | DoorRegistration
            | DoorConnect
            | DoorTicketRequest
            | DoorSwitchOff
            | KeyVerification,
            Field(discriminator="action"),
        ]
    ]
):
    """The exhaustive public request door, excluding arbitrary command dispatch."""


class SecretReady(BaseModel):
    """Authorize exactly one following secret frame after native/profile preflight."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["secret_ready"] = "secret_ready"
    request_id: UUID
    runtime_boot_id: UUID
    connection_id: UUID


class ProfileStatus(BaseModel):
    """Release only the canonical nonsecret access projection."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["profile_status"] = "profile_status"
    request_id: UUID
    runtime_boot_id: UUID
    connection_id: UUID
    status: ProfileAccessStatus
    human_login: ProfileHumanLoginReceipt | None = None
    #: The other profiles a password sign-in signed out, since one profile is signed in at a time.
    signed_out_profile_ids: tuple[UUID, ...] = ()


def status_admits_session(
    status: ProfileAccessStatus,
    *,
    profile_id: UUID,
    session_id: UUID,
    at: datetime,
    requires_automation_grant: bool,
) -> bool:
    """Whether ``status`` reports this exact lease as live and undenied at ``at``.

    Only API-key sessions carry an automation grant; a human session has none,
    so callers holding an API-key lease ask for the grant to be active too.
    """
    admitted = _session_is_live_for_profile(status, profile_id=profile_id, session_id=session_id, at=at)
    if not admitted or not requires_automation_grant:
        return admitted
    return _automation_grant_is_live(status, at=at)


def _session_is_live_for_profile(
    status: ProfileAccessStatus, *, profile_id: UUID, session_id: UUID, at: datetime
) -> bool:
    return (
        status.connected
        and status.credential_authenticated
        and status.profile_bound
        and status.profile_id == profile_id
        and status.session_id == session_id
        and status.session_expires_at is not None
        and status.session_expires_at > at
        and status.denial is None
    )


def _automation_grant_is_live(status: ProfileAccessStatus, *, at: datetime) -> bool:
    return (
        status.grant_valid
        and status.grant_state is AuthorityState.ACTIVE
        and status.grant_expires_at is not None
        and status.grant_expires_at > at
    )


class ProfileDisclosurePage(BaseModel):
    """One page of the effective disclosures the caller's own status counts."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["disclosure_page"] = "disclosure_page"
    request_id: UUID
    runtime_boot_id: UUID
    connection_id: UUID
    page: DisclosurePage


class ProfileStatusTransfer(BaseModel):
    """Bounded full-scope status transfer, correlated before its chunks are read."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["profile_status_transfer"] = "profile_status_transfer"
    request_id: UUID
    runtime_boot_id: UUID
    connection_id: UUID
    byte_count: Annotated[int, Field(ge=MINIMUM_JSON_DOCUMENT_BYTES, le=1_048_576)]
    payload_digest: ContentDigest


class SessionsLocked(BaseModel):
    """Acknowledge precisely the sessions retired by the application authority."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["sessions_locked"] = "sessions_locked"
    request_id: UUID
    runtime_boot_id: UUID
    connection_id: UUID
    session_ids: tuple[UUID, ...]


class AccessRefusal(BaseModel):
    """Allowlisted application or native refusal, with no input attached.

    ``request_faults`` says why an operation's request was refused before it
    became an operation, or why a read could not be served: where, what kind,
    and the validator's own message or a registered error's, the text the
    command line shows for the same refusal. A fault never attaches the
    refused input. Only a refusal whose code is ``invalid`` has any.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["access_refusal"] = "access_refusal"
    request_id: UUID
    runtime_boot_id: UUID
    connection_id: UUID
    code: AccessDenialCode | AutomationCustodyCode | RefusalCode
    sign_in: SignInRefusal | None = None
    request_faults: Annotated[tuple[RequestFault, ...], Field(max_length=MAX_REQUEST_FAULTS)] = ()
    #: The unsettled operation that holds the subject of a ``subject_busy`` refusal.
    holder_operation_id: OperationId | None = None
    #: When that operation began, and the latest instant its subject frees itself.
    holder_started_at: AwareDatetime | None = None
    holder_releases_by: AwareDatetime | None = None
    #: Whole seconds left in the recovery window of a ``custody_recovering`` refusal.
    recovery_remaining_seconds: int | None = Field(default=None, ge=0)
    #: ``unknown`` when the worker was lost while it served a change this request
    #: carried: the change may have taken effect, so repeating it is not safe.
    effect: OperationEffect | None = None
    #: The operation whose change has that unknown effect, when the request named one.
    operation_id: OperationId | None = None

    @model_validator(mode="after")
    def _only_an_invalid_request_has_faults(self) -> AccessRefusal:
        if self.request_faults and self.code is not AutomationCustodyCode.INVALID:
            raise ValueError("only an invalid request carries request faults")
        names_holder = (
            self.holder_operation_id is not None
            or self.holder_started_at is not None
            or self.holder_releases_by is not None
        )
        if names_holder and self.code is not AccessDenialCode.SUBJECT_BUSY:
            raise ValueError("only a busy subject names the operation that holds it")
        if self.recovery_remaining_seconds is not None and self.code is not AccessDenialCode.CUSTODY_RECOVERING:
            raise ValueError("only a session suspended for custody recovery carries a recovery window")
        self._validate_unknown_effect()
        return self

    def _validate_unknown_effect(self) -> None:
        """Allow unknown change effects only for custody recovery and correlate their operation."""
        if self.effect is not None and (
            self.effect is not OperationEffect.UNKNOWN or self.code is not AccessDenialCode.CUSTODY_RECOVERING
        ):
            raise ValueError("only a change the lost worker was serving has an effect, and it is unknown")
        if self.operation_id is not None and self.effect is None:
            raise ValueError("only a change of unknown effect names its operation")


class Reply(
    RootModel[
        Annotated[
            SecretReady
            | ProfileLoginPending
            | ProfileDeletePrepared
            | ProfileDeleted
            | ProfileDeleteRefused
            | PasswordResetPrepared
            | PasswordResetCompleted
            | PasswordResetRefused
            | HumanSignedOut
            | SignInStatusReply
            | ActiveProfileReply
            | LoginTargetReply
            | ProfileListingReply
            | ProfileStatus
            | ProfileStatusTransfer
            | ProfileDisclosurePage
            | SessionInventoryTransfer
            | SessionsLocked
            | AttendancePending
            | AttendanceInventory
            | AttendanceDecided
            | OperationReply
            | EnrollmentReply
            | AccessManagementReply
            | InstallationReply
            | InstallationReplyTransfer
            | ServiceConnected
            | ServiceAdmissionPending
            | ExtensionRecordReply
            | ModelRunFetched
            | ModelRunCompleted
            | ApplicationAttached
            | DoorRegistered
            | DoorConnected
            | DoorTicketIssued
            | DoorSwitchState
            | KeyVerified
            | AccessRefusal,
            Field(discriminator="kind"),
        ]
    ]
):
    """Strict response union shared by local projections."""
