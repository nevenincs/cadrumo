"""Cross-platform exclusive file locking.

The helper exposes :func:`exclusive_file_lock`, a context manager that
acquires an OS-level exclusive lock on a sidecar file alongside a
protected resource. Two operating-system primitives back the helper:

- POSIX (Linux, macOS): :func:`fcntl.flock` with ``LOCK_EX | LOCK_NB``.
- Windows: :func:`msvcrt.locking` with ``LK_NBLCK`` against a one-byte
  region of the lock file.

The wait loop is identical across platforms: try the non-blocking
acquire, sleep for a small backoff interval, retry until the timeout
elapses. On timeout the helper raises :class:`LockAcquisitionError`
(category ``LOCKED`` in the error registry).

The lock file is created adjacent to the protected path by appending
the suffix ``.lock``. The lock fd is held for the duration of the
context. The sidecar is deliberately retained after release. Lock
ownership is managed by the OS against the open descriptor; the mere
existence of the sidecar does not mean that any process owns the lock.
Consumers must not delete it because doing so while another process is
racing to acquire it would create a TOCTOU window.

This primitive is deliberately metadata-free. It does not write a PID,
hostname, profile id, timeout stamp, or secure-storage custody state into
the sidecar file, and it does not perform stale-lock recovery. Consumers
that need recoverable lock records, bucket ownership, or auth-acquisition
TTL semantics own those protocols above this OS-lock layer.
"""

from __future__ import annotations

import math
import os
import sys
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Final, NoReturn, override
from weakref import WeakValueDictionary

from .locks_errors import LockAcquisitionError
from .logging import get_logger

log = get_logger(__name__)


def _default_lock_timeout() -> float:
    """Return the currently effective lock-acquire timeout in seconds.

    Resolved each call via :func:`load_settings` so an
    :func:`override_settings` block (test scope) is honoured. Replaces a
    module-level constant that snapshotted ``Settings()`` at import time
    and could not be overridden after the module had loaded.

    The setting is only a local wait budget. It is not a lease, TTL, or
    stale-lock age; the OS lock is released by descriptor teardown.
    """
    from .config import load_settings

    return load_settings().cadrumo_file_lock_timeout_s


def _default_retry_backoff() -> float:
    """Return the currently effective non-blocking retry backoff in seconds."""
    from .config import load_settings

    return load_settings().cadrumo_file_lock_retry_backoff_s


class _DefaultLockTimeout:
    """Sentinel marking ``timeout`` as "resolve from settings on call"."""

    @override
    def __repr__(self) -> str:
        return "DEFAULT_LOCK_TIMEOUT"


DEFAULT_LOCK_TIMEOUT: Final[_DefaultLockTimeout] = _DefaultLockTimeout()
"""Sentinel for :func:`exclusive_file_lock` ``timeout``; resolves at call time."""

_DEFAULT_RETRY_BACKOFF: Final[_DefaultLockTimeout] = _DefaultLockTimeout()
"""Sentinel for :func:`exclusive_file_lock` ``retry_backoff``; resolves at call time."""

SLOW_LOCK_HOLD_SECONDS: Final = 1.0
"""A hold at least this long is recorded at release even when its acquisition did not wait."""


class _ProcessGate:
    """The turn of this process's threads at one sidecar lock."""

    __slots__ = ("__weakref__", "turn")

    def __init__(self) -> None:
        self.turn = threading.Lock()


# A gate lives while a thread holds or awaits it, so locking many distinct files retains nothing.
_gates: WeakValueDictionary[str, _ProcessGate] = WeakValueDictionary()
_gates_guard = threading.Lock()


def _process_gate(lock_path: Path) -> _ProcessGate:
    """Return the gate this process's threads share for ``lock_path``."""
    key = os.path.normcase(os.path.abspath(lock_path))
    with _gates_guard:
        gate = _gates.get(key)
        if gate is None:
            gate = _gates[key] = _ProcessGate()
        return gate


def _forget_gates_after_fork() -> None:
    # A forked child holds none of its parent's turns, and a gate another thread held at the fork
    # would never be released in it.
    global _gates_guard
    _gates.clear()
    _gates_guard = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forget_gates_after_fork)


