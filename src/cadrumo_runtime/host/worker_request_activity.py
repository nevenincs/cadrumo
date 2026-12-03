"""Which worker requests and operations this process is serving, so background warm-up work defers to them.

The profile grounding warm-up, every worker request and every running
operation share one interpreter. A request in flight, one that ended moments
ago, or an operation still running after its submission was answered holds
the warm-up back.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from threading import Lock
from time import monotonic

from cadrumo.application.operations.models import OperationId

# How long worker requests must stay quiet before the grounding warm-up
# decodes its next revision. A frontend's burst of requests after sign-in has
# short gaps between round trips; the warm-up must not fill them.
_GROUNDING_WARMUP_QUIET_SECONDS = 0.75


class _WorkerRequestActivity:
    """The worker requests this process is serving, and when the last one ended.

    Process-wide because the contention it avoids is: the grounding warm-up
    and every request share one interpreter. Written only on the service
    loop; the warm-up thread only reads it.
    """

    def __init__(self) -> None:
        self.serving = 0
        self.quiet_since = monotonic()
        # Operations whose execution runs on after the request that submitted them was answered.
        self.running: set[OperationId] = set()
        self.running_guard = Lock()


_REQUEST_ACTIVITY = _WorkerRequestActivity()


@contextmanager
def worker_request_served() -> Generator[None]:
    """Mark one worker request as being served, so the grounding warm-up defers to it.

    The warm-up is a registry-wide decode that holds the interpreter. Run
    beside a person's first operations it slowed each of them several
    fold, though none of them waits for the index it builds.
    """
    _REQUEST_ACTIVITY.serving += 1
    try:
        yield
    finally:
        _REQUEST_ACTIVITY.serving -= 1
        _REQUEST_ACTIVITY.quiet_since = monotonic()


def operation_running(operation_id: OperationId, *, running: bool) -> None:
    """Record whether a committed operation still runs, so the warm-up defers to it until it settles or waits.

    An operation executes on after its submission is answered, so no served
    request covers it; a warm-up beside it slowed a one-second read to many.
    An operation waiting for a person's answer runs nothing and is not held.
    """
    with _REQUEST_ACTIVITY.running_guard:
        if running:
            _REQUEST_ACTIVITY.running.add(operation_id)
        else:
            _REQUEST_ACTIVITY.running.discard(operation_id)
        if not _REQUEST_ACTIVITY.running:
            _REQUEST_ACTIVITY.quiet_since = monotonic()


def grounding_deferred() -> bool:
    """Answer whether a request or an operation is being served, or they have not yet been quiet long enough."""
    with _REQUEST_ACTIVITY.running_guard:
        operating = bool(_REQUEST_ACTIVITY.running)
    return (
        _REQUEST_ACTIVITY.serving > 0
        or operating
        or monotonic() - _REQUEST_ACTIVITY.quiet_since < _GROUNDING_WARMUP_QUIET_SECONDS
    )


def restart_quiet_window() -> None:
    """Start the quiet window afresh, so the request that usually follows a sign-in reply comes first."""
    _REQUEST_ACTIVITY.quiet_since = monotonic()
