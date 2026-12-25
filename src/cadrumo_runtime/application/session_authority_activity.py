"""Renew live human authority only after the host admits a person's input, or work that person started."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Final
from uuid import UUID

from cadrumo.application.user_profile.access_contracts import AccessSession, SessionKind
from cadrumo_client.contracts.access_refusals import AccessDenialCode, AccessDenied
from cadrumo_client.contracts.profile_access import HeldWork, HeldWorkPhase

from .session_authority_sign_out import SessionAuthoritySignOut

HELD_WORK_PER_SESSION: Final = 32
"""How much work one lease may have open at once; any further is served but holds nothing."""


class SessionAuthorityActivity(SessionAuthoritySignOut):
    """Keep one login's existing human leases alive without reviving expired ones."""

    def note_human_activity(
        self, *, connection_id: UUID, session_id: UUID, idle_window: timedelta
    ) -> AccessSession | AccessDenied:
        """Reauthorize input and advance only expiry, preserving lineage issuance."""
        if idle_window <= timedelta(0):
            raise ValueError("human activity requires a positive idle window")
        with self.owner.admission_guard():
            admitted = self._admitted_person(connection_id, session_id)
            if isinstance(admitted, AccessDenied):
                return admitted
            session, now = admitted
            deadline = now + idle_window
            # Bound writes even if an admitted frontend sends every keystroke.
            if deadline - session.expires_at < min(timedelta(seconds=15), idle_window / 2):
                return session
            self._renew_related_human_sessions(session, deadline, by_work=False)
            self._review_sign_out(now)
            return self._sessions.get(session_id) or AccessDenied(code=AccessDenialCode.AUTHENTICATION_REQUIRED)

    def note_held_work(
        self,
        *,
        connection_id: UUID,
        session_id: UUID,
        work: HeldWork,
        work_id: str,
        phase: HeldWorkPhase,
        idle_window: timedelta,
    ) -> AccessSession | AccessDenied:
        """Hold the sign-in for work its person started, never past the sign-in's absolute limit.

        This is not the person's activity. Each report that the work is under
        way moves the expiry one idle window ahead, so work nobody reports any
        more holds nothing. A run that waits for the person moves nothing, and
        the end of any work gives the person one whole idle window. Work whose
        start was not reported under this lease, or that ended, holds nothing.
        """
        if idle_window <= timedelta(0):
            raise ValueError("held work requires a positive idle window")
        with self.owner.admission_guard():
            admitted = self._admitted_person(connection_id, session_id)
            if isinstance(admitted, AccessDenied):
                return admitted
            session, now = admitted
            if not self._record_held_work(session_id, (work, work_id), phase):
                return session
            self._renew_related_human_sessions(session, now + idle_window, by_work=True)
            self._review_sign_out(now)
            return self._sessions.get(session_id) or AccessDenied(code=AccessDenialCode.AUTHENTICATION_REQUIRED)

    def _record_held_work(self, session_id: UUID, item: tuple[HeldWork, str], phase: HeldWorkPhase) -> bool:
        """Keep the work's state under its lease and say whether this report renews the sign-in."""
        held = self._held_work.setdefault(session_id, set())
        if phase is HeldWorkPhase.STARTED:
            if len(held) < HELD_WORK_PER_SESSION:
                held.add(item)
            return item in held
        if item not in held:
            return False
        if phase is HeldWorkPhase.ENDED:
            held.discard(item)
        return phase is not HeldWorkPhase.WAITING

    def _admitted_person(self, connection_id: UUID, session_id: UUID) -> tuple[AccessSession, datetime] | AccessDenied:
        """Reauthorize the person's own live lease on this connection; the caller holds the guard."""
        # Observe first: this very observation may be the one that suspends the session.
        facts = self._facts(connection_id)
        if isinstance(facts, AccessDenied):
            return facts
        session = self._sessions.get(session_id)
        if session is None:
            return self._absent_session(session_id, AccessDenialCode.AUTHENTICATION_REQUIRED)
        if session.kind is not SessionKind.HUMAN or session.parent_session_id is not None:
            return AccessDenied(code=AccessDenialCode.PERSON_ACT_REQUIRED)
        decision = self._evaluate(session, facts, None, None)
        return decision if isinstance(decision, AccessDenied) else (session, facts.context.now)

    def _renew_related_human_sessions(self, session: AccessSession, deadline: datetime, *, by_work: bool) -> None:
        """Renew only still-admitted human leases on the same originating login."""
        for current in tuple(self._sessions.values()):
            if current.kind is not SessionKind.HUMAN or current.originating_login_id != session.originating_login_id:
                continue
            observed = self._facts(current.connection_id)
            if isinstance(observed, AccessDenied) or isinstance(
                self._evaluate(current, observed, None, None), AccessDenied
            ):
                continue
            expires_at = self._limited(current.session_id, deadline, by_work=by_work)
            if expires_at is None or current.expires_at >= expires_at:
                continue
            renewed = AccessSession.model_validate(
                {
                    **{name: getattr(current, name) for name in AccessSession.model_fields},
                    "expires_at": expires_at,
                }
            )
            with self._activation(current.session_id):
                self.owner.refresh(renewed)
            self._sessions[current.session_id] = renewed

    def _limited(self, session_id: UUID, deadline: datetime, *, by_work: bool) -> datetime | None:
        """Bound held work's renewal by the lease's absolute limit; only the person's input moves that limit.

        ``None`` renews nothing: work holds no lease whose limit is unknown.
        """
        limit = self._human_limits.get(session_id)
        if not by_work:
            if limit is not None:
                self._human_limits[session_id] = replace(
                    limit, absolute=max(limit.absolute, deadline), ends_session=False
                )
            return deadline
        if limit is None:
            return None
        self._human_limits[session_id] = replace(limit, ends_session=limit.absolute <= deadline)
        return min(deadline, limit.absolute)