def sidecar_lock_path(target: Path) -> Path:
    """Return the canonical lock-file path adjacent to ``target``."""
    return target.with_name(target.name + ".lock")


if sys.platform == "win32":  # pragma: no cover - branch covered on Windows only
    import msvcrt

    def try_lock(fd: int) -> bool:
        """Try to acquire an exclusive lock on ``fd``; return ``True`` on success."""
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def release_lock(fd: int, *, log_events: bool = True) -> None:
        """Release the exclusive lock previously acquired via :func:`try_lock`."""
        # Best-effort: the OS already releases the lock when the
        # descriptor is closed. Avoid raising during teardown.
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            if log_events:
                log.debug("exclusive_file_lock: Windows lock release failed for fd %s", fd, exc_info=True)

else:  # POSIX
    import fcntl

    def try_lock(fd: int) -> bool:
        """Try a non-blocking exclusive lock on the descriptor and report whether it was taken."""
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def release_lock(fd: int, *, log_events: bool = True) -> None:
        """Release the lock on the descriptor, logging a failed release when requested."""
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            if log_events:
                log.debug("exclusive_file_lock: POSIX lock release failed for fd %s", fd, exc_info=True)


def _refuse_invalid_budget(
    timeout: float | _DefaultLockTimeout,
    retry_backoff: float | _DefaultLockTimeout,
) -> None:
    """Enforce both bounds on the values a caller supplied, before anything is opened or tried."""
    if not isinstance(timeout, _DefaultLockTimeout) and timeout < 0:
        raise LockAcquisitionError(f"timeout must be non-negative; got {timeout}")
    if not isinstance(retry_backoff, _DefaultLockTimeout) and retry_backoff <= 0:
        raise LockAcquisitionError(f"retry_backoff must be strictly positive; got {retry_backoff}")


def _resolved_lock_budget(
    timeout: float | _DefaultLockTimeout,
    retry_backoff: float | _DefaultLockTimeout,
) -> tuple[float, float]:
    """Resolve sentinel defaults from settings and enforce both bounds."""
    # Resolve sentinel defaults via load_settings() so override_settings()
    # blocks (test scope) propagate. A literal float passed by the caller
    # bypasses settings entirely.
    if isinstance(timeout, _DefaultLockTimeout):
        timeout = _default_lock_timeout()
    if isinstance(retry_backoff, _DefaultLockTimeout):
        retry_backoff = _default_retry_backoff()
    if timeout < 0:
        raise LockAcquisitionError(f"timeout must be non-negative; got {timeout}")
    # The Settings field that supplies the default is bound `gt=0`, but a
    # caller-supplied value bypassed settings entirely and reached the sleep,
    # which raises a bare ValueError on a negative interval — surfacing as an
    # unhandled crash instead of this primitive's documented refusal. The bound
    # is enforced here so both routes carry one contract. Zero is refused too:
    # a zero interval is a busy-spin the typed field does not permit.
    if retry_backoff <= 0:
        raise LockAcquisitionError(f"retry_backoff must be strictly positive; got {retry_backoff}")
    return timeout, retry_backoff


def open_lock_fd(target: Path) -> tuple[int, Path]:
    """Open the sidecar lock descriptor for ``target``."""
    lock_path = sidecar_lock_path(target)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    # Add the close-on-exec / no-inherit flag so the lock-file descriptor
    # cannot leak into a subprocess spawned while the lock is held.
    # POSIX: O_CLOEXEC; Windows: O_NOINHERIT. A leaked descriptor would
    # extend the lock's lifetime to the child process and could deadlock
    # an unrelated writer if the child outlives the parent.
    open_flags = os.O_RDWR | os.O_CREAT
    open_flags |= getattr(os, "O_CLOEXEC", 0)
    open_flags |= getattr(os, "O_NOINHERIT", 0)
    return os.open(lock_path, open_flags, 0o600), lock_path


