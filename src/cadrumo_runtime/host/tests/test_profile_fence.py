"""A profile's commit hold orders commit bodies against revocation without holding up admission checks."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from ..profile_fence import ProfileAdmissionFence

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def _commit_body(fence: ProfileAdmissionFence, running: Event, release: Event) -> None:
    with fence.commit_body():
        running.set()
        assert release.wait(10)


def test_a_check_is_admitted_beside_a_running_commit_body() -> None:
    fence = ProfileAdmissionFence()
    running, release = Event(), Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        body = pool.submit(_commit_body, fence, running, release)
        try:
            assert running.wait(10)
            assert fence.acquire(blocking=False)
            fence.release()
        finally:
            release.set()
        body.result(timeout=10)


def test_a_revocation_waits_for_a_running_commit_body_and_keeps_the_next_one_out() -> None:
    fence = ProfileAdmissionFence()
    running, release, revoking, revoked, finish = Event(), Event(), Event(), Event(), Event()
    order: list[str] = []

    def revoke() -> None:
        revoking.set()
        with fence.revocation():
            order.append("revoked")
            revoked.set()
            assert finish.wait(10)

    next_running = Event()

    def next_body() -> None:
        with fence.commit_body():
            order.append("next body")
            next_running.set()

    with ThreadPoolExecutor(max_workers=3) as pool:
        body = pool.submit(_commit_body, fence, running, release)
        assert running.wait(10)
        revocation = pool.submit(revoke)
        assert revoking.wait(10)
        assert not revoked.wait(0.2)
        order.append("body ended")
        release.set()
        body.result(timeout=10)
        assert revoked.wait(10)
        following = pool.submit(next_body)
        assert not next_running.wait(0.2)
        finish.set()
        revocation.result(timeout=10)
        following.result(timeout=10)
    assert order == ["body ended", "revoked", "next body"]


def test_one_commit_body_runs_at_a_time() -> None:
    fence = ProfileAdmissionFence()
    running, release, second_running, second_release = Event(), Event(), Event(), Event()
    second_release.set()
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(_commit_body, fence, running, release)
        assert running.wait(10)
        second = pool.submit(_commit_body, fence, second_running, second_release)
        assert not second_running.wait(0.2)
        release.set()
        first.result(timeout=10)
        second.result(timeout=10)
    assert second_running.is_set()


def test_a_thread_holding_the_lock_is_told_a_commit_body_runs_instead_of_waiting_for_it() -> None:
    fence = ProfileAdmissionFence()
    running, release = Event(), Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        body = pool.submit(_commit_body, fence, running, release)
        try:
            assert running.wait(10)
            with fence:
                # A revocation entered under the lock proceeds, and learns that custody must stay.
                with fence.revocation(), fence.custody_release() as released:
                    assert not released
                assert not fence.commit_held()
            assert not fence.try_revocation()
        finally:
            release.set()
        body.result(timeout=10)
    with fence, fence.custody_release() as released:
        assert released
    assert fence.try_revocation()
    assert fence.commit_held() and fence.owned()
    fence.release_revocation()
    assert not fence.commit_held() and not fence.owned()


def test_a_commit_body_may_revoke_and_release_custody_on_its_own_thread() -> None:
    fence = ProfileAdmissionFence()
    with fence.commit_body(), fence.revocation(), fence.custody_release() as released:
        assert released and fence.owned()
    assert not fence.commit_held()
