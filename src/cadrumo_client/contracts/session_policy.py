"""Live session lineage, grant authorization and key-admitted session policy."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from cadrumo.application.user_profile.access_contracts import (
    AccessEvaluationContext,
    AccessSession,
    ApiKeyRecord,
    AutomationGrant,
    ClockState,
    KeyState,
    KeyStoreState,
    LoginEligibility,
    OsLoginContext,
    ProfileAccessBinding,
    ProfileAccessState,
    SessionKind,
    SessionState,
    is_key_admitted,
)
from cadrumo.application.user_profile.access_policy import scope_is_subset
from cadrumo.core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from cadrumo.core.time.utc import UtcInstant

from .access_refusals import AccessAllowed, AccessDecision, AccessDenialCode, AccessDenied, DoorGateFacts
from .access_vocabulary import AccessScope, AuthorityState, Availability


def session_refusal(
    session: AccessSession,
    profile: ProfileAccessState,
    context: AccessEvaluationContext,
) -> AccessDenialCode | None:
    """Refuse one lease on its own terms: profile custody, runtime, state and time, but not lineage or grant."""
    binding_refusal = _session_binding_refusal(session, profile, context)
    if binding_refusal is not None:
        return binding_refusal
    if session.state is not SessionState.ACTIVE:
        return AccessDenialCode.SESSION_INACTIVE
    return _session_time_refusal(session, context)


def _session_time_refusal(
    session: AccessSession,
    context: AccessEvaluationContext,
) -> AccessDenialCode | None:
    if (
        context.clock_rollback_detected
        or context.now < session.issued_at
        or context.monotonic_now < session.issued_monotonic
    ):
        return AccessDenialCode.CLOCK_INVALID
    if is_key_admitted(session):
        # Its key's own expiry bounds it, judged by the key-admitted session policy.
        return None
    elapsed = context.monotonic_now - session.issued_monotonic
    if context.now >= session.expires_at or elapsed >= (session.expires_at - session.issued_at).total_seconds():
        return AccessDenialCode.SESSION_EXPIRED
    return None


def _session_binding_refusal(
    session: AccessSession,
    profile: ProfileAccessState,
    context: AccessEvaluationContext,
) -> AccessDenialCode | None:
    """Match profile custody and runtime before considering session time/state."""
    if session.binding.profile_id != profile.binding.profile_id:
        return AccessDenialCode.PROFILE_MISMATCH
    if session.binding != profile.binding:
        return AccessDenialCode.CUSTODY_CHANGED
    # The lock-down is not a condition of a key-admitted session.
    if not is_key_admitted(session) and (
        session.profile_lock_generation != profile.lock_generation or profile.globally_locked
    ):
        return AccessDenialCode.PROFILE_LOCKED
    if session.runtime_boot_id != context.runtime_boot_id:
        return AccessDenialCode.RUNTIME_CHANGED
    return None


def _grant_refusal(
    session: AccessSession,
    grant: AutomationGrant | None,
    key: ApiKeyRecord | None,
    profile: ProfileAccessState,
    context: AccessEvaluationContext,
) -> AccessDenialCode | None:
    if grant is None:
        return AccessDenialCode.GRANT_INACTIVE
    refusal = _grant_record_refusal(session, grant, profile, context)
    if refusal is not None:
        return refusal
    if session.kind is SessionKind.API_KEY:
        return _api_key_grant_refusal(session, grant, key, profile, context)
    return None


def _grant_record_refusal(
    session: AccessSession,
    grant: AutomationGrant,
    profile: ProfileAccessState,
    context: AccessEvaluationContext,
) -> AccessDenialCode | None:
    """Check a grant's identity, lifecycle, time bound, and inherited scope."""
    refusal = _grant_identity_refusal(session, grant, profile)
    if refusal is not None:
        return refusal
    return _grant_window_refusal(session, grant, profile, context)


