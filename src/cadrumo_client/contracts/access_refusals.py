"""Access outcomes that cross the wire: denial codes, decisions, the status reply and decision records.

Each carries only allowlisted facts, never client input, exception text or a credential.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from cadrumo.application.user_profile.access_contracts import ClockState, KeyStoreState
from cadrumo.core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from cadrumo.core.profile_session import ProfileSessionRefusalReason
from cadrumo.core.time.utc import UtcInstant

from .access_vocabulary import AuthorityState, Availability, EffectiveScopeSummary
from .sign_in_outcomes import SignInRefusal


class AccessDenialCode(StrEnum):
    """Safe refusal facts, with no client input or exception text."""

    AUTHENTICATION_REQUIRED = "authentication_required"
    PROFILE_MISMATCH = "profile_mismatch"
    CUSTODY_CHANGED = "custody_changed"
    PROFILE_LOCKED = "profile_locked"
    AUTOMATION_SUSPENDED = "automation_suspended"
    SESSION_INACTIVE = "session_inactive"
    SESSION_EXPIRED = "session_expired"
    CONNECTION_MISMATCH = "connection_mismatch"
    CLIENT_MISMATCH = "client_mismatch"
    RUNTIME_CHANGED = "runtime_changed"
    CLOCK_INVALID = "clock_invalid"
    PARENT_INVALID = "parent_invalid"
    PRIVILEGE_EXPANSION = "privilege_expansion"
    GRANT_INACTIVE = "grant_inactive"
    GRANT_EXPIRED = "grant_expired"
    KEY_INACTIVE = "key_inactive"
    KEY_EXPIRED = "key_expired"
    OS_SESSION_UNAVAILABLE = "os_session_unavailable"
    STORAGE_UNAVAILABLE = "storage_unavailable"
    CUSTODY_UNAVAILABLE = "custody_unavailable"
    CUSTODY_RECOVERING = "custody_recovering"
    """The profile's worker was lost; the session is suspended and grants nothing until a fresh proof rebinds it."""
    OPERATION_UNAVAILABLE = "operation_unavailable"
    SUBJECT_BUSY = "subject_busy"
    """An earlier operation of the same definition on the same subject has not settled."""
    FRONTEND_DENIED = "frontend_denied"
    OPERATION_DENIED = "operation_denied"
    DISCLOSURE_DENIED = "disclosure_denied"
    PERIOD_DENIED = "period_denied"
    BACKEND_UNAVAILABLE = "backend_unavailable"
    AUTHORITY_UNAVAILABLE = "authority_unavailable"
    PROVIDER_REQUIRED = "provider_required"
    RESPONSE_AUTHORITY_REQUIRED = "response_authority_required"
    TRANSACTION_AUTHORITY_REQUIRED = "transaction_authority_required"
    HUMAN_AUTHORITY_REQUIRED = "human_authority_required"
    FRESH_PASSWORD_REQUIRED = "fresh_password_required"  # noqa: S105 -- public refusal code.
    ADMINISTRATION_DENIED = "administration_denied"
    PERSON_ACT_REQUIRED = "person_act_required"
    """The act is the person's own in Cadrumo: signing in, sessions, keys, secrets or work outside the profile."""
    DOOR_UNAVAILABLE = "door_unavailable"
    """The running desktop no longer vouches for the door the session came through."""
    DOOR_SWITCHED_OFF = "door_switched_off"
    """The switch that lets the door admit outside agents is off."""
    CLOCK_UNTRUSTED = "clock_untrusted"
    """The clock reads behind the latest instant seen, so a key with an expiry is not admitted."""
    KEY_STORE_UNAVAILABLE = "key_store_unavailable"
    """The OS store holding the keys' wrap keys cannot be read."""


class KeyVerificationOutcome(StrEnum):
    """What the runtime found when it verified one presented key; recorded, never shown to the agent."""

    VERIFIED = "verified"
    KEY_ABSENT = "key_absent"
    KEY_REMOVED = "key_removed"
    KEY_EXPIRED = "key_expired"
    KEY_MISMATCH = "key_mismatch"
    """The key id matched a stored key and the presented secret did not."""
    CLOCK_UNTRUSTED = "clock_untrusted"
    KEY_STORE_UNAVAILABLE = "key_store_unavailable"

    @property
    def denial(self) -> AccessDenialCode | None:
        """Return the typed refusal of this outcome, or ``None`` when the key verified."""
        return _KEY_OUTCOME_DENIALS[self]


