"""ProfileWorkerNativeLifetime for runtime-owned profile worker custody."""

from __future__ import annotations

import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from logging import WARNING
from queue import Queue
from threading import RLock, Thread
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from cadrumo.application.user_profile.proof_cancellation import ProfileProofCancellation
from cadrumo.core.diagnostic_log import diagnostic_event
from cadrumo.core.logging import get_logger
from cadrumo_client.contracts.contracts import ChannelWake, RefusalCode, RefusalError
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity
from cadrumo_client.transport.native_wake import NativeWake
from cadrumo_client.transport.windows_owned_process import WindowsOwnedProcess
from cadrumo_client.transport.windows_process import WindowsProcessScope

from .linux_worker_process import LinuxOwnedProcess, LinuxProcessScope
from .macos_worker_process import MacosOwnedProcess, MacosProcessScope
from .worker_authorization import WorkerAuthorizationServer
from .worker_native_identity import verify_worker_native_pid
from .worker_resource_cleanup import WorkerResourceCleanup, release_worker_resources
from .worker_transport import WorkerChannel

if TYPE_CHECKING:
    from .worker_proof_control import ProofCommand

_WORKER_NATIVE_HEALTH_WAIT_SECONDS = 2.0
_NATIVE_GUARD_SLOW_SECONDS = 0.5
LOST_WORKER_EXIT_SETTLE_SECONDS = 0.5
"""How long a lost worker is given to finish ending on its own before containment replaces its exit status."""
_NativeCallName = Literal[
    "process_health",
    "peer_verification",
    "process_membership",
    "exchange_membership",
    "health_check",
    "containment",
]
WorkerChannelRole = Literal["control", "operation", "read"]
"""A request-and-reply worker channel: custody control, operation execution, or reads."""
WORKER_CHANNEL_ROLES: tuple[WorkerChannelRole, ...] = ("control", "operation", "read")
log = get_logger(__name__)


