"""Wait for a real OS process to exit, shared across the AEAT adapter tests.

Four copies of this loop had accumulated across two sibling test packages --
``auth/tests/test_browser_lifecycle.py``, ``auth/tests/test_authenticator_real_boundary.py``,
``browser/tests/test_factory.py``, and ``browser/tests/test_async_cleanup_real.py`` --
identical but for the message each failed with. All four assert the same
thing: that a Playwright driver process reached an OS-terminal state within a
bounded wait, rather than being merely detached or leaked. The message is the
only part that is genuinely per-caller, so it is the only parameter.

Probes with the canonical :func:`~core.pid_is_alive` rather than
``psutil.pid_exists``. The distinction is not academic on the platform these
tests run on: a PID-existence check reports a terminated-but-cached PID as
still present until Windows reclaims the PID, while ``pid_is_alive`` asks
``OpenProcess``/``GetExitCodeProcess`` whether the process actually exited.
That is the exact case this loop is built around -- a driver that has
terminated but whose PID the kernel has not yet released.

The failure it removes is a false NEGATIVE, which is the expensive direction.
A probe that keeps reporting a dead driver as alive does not let a leak
through; it spins to the deadline and fails, so the symptom is an
intermittently failing lifecycle test rather than a missed defect. Those get
re-run, then marked slow, then weakened -- and the wall that was supposed to
catch a genuinely leaked process is gone by attrition rather than by decision.
Asking the kernel whether the process exited makes the wait terminate for the
reason it is testing.

``pid_is_alive`` treats an unreadable probe (permission denied, a PID this
process cannot query) as ALIVE. That bias was chosen for lock reclamation,
where assuming alive is the safe error, and it is also the safe error here: an
unreadable PID fails this wait rather than passing it, so the helper still
cannot green a leak it could not see.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable
from weakref import WeakKeyDictionary

import psutil
import pytest
from playwright.async_api import Playwright

from .....core.pid_liveness import pid_is_alive

#: Bound shared by every caller. Generous: these tests race a real Playwright
#: driver teardown, so the wait must survive a slow machine without flaking,
#: while still failing rather than hanging when a process genuinely leaks.
DEFAULT_PROCESS_EXIT_TIMEOUT_SECONDS = 10.0

#: Poll interval. Short enough that a fast teardown is not charged the full
#: interval, long enough not to spin the event loop against the OS.
_POLL_INTERVAL_SECONDS = 0.1


#: The command a local Playwright runtime starts its driver subprocess with.
_DRIVER_COMMAND = "run-driver"

#: The driver each live runtime was matched to, so a later runtime's search sets it aside.
_ATTRIBUTED_DRIVERS: WeakKeyDictionary[Playwright, int] = WeakKeyDictionary()


def playwright_driver_pid(playwright: Playwright) -> int:
    """Return the OS pid of the driver subprocess a real Playwright runtime owns.

    Playwright exposes no public handle on its driver process, and the product
    never needs one: it releases the driver through ``Playwright.stop``. The
    lifecycle tests do need it, to prove that release actually terminated the
    process. A local runtime starts its driver as a direct child of this
    process running ``run-driver``. Call this as soon as ``playwright`` has
    started: the one such child no earlier live runtime was matched to is its
    driver. No such child, or more than one, fails here instead of yielding a
    pid the test could not have meant.
    """
    known = _ATTRIBUTED_DRIVERS.get(playwright)
    if known is not None:
        return known
    claimed = set(_ATTRIBUTED_DRIVERS.values())
    drivers: list[int] = []
    for child in psutil.Process().children(recursive=False):
        try:
            if child.status() == psutil.STATUS_ZOMBIE:
                continue
            command = child.cmdline()
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            continue
        if _DRIVER_COMMAND in command and child.pid not in claimed:
            drivers.append(child.pid)
    if len(drivers) != 1:
        pytest.fail(f"expected exactly one unclaimed Playwright driver child of this process, found {len(drivers)}")
    _ATTRIBUTED_DRIVERS[playwright] = drivers[0]
    return drivers[0]


async def wait_for_task_readiness[T](
    readiness: Awaitable[object],
    owner_task: asyncio.Task[T],
    *,
    after: str,
    timeout_seconds: float = 20.0,
) -> None:
    """Bound readiness while preserving an owner's early exception.

    The caller retains ownership of ``owner_task`` and must cancel and join it
    in ``finally`` when readiness or subsequent assertions fail.
    """
    ready_task = asyncio.ensure_future(readiness)
    try:
        done, _pending = await asyncio.wait(
            (ready_task, owner_task),
            timeout=timeout_seconds,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if owner_task in done:
            await owner_task
            pytest.fail(f"Owner exited before readiness after {after}")
        if ready_task not in done:
            pytest.fail(f"Owner did not reach readiness after {after}")
        await ready_task
    finally:
        if not ready_task.done():
            ready_task.cancel()
        await asyncio.gather(ready_task, return_exceptions=True)


async def wait_for_process_exit(
    pid: int,
    *,
    after: str,
    timeout_seconds: float = DEFAULT_PROCESS_EXIT_TIMEOUT_SECONDS,
) -> None:
    """Fail unless ``pid`` leaves the process table within ``timeout_seconds``.

    Args:
        pid: The process id expected to terminate.
        after: What the caller just did, phrased to complete "remained alive
            after ..." -- e.g. ``"session close"``. Carrying it keeps each
            call site's failure as specific as its own copy was.
        timeout_seconds: Bound on the wait.

    Raises:
        Failed: Via :func:`pytest.fail`, when the process is still present at
            the deadline. A leaked driver process is the defect these tests
            exist to catch, so this fails rather than returning a flag no
            caller would be obliged to check.
    """
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if not pid_is_alive(pid):
            return
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)
    pytest.fail(f"Playwright driver process {pid} remained alive after {after}")


__all__ = [
    "DEFAULT_PROCESS_EXIT_TIMEOUT_SECONDS",
    "playwright_driver_pid",
    "wait_for_process_exit",
    "wait_for_task_readiness",
]