_KEY_OUTCOME_DENIALS: Final[dict[KeyVerificationOutcome, AccessDenialCode | None]] = {
    KeyVerificationOutcome.VERIFIED: None,
    KeyVerificationOutcome.KEY_ABSENT: AccessDenialCode.KEY_INACTIVE,
    KeyVerificationOutcome.KEY_REMOVED: AccessDenialCode.KEY_INACTIVE,
    KeyVerificationOutcome.KEY_MISMATCH: AccessDenialCode.KEY_INACTIVE,
    KeyVerificationOutcome.KEY_EXPIRED: AccessDenialCode.KEY_EXPIRED,
    KeyVerificationOutcome.CLOCK_UNTRUSTED: AccessDenialCode.CLOCK_UNTRUSTED,
    KeyVerificationOutcome.KEY_STORE_UNAVAILABLE: AccessDenialCode.KEY_STORE_UNAVAILABLE,
}


class DoorAnswer(StrEnum):
    """The only answers an outside agent can tell apart for a presented key."""

    ADMITTED = "admitted"
    UNAUTHORIZED = "unauthorized"


def door_answer(outcome: KeyVerificationOutcome) -> DoorAnswer:
    """Return what the agent is told: every outcome but a verified key is the same unauthorized answer.

    An absent, removed, expired or wrong-secret key, and one refused for the
    clock or the key store, must not be told apart by the agent.
    """
    return DoorAnswer.ADMITTED if outcome is KeyVerificationOutcome.VERIFIED else DoorAnswer.UNAUTHORIZED


class ServiceTreeOrigin(StrEnum):
    """Who started a service-tree session, read from the ancestry admission walks; attribution only."""

    HOSTED_AGENT = "hosted_agent"
    CONSOLE = "console"


class AccessDecisionKind(StrEnum):
    """The closed kinds of access decision the runtime records."""

    KEY_VERIFICATION = "key_verification"
    KEY_SESSION_ADMITTED = "key_session_admitted"
    KEY_SESSION_RETIRED = "key_session_retired"
    SERVICE_TREE_ADMITTED = "service_tree_admitted"
    SERVICE_TREE_REFUSED = "service_tree_refused"


_KEY_DECISIONS: Final = frozenset(
    {
        AccessDecisionKind.KEY_VERIFICATION,
        AccessDecisionKind.KEY_SESSION_ADMITTED,
        AccessDecisionKind.KEY_SESSION_RETIRED,
    }
)
_REFUSING_DECISIONS: Final = frozenset(
    {AccessDecisionKind.KEY_SESSION_RETIRED, AccessDecisionKind.SERVICE_TREE_REFUSED}
)

type AttributionText = Annotated[str, Field(min_length=1, max_length=256)]