def lock_acquired_before_deadline(
    fd: int, lock_path: Path, *, deadline: float, timeout: float, log_events: bool = True
) -> bool:
    """Attempt one non-blocking acquire; refuse once the deadline has passed.

    Returns ``True`` when the lock is held and ``False`` when the caller
    should back off and retry. The waiting itself belongs to the caller,
    which is what lets the synchronous and awaitable acquisitions share
    one deadline and one refusal without sharing a sleep.
    """
    if try_lock(fd):
        return True
    _refuse_past_deadline(lock_path, deadline=deadline, timeout=timeout, log_events=log_events)
    return False


def _refuse_past_deadline(lock_path: Path, *, deadline: float, timeout: float, log_events: bool) -> None:
    """Refuse an acquisition whose attempt failed at or after its deadline."""
    if time.monotonic() >= deadline:
        _refuse_timed_out(lock_path, timeout=timeout, log_events=log_events)


def _refuse_timed_out(lock_path: Path, *, timeout: float, log_events: bool) -> NoReturn:
    """Refuse an acquisition that did not get the lock within its budget."""
    if log_events:
        log.warning(
            "exclusive_file_lock: timed out waiting for %s after %.2fs",
            lock_path.name,
            timeout,
        )
    raise LockAcquisitionError(
        f"failed to acquire exclusive lock on {lock_path} within {timeout:.2f}s",
    )


@contextmanager
def exclusive_file_lock(
    target: Path,
    *,
    timeout: float | _DefaultLockTimeout = DEFAULT_LOCK_TIMEOUT,
    retry_backoff: float | _DefaultLockTimeout = _DEFAULT_RETRY_BACKOFF,
    log_events: bool = True,
) -> Generator[Path]:
    """Acquire an OS-level exclusive lock on a sidecar lock file.

    The sidecar lock file is created alongside ``target`` with the suffix
    ``.lock``. The caller is expected to use the lock to coordinate
    concurrent access to ``target``. The lock is released when the
    context manager exits, whether normally or via exception. The lock
    file itself is left on disk so a racing acquirer never sees a
    transient missing-file state.

    On Windows ``msvcrt.locking`` enforces a mandatory lock against a
    single byte of the lock file. On POSIX ``fcntl.flock`` is advisory —
    readers that do not also acquire the lock can still observe the
    protected resource mid-write. Callers MUST treat the lock as advisory
    across the whole file regardless of the underlying primitive.

    The sidecar carries no ownership metadata and is not deleted on
    release. This is a generic local coordination primitive for atomic
    file updates; higher-level bucket lockfiles, auth acquisition locks,
    and secure-object sessions provide their own holder records, TTLs,
    custody checks, and recovery rules.

    Args:
        target: Path to the resource being protected. The lock sidecar
            is created at ``<target>.lock``. The parent directory must
            exist before the call.
        timeout: Maximum time in seconds to wait for the lock. Defaults
            to ``DEFAULT_LOCK_TIMEOUT``. ``0`` requests a single non-
            blocking attempt.
        retry_backoff: Sleep interval between non-blocking attempts.
            Must be strictly positive, matching the ``gt=0`` bound on the
            :class:`~core.config.Settings` field that supplies its default.
            Tests may shorten this; defaults to ``0.05``.
        log_events: Emit lock diagnostics: an acquisition that waited, with its
            wait, and its release; a release after a hold of at least
            :data:`SLOW_LOCK_HOLD_SECONDS`; a timeout; a failed release. An
            uncontended, short hold records nothing. Logging sinks disable this
            to avoid recursively writing to the resource whose lock they are
            acquiring.

    Yields:
        The :class:`Path` of the acquired lock sidecar.

    Raises:
        LockAcquisitionError: If the lock cannot be acquired within
            ``timeout`` seconds, if ``timeout`` is negative, or if
            ``retry_backoff`` is not strictly positive. The
            error category is ``LOCKED`` and ``retryable`` is ``True``.
            The retryable flag means "another acquirer may release
            shortly and the operation could succeed on retry"; consumers
            that retry MUST bound the retry budget themselves.
    """
    _refuse_invalid_budget(timeout, retry_backoff)
    fd, lock_path = open_lock_fd(target)
    try:
        with held_descriptor_lock(fd, lock_path, timeout=timeout, retry_backoff=retry_backoff, log_events=log_events):
            yield lock_path
    finally:
        os.close(fd)


