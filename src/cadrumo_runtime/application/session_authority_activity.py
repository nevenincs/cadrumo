"""Renew live human authority only after the host admits a person's input."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from uuid import UUID

from cadrumo.application.user_profile.access_contracts import AccessSession, SessionKind
from cadrumo_client.contracts.access_refusals import AccessDenialCode, AccessDenied

from .session_authority_sign_out import SessionAuthoritySignOut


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
            self._renew_related_human_sessions(session, deadline)
            self._review_sign_out(now)
            return self._sessions.get(session_id) or AccessDenied(code=AccessDenialCode.AUTHENTICATION_REQUIRED)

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

    def _renew_related_human_sessions(self, session: AccessSession, deadline: datetime) -> None:
        """Renew only still-admitted human leases on the same originating login."""
        for current in tuple(self._sessions.values()):
            if current.kind is not SessionKind.HUMAN or current.originating_login_id != session.originating_login_id:
                continue
            observed = self._facts(current.connection_id)
            if isinstance(observed, AccessDenied) or isinstance(
                self._evaluate(current, observed, None, None), AccessDenied
            ):
                continue
            limit = self._human_limits.get(current.session_id)
            if limit is not None:
                self._human_limits[current.session_id] = replace(
                    limit, absolute=max(limit.absolute, deadline), ends_session=False
                )
            if current.expires_at >= deadline:
                continue
            renewed = AccessSession.model_validate(
                {
                    **{name: getattr(current, name) for name in AccessSession.model_fields},
                    "expires_at": deadline,
                }
            )
            with self._activation(current.session_id):
                self.owner.refresh(renewed)
            self._sessions[current.session_id] = renewed