class DoorGateFacts(BaseModel):
    """The gate of a key-admitted session as the runtime saw it at one decision."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    door_live: bool
    switch_on: bool
    clock: ClockState
    key_store: KeyStoreState


class AccessDecisionRecord(BaseModel):
    """One bounded, typed access decision; repeats of the same refusal are one record with a count.

    Source address, image and self-reported name are attribution only and decide
    nothing. A record carries no secret and no payload.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: AccessDecisionKind
    first_at: UtcInstant
    last_at: UtcInstant
    count: Annotated[int, Field(ge=1)] = 1
    code: AccessDenialCode | None = None
    key_outcome: KeyVerificationOutcome | None = None
    key_id: UUID | None = None
    """The key, only where a stored key matched the presented key id."""
    profile_id: UUID | None = None
    session_id: UUID | None = None
    gate: DoorGateFacts | None = None
    source_address: AttributionText | None = None
    image_path: Annotated[str, Field(min_length=1, max_length=32768)] | None = None
    client_name: AttributionText | None = None
    origin: ServiceTreeOrigin | None = None

    @model_validator(mode="after")
    def _facts_follow_the_kind(self) -> AccessDecisionRecord:
        if self.last_at < self.first_at:
            raise ValueError("a decision record cannot end before it begins")
        key_decision = self.kind in _KEY_DECISIONS
        if key_decision != (self.gate is not None):
            raise ValueError("exactly the decisions on a key carry the door's gate facts")
        if key_decision and (self.origin is not None or self.image_path is not None):
            raise ValueError("a key decision has no service-tree origin or image")
        if not key_decision and (self.origin is None or self.image_path is None):
            raise ValueError("a service-tree decision names its image and origin")
        if not key_decision and (self.key_id is not None or self.key_outcome is not None):
            raise ValueError("a service-tree decision involves no key")
        if (self.kind is AccessDecisionKind.KEY_VERIFICATION) != (self.key_outcome is not None):
            raise ValueError("exactly a key verification carries its outcome")
        if self.key_outcome is KeyVerificationOutcome.KEY_ABSENT and self.key_id is not None:
            raise ValueError("an absent key matched no stored key")
        if self.key_outcome is not None and self.code is not self.key_outcome.denial:
            raise ValueError("a key verification's code is its outcome's refusal")
        if self.key_outcome is None and (self.code is None) == (self.kind in _REFUSING_DECISIONS):
            raise ValueError("exactly a retirement or a refusal carries a refusal code")
        if self.kind in {AccessDecisionKind.KEY_SESSION_ADMITTED, AccessDecisionKind.KEY_SESSION_RETIRED} and (
            self.key_id is None or self.session_id is None
        ):
            raise ValueError("a key-admitted session's admission and retirement name its key and session")
        return self


class AccessDenied(BaseModel):
    """A typed refusal; existing operator actions supply frontend recovery routes."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    outcome: Literal["denied"] = "denied"
    code: AccessDenialCode
    sign_in: SignInRefusal | None = None
    recovery_remaining_seconds: int | None = Field(default=None, ge=0)
    """Whole seconds left in a suspended session's recovery window; only a ``custody_recovering`` refusal has it."""

    @model_validator(mode="after")
    def _only_recovering_has_a_window(self) -> AccessDenied:
        _require_recovery_window(self.code, self.recovery_remaining_seconds)
        return self


class AccessAllowed(BaseModel):
    """Point-in-time policy result, not a credential or an execution capability."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    outcome: Literal["allowed"] = "allowed"
    profile_id: UUID
    session_id: UUID
    expires_at: UtcInstant


type AccessDecision = Annotated[AccessAllowed | AccessDenied, Field(discriminator="outcome")]


class OperationResponseScopeAllowed(BaseModel):
    """Current profile permission only; the response owner still must prove its bearer."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    outcome: Literal["response_scope_allowed"] = "response_scope_allowed"
    profile_id: UUID
    session_id: UUID
    expires_at: UtcInstant


class ProfileAccessStatus(BaseModel):
    """Non-secret independent status axes; never a cached logged-in authority."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    connected: bool
    credential_authenticated: bool
    profile_id: UUID | None
    session_id: UUID | None
    session_expires_at: UtcInstant | None
    grant_state: AuthorityState | None
    grant_expires_at: UtcInstant | None
    grant_valid: bool
    profile_bound: bool
    storage: Availability
    automation_custody: Availability
    published_authority: Availability
    provider: Availability
    effective_scope: EffectiveScopeSummary
    denial: AccessDenialCode | None
    human_resume_refusal: ProfileSessionRefusalReason | None = None
    recovery_remaining_seconds: int | None = Field(default=None, ge=0)
    """Whole seconds left in the recovery window of a session suspended by ``custody_recovering``."""

    @model_validator(mode="after")
    def _only_recovering_has_a_window(self) -> ProfileAccessStatus:
        _require_recovery_window(self.denial, self.recovery_remaining_seconds)
        return self


def _require_recovery_window(code: object, remaining_seconds: int | None) -> None:
    if remaining_seconds is not None and code is not AccessDenialCode.CUSTODY_RECOVERING:
        raise ValueError("only a session suspended for custody recovery carries a recovery window")
