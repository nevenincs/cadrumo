"""The one place a registered operation leaves a secret for the person's desktop window.

A key added or displayed must reach the signed-in person and nothing else: no
result, journal entry, log or argument carries it. The executor leaves the
secret here, in the worker's memory, bound to its operation and to the desktop
session that admitted it. The first result projection that session asks for
takes it, and the runtime writes it on one protected secret frame after the
result. It is taken once; a later projection of the same result carries none,
and a worker that closes wipes whatever was never taken.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final
from uuid import UUID

from .models import OperationId, OperationIdentity

MAXIMUM_SECRET_REPLY_BYTES: Final = 64 * 1024
"""The bound of one secret reply; it travels as a single protected secret frame."""

type OperationSecretReplySink = Callable[[bytearray], None]
"""Leave one operation's secret reply; the sink copies it and wipes the buffer it was handed."""

type OperationSecretReplyOpener = Callable[[OperationIdentity], OperationSecretReplySink]
"""The worker host's door: binds the sink to the desktop person's session that admitted the operation, or refuses."""


@dataclass(slots=True)
class _HeldReply:
    session_id: UUID
    payload: bytearray = field(repr=False)


class OperationSecretReplies:
    """One worker's held secret replies, each taken at most once by the session it is bound to."""

    def __init__(self) -> None:
        """Hold nothing yet."""
        self._lock = threading.Lock()
        self._held: dict[OperationId, _HeldReply] = {}
        self._closed = False

    def deposit(self, operation_id: OperationId, session_id: UUID, payload: bytearray) -> None:
        """Hold ``payload`` for ``session_id``; ``payload`` is wiped whatever happens."""
        try:
            if not 0 < len(payload) <= MAXIMUM_SECRET_REPLY_BYTES:
                raise ValueError("a secret reply is one bounded secret frame")
            held = _HeldReply(session_id=session_id, payload=bytearray(payload))
            with self._lock:
                if self._closed or operation_id in self._held:
                    held.payload[:] = bytes(len(held.payload))
                    raise ValueError("an operation leaves one secret reply while its worker is open")
                self._held[operation_id] = held
        finally:
            payload[:] = bytes(len(payload))

    def take(self, operation_id: OperationId, session_id: UUID) -> bytearray | None:
        """Hand over the reply held for this operation and session, once; ``None`` when there is none for them."""
        with self._lock:
            held = self._held.get(operation_id)
            if held is None or held.session_id != session_id:
                return None
            del self._held[operation_id]
            return held.payload

    def close(self) -> None:
        """Wipe every reply never taken and hold no more."""
        with self._lock:
            self._closed = True
            held, self._held = self._held, {}
        for reply in held.values():
            reply.payload[:] = bytes(len(reply.payload))


__all__ = [
    "MAXIMUM_SECRET_REPLY_BYTES",
    "OperationSecretReplies",
    "OperationSecretReplyOpener",
    "OperationSecretReplySink",
]