def _grant_identity_refusal(
    session: AccessSession,
    grant: AutomationGrant,
    profile: ProfileAccessState,
) -> AccessDenialCode | None:
    if grant.grant_id != session.grant_id or grant.generation != session.grant_generation:
        return AccessDenialCode.GRANT_INACTIVE
    if grant.binding != profile.binding:
        return AccessDenialCode.CUSTODY_CHANGED
    if grant.client_id != session.client_id:
        return AccessDenialCode.CLIENT_MISMATCH
    if grant.state is not AuthorityState.ACTIVE:
        return AccessDenialCode.GRANT_INACTIVE
    if grant.profile_lock_generation != profile.lock_generation:
        return AccessDenialCode.AUTOMATION_SUSPENDED
    return None


def _grant_window_refusal(
    session: AccessSession,
    grant: AutomationGrant,
    profile: ProfileAccessState,
    context: AccessEvaluationContext,
) -> AccessDenialCode | None:
    if not grant.valid_from <= context.now < grant.expires_at:
        return AccessDenialCode.GRANT_EXPIRED
    if session.issued_at < grant.valid_from or session.expires_at > grant.expires_at:
        return AccessDenialCode.PRIVILEGE_EXPANSION
    if not scope_is_subset(session.scope, grant.scope):
        return AccessDenialCode.PRIVILEGE_EXPANSION
    if not profile.automation_enabled:
        return AccessDenialCode.AUTOMATION_SUSPENDED
    return None


def _api_key_grant_refusal(
    session: AccessSession,
    grant: AutomationGrant,
    key: ApiKeyRecord | None,
    profile: ProfileAccessState,
    context: AccessEvaluationContext,
) -> AccessDenialCode | None:
    """Require unattended custody, exact key lineage, and eligible OS login."""
    refusal = _api_key_authority_refusal(grant, profile)
    if refusal is not None:
        return refusal
    refusal = _api_key_record_refusal(session, grant, key, profile, context)
    if refusal is not None:
        return refusal
    eligible = _eligible_api_logins(profile, context)
    if not eligible:
        return AccessDenialCode.OS_SESSION_UNAVAILABLE
    return None


def _api_key_authority_refusal(
    grant: AutomationGrant,
    profile: ProfileAccessState,
) -> AccessDenialCode | None:
    if not grant.unattended:
        return AccessDenialCode.GRANT_INACTIVE
    if profile.automation_custody is not Availability.AVAILABLE:
        return AccessDenialCode.CUSTODY_UNAVAILABLE
    return None


def _api_key_record_refusal(
    session: AccessSession,
    grant: AutomationGrant,
    key: ApiKeyRecord | None,
    profile: ProfileAccessState,
    context: AccessEvaluationContext,
) -> AccessDenialCode | None:
    if key is None:
        return AccessDenialCode.KEY_INACTIVE
    if not _api_key_matches_session(session, grant, key, profile):
        return AccessDenialCode.KEY_INACTIVE
    if not key.valid_from <= context.now < key.expires_at:
        return AccessDenialCode.KEY_EXPIRED
    if (
        key.valid_from < grant.valid_from
        or key.expires_at > grant.expires_at
        or session.issued_at < key.valid_from
        or session.expires_at > key.expires_at
    ):
        return AccessDenialCode.PRIVILEGE_EXPANSION
    return None


def _api_key_matches_session(
    session: AccessSession,
    grant: AutomationGrant,
    key: ApiKeyRecord,
    profile: ProfileAccessState,
) -> bool:
    return (
        key.key_id == session.key_id
        and key.generation == session.key_generation
        and key.grant_id == grant.grant_id
        and key.binding == profile.binding
        and key.state is AuthorityState.ACTIVE
    )


def _eligible_api_logins(
    profile: ProfileAccessState,
    context: AccessEvaluationContext,
) -> tuple[OsLoginContext, ...]:
    """Return only live unattended OS sessions for this bound profile owner."""
    return tuple(
        login
        for login in context.login_contexts
        if login.os_owner_id == profile.binding.os_owner_id
        and login.active
        and login.unattended is LoginEligibility.ELIGIBLE
        and login.credential_facilities is Availability.AVAILABLE
    )


