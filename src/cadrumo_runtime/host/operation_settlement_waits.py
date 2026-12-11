"""Let a connection's run wait for the worker's report that its own operation settled."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from threading import Event, Lock
from uuid import UUID

from cadrumo.application.operations.models import OperationId


class OperationSettlementWaits:
    """Wake the runs waiting on an operation when its worker reports it settled.

    A report carries no authority: it only ends a wait early, after which the
    run observes the operation under its own freshly checked authority.
    """

    def __init__(self) -> None:
        """Hold no waits."""
        self._lock = Lock()
        self._waits: dict[tuple[UUID, OperationId], list[Event]] = {}

    @contextmanager
    def watching(self, profile_id: UUID, operation_id: OperationId) -> Generator[Event]:
        """Yield an event set once ``operation_id`` of ``profile_id`` is reported settled.

        Enter it before the operation starts, so a settlement reported at once is not missed.
        """
        key = (profile_id, operation_id)
        event = Event()
        with self._lock:
            self._waits.setdefault(key, []).append(event)
        try:
            yield event
        finally:
            with self._lock:
                events = self._waits.get(key, [])
                if event in events:
                    events.remove(event)
                if not events:
                    self._waits.pop(key, None)

    def settled(self, profile_id: UUID, operation_ids: tuple[OperationId, ...]) -> None:
        """Wake every run waiting on one of ``operation_ids``."""
        with self._lock:
            events = [
                event for operation_id in operation_ids for event in self._waits.get((profile_id, operation_id), ())
            ]
        for event in events:
            event.set()
