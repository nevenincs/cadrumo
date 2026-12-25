"""Work its person started holds the sign-in within its absolute limit, and a sign-out by time is announced first."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

import pytest

from cadrumo.adapters.persistence.storage.custody.automation_crypto import CustodyAutomationKeyIssuer
from cadrumo.application.user_profile.access_contracts import AccessSession
from cadrumo.core.config import load_settings
from cadrumo_client.contracts.access_refusals import AccessDenialCode, AccessDenied
from cadrumo_client.contracts.access_vocabulary import Availability
from cadrumo_client.contracts.profile_access import HeldWork, HeldWorkPhase
from cadrumo_client.contracts.sign_out_signal import SIGN_OUT_LEAD_SECONDS, SignOutReason, SignOutSignal

from ..session_authority import ProfileSessionAuthority
from ..session_authority_activity import HELD_WORK_PER_SESSION
from .session_authority_support import Subject, attended_tree

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_persistence_adapter,
    pytest.mark.usefixtures("authority_operation"),
]

RUN: Final = "run-1"
ATTEMPT: Final = "11111111-2222-4333-8444-555555555555"


class _Watched:
    """One person's sign-in on the real authority, moved by the clock and by reports, as the host moves it."""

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

    def report(
        self, session: AccessSession, phase: HeldWorkPhase, work_id: str = RUN, work: HeldWork = HeldWork.AGENT_RUN
    ) -> AccessSession | AccessDenied:
        return self.subject.authority.note_held_work(
            connection_id=session.connection_id,
            session_id=session.session_id,
            work=work,
            work_id=work_id,
            phase=phase,
            idle_window=self.idle,
        )

    def held(
        self, session: AccessSession, phase: HeldWorkPhase, work_id: str = RUN, work: HeldWork = HeldWork.AGENT_RUN
    ) -> timedelta:
        """Report ``phase`` and return how long the sign-in still lasts."""
        renewed = self.report(session, phase, work_id, work)
        assert isinstance(renewed, AccessSession), renewed
        return renewed.expires_at - self.subject.owner.current.context.now

    def advance(self, by: timedelta) -> tuple[object, ...]:
        """Move both clocks and run the lifecycle pass the host would run then."""
        self.subject.advance(by.total_seconds())
        return self.subject.authority.revalidate_sessions()

    def kinds(self) -> list[tuple[str, SignOutReason]]:
        return [(signal.kind, signal.reason) for signal, _ in self.signals]


@pytest.fixture
def watched(subject: Subject) -> _Watched:
    return _Watched(subject)


def test_a_run_under_way_holds_the_sign_in_past_the_idle_limit(watched: _Watched) -> None:
    session = watched.sign_in()
    watched.report(session, HeldWorkPhase.STARTED)
    for _ in range(4):
        assert not watched.advance(watched.idle * 0.6)
        assert watched.held(session, HeldWorkPhase.RUNNING) == watched.idle
    # The lease keeps its lineage: only its expiry moved, and custody heard each move.
    assert {lease.session_id for lease in watched.subject.owner.refreshed} == {session.session_id}
    assert {lease.issued_at for lease in watched.subject.owner.refreshed} == {session.issued_at}
    assert not watched.signals


def test_a_run_that_waits_for_the_person_holds_nothing(watched: _Watched) -> None:
    session = watched.sign_in()
    watched.report(session, HeldWorkPhase.STARTED)
    watched.advance(watched.idle / 2)
    assert watched.held(session, HeldWorkPhase.WAITING) == watched.idle / 2
    watched.advance(watched.idle / 4)
    assert watched.held(session, HeldWorkPhase.WAITING) == watched.idle / 4
    assert watched.advance(watched.idle / 4 + timedelta(seconds=1)) == (session.session_id,)
    assert watched.subject.authority.expired_by is SignOutReason.IDLE


def test_a_run_nobody_reports_any_more_holds_nothing(watched: _Watched) -> None:
    session = watched.sign_in()
    watched.report(session, HeldWorkPhase.STARTED)
    watched.advance(watched.idle / 2)
    watched.report(session, HeldWorkPhase.RUNNING)
    assert watched.advance(watched.idle + timedelta(seconds=1)) == (session.session_id,)


