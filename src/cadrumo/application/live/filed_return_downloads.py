"""Download filed returns' documents while the register form goes on to the next return.

The form gives a return's document addresses one return at a time; fetching
the documents needs the signed-in browser but not the form. Handed here, a
bounded number of returns are downloaded at once while the form takes the
next addresses. Nothing is stored: each download ends in bytes held in memory.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from time import monotonic

from .filed_data_ports import DeferredFiledObservation, FiledReturnDownloads
from .filed_register_ledger import stop_requested

# How long a wait for downloads runs before it asks again whether the capture was told to stop.
_STOP_CHECK_SECONDS = 0.1


class FiledDownloadNotStartedError(Exception):
    """A download was not started because the capture had been told to stop."""


class FiledReturnDownloadPool:
    """The downloads of one capture pass, at most ``concurrent`` returns at once."""

    def __init__(
        self,
        *,
        concurrent: int,
        cancelled: Callable[[], bool] | None,
        downloaded: Callable[[DeferredFiledObservation], None],
    ) -> None:
        """Bound the pool and name what is told of each return as its download ends."""
        self._slots = asyncio.Semaphore(concurrent)
        self._cancelled = cancelled
        self._downloaded = downloaded
        self._handed: list[asyncio.Task[DeferredFiledObservation]] = []
        self.download_seconds = 0.0

    def hand(self, downloads: FiledReturnDownloads) -> asyncio.Task[DeferredFiledObservation]:
        """Queue one return's downloads; the task ends in what was downloaded or in why it could not be."""
        task = asyncio.create_task(self._download(downloads))
        self._handed.append(task)
        return task

    async def _download(self, downloads: FiledReturnDownloads) -> DeferredFiledObservation:
        async with self._slots:
            if stop_requested(self._cancelled):
                raise FiledDownloadNotStartedError
            began = monotonic()
            try:
                deferred = await downloads.download()
            finally:
                self.download_seconds += monotonic() - began
        self._downloaded(deferred)
        return deferred

    async def settle(self) -> bool:
        """Wait until every handed download has ended; ``False`` when the capture was told to stop first."""
        waiting = {task for task in self._handed if not task.done()}
        while waiting:
            if stop_requested(self._cancelled):
                return False
            _, waiting = await asyncio.wait(waiting, timeout=_STOP_CHECK_SECONDS)
        return not stop_requested(self._cancelled)

    async def abandon(self) -> None:
        """Stop every download still running and wait until none is left."""
        for task in self._handed:
            task.cancel()
        await asyncio.gather(*self._handed, return_exceptions=True)
        self._handed.clear()


__all__ = ["FiledDownloadNotStartedError", "FiledReturnDownloadPool"]
