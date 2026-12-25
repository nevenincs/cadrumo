"""Connection-bound access leases over existing custody and authorization policy.

The authority retains non-secret live leases only. Its owner supplies verified
transport/login observations, the shared lifecycle fence and profile-bound key
custody. None of these ports accepts facts deserialized from a client request.
Durable grants remain in the existing automation control store.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from cadrumo.application.user_profile.access_contracts import (
    AccessSession,
    ApiKeyRecord,
    AutomationGrant,
    ProfileAccessBinding,
    SessionKind,
    is_key_admitted,
)
from cadrumo.application.user_profile.automation_custody_port import AutomationCustodyPort, AutomationCustodySnapshot
from cadrumo.application.user_profile.automation_enrollment import AutomationKeyIssuer
from cadrumo.application.user_profile.session_retirement import SessionRetirement, SessionRetirementKind
from cadrumo.core.diagnostic_log import diagnostic_event
from cadrumo.core.logging import get_logger
from cadrumo.core.time.utc import UtcInstant
from cadrumo_client.contracts.access_refusals import AccessDecision, AccessDenialCode, AccessDenied
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_client.contracts.profile_access import HeldWork
from cadrumo_client.contracts.session_policy import (
    evaluate_session_authority,
    session_refusal,
    session_requires_grant,
)
from cadrumo_client.contracts.sign_out_signal import SIGN_OUT_LEAD_SECONDS, SignOutReason, SignOutSignal

from .session_authority_contracts import HumanLimit, SessionAuthorityFacts, SessionAuthorityOwner
from .session_login_observation import observable_login_ids, unavailable_observation_reason, uncertain_login_denial

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class KeySessionRefusal:
    """Why a key-admitted session is refused now, and whether that ends it.

    A refusal that ends the session is one of its lasting conditions failing:
    the door, the switch, the key or its custody. A key store that cannot be
    read, an untrusted clock or a request presented with a secret that does
    not match refuses the use and leaves the session standing.
    """

    code: AccessDenialCode
    retires: bool


type KeySessionCheck = Callable[[AccessSession, SessionAuthorityFacts], KeySessionRefusal | None]
"""Evaluate a key-admitted session's door, switch, key and secret conditions; ``None`` when they hold."""


@dataclass(frozen=True, slots=True)
class CustodyRecoveryPolicy:
    """How long a profile's leases wait for a fresh proof after its worker is lost, and when none wait.

    ``monotonic`` measures only these two intervals; every lease keeps its own
    deadlines on the clocks its facts report.
    """

    window_seconds: float = 120.0
    """A positive worker loss suspends every lease this long from the moment the loss is established."""
    repeat_loss_seconds: float = 600.0
    """A loss this soon after the previous one retires every lease at once and opens no window."""
    monotonic: Callable[[], float] = time.monotonic


def _retirement_kind(kind: SessionRetirementKind, reason: AccessDenialCode) -> SessionRetirementKind:
    """Name the explicit lock or custody retirement when a revoke carries that reason."""
    if kind is SessionRetirementKind.REVOKED:
        if reason is AccessDenialCode.PROFILE_LOCKED:
            return SessionRetirementKind.PROFILE_LOCKED
        if reason is AccessDenialCode.CUSTODY_CHANGED:
            return SessionRetirementKind.CUSTODY_CHANGED
    return kind


