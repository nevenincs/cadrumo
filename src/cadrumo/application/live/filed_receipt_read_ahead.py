"""Read fetched receipts while the AEAT is still being read.

Turning a receipt PDF into its text is the slowest local step of a filed
capture, and it writes nothing. Done in the store pass it holds the event loop
for every receipt in turn after the last remote read; done on a worker thread
as each receipt arrives, it runs while the capture waits on the AEAT.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from time import monotonic
from typing import TYPE_CHECKING

from ...core.hashing import sha256_hex
from ...core.logging import get_logger
from .filed_data_ports import ReceiptBytesInHand

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.justificante.schema import Justificante
    from .filed_observation_ports import FiledObservationParserPort

log = get_logger(__name__)

# How long a wait for receipts runs before it asks again whether the capture was told to stop.
_STOP_CHECK_SECONDS = 0.1


class FiledReceiptsReadAhead:
    """The receipt parser of one capture pass, answering from what it read while the AEAT was read.

    A receipt is known by the digest of its bytes, so the store pass is
    answered only for the very bytes it loaded back from custody; any other
    receipt is parsed when asked, as without this. What was read is held for
    the pass alone.

    Receipts are read one at a time: the PDF reader keeps process-wide tables
    that two concurrent reads would share.
    """

    def __init__(self, parser: FiledObservationParserPort, *, operation: PinnedAuthorityOperation) -> None:
        """Bind the pass to the parser it stands in for and the authority it reads under."""
        self._parser = parser
        self._operation = operation
        self._waiting: deque[tuple[str, bytes]] = deque()
        self._known: set[str] = set()
        self._read: dict[str, Justificante | Exception] = {}
        self._reader: asyncio.Task[None] | None = None
        self._spent = 0.0

    def begin(self, deferred: object) -> None:
        """Start reading the receipts ``deferred`` holds, when it can show them before they are stored."""
        if not isinstance(deferred, ReceiptBytesInHand):
            return
        for body in deferred.receipt_bodies():
            digest = sha256_hex(body)
            if digest in self._known:
                continue
            self._known.add(digest)
            self._waiting.append((digest, body))
        if self._waiting and (self._reader is None or self._reader.done()):
            self._reader = asyncio.get_running_loop().create_task(self._read_waiting())

    async def _read_waiting(self) -> None:
        while self._waiting:
            digest, body = self._waiting.popleft()
            began = monotonic()
            try:
                self._read[digest] = await asyncio.to_thread(
                    self._parser.parse_justificante, body, operation=self._operation
                )
            except Exception as exc:
                # The store pass decides what an unreadable receipt means, so it is told then.
                self._read[digest] = exc
            self._spent += monotonic() - began

    async def settle(self, *, cancelled: Callable[[], bool] | None = None) -> None:
        """Wait for every receipt begun, so the store pass finds each one read.

        The wait ends early once ``cancelled`` says the capture was asked to
        stop; the caller then stores nothing, so what is unread is not missed.
        """
        began = monotonic()
        reader = self._reader
        while reader is not None and not reader.done():
            if cancelled is not None and cancelled():
                return
            await asyncio.wait({reader}, timeout=_STOP_CHECK_SECONDS)
        if reader is not None:
            # A reading that failed outright is raised here, not left on the task.
            await reader
        if self._known:
            log.info(
                "filed receipts read ahead count=%d read_seconds=%.2f waited_seconds=%.2f",
                len(self._read),
                self._spent,
                monotonic() - began,
            )

    async def abandon(self) -> None:
        """Drop what is waiting and what was read; a receipt being read is left to finish unheard."""
        self._waiting.clear()
        reader, self._reader = self._reader, None
        if reader is not None and not reader.done():
            reader.cancel()
            with suppress(asyncio.CancelledError):
                await reader
        self._read.clear()

    def parse_justificante(self, body: bytes, *, operation: PinnedAuthorityOperation) -> Justificante:
        """Return the receipt read from these bytes, reading them now when they were not read ahead."""
        outcome = self._read.get(sha256_hex(body)) if operation is self._operation else None
        if outcome is None:
            return self._parser.parse_justificante(body, operation=operation)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def csv_from_source_url(self, source_url: str) -> str:
        """Recover the independent CSV witness from a source URL."""
        return self._parser.csv_from_source_url(source_url)


__all__ = ["FiledReceiptsReadAhead"]
