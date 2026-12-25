"""Connection-bound access leases over existing custody and authorization policy.

The authority retains non-secret live leases only. Its owner supplies verified
transport/login observations, the shared lifecycle fence and profile-bound key
custody. None of these ports accepts facts deserialized from a client request.
Durable grants remain in the existing automation control store.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from uuid import UUID

from cadrumo.application.user_profile.access_contracts import AccessSession, SessionKind
from cadrumo.application.user_profile.automation_lifecycle import AutomationDenial, AutomationDenialKind
from cadrumo.application.user_profile.session_retirement import SessionRetirementKind
from cadrumo_client.contracts.access_refusals import AccessDenialCode

from .session_authority_sign_out import SessionAuthoritySignOut


def _denial_matches_session(change: AutomationDenial, session: AccessSession) -> bool:
    """Select the sessions named by this trusted lifecycle denial."""
    return (
        change.kind is AutomationDenialKind.PROFILE_LOCK
        or (change.kind is AutomationDenialKind.ALL and session.kind is not SessionKind.HUMAN)
        or (change.kind is AutomationDenialKind.KEY and session.key_id == change.target_id)
        or (change.kind is AutomationDenialKind.GRANT and session.grant_id == change.target_id)
    )


class SessionAuthorityLifecycle(SessionAuthoritySignOut):
    """Own trusted lifecycle invalidation and retirement entry points."""

    def human_login_ids(self) -> frozenset[str]:
        """Identify login observations relevant to this profile's live human leases."""
        with self.owner.admission_guard():
            return frozenset(
                session.originating_login_id
                for session in self._leases()
                if session.kind is not SessionKind.API_KEY and session.originating_login_id is not None
            )

    def retire_human_sessions(
        self,
        *,
        reason: AccessDenialCode = AccessDenialCode.AUTHENTICATION_REQUIRED,
        kind: SessionRetirementKind = SessionRetirementKind.SIGNED_OUT,
    ) -> tuple[UUID, ...]:
        """Fence pending human admissions and retire human/attended access only.

        The runtime lifecycle owner first commits its durable sign-in fence,
        under this same guard. API-key grants and sessions retain their policy.
        """
        with self.owner.revocation_guard():
            self._human_admission_generation += 1
            retired = {session.session_id for session in self._leases() if session.kind is not SessionKind.API_KEY}
            self._retire(retired, reason=reason, kind=kind)
            return tuple(sorted(retired))

    def holds_no_access(self: SessionAuthorityLifecycle) -> bool:
        """Whether no lease, suspended lease, unfinished retirement or admission under way remains."""
        with self.owner.admission_guard():
            return not (self._sessions or self._suspended or self._pending_retirements or self._admissions)

    def disconnect(self: SessionAuthorityLifecycle, connection_id: UUID) -> None:
        """Irreversibly retire this connection and all of its dependent leases."""
        with self.owner.revocation_guard():
            retired = {item.session_id for item in self._leases() if item.connection_id == connection_id}
            self._retire(retired)

    def revalidate_sessions(self: SessionAuthorityLifecycle) -> tuple[UUID, ...]:
        """Fence expired or newly ineligible leases during host lifecycle polling.

        The host calls this even when no frontend asks for output. Loss of the
        optional automation store retires automation custody while leaving
        independently valid password sessions available.
        """
        with self.owner.revocation_guard():
            retired = self._revalidate_sessions_locked()
            if self._last_observation is not None:
                self._review_sign_out(self._last_observation[0])
            return retired

    def revalidation_due(self: SessionAuthorityLifecycle, *, monotonic_now: float, wall_now: datetime) -> float | None:
        """Return the monotonic instant the earliest lease lapses or its end is announced, or now while one is owed.

        A login, lock or custody change can end a lease sooner; such changes
        call for their own revalidation, so only lapse needs a deadline here.
        """
        with self.owner.admission_guard():
            if self._pending_retirements:
                return monotonic_now

            def lapse(session: AccessSession) -> float:
                return min(
                    session.issued_monotonic + (session.expires_at - session.issued_at).total_seconds(),
                    monotonic_now + (session.expires_at - wall_now).total_seconds(),
                )

            lapses = [lapse(session) for session in self._leases()]
            if self.sign_out_signal is None:
                lead = self._sign_out_lead().total_seconds()
                lapses.extend(max(monotonic_now, lapse(root) - lead) for root in self._human_roots())
            if self._suspended and self._recovery_deadline is not None:
                # The window is measured on the recovery clock; translate what is left of it.
                lapses.append(monotonic_now + self._recovery_deadline - self._recovery.monotonic())
            return min(lapses, default=None)

    def invalidate_automation(self: SessionAuthorityLifecycle, change: AutomationDenial) -> None:
        """Trusted lifecycle hook: fence matching leases before durable denial.

        The lifecycle service owns authorization and holds the same guard through
        persistence. Client-supplied denial records cannot invoke this capability.
        """
        with self.owner.revocation_guard():
            if change.binding != self.binding:
                raise ValueError("denial does not name this session authority")
            retired = {session.session_id for session in self._leases() if _denial_matches_session(change, session)}
            self._retire(
                retired,
                reason=(
                    AccessDenialCode.PROFILE_LOCKED
                    if change.kind is AutomationDenialKind.PROFILE_LOCK
                    else AccessDenialCode.GRANT_INACTIVE
                ),
            )

    async def close(
        self: SessionAuthorityLifecycle, *, reason: AccessDenialCode = AccessDenialCode.RUNTIME_CHANGED
    ) -> None:
        """Retire all live leases through the existing async cleanup protocol.

        The owner supplies bounded worker cleanup. Cancelling this wait does not
        stop the cleanup thread or restore any authority already removed.
        """
        await asyncio.to_thread(self._close, reason=reason)

    def _close(self: SessionAuthorityLifecycle, *, reason: AccessDenialCode = AccessDenialCode.RUNTIME_CHANGED) -> None:
        with self.owner.revocation_guard():
            self._closed = True
            self._retire(set(self._sessions) | set(self._suspended) | self._pending_retirements, reason=reason)