def test_the_end_of_a_run_gives_one_whole_idle_window_and_then_holds_nothing(watched: _Watched) -> None:
    session = watched.sign_in()
    watched.report(session, HeldWorkPhase.STARTED)
    watched.advance(watched.idle * 0.9)
    assert watched.held(session, HeldWorkPhase.ENDED) == watched.idle
    watched.advance(watched.idle / 2)
    # A late report of an ended run, or of one whose start was never reported, renews nothing.
    assert watched.held(session, HeldWorkPhase.RUNNING) == watched.idle / 2
    assert watched.held(session, HeldWorkPhase.ENDED) == watched.idle / 2
    assert watched.held(session, HeldWorkPhase.RUNNING, "run-unknown") == watched.idle / 2


@pytest.mark.parametrize("work", HeldWork)
def test_no_held_work_moves_the_absolute_limit(watched: _Watched, work: HeldWork) -> None:
    session = watched.sign_in()
    limit = session.issued_at + watched.absolute
    watched.report(session, HeldWorkPhase.STARTED, work=work)
    ended: tuple[object, ...] = ()
    while not ended:
        ended = watched.advance(watched.idle / 2)
        if not ended:
            renewed = watched.report(session, HeldWorkPhase.RUNNING, work=work)
            assert isinstance(renewed, AccessSession) and renewed.expires_at <= limit
    assert ended == (session.session_id,)
    now = watched.subject.owner.current.context.now
    assert limit <= now <= limit + watched.idle / 2
    assert watched.subject.authority.expired_by is SignOutReason.ABSOLUTE_LIMIT


def test_a_run_ending_near_the_absolute_limit_gets_no_more_than_what_is_left(watched: _Watched) -> None:
    session = watched.sign_in()
    watched.report(session, HeldWorkPhase.STARTED)
    left = watched.idle / 3
    remaining = watched.absolute - left
    while remaining > timedelta(0):
        step = min(remaining, watched.idle / 2)
        watched.advance(step)
        watched.report(session, HeldWorkPhase.RUNNING)
        remaining -= step
    assert watched.held(session, HeldWorkPhase.ENDED) == left


def test_polling_and_an_agents_own_sessions_never_hold_the_sign_in(subject: Subject) -> None:
    watched = _Watched(subject)
    api, human, child, recipient = attended_tree(subject)
    watched.report(human, HeldWorkPhase.STARTED)
    subject.advance(30)
    for session in (human, child):
        subject.authority.status(
            connection_id=session.connection_id,
            session_id=session.session_id,
            published_authority=Availability.AVAILABLE,
            provider=Availability.NOT_REQUIRED,
        )
    assert not subject.owner.refreshed
    # A service's attended session and an automation's own cannot report a run for the person.
    for session in (child, api):
        refused = watched.report(session, HeldWorkPhase.RUNNING)
        assert isinstance(refused, AccessDenied) and refused.code is AccessDenialCode.PERSON_ACT_REQUIRED
    # Nor can the service's connection name the person's session.
    borrowed = subject.authority.note_held_work(
        connection_id=recipient,
        session_id=human.session_id,
        work=HeldWork.AGENT_RUN,
        work_id=RUN,
        phase=HeldWorkPhase.RUNNING,
        idle_window=watched.idle,
    )
    assert isinstance(borrowed, AccessDenied)
    assert not subject.owner.refreshed


def test_a_sign_out_ends_the_sign_in_of_a_run_under_way(watched: _Watched) -> None:
    session = watched.sign_in()
    watched.report(session, HeldWorkPhase.STARTED)
    assert session.session_id in watched.subject.authority.retire_human_sessions()
    refused = watched.report(session, HeldWorkPhase.RUNNING)
    assert isinstance(refused, AccessDenied) and refused.code is AccessDenialCode.AUTHENTICATION_REQUIRED
    # A sign-out the person asked for is no limit's doing, and is announced to no one.
    assert watched.subject.authority.expired_by is None
    assert not watched.signals
    # A run of the ended sign-in holds nothing of the next one.
    later = watched.sign_in()
    watched.advance(watched.idle / 2)
    assert watched.held(later, HeldWorkPhase.RUNNING) == watched.idle / 2