def evaluate_session_authority(
    *,
    session: AccessSession | None,
    ancestors: tuple[AccessSession, ...],
    grant: AutomationGrant | None,
    key: ApiKeyRecord | None,
    profile: ProfileAccessState,
    context: AccessEvaluationContext,
) -> AccessDecision:
    """Validate a complete live lineage, supplied immediate parent first.

    The owner resolves every ancestor from current state. A missing, repeated,
    unrelated or stale ancestor refuses. automation labels are deliberately absent:
    only the peer-authenticated connection and enrolled client identity count.
    """
    if session is None:
        return AccessDenied(code=AccessDenialCode.AUTHENTICATION_REQUIRED)
    refusal = _session_header_refusal(session, context)
    if refusal is not None:
        return AccessDenied(code=refusal)
    chain = (session, *ancestors)
    if len({item.session_id for item in chain}) != len(chain):
        return AccessDenied(code=AccessDenialCode.PARENT_INVALID)
    for index, item in enumerate(chain):
        parent = _lineage_parent(chain, index)
        refusal = _lineage_member_refusal(item, parent, grant, key, profile, context)
        if refusal is not None:
            return AccessDenied(code=refusal)
    if profile.storage is not Availability.AVAILABLE:
        return AccessDenied(code=AccessDenialCode.STORAGE_UNAVAILABLE)
    return AccessAllowed(
        profile_id=session.binding.profile_id, session_id=session.session_id, expires_at=session.expires_at
    )


def _session_header_refusal(
    session: AccessSession,
    context: AccessEvaluationContext,
) -> AccessDenialCode | None:
    if not context.private_work_available:
        return AccessDenialCode.OS_SESSION_UNAVAILABLE
    if session.connection_id != context.connection_id:
        return AccessDenialCode.CONNECTION_MISMATCH
    if session.client_id != context.authenticated_client_id:
        return AccessDenialCode.CLIENT_MISMATCH
    return None


def _lineage_parent(chain: tuple[AccessSession, ...], index: int) -> AccessSession | None:
    return chain[index + 1] if index + 1 < len(chain) else None


def _lineage_member_refusal(
    item: AccessSession,
    parent: AccessSession | None,
    grant: AutomationGrant | None,
    key: ApiKeyRecord | None,
    profile: ProfileAccessState,
    context: AccessEvaluationContext,
) -> AccessDenialCode | None:
    """Validate one lease and its relationship to its immediate parent."""
    refusal = session_refusal(item, profile, context)
    if refusal is not None:
        return refusal
    if session_requires_grant(item):
        refusal = _grant_refusal(item, grant, key, profile, context)
        if refusal is not None:
            return refusal
    if item.kind is not SessionKind.API_KEY:
        refusal = _originating_login_refusal(item, context)
        if refusal is not None:
            return refusal
    return _lineage_parent_refusal(item, parent)


def _originating_login_refusal(
    item: AccessSession,
    context: AccessEvaluationContext,
) -> AccessDenialCode | None:
    login = next(
        (
            login
            for login in context.login_contexts
            if login.login_id == item.originating_login_id
            and login.os_owner_id == item.binding.os_owner_id
            and login.active
        ),
        None,
    )
    if login is None:
        return AccessDenialCode.OS_SESSION_UNAVAILABLE
    return None


def _lineage_parent_refusal(item: AccessSession, parent: AccessSession | None) -> AccessDenialCode | None:
    if item.parent_session_id != (None if parent is None else parent.session_id):
        return AccessDenialCode.PARENT_INVALID
    if parent is not None:
        return _parent_refusal(item, parent)
    return None