class SessionAuthorityCore:
    """One profile's ephemeral leases for one runtime boot, serialized by its owner."""

    def __init__(
        self,
        *,
        binding: ProfileAccessBinding,
        runtime_boot_id: UUID,
        owner: SessionAuthorityOwner,
        custody: AutomationCustodyPort,
        issuer: AutomationKeyIssuer,
        retired: Callable[[SessionRetirement], None] | None = None,
        replace_lost_owner: Callable[[], SessionAuthorityOwner] | None = None,
        suspended: Callable[[tuple[AccessSession, ...]], None] | None = None,
        rebound: Callable[[tuple[AccessSession, ...]], None] | None = None,
        recovery: CustodyRecoveryPolicy | None = None,
        key_session: KeySessionCheck | None = None,
        sign_out: Callable[[SignOutSignal, tuple[AccessSession, ...]], None] | None = None,
        sign_out_lead: Callable[[], timedelta] = lambda: timedelta(seconds=SIGN_OUT_LEAD_SECONDS),
    ) -> None:
        """Bind trusted collaborators; construction grants no session authority.

        Without ``replace_lost_owner`` a positive worker loss retires every
        lease at once. With it the loss suspends them for the recovery window
        under a fresh owner; ``suspended`` hears which leases wait and
        ``rebound`` which returned to custody after a fresh proof.
        ``key_session`` evaluates a key-admitted session's own conditions;
        without it every key-admitted session is refused. ``sign_out`` hears
        each sign-out by time announced or withdrawn, ``sign_out_lead`` before
        it, with the leases the person then holds.
        """
        self.binding = binding
        self.runtime_boot_id = runtime_boot_id
        self.owner = owner
        self.custody = custody
        self.issuer = issuer
        self._sessions: dict[UUID, AccessSession] = {}
        # Leases of a lost worker: they grant nothing until a fresh proof rebinds them.
        self._suspended: dict[UUID, AccessSession] = {}
        self._recovery_deadline: float | None = None
        self._last_worker_loss: float | None = None
        self._pending_retirements: set[UUID] = set()
        # Rises each time a published lease ends, so a watcher can order an evaluation against a retirement.
        self.retirement_sequence = 0
        self._last_observation: tuple[UtcInstant, float] | None = None
        self._closed = False
        self._human_admission_generation = 0
        # Admissions under way: each may hold a worker candidate before it publishes a lease.
        self._admissions = 0
        self._retired = retired
        self._replace_lost_owner = replace_lost_owner
        self._suspended_notice = suspended
        self._rebound_notice = rebound
        self._recovery = CustodyRecoveryPolicy() if recovery is None else recovery
        self._key_session = key_session
        self._sign_out_notice = sign_out
        self._sign_out_lead = sign_out_lead
        # Each person's lease: how long its sign-in may last at most, and whether that is what ends it now.
        self._human_limits: dict[UUID, HumanLimit] = {}
        # The open work the person started, by the lease that reported it.
        self._held_work: dict[UUID, set[tuple[HeldWork, str]]] = {}
        self.sign_out_signal: SignOutSignal | None = None
        """The announced sign-out not yet withdrawn; read without a guard, it is a notice and never authority."""
        self.expired_by: SignOutReason | None = None
        """The limit that ended the last person's lease; ``None`` once another is admitted or it ended otherwise."""

    @contextmanager
    def _admission(self) -> Generator[None]:
        """Count one admission from its first guarded look until it publishes or refuses."""
        with self.owner.admission_guard():
            self._admissions += 1
        try:
            yield
        finally:
            with self.owner.admission_guard():
                self._admissions -= 1

    def _facts(self, connection_id: UUID) -> SessionAuthorityFacts | AccessDenied:
        if self._closed:
            return AccessDenied(code=AccessDenialCode.RUNTIME_CHANGED)
        self._observe_worker_loss()
        try:
            facts = self.owner.facts(connection_id)
        except AutomationCustodyError:
            # This very observation may be the one that found the worker gone.
            if not self._observe_worker_loss():
                raise
            facts = self.owner.facts(connection_id)
        mismatch = self._facts_binding_denial(facts, connection_id)
        if mismatch is not None:
            return mismatch
        if self._clock_rollback_detected(facts):
            self._retire(set(self._sessions) | set(self._suspended), reason=AccessDenialCode.CLOCK_INVALID)
            return AccessDenied(code=AccessDenialCode.CLOCK_INVALID)
        self._retire_sessions_without_live_login(facts)
        return facts

    def _leases(self) -> tuple[AccessSession, ...]:
        """Every lease this authority still answers for, live or suspended."""
        return (*self._sessions.values(), *self._suspended.values())

    def _observe_worker_loss(self) -> bool:
        """Turn a positive worker loss into suspension, or retirement, of every lease; say whether one was found.

        The caller holds the admission guard. The lost owner is replaced at
        once, so later observations read the fresh owner. A second loss within
        the repeat interval of the previous one opens no window.
        """
        if self._replace_lost_owner is None or self._closed or not self.owner.worker_lost:
            return False
        instant = self._recovery.monotonic()
        previous, self._last_worker_loss = self._last_worker_loss, instant
        self.owner = self._replace_lost_owner()
        if previous is not None and instant - previous < self._recovery.repeat_loss_seconds:
            self._retire(set(self._sessions) | set(self._suspended), reason=AccessDenialCode.CUSTODY_UNAVAILABLE)
            return True
        suspended = tuple(self._sessions.values())
        self._sessions.clear()
        if not suspended:
            return True
        self._suspended.update((lease.session_id, lease) for lease in suspended)
        self._recovery_deadline = instant + self._recovery.window_seconds
        diagnostic_event(
            _log,
            "runtime_sessions_suspended",
            fields={
                "session_kinds": ",".join(sorted(lease.kind.value for lease in suspended)),
                "window_seconds": self._recovery.window_seconds,
            },
            level=logging.INFO,
        )
        if self._suspended_notice is not None:
            self._suspended_notice(suspended)
        return True

    def _recovery_remaining_seconds(self) -> int:
        """Whole seconds, rounded up, until unrebound suspended leases retire."""
        if self._recovery_deadline is None:
            return 0
        return max(0, math.ceil(self._recovery_deadline - self._recovery.monotonic()))

    def _recovering(self, session_id: UUID) -> AccessDenied | None:
        """Refuse a suspended lease with the time left to rebind it; ``None`` for any other identity."""
        if session_id not in self._suspended:
            return None
        return AccessDenied(
            code=AccessDenialCode.CUSTODY_RECOVERING,
            recovery_remaining_seconds=self._recovery_remaining_seconds(),
        )

    def _absent_session(self, session_id: UUID, code: AccessDenialCode) -> AccessDenied:
        """Refuse an identity no live lease holds: recovering while it is suspended, else ``code``."""
        return self._recovering(session_id) or AccessDenied(code=code)

    def _expire_suspended_locked(self) -> None:
        """Retire suspended leases whose window, own time or profile custody has ended, or whose connection is gone."""
        if not self._suspended:
            return
        if self._recovery_deadline is None or self._recovery.monotonic() >= self._recovery_deadline:
            self._retire(set(self._suspended), reason=AccessDenialCode.CUSTODY_UNAVAILABLE)
            return
        for connection_id in {lease.connection_id for lease in self._suspended.values()}:
            self._expire_suspended_connection(connection_id)

    def _expire_suspended_connection(self, connection_id: UUID) -> None:
        """Revalidate each suspended lease for one observed connection."""
        waiting = {lease.session_id for lease in self._suspended.values() if lease.connection_id == connection_id}
        try:
            facts = self._facts(connection_id)
        except AutomationCustodyError as error:
            if error.reason is AutomationCustodyCode.UNAVAILABLE and not self.owner.lost:
                return
            self._retire(waiting & self._suspended.keys(), reason=AccessDenialCode.CUSTODY_UNAVAILABLE)
            return
        if isinstance(facts, AccessDenied):
            self._retire(waiting & self._suspended.keys(), reason=facts.code)
            return
        for session_id in waiting & self._suspended.keys():
            lapsed = session_refusal(self._suspended[session_id], facts.profile, facts.context)
            if lapsed is not None:
                self._retire({session_id}, reason=lapsed)

    def _facts_binding_denial(self, facts: SessionAuthorityFacts, connection_id: UUID) -> AccessDenied | None:
        if facts.context.connection_id != connection_id:
            return AccessDenied(code=AccessDenialCode.CONNECTION_MISMATCH)
        if facts.context.runtime_boot_id != self.runtime_boot_id:
            return AccessDenied(code=AccessDenialCode.RUNTIME_CHANGED)
        if facts.profile.binding != self.binding:
            return AccessDenied(code=AccessDenialCode.CUSTODY_CHANGED)
        return None

    def _clock_rollback_detected(self, facts: SessionAuthorityFacts) -> bool:
        observed = (facts.context.now, facts.context.monotonic_now)
        previous = self._last_observation
        self._last_observation = observed
        return facts.context.clock_rollback_detected or (
            previous is not None and (observed[0] < previous[0] or observed[1] < previous[1])
        )

    def _retire_sessions_without_live_login(self, facts: SessionAuthorityFacts) -> None:
        retained_logins = observable_login_ids(facts, self.binding.os_owner_id)
        self._retire(
            {
                session.session_id
                for session in self._leases()
                if session.originating_login_id is not None and session.originating_login_id not in retained_logins
            },
            reason=AccessDenialCode.OS_SESSION_UNAVAILABLE,
        )

    def _snapshot(self, facts: SessionAuthorityFacts) -> AutomationCustodySnapshot | AccessDenied:
        snapshot = self.custody.snapshot()
        if snapshot.binding != self.binding:
            return AccessDenied(code=AccessDenialCode.CUSTODY_CHANGED)
        if snapshot.profile_lock_generation != facts.profile.lock_generation:
            return AccessDenied(code=AccessDenialCode.PROFILE_LOCKED)
        if not snapshot.automation_enabled:
            return AccessDenied(code=AccessDenialCode.AUTOMATION_SUSPENDED)
        return snapshot

    def _ancestors(self, session: AccessSession) -> tuple[AccessSession, ...]:
        result: list[AccessSession] = []
        seen = {session.session_id}
        parent_id = session.parent_session_id
        while parent_id is not None and parent_id not in seen:
            parent = self._sessions.get(parent_id)
            if parent is None:
                break
            seen.add(parent_id)
            result.append(parent)
            parent_id = parent.parent_session_id
        return tuple(result)

    @staticmethod
    def _records(
        snapshot: AutomationCustodySnapshot, *, key_id: UUID | None, grant_id: UUID | None = None
    ) -> tuple[AutomationGrant | None, ApiKeyRecord | None]:
        keys = tuple(item for item in snapshot.keys if item.key_id == key_id)
        key = keys[0] if len(keys) == 1 else None
        target = key.grant_id if key is not None else grant_id
        grants = tuple(item for item in snapshot.grants if item.grant_id == target)
        return (grants[0] if len(grants) == 1 else None), key

    def _evaluate(
        self,
        session: AccessSession,
        facts: SessionAuthorityFacts,
        grant: AutomationGrant | None,
        key: ApiKeyRecord | None,
    ) -> AccessDecision:
        if is_key_admitted(session):
            refusal = (
                KeySessionRefusal(AccessDenialCode.DOOR_UNAVAILABLE, retires=True)
                if self._key_session is None
                else self._key_session(session, facts)
            )
            if refusal is not None:
                if refusal.retires and session.session_id in self._sessions:
                    self._retire({session.session_id}, reason=refusal.code)
                return AccessDenied(code=refusal.code)
        decision = evaluate_session_authority(
            session=session,
            ancestors=self._ancestors(session),
            grant=grant,
            key=key,
            profile=facts.profile,
            context=facts.context,
        )
        if isinstance(decision, AccessDenied) and decision.code is AccessDenialCode.OS_SESSION_UNAVAILABLE:
            diagnostic_event(
                _log,
                "runtime_session_observation_unavailable",
                fields={"reason_code": unavailable_observation_reason(session, facts)},
                level=logging.DEBUG,
            )
        if (
            isinstance(decision, AccessDenied)
            and session.session_id in self._sessions
            and decision.code not in {AccessDenialCode.CONNECTION_MISMATCH, AccessDenialCode.CLIENT_MISMATCH}
            and not uncertain_login_denial(session, facts, decision)
        ):
            self._retire({session.session_id}, reason=decision.code)
        return decision

    @contextmanager
    def _activation(self, session_id: UUID) -> Generator[None]:
        # A resource's exit may fail after the host accepted custody. The lease
        # is still unpublished, and the host must relinquish that candidate too.
        try:
            yield
        except BaseException:
            self._retire({session_id})
            raise

    def _automation_snapshot_for_sweep(
        self: SessionAuthorityCore,
        facts: SessionAuthorityFacts,
        sessions: tuple[AccessSession, ...],
    ) -> AutomationCustodySnapshot | None:
        if not any(session_requires_grant(item) for item in sessions):
            return None
        try:
            snapshot = self._snapshot(facts)
        except AutomationCustodyError:
            return None
        return None if isinstance(snapshot, AccessDenied) else snapshot

    def _human_roots(self) -> tuple[AccessSession, ...]:
        """Every lease a person holds, live or suspended; what they delegated is not among them."""
        return tuple(
            lease for lease in self._leases() if lease.kind is SessionKind.HUMAN and lease.parent_session_id is None
        )

    def _forget_human_leases(self, published: tuple[AccessSession, ...], reason: AccessDenialCode) -> None:
        """Drop what was kept for ended leases, and keep which limit ended the last of the person's."""
        limits = [
            self._human_limits.pop(lease.session_id, None) for lease in published if lease.kind is SessionKind.HUMAN
        ]
        for lease in published:
            self._held_work.pop(lease.session_id, None)
        if not limits or self._human_roots():
            return
        # The session's end answers an announced sign-out; there is nothing left to withdraw.
        self.sign_out_signal = None
        self.expired_by = None
        if reason is AccessDenialCode.SESSION_EXPIRED:
            absolute = any(limit is not None and limit.ends_session for limit in limits)
            self.expired_by = SignOutReason.ABSOLUTE_LIMIT if absolute else SignOutReason.IDLE

    def _expand_retirement(self, retired: set[UUID]) -> None:
        """Include every descendant before releasing any published lease."""
        while True:
            dependents = {s.session_id for s in self._leases() if s.parent_session_id in retired}
            if dependents <= retired:
                break
            retired.update(dependents)

    def _publish_retirements(
        self,
        published: tuple[AccessSession, ...],
        reason: AccessDenialCode,
        kind: SessionRetirementKind,
        failures: list[Exception],
    ) -> None:
        """Notify each published lease once and retain notification failures."""
        if self._retired is not None:
            for session in published:
                try:
                    self._retired(
                        SessionRetirement(
                            profile_id=self.binding.profile_id,
                            connection_id=session.connection_id,
                            session_id=session.session_id,
                            session_kind=session.kind,
                            reason=reason,
                            kind=kind,
                        )
                    )
                except Exception as error:
                    failures.append(error)

    def _retire_physical(self, retired: set[UUID], failures: list[Exception]) -> None:
        """Retain each failed physical retirement for a later retry.

        A commit body admitted before this retirement keeps its session's
        custody until it ends: the retirement stays pending and the next
        sweep, which waits for that body, completes it.
        """
        with self.owner.custody_release() as released:
            if not released:
                return
            for session_id in retired:
                try:
                    self.owner.retire(session_id)
                except Exception as error:
                    failures.append(error)
                else:
                    self._pending_retirements.discard(session_id)

    def _retire(
        self: SessionAuthorityCore,
        retired: set[UUID],
        *,
        reason: AccessDenialCode = AccessDenialCode.SESSION_INACTIVE,
        kind: SessionRetirementKind = SessionRetirementKind.REVOKED,
    ) -> None:
        self._expand_retirement(retired)
        # Remove authority for the entire cascade before fallible physical cleanup.
        # A suspended lease was published to its frontend, so its end is announced too.
        published = tuple(
            lease
            for identity in retired
            if (lease := self._sessions.pop(identity, None) or self._suspended.pop(identity, None)) is not None
        )
        if published:
            self.retirement_sequence += 1
            self._forget_human_leases(published, reason)
        if not self._suspended:
            self._recovery_deadline = None
        self._pending_retirements.update(retired)
        failures: list[Exception] = []
        kind = _retirement_kind(kind, reason)
        if published:
            # A frontend hears only that its session ended; the runtime log keeps why.
            # A connection's own end is routine, every other retirement ends a person's access.
            diagnostic_event(
                _log,
                "runtime_sessions_retired",
                fields={
                    "reason": reason.value,
                    "retirement_kind": kind.value,
                    "session_kinds": ",".join(sorted(session.kind.value for session in published)),
                },
                level=logging.DEBUG if reason is AccessDenialCode.SESSION_INACTIVE else logging.INFO,
            )
        # Delivery is a nonblocking owner queue. Only actually published leases
        # emit; retries of failed physical cleanup never emit a second event.
        self._publish_retirements(published, reason, kind, failures)
        self._retire_physical(retired, failures)
        if failures:
            raise ExceptionGroup("session custody retirement failed", failures)

    def _retire_pending_sessions(self: SessionAuthorityCore) -> None:
        if self._pending_retirements:
            self._retire(self._pending_retirements.copy())

    def _revalidate_connection_sessions(self: SessionAuthorityCore, connection_id: UUID) -> None:
        connected = {item.session_id for item in self._sessions.values() if item.connection_id == connection_id}
        try:
            facts = self._facts(connection_id)
        except AutomationCustodyError as error:
            if error.reason is AutomationCustodyCode.UNAVAILABLE and not self.owner.lost:
                # A worker that could not be observed in time is busy, not lost. Every use
                # still refuses until it answers; the next sweep revalidates these leases.
                return
            self._retire(connected, reason=AccessDenialCode.CUSTODY_UNAVAILABLE)
            return
        if isinstance(facts, AccessDenied):
            self._retire(connected, reason=facts.code)
            return
        current = tuple(item for item in self._sessions.values() if item.connection_id == connection_id)
        snapshot = self._automation_snapshot_for_sweep(facts, current)
        for session in current:
            self._revalidate_one_session(session, facts, snapshot)

    def _revalidate_one_session(
        self: SessionAuthorityCore,
        session: AccessSession,
        facts: SessionAuthorityFacts,
        snapshot: AutomationCustodySnapshot | None,
    ) -> None:
        if session.session_id not in self._sessions:
            return
        if not session_requires_grant(session):
            # A person's session, and an attended child of one, answer to their lineage, not to automation custody.
            self._evaluate(session, facts, None, None)
            return
        if snapshot is None:
            self._retire({session.session_id}, reason=AccessDenialCode.CUSTODY_UNAVAILABLE)
            return
        grant, key = self._records(snapshot, key_id=session.key_id, grant_id=session.grant_id)
        self._evaluate(session, facts, grant, key)

    def _revalidate_sessions_locked(self: SessionAuthorityCore) -> tuple[UUID, ...]:
        """Run the one canonical lease sweep while the admission fence is held."""
        before = set(self._sessions) | set(self._suspended)
        self._observe_worker_loss()
        for connection_id in {session.connection_id for session in self._sessions.values()}:
            self._revalidate_connection_sessions(connection_id)
        self._expire_suspended_locked()
        self._retire_pending_sessions()
        return tuple(sorted(before - self._sessions.keys() - self._suspended.keys()))