def _os_lock_attempts(
    fd: int,
    lock_path: Path,
    timeout: float | _DefaultLockTimeout,
    retry_backoff: float | _DefaultLockTimeout,
    *,
    log_events: bool,
    requested: float,
    first: int,
) -> int:
    """Take the OS lock on ``fd`` within the budget counted from ``requested``; return the attempts it took."""
    attempts = first
    # A free lock is taken at once and needs no wait budget. Resolving the default budget loads
    # settings, which reads the active profile from disk, and hot paths take this lock many times
    # per operation: only an acquisition that has to wait resolves it.
    if not lock_acquired_before_deadline(fd, lock_path, deadline=math.inf, timeout=math.inf, log_events=log_events):
        timeout, retry_backoff = _resolved_lock_budget(timeout, retry_backoff)
        deadline = requested + timeout
        _refuse_past_deadline(lock_path, deadline=deadline, timeout=timeout, log_events=log_events)
        time.sleep(retry_backoff)
        attempts += 1
        while not lock_acquired_before_deadline(
            fd, lock_path, deadline=deadline, timeout=timeout, log_events=log_events
        ):
            time.sleep(retry_backoff)
            attempts += 1
    return attempts


@contextmanager
def held_descriptor_lock(
    fd: int,
    lock_path: Path,
    *,
    timeout: float | _DefaultLockTimeout = DEFAULT_LOCK_TIMEOUT,
    retry_backoff: float | _DefaultLockTimeout = _DEFAULT_RETRY_BACKOFF,
    log_events: bool = True,
) -> Generator[None]:
    """Hold the exclusive lock of :func:`exclusive_file_lock` on an already open sidecar descriptor.

    ``fd`` must be a read-write descriptor of ``lock_path``, positioned at
    offset zero, which the caller opened and keeps owning; the lock is
    released on exit and the descriptor stays open. A caller that retains
    the descriptor across holds is responsible for noticing that the sidecar
    it names was replaced, since two descriptors of different files exclude
    nobody. Timeout, backoff, refusal and the diagnostics ``log_events``
    enables are those of :func:`exclusive_file_lock`.
    """
    _refuse_invalid_budget(timeout, retry_backoff)
    requested = time.monotonic()
    # The OS lock is only ever tried without blocking, so a thread that finds it held sleeps a
    # whole retry interval however briefly it is held. Threads of this process take turns here
    # first: one that finds another at this lock waits exactly as long as that one holds it.
    gate = _process_gate(lock_path)
    queued = not gate.turn.acquire(blocking=False)
    if queued:
        timeout, retry_backoff = _resolved_lock_budget(timeout, retry_backoff)
        remaining = min(max(0.0, requested + timeout - time.monotonic()), threading.TIMEOUT_MAX)
        if not gate.turn.acquire(timeout=remaining):
            _refuse_timed_out(lock_path, timeout=timeout, log_events=log_events)
    try:
        # Finding the lock held by another thread of this process was this acquisition's first attempt.
        attempts = _os_lock_attempts(
            fd, lock_path, timeout, retry_backoff, log_events=log_events, requested=requested, first=2 if queued else 1
        )
    except BaseException:
        gate.turn.release()
        raise
    # An uncontended acquire and a short hold say nothing an operator can act
    # on, and hot paths take this lock many times per operation: only waits,
    # long holds, timeouts and release failures are recorded.
    contended = attempts > 1
    acquired = time.monotonic()
    try:
        yield
    finally:
        try:
            release_lock(fd, log_events=log_events)
        finally:
            # The turn ends with the ownership: a diagnostic below may block or fail, and must not
            # hold up the next owner.
            gate.turn.release()
        if log_events:
            held = time.monotonic() - acquired
            # Diagnostic sinks may acquire their own file lock. Publish both
            # events after release, using the captured ownership durations.
            if contended:
                log.debug(
                    "exclusive_file_lock: acquired %s after waiting %.3fs over %d attempts",
                    lock_path.name,
                    acquired - requested,
                    attempts,
                )
            if contended or held >= SLOW_LOCK_HOLD_SECONDS:
                log.debug("exclusive_file_lock: released %s after holding it %.3fs", lock_path.name, held)