def _parent_refusal(child: AccessSession, parent: AccessSession) -> AccessDenialCode | None:
    if not parent.scope.allow_delegation or not scope_is_subset(child.scope, parent.scope):
        return AccessDenialCode.PRIVILEGE_EXPANSION
    if child.issued_at < parent.issued_at or child.expires_at > parent.expires_at:
        return AccessDenialCode.PRIVILEGE_EXPANSION
    if _api_key_parent_mismatch(child, parent):
        return AccessDenialCode.PARENT_INVALID
    if _attended_parent_mismatch(child, parent):
        return AccessDenialCode.PARENT_INVALID
    return None


def _api_key_parent_mismatch(child: AccessSession, parent: AccessSession) -> bool:
    return child.kind is SessionKind.API_KEY and (
        parent.kind is not SessionKind.API_KEY
        or child.grant_id != parent.grant_id
        or child.key_id != parent.key_id
        or child.client_id != parent.client_id
    )


def _attended_parent_mismatch(child: AccessSession, parent: AccessSession) -> bool:
    return child.kind is SessionKind.ATTENDED and (
        parent.kind not in {SessionKind.HUMAN, SessionKind.ATTENDED}
        or child.originating_login_id != parent.originating_login_id
        # A child without a grant is bounded only by its lineage, which must root in a person's session.
        or (child.grant_id is None and session_requires_grant(parent))
    )


def session_requires_grant(session: AccessSession) -> bool:
    """Whether ``session`` is authorized by an automation grant rather than by a person's session.

    A human session needs none. An attended child issued from a person's
    session carries none: its parent bounds its scope and expiry. A session a
    key admitted through the door carries none: its key bounds it.
    """
    return (
        session.kind is not SessionKind.HUMAN
        and not (session.kind is SessionKind.ATTENDED and session.grant_id is None)
        and not is_key_admitted(session)
    )


class KeyAdmittedSession(BaseModel):
    """A session admitted by a key presented through the door, bound to one runtime boot and one door connection.

    It has no lease of its own: the key's expiry, the boot and the connection bound it.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    session_id: UUID
    key_id: UUID
    binding: ProfileAccessBinding
    runtime_boot_id: UUID
    door_connection_id: UUID
    scope: AccessScope
    issued_at: UtcInstant


class StoredKey(BaseModel):
    """What the key store holds for one key, as policy reads it; never its secret or verifier."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    key_id: UUID
    binding: ProfileAccessBinding
    scope: AccessScope
    expires_at: UtcInstant | None
    """The expiry fixed when the key was added, or ``None`` for a key added with no expiry."""
    state: KeyState