class ProfileWorkerNativeLifetime:
    """Own the worker capability while retaining native custody and deadlines."""

    identity: ProfileWorkerIdentity
    _lock: RLock
    _operation_lock: RLock
    _read_lock: RLock
    _human_lock: RLock
    _native_guard: RLock
    _native_activity_lock: RLock
    _native_activity: tuple[str, float] | None
    _scope: WindowsProcessScope | LinuxProcessScope | MacosProcessScope
    _process: WindowsOwnedProcess | LinuxOwnedProcess | MacosOwnedProcess
    _authorization: WorkerAuthorizationServer | None
    _stopping: NativeWake
    _owner_stopping: ChannelWake | None
    _stop_requested: bool = False
    _channel: WorkerChannel | None
    _operation_channel: WorkerChannel | None
    _read_channel: WorkerChannel | None = None
    _proof_channel: WorkerChannel | None = None
    _proof_dispatch_thread: Thread | None = None
    _proof_commands: Queue[ProofCommand | None] | None = None
    _human_cancellation: ProfileProofCancellation | None = None
    _human_candidate: UUID | None
    _human_deadline: float | None
    _human_transaction_deadline: float | None
    _listener_cleanup: tuple[WorkerResourceCleanup, ...]
    _pending_channel_cleanup: list[WorkerResourceCleanup]

    def _require_process_alive(self) -> None:
        with self._native_guard, self._native_call("process_health"):
            if self._stopping.is_set():
                raise RefusalError(RefusalCode.CONNECTION_CLOSED, check="profile_worker_stopping")
            try:
                self._process.wait(timeout=0)
            except RefusalError as error:
                if error.reason is RefusalCode.TIMEOUT:
                    return
                raise
        raise RefusalError(RefusalCode.CONNECTION_CLOSED, check="profile_worker_exited")

    def _verify_native_peer(self, channel: WorkerChannel) -> int:
        with self._native_guard, self._native_call("peer_verification"):
            if self._stopping.is_set():
                raise RefusalError(RefusalCode.CONNECTION_CLOSED)
            return verify_worker_native_pid(channel, self._scope, self.identity.binding.os_owner_id)

    def verify_view_channel(self, channel: WorkerChannel) -> None:
        """Admit a view channel only from this worker's own retained native process.

        The channel's kernel peer must equal the control channel's and pass
        the same native process and containment check.
        """
        # Read without the control channel's transport lock, which a long control call may hold.
        control = self._channel
        if control is None or channel.peer != control.peer:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="view_channel_peer")
        self._verify_native_peer(channel)

    def _owns_native_process(self, process_id: int) -> bool:
        with self._native_guard, self._native_call("process_membership"):
            return not self._stopping.is_set() and process_id in self._scope.active_process_ids()

    def _report_ended_worker(self, *, within: float = 0.0) -> None:
        """Account for a worker that ended on its own; the launching process class records its exit."""

    def _settle_lost_worker(self) -> None:
        """Record how a lost worker ended before containment terminates its job and replaces that status.

        A worker found lost before any requested stop is given a short fixed
        bound to finish ending on its own. A requested stop is neither extended
        nor reported: the exit it observes is the stop's own.
        """
        if self._stop_requested or (self._owner_stopping is not None and self._owner_stopping.is_set()):
            return
        self._report_ended_worker(within=LOST_WORKER_EXIT_SETTLE_SECONDS)

    def _contain_lost_worker(self) -> None:
        """Contain a worker whose permit or channel was lost, after recording how it ended."""
        self._settle_lost_worker()
        self._contain_native_process()

    def _contain_native_process(self, *, timeout: float = 2.0) -> None:
        self._stopping.set()
        wait_started = time.monotonic()
        acquired = self._native_guard.acquire(blocking=False)
        if not acquired:
            deadline = time.monotonic() + timeout
            acquired = self._native_guard.acquire(timeout=max(0.0, timeout))
            timeout = max(0.0, deadline - time.monotonic())
        if not acquired:
            self._log_native_guard_wait_failure("containment", wait_started)
            raise RefusalError(RefusalCode.TIMEOUT)
        try:
            with self._native_call("containment"):
                self._scope.terminate(timeout=timeout)
        finally:
            self._native_guard.release()

    @property
    def stopping(self) -> bool:
        """Whether containment or a dispatched control failure fenced this worker."""
        return self._stopping.is_set()

    def require_alive(self) -> None:
        """Bound native contention, then observe the retained worker's current health.

        Native membership checks do not await host callbacks or worker wire
        replies. Waiting briefly for their guard avoids refusing a healthy
        concurrent call; expiry never closes the other guard owner.
        """
        if self._stopping.is_set():
            raise RefusalError(RefusalCode.CONNECTION_CLOSED)
        wait_started = time.monotonic()
        if not self._native_guard.acquire(timeout=_WORKER_NATIVE_HEALTH_WAIT_SECONDS):
            self._log_native_guard_wait_failure("health_check", wait_started)
            raise RefusalError(RefusalCode.TIMEOUT)
        try:
            with self._native_call("health_check"):
                if self._stopping.is_set() or self._channel is None:
                    raise RefusalError(RefusalCode.CONNECTION_CLOSED)
                if self._authorization is not None:
                    self._authorization.require_healthy()
                self._require_process_alive()
        finally:
            self._native_guard.release()

    @contextmanager
    def _native_call(self, call_name: _NativeCallName) -> Generator[None]:
        """Attribute a held native guard to a closed call name without logging process data."""
        started = time.monotonic()
        activity = (call_name, started)
        with self._native_activity_lock:
            previous = self._native_activity
            self._native_activity = activity
        try:
            yield
        finally:
            primary = sys.exception()
            elapsed = max(0.0, time.monotonic() - started)
            with self._native_activity_lock:
                if self._native_activity is activity:
                    self._native_activity = previous
            if elapsed >= _NATIVE_GUARD_SLOW_SECONDS:
                _safe_diagnostic_event(
                    "profile_worker_native_guard_call_slow",
                    fields={
                        "call_name": call_name,
                        "elapsed_seconds": round(elapsed, 3),
                        "outcome": "raised" if primary is not None else "completed",
                    },
                    primary_error=primary,
                )

    def _log_native_guard_wait_failure(self, call_name: _NativeCallName, started: float) -> None:
        """Name the call holding the guard when a bounded wait expires."""
        elapsed = max(0.0, time.monotonic() - started)
        with self._native_activity_lock:
            activity = self._native_activity
        fields: dict[str, str | float] = {
            "call_name": call_name,
            "held_call_name": "unknown" if activity is None else activity[0],
            "elapsed_seconds": round(elapsed, 3),
            "held_elapsed_seconds": 0.0 if activity is None else round(max(0.0, time.monotonic() - activity[1]), 3),
        }
        _safe_diagnostic_event("profile_worker_native_guard_wait_failed", fields=fields, level=WARNING)

    def close(self, *, deadline: float | None = None) -> None:
        """Fence calls and terminate the complete owned process scope."""
        if not self._stop_requested:
            # A worker already ended before this stop ended on its own, however the loss was observed.
            self._report_ended_worker()
        self._stop_requested = True
        self._close_resources(deadline=deadline, retire_listeners=True)

    def _close_resources(self, *, deadline: float | None, retire_listeners: bool) -> None:
        self._stopping.set()
        failures: list[BaseException] = []
        if self._authorization is not None:
            try:
                self._authorization.close()
            except BaseException as error:
                failures.append(error)
        # Contain first: an operation may be waiting for the caller's profile
        # guard. Do not wait for its transport lock while it is still alive.
        try:
            self._contain_native_process(timeout=2.0 if deadline is None else max(0.0, deadline - time.monotonic()))
        except BaseException as error:
            failures.append(error)
        self._close_proof_channel(failures)
        for role in WORKER_CHANNEL_ROLES:
            self._close_worker_channel(role, deadline, failures)
        if retire_listeners:
            try:
                release_worker_resources(*self._listener_cleanup, *self._pending_channel_cleanup)
            except BaseException as error:
                failures.append(error)
        if len(failures) == 1:
            raise failures[0]
        if failures:
            raise BaseExceptionGroup("Profile worker release failed", failures)

    def settle(self, *, deadline: float | None = None) -> None:
        """Join authorization callbacks after releasing the profile admission guard."""
        self._settle_proof_dispatcher(deadline=deadline)
        if self._authorization is not None:
            if deadline is None:
                self._authorization.settle()
            else:
                self._authorization.settle(timeout=max(0.0, deadline - time.monotonic()))

    def _close_proof_channel(self, failures: list[BaseException]) -> None:
        """The already contained worker cannot retain a sideband callback."""
        if self._proof_commands is not None:
            self._proof_commands.put_nowait(None)
        channel = self._proof_channel
        if channel is not None:
            try:
                channel.close()
            except BaseException as error:
                failures.append(error)
            else:
                self._proof_channel = None

    def _settle_proof_dispatcher(self, *, deadline: float | None) -> None:
        thread = self._proof_dispatch_thread
        if thread is not None:
            thread.join(timeout=None if deadline is None else max(0.0, deadline - time.monotonic()))
            if thread.is_alive():
                raise RefusalError(RefusalCode.TIMEOUT)

    def _role_lock(self, role: WorkerChannelRole) -> RLock:
        """The transport lock that serializes exchanges on one role's channel."""
        return self._lock if role == "control" else self._operation_lock if role == "operation" else self._read_lock

    def _role_channel(self, role: WorkerChannelRole) -> WorkerChannel | None:
        """The retained channel of one role, or ``None`` once it is released."""
        if role == "control":
            return self._channel
        return self._operation_channel if role == "operation" else self._read_channel

    def _forget_channel(self, role: WorkerChannelRole) -> None:
        """Drop one role's channel after its native release."""
        if role == "control":
            self._channel = None
        elif role == "operation":
            self._operation_channel = None
        else:
            self._read_channel = None

    def _close_worker_channel(
        self,
        role: WorkerChannelRole,
        deadline: float | None,
        failures: list[BaseException],
    ) -> None:
        """Release one channel under its original lock and retain it when native close fails."""
        lock = self._role_lock(role)
        acquired = lock.acquire(timeout=2.0 if deadline is None else max(0.0, deadline - time.monotonic()))
        if acquired:
            try:
                channel = self._role_channel(role)
                if channel is not None:
                    try:
                        channel.close()
                    except BaseException as error:
                        failures.append(error)
                    else:
                        self._forget_channel(role)
            finally:
                lock.release()
        else:
            failures.append(RefusalError(RefusalCode.TIMEOUT))


def _safe_diagnostic_event(
    event: str,
    *,
    fields: dict[str, str | float],
    level: int | None = None,
    primary_error: BaseException | None = None,
) -> None:
    """Keep timing telemetry from changing containment or refusal behavior."""
    try:
        diagnostic_event(log, event, fields=fields, level=level, primary_error=primary_error)
    except BaseException:
        return
