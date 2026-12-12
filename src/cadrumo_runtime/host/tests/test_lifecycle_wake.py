"""A lifecycle pass is called for, not timed, wherever the OS reports what changes the logins."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

import pytest

from cadrumo.application.user_profile.access_contracts import LoginEligibility, OsLoginContext
from cadrumo_client.contracts.access_vocabulary import Availability
from cadrumo_client.contracts.login import LoginEvidence, LoginInventory

from ..profile_connections import RuntimeProfileConnections
from ..profile_host import RuntimeProfileHost

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


@dataclass
class _Login:
    # Logout is pushed by default, as for a Windows desktop session.
    logout_pushed: bool = True
    active: bool = True
    unattended: LoginEligibility = LoginEligibility.ELIGIBLE
    login_id: str = "synthetic-native-login"
    observations: int = 0

    def observe(self, *, credential_facilities: Availability) -> OsLoginContext:
        self.observations += 1
        return OsLoginContext(
            login_id=self.login_id,
            os_owner_id="synthetic-owner",
            active=self.active,
            unattended=self.unattended,
            credential_facilities=credential_facilities,
        )


def _runtime(tmp_path: Path, login: _Login) -> RuntimeProfileConnections:
    return RuntimeProfileConnections(
        storage_root=tmp_path,
        storage_identity="a" * 64,
        runtime_boot_id=uuid4(),
        stop=Event(),
        service_descriptors=(),
        login_inventory=lambda: LoginInventory(logins=(cast(LoginEvidence, login),), complete=True),
    )


def test_reported_logins_leave_nothing_due_and_a_request_is_looked_at_one_interval_later(tmp_path: Path) -> None:
    login = _Login()
    profiles = _runtime(tmp_path, login)
    profiles.poll()
    due = profiles.lifecycle_due_in()
    assert due is not None and due <= 0.5, "without session notifications the logins are observed on an interval"
    profiles.session_changes_pushed(True)
    assert profiles.lifecycle_due_in() is None
    observed = login.observations
    profiles.lifecycle_changed()
    assert profiles.lifecycle_wake.is_set()
    profiles.poll()
    assert not profiles.lifecycle_wake.is_set()
    # The wake only decides the wait again; the pass comes an interval on, so a burst costs one.
    assert login.observations == observed
    owed = profiles.lifecycle_due_in()
    assert owed is not None and 0 < owed <= 0.5


def test_an_os_session_change_calls_for_a_pass_at_once(tmp_path: Path) -> None:
    login = _Login()
    profiles = _runtime(tmp_path, login)
    profiles.session_changes_pushed(True)
    profiles.poll()
    observed = login.observations
    profiles.os_session_changed()
    assert profiles.lifecycle_wake.is_set()
    # Asked within the interval of the last pass: owed at the interval's end, not dropped.
    profiles.poll()
    owed = profiles.lifecycle_due_in()
    assert owed is not None and 0 < owed <= 0.5
    profiles._last_poll -= 1.0
    profiles.os_session_changed()
    profiles.poll()
    assert login.observations > observed


@pytest.mark.parametrize(
    "login",
    [
        pytest.param(_Login(logout_pushed=False), id="logout-not-pushed"),
        pytest.param(_Login(active=False, unattended=LoginEligibility.UNKNOWN), id="unknown"),
    ],
)
def test_a_login_no_session_notification_reports_is_observed_on_an_interval(tmp_path: Path, login: _Login) -> None:
    profiles = _runtime(tmp_path, login)
    profiles.session_changes_pushed(True)
    profiles.poll()
    due = profiles.lifecycle_due_in()
    assert due is not None and due <= 0.5


class _Host:
    """A profile whose checks all pass, counting how often its next lapse is asked for.

    ``observe`` stands for the login observation the real logout check and
    each session's revalidation make through the profile's facts.
    """

    def __init__(self, due: float, observe: Callable[[], object] = lambda: None) -> None:
        self.due, self.asked, self.profile_id, self._observe = due, 0, uuid4(), observe
        self.store = SimpleNamespace(binding=SimpleNamespace(profile_id=self.profile_id))
        self.approvals = SimpleNamespace(expire=lambda: None, retire_sessions=lambda _identities: None)
        self.authority = SimpleNamespace(revalidate_sessions=self._revalidate_sessions)
        self.owner = SimpleNamespace(lost=False)

    def _revalidate_sessions(self) -> tuple[UUID, ...]:
        self._observe()
        return ()

    def retire_replaced_binding(self, *, deadline: float) -> bool:
        return False

    def retire_unheld_worker(self, *, deadline: float) -> bool | None:
        # No signed-in worker outlives its access here: nothing to retire.
        return False

    def settle_lost_owners(self, *, deadline: float) -> None:
        # No worker incarnation of this profile was ever lost.
        return None

    def observe_human_logout(self) -> tuple[UUID, ...]:
        self._observe()
        return ()

    def lifecycle_due(self) -> float:
        self.asked += 1
        return self.due


def test_the_wait_reads_the_deadlines_the_last_pass_took_and_never_asks_a_profile(tmp_path: Path) -> None:
    profiles = _runtime(tmp_path, _Login())
    profiles.session_changes_pushed(True)
    host = _Host(due=time.monotonic() + 60)
    profiles._profiles[host.profile_id] = cast(RuntimeProfileHost, host)
    profiles.poll()
    assert host.asked == 1
    due = profiles.lifecycle_due_in()
    # A profile's guard can be held through a long private effect; the accept loop must not wait on it.
    assert host.asked == 1
    assert due is not None and 59 < due <= 60


def test_a_pass_whose_profile_checks_observe_the_logins_again_owes_no_further_pass(tmp_path: Path) -> None:
    profiles = _runtime(tmp_path, _Login())
    profiles.session_changes_pushed(True)
    host = _Host(due=time.monotonic() + 60, observe=profiles._login_contexts)
    profiles._profiles[host.profile_id] = cast(RuntimeProfileHost, host)
    profiles.poll()
    due = profiles.lifecycle_due_in()
    # The repeat observations inside the sweep's rate limit saw nothing new, so the next pass is the profile's lapse.
    assert due is not None and 59 < due <= 60


def test_a_reported_session_change_never_waits_on_the_runtime_guard(tmp_path: Path) -> None:
    profiles = _runtime(tmp_path, _Login())
    profiles.session_changes_pushed(True)
    profiles.poll()
    held, release = Event(), Event()

    def hold_the_guard() -> None:
        with profiles._guard:
            held.set()
            release.wait(5)

    holder = Thread(target=hold_the_guard)
    holder.start()
    assert held.wait(5)
    try:
        reported = Thread(target=profiles.os_session_changed)
        reported.start()
        reported.join(1)
        # Windows calls this from its window procedure while long work may hold the guard.
        assert not reported.is_alive(), "a session change report waited on the runtime guard"
    finally:
        release.set()
        holder.join(5)
    assert profiles.lifecycle_wake.is_set()


def test_two_observations_at_once_run_one_sign_in_sweep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profiles = _runtime(tmp_path, _Login())
    entered, release, sweeps = Event(), Event(), []

    def sweep(logins: tuple[OsLoginContext, ...], *, complete: bool, include_hosted: bool) -> None:
        sweeps.append(logins)
        entered.set()
        release.wait(5)

    monkeypatch.setattr(profiles, "_sweep_sign_ins", sweep)
    first = Thread(target=profiles._login_contexts)
    first.start()
    assert entered.wait(5)
    try:
        # A request's revalidation observes the logins while the pass's sweep is still running.
        second = Thread(target=profiles._login_contexts)
        second.start()
        second.join(2)
    finally:
        release.set()
        first.join(5)
    assert len(sweeps) == 1


def test_a_login_change_the_sweep_rate_limit_held_back_is_swept_once_the_limit_passes(tmp_path: Path) -> None:
    login = _Login()
    profiles = _runtime(tmp_path, login)
    profiles.session_changes_pushed(True)
    host = _Host(due=time.monotonic() + 60, observe=profiles._login_contexts)
    profiles._profiles[host.profile_id] = cast(RuntimeProfileHost, host)
    profiles.poll()
    # A new logon incarnation replaces the one the pass saw.
    login.login_id = "synthetic-later-login"
    # A request's revalidation observes the change before the limit passes.
    profiles._login_contexts()
    due = profiles.lifecycle_due_in()
    assert due is not None and due <= 1.0
