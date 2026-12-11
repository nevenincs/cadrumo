"""The worker's ordered view of the sessions its runtime has ended.

The runtime states its retirement sequence on one dedicated connection, a few
times within every interval the worker tolerates as silence. A worker that has
not heard a statement within that interval holds the watch stalled, and knows
nothing about which sessions still stand.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import suppress
from threading import Lock, Thread
from uuid import uuid4

from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.transport.frame_io import read_document, write_document
from cadrumo_runtime.contracts.worker_authorization import (
    WORKER_RETIREMENT_BEAT_SECONDS,
    WORKER_RETIREMENT_STALL_SECONDS,
    WorkerRetirementBeat,
    WorkerRetirementWatch,
)

from .worker_authorization_connections import WorkerAuthorizationConnections
from .worker_transport import WorkerChannel

_OPEN_SECONDS = 5.0
"""How long opening the watch connection and asking for the watch may take."""

_REOPEN_SECONDS = WORKER_RETIREMENT_BEAT_SECONDS


class WorkerRetirementWatcher:
    """Follow the runtime's retirement sequence, and refuse to state it once the runtime has gone silent."""

    def __init__(
        self,
        *,
        connections: WorkerAuthorizationConnections,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """Bind the watch to its worker's connections; nothing is opened until the sequence is first read."""
        self._connections, self._monotonic = connections, monotonic
        self._lock = Lock()
        self._thread: Thread | None = None
        self._channel: WorkerChannel | None = None
        self._sequence = 0
        self._heard_at: float | None = None
        self._closed = False

    def close(self) -> None:
        """End the watch and close its connection, which ends the reading thread."""
        with self._lock:
            self._closed = True
            channel, self._channel = self._channel, None
        if channel is not None:
            channel.close()

    def follow(self) -> None:
        """Open the watch if it is not open yet; its first statement arrives a moment later."""
        with self._lock:
            self._start_locked()

    def current(self) -> int | None:
        """Return the sequence last stated, or ``None`` when no statement is recent enough; never blocks."""
        with self._lock:
            return self._current_locked()

    def _current_locked(self) -> int | None:
        heard_at = self._heard_at
        if heard_at is None or self._monotonic() - heard_at >= WORKER_RETIREMENT_STALL_SECONDS:
            return None
        return self._sequence

    def _start_locked(self) -> None:
        if self._thread is None and not self._closed:
            self._thread = Thread(target=self._follow, name="worker-retirement-watch", daemon=True)
            self._thread.start()

    def _ended(self) -> bool:
        """Whether the watch was closed; read afresh, since another thread closes it."""
        with self._lock:
            return self._closed

    def _follow(self) -> None:
        while not self._ended():
            with suppress(RefusalError):
                self._follow_one_connection()
            with self._lock:
                # Silence from here on: nothing is known until a new connection states the sequence.
                self._heard_at = None
                channel, self._channel = self._channel, None
            if channel is not None:
                channel.close()
            time.sleep(_REOPEN_SECONDS)

    def _follow_one_connection(self) -> None:
        channel = self._connections.open_unpooled(self._monotonic() + _OPEN_SECONDS)
        with self._lock:
            # Held even when the watch closed meanwhile: the follower closes whatever it finds here.
            self._channel = channel
        if self._ended():
            return
        watch = WorkerRetirementWatch(request_id=uuid4())
        write_document(channel, watch, deadline=self._monotonic() + _OPEN_SECONDS)
        while True:
            beat = read_document(
                channel, WorkerRetirementBeat, deadline=self._monotonic() + WORKER_RETIREMENT_STALL_SECONDS * 2
            )
            if (
                beat.request_id != watch.request_id
                or beat.runtime_boot_id != self._connections.identity.runtime_boot_id
            ):
                raise RefusalError(RefusalCode.INVALID_FRAME)
            if self._ended():
                return
            with self._lock:
                if beat.retirement_sequence < self._sequence:
                    # A sequence never falls; one that does is not this runtime's.
                    raise RefusalError(RefusalCode.INVALID_FRAME)
                self._sequence = beat.retirement_sequence
                self._heard_at = self._monotonic()