class KeySessionAllowed(BaseModel):
    """Point-in-time admission of a key-admitted session, bounded only by the key's expiry."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    outcome: Literal["allowed"] = "allowed"
    profile_id: UUID
    session_id: UUID
    key_id: UUID
    key_expires_at: UtcInstant | None


type KeySessionDecision = Annotated[KeySessionAllowed | AccessDenied, Field(discriminator="outcome")]


def evaluate_key_session_authority(
    *,
    session: KeyAdmittedSession,
    key: StoredKey | None,
    secret_matches: bool,
    gate: DoorGateFacts,
    profile: ProfileAccessState,
    context: AccessEvaluationContext,
    requested_scope: AccessScope | None = None,
) -> KeySessionDecision:
    """Decide a key-admitted session on every use, at verification and at each recheck.

    The conditions are exactly these: the door class is live, the switch is
    on, the key exists and the presented secret matches it, the key has not
    expired and, when it has an expiry, the clock is trusted, the session's
    scope and any requested scope lie in the key's scope, the key's custody and
    the profile's storage are available, and the session belongs to this
    runtime boot and this door connection. Nothing else is read: no sign-in,
    login, lock-down, automation switch, grant or rollback latch decides a
    key-admitted session. ``requested_scope`` is the scope of the operation a
    use asks for; verification, which names no operation, omits it.
    """
    refusal = _key_session_binding_refusal(session, gate, context)
    if refusal is not None:
        return AccessDenied(code=refusal)
    if key is None or key.key_id != session.key_id:
        return AccessDenied(code=AccessDenialCode.KEY_INACTIVE)
    refusal = _key_use_refusal(session, key, secret_matches, gate, profile, context, requested_scope)
    if refusal is not None:
        return AccessDenied(code=refusal)
    return KeySessionAllowed(
        profile_id=session.binding.profile_id,
        session_id=session.session_id,
        key_id=key.key_id,
        key_expires_at=key.expires_at,
    )


def _key_use_refusal(
    session: KeyAdmittedSession,
    key: StoredKey,
    secret_matches: bool,
    gate: DoorGateFacts,
    profile: ProfileAccessState,
    context: AccessEvaluationContext,
    requested_scope: AccessScope | None,
) -> AccessDenialCode | None:
    refusal = _stored_key_refusal(session, key, secret_matches, gate, profile, context)
    if refusal is not None:
        return refusal
    if not _key_scope_covers(session, key, requested_scope):
        return AccessDenialCode.PRIVILEGE_EXPANSION
    if profile.storage is not Availability.AVAILABLE:
        return AccessDenialCode.STORAGE_UNAVAILABLE
    return None


def _key_session_binding_refusal(
    session: KeyAdmittedSession,
    gate: DoorGateFacts,
    context: AccessEvaluationContext,
) -> AccessDenialCode | None:
    if session.runtime_boot_id != context.runtime_boot_id:
        return AccessDenialCode.RUNTIME_CHANGED
    if session.door_connection_id != context.connection_id:
        return AccessDenialCode.CONNECTION_MISMATCH
    if not gate.door_live:
        return AccessDenialCode.DOOR_UNAVAILABLE
    if not gate.switch_on:
        return AccessDenialCode.DOOR_SWITCHED_OFF
    return None


def _stored_key_refusal(
    session: KeyAdmittedSession,
    key: StoredKey,
    secret_matches: bool,
    gate: DoorGateFacts,
    profile: ProfileAccessState,
    context: AccessEvaluationContext,
) -> AccessDenialCode | None:
    if gate.key_store is not KeyStoreState.AVAILABLE:
        return AccessDenialCode.KEY_STORE_UNAVAILABLE
    if not secret_matches:
        return AccessDenialCode.KEY_INACTIVE
    if session.binding.profile_id != profile.binding.profile_id:
        return AccessDenialCode.PROFILE_MISMATCH
    # A key holds its own wrap of the profile DEK, so a password change (custody
    # generation) leaves it usable; only another installation, owner or DEK does not.
    if not (_same_key_custody(session.binding, profile.binding) and _same_key_custody(key.binding, profile.binding)):
        return AccessDenialCode.CUSTODY_CHANGED
    return _key_expiry_refusal(key, gate, context)


def _same_key_custody(held: ProfileAccessBinding, current: ProfileAccessBinding) -> bool:
    return (
        held.profile_id == current.profile_id
        and held.installation_id == current.installation_id
        and held.os_owner_id == current.os_owner_id
        and held.dek_epoch == current.dek_epoch
    )


def _key_expiry_refusal(
    key: StoredKey,
    gate: DoorGateFacts,
    context: AccessEvaluationContext,
) -> AccessDenialCode | None:
    if key.state is KeyState.EXPIRED:
        return AccessDenialCode.KEY_EXPIRED
    if key.expires_at is None:
        return None
    # Expiry cannot be judged against a clock that reads behind what this root has seen.
    if gate.clock is not ClockState.TRUSTED:
        return AccessDenialCode.CLOCK_UNTRUSTED
    if context.now >= key.expires_at:
        return AccessDenialCode.KEY_EXPIRED
    return None


def _key_scope_covers(
    session: KeyAdmittedSession,
    key: StoredKey,
    requested_scope: AccessScope | None,
) -> bool:
    return scope_is_subset(session.scope, key.scope) and (
        requested_scope is None or scope_is_subset(requested_scope, key.scope)
    )
