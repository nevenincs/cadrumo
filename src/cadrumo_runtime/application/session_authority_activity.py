"""Renew live human authority only after the host admits a person's input, or a run that person started."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Final
from uuid import UUID

from cadrumo.application.user_profile.access_contracts import AccessSession, SessionKind
from cadrumo_client.contracts.access_refusals import AccessDenialCode, AccessDenied
from cadrumo_client.contracts.profile_access import AgentRunPhase

from .session_authority_sign_out import SessionAuthoritySignOut

AGENT_RUNS_PER_SESSION: Final = 32
"""How many runs one lease may have open at once; a further one is served but holds nothing."""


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
            self._renew_related_human_sessions(session, deadline, by_run=False)
            self._review_sign_out(now)
            return self._sessions.get(session_id) or AccessDenied(code=AccessDenialCode.AUTHENTICATION_REQUIRED)

    def note_agent_run(
        self, *, connection_id: UUID, session_id: UUID, run_id: str, phase: AgentRunPhase, idle_window: timedelta
    ) -> AccessSession | AccessDenied:
        """Hold the sign-in for a run its person started, never past the sign-in's absolute limit.

        This is not the person's activity. Each report that the run is under
        way moves the expiry one idle window ahead, so a run nobody reports any
        more holds nothing. A run that waits for the person moves nothing, and
        its end gives the person one whole idle window. A run whose start was
        not reported under this lease, or that ended, holds nothing.
        """
        if idle_window <= timedelta(0):
            raise ValueError("an agent run requires a positive idle window")
        with self.owner.admission_guard():
            admitted = self._admitted_person(connection_id, session_id)
            if isinstance(admitted, AccessDenied):
                return admitted
            session, now = admitted
            if not self._record_agent_run(session_id, run_id, phase):
                return session
            self._renew_related_human_sessions(session, now + idle_window, by_run=True)
            self._review_sign_out(now)
            return self._sessions.get(session_id) or AccessDenied(code=AccessDenialCode.AUTHENTICATION_REQUIRED)

    def _record_agent_run(self, session_id: UUID, run_id: str, phase: AgentRunPhase) -> bool:
        """Keep the run's state under its lease and say whether this report renews the sign-in."""
        runs = self._agent_runs.setdefault(session_id, set())
        if phase is AgentRunPhase.STARTED:
            if len(runs) < AGENT_RUNS_PER_SESSION:
                runs.add(run_id)
            return run_id in runs
        if run_id not in runs:
            return False
        if phase is AgentRunPhase.ENDED:
            runs.discard(run_id)
        return phase is not AgentRunPhase.WAITING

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

    def _renew_related_human_sessions(self, session: AccessSession, deadline: datetime, *, by_run: bool) -> None:
        """Renew only still-admitted human leases on the same originating login."""
        for current in tuple(self._sessions.values()):
            if current.kind is not SessionKind.HUMAN or current.originating_login_id != session.originating_login_id:
                continue
            observed = self._facts(current.connection_id)
            if isinstance(observed, AccessDenied) or isinstance(
                self._evaluate(current, observed, None, None), AccessDenied
            ):
                continue
            expires_at = self._limited(current.session_id, deadline, by_run=by_run)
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

    def _limited(self, session_id: UUID, deadline: datetime, *, by_run: bool) -> datetime | None:
        """Bound a run's renewal by the lease's absolute limit; only the person's input moves that limit.

        ``None`` renews nothing: a run holds no lease whose limit is unknown.
        """
        limit = self._human_limits.get(session_id)
        if not by_run:
            if limit is not None:
                self._human_limits[session_id] = replace(
                    limit, absolute=max(limit.absolute, deadline), ends_session=False
                )
            return deadline
        if limit is None:
            return None
        self._human_limits[session_id] = replace(limit, ends_session=limit.absolute <= deadline)
        return min(deadline, limit.absolute)
