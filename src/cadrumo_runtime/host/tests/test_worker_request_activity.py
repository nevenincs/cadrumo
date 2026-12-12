"""Background work in a profile worker defers to the requests and operations it serves."""

from __future__ import annotations

import pytest

from .. import worker_request_activity
from ..worker_request_activity import background_deferred, operation_running, worker_request_served

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def test_background_work_defers_to_a_served_request_until_requests_are_quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker_request_activity, "_BACKGROUND_QUIET_SECONDS", 0.0)
    assert not background_deferred()
    with worker_request_served():
        assert background_deferred()
    assert not background_deferred()

    monkeypatch.setattr(worker_request_activity, "_BACKGROUND_QUIET_SECONDS", 3600.0)
    with worker_request_served():
        pass
    # Quiet for less than the window: still deferring.
    assert background_deferred()


def test_background_work_defers_to_a_running_operation_until_it_settles_or_waits_for_a_person(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An operation runs on after its submission is answered, and background work waits for it as for a request."""
    monkeypatch.setattr(worker_request_activity, "_BACKGROUND_QUIET_SECONDS", 0.0)
    running, waiting = "a" * 64, "b" * 64
    assert not background_deferred()

    operation_running(running, running=True)
    operation_running(waiting, running=True)
    assert background_deferred()
    # Waiting for a person's answer runs nothing.
    operation_running(waiting, running=False)
    assert background_deferred()
    operation_running(running, running=False)
    assert not background_deferred()
