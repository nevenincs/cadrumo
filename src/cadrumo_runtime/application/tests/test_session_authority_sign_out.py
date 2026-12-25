"""A sign-out by time is announced before it happens, withdrawn when it will not, and named afterwards."""

from __future__ import annotations

from datetime import timedelta

import pytest

from cadrumo.adapters.persistence.storage.custody.automation_crypto import CustodyAutomationKeyIssuer
from cadrumo.application.user_profile.access_contracts import AccessSession
from cadrumo.core.config import load_settings
from cadrumo_client.contracts.sign_out_signal import SIGN_OUT_LEAD_SECONDS, SignOutReason, SignOutSignal

from ..session_authority import ProfileSessionAuthority
from .session_authority_support import Subject

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_persistence_adapter,
    pytest.mark.usefixtures("authority_operation"),
]


class _Watched:
    """One person's sign-in on the real authority, moved by the clock as the host moves it."""

    def __init__(self, subject: Subject) -> None:
        self.subject = subject
        self.signals: list[tuple[SignOutSignal, tuple[AccessSession, ...]]] = []
        subject.authority = ProfileSessionAuthority(
            binding=subject.owner.current.profile.binding,
            runtime_boot_id=subject.owner.current.context.runtime_boot_id,
            owner=subject.owner,
            custody=subject.store,
            issuer=CustodyAutomationKeyIssuer(),
            sign_out=lambda signal, leases: self.signals.append((signal, leases)),
        )
        settings = load_settings()
        self.idle = timedelta(minutes=settings.cadrumo_bucket_default_idle_lock_minutes)
        self.absolute = timedelta(minutes=settings.cadrumo_bucket_default_session_absolute_minutes)

    def sign_in(self) -> AccessSession:
        session = self.subject.authority.admit_human(connection_id=self.subject.connection)
        assert isinstance(session, AccessSession)
        return session

    def advance(self, by: timedelta) -> tuple[object, ...]:
        """Move both clocks and run the lifecycle pass the host would run then."""
        self.subject.advance(by.total_seconds())
        return self.subject.authority.revalidate_sessions()

    def kinds(self) -> list[tuple[str, SignOutReason]]:
        return [(signal.kind, signal.reason) for signal, _ in self.signals]


@pytest.fixture
def watched(subject: Subject) -> _Watched:
    return _Watched(subject)


def test_an_idle_sign_out_is_announced_before_it_happens_and_withdrawn_by_input(watched: _Watched) -> None:
    session = watched.sign_in()
    lead = timedelta(seconds=SIGN_OUT_LEAD_SECONDS)
    context = watched.subject.owner.current.context
    due = watched.subject.authority.revalidation_due(monotonic_now=context.monotonic_now, wall_now=context.now)
    assert due == context.monotonic_now + (watched.idle - lead).total_seconds()
    watched.advance(watched.idle - lead - timedelta(seconds=1))
    assert not watched.signals
    watched.advance(timedelta(seconds=1))

    [(announced, leases)] = watched.signals
    assert (announced.kind, announced.reason) == ("approaching", SignOutReason.IDLE)
    assert announced.deadline == session.expires_at
    assert announced.seconds_left == SIGN_OUT_LEAD_SECONDS
    assert [lease.session_id for lease in leases] == [session.session_id]
    assert watched.subject.authority.sign_out_signal == announced
    # It is announced once; the next due instant is the sign-out itself.
    watched.advance(timedelta(seconds=10))
    assert len(watched.signals) == 1
    context = watched.subject.owner.current.context
    due = watched.subject.authority.revalidation_due(monotonic_now=context.monotonic_now, wall_now=context.now)
    assert due == context.monotonic_now + SIGN_OUT_LEAD_SECONDS - 10

    renewed = watched.subject.authority.note_human_activity(
        connection_id=session.connection_id, session_id=session.session_id, idle_window=watched.idle
    )
    assert isinstance(renewed, AccessSession)
    withdrawn, _ = watched.signals[-1]
    assert (withdrawn.kind, withdrawn.signal_id) == ("withdrawn", announced.signal_id)
    assert (withdrawn.deadline, withdrawn.seconds_left) == (announced.deadline, SIGN_OUT_LEAD_SECONDS - 10)
    assert watched.subject.authority.sign_out_signal is None


def test_a_sign_out_that_happened_is_not_withdrawn_and_the_next_sign_in_forgets_its_cause(watched: _Watched) -> None:
    session = watched.sign_in()
    watched.advance(watched.idle - timedelta(seconds=30))
    assert watched.advance(timedelta(seconds=31)) == (session.session_id,)
    assert watched.kinds() == [("approaching", SignOutReason.IDLE)]
    assert watched.subject.authority.sign_out_signal is None
    assert watched.subject.authority.expired_by is SignOutReason.IDLE
    watched.sign_in()
    assert watched.subject.authority.expired_by is None