def test_a_provider_sign_in_the_person_finishes_in_the_browser_is_not_cut_by_the_idle_limit(watched: _Watched) -> None:
    session = watched.sign_in()
    watched.report(session, HeldWorkPhase.STARTED, ATTEMPT, HeldWork.PROVIDER_SIGN_IN)
    # The person last touched the application when they started it, longer ago than the idle limit.
    for _ in range(3):
        assert not watched.advance(watched.idle * 0.6)
        assert watched.held(session, HeldWorkPhase.RUNNING, ATTEMPT, HeldWork.PROVIDER_SIGN_IN) == watched.idle
    assert not watched.signals
    watched.advance(watched.idle * 0.6)
    assert watched.held(session, HeldWorkPhase.ENDED, ATTEMPT, HeldWork.PROVIDER_SIGN_IN) == watched.idle
    # It ended: a late report renews nothing, and the idle limit ends the sign-in as ever.
    watched.advance(watched.idle / 2)
    assert watched.held(session, HeldWorkPhase.RUNNING, ATTEMPT, HeldWork.PROVIDER_SIGN_IN) == watched.idle / 2
    assert watched.advance(watched.idle / 2 + timedelta(seconds=1)) == (session.session_id,)
    assert watched.subject.authority.expired_by is SignOutReason.IDLE


def test_a_provider_sign_in_and_a_run_of_one_name_are_held_apart(watched: _Watched) -> None:
    session = watched.sign_in()
    watched.report(session, HeldWorkPhase.STARTED, ATTEMPT, HeldWork.PROVIDER_SIGN_IN)
    watched.advance(watched.idle / 2)
    assert watched.held(session, HeldWorkPhase.RUNNING, ATTEMPT, HeldWork.AGENT_RUN) == watched.idle / 2
    assert watched.held(session, HeldWorkPhase.RUNNING, ATTEMPT, HeldWork.PROVIDER_SIGN_IN) == watched.idle


def test_the_runs_one_lease_may_hold_are_bounded(watched: _Watched) -> None:
    session = watched.sign_in()
    for index in range(HELD_WORK_PER_SESSION):
        watched.report(session, HeldWorkPhase.STARTED, f"run-{index}")
    watched.advance(watched.idle / 2)
    assert watched.held(session, HeldWorkPhase.STARTED, "run-beyond") == watched.idle / 2
    assert watched.held(session, HeldWorkPhase.RUNNING, "run-0") == watched.idle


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


def test_a_waiting_run_is_announced_and_its_resumption_withdraws_the_sign_out(watched: _Watched) -> None:
    session = watched.sign_in()
    watched.report(session, HeldWorkPhase.STARTED)
    watched.report(session, HeldWorkPhase.WAITING)
    watched.advance(watched.idle - timedelta(seconds=SIGN_OUT_LEAD_SECONDS))
    assert watched.kinds() == [("approaching", SignOutReason.IDLE)]
    watched.report(session, HeldWorkPhase.RUNNING)
    assert watched.kinds() == [("approaching", SignOutReason.IDLE), ("withdrawn", SignOutReason.IDLE)]


def test_the_absolute_limit_is_announced_while_the_run_goes_on(watched: _Watched) -> None:
    session = watched.sign_in()
    watched.report(session, HeldWorkPhase.STARTED)
    lead = timedelta(seconds=SIGN_OUT_LEAD_SECONDS)
    remaining = watched.absolute - lead
    while remaining > timedelta(0):
        assert not watched.signals
        step = min(remaining, watched.idle / 2)
        watched.advance(step)
        watched.report(session, HeldWorkPhase.RUNNING)
        remaining -= step
    assert watched.kinds() == [("approaching", SignOutReason.ABSOLUTE_LIMIT)]
    assert watched.signals[0][0].deadline == session.issued_at + watched.absolute
    # The run's next reports change nothing about it.
    watched.advance(timedelta(seconds=30))
    watched.report(session, HeldWorkPhase.RUNNING)
    assert len(watched.signals) == 1


def test_a_sign_out_that_happened_is_not_withdrawn_and_the_next_sign_in_forgets_its_cause(watched: _Watched) -> None:
    session = watched.sign_in()
    watched.advance(watched.idle - timedelta(seconds=30))
    assert watched.advance(timedelta(seconds=31)) == (session.session_id,)
    assert watched.kinds() == [("approaching", SignOutReason.IDLE)]
    assert watched.subject.authority.sign_out_signal is None
    assert watched.subject.authority.expired_by is SignOutReason.IDLE
    watched.sign_in()
    assert watched.subject.authority.expired_by is None
