"""Observe the server exchanges of a ZK page, so a read waits for the answer and not for a fixed delay.

A ZK control changes the page by posting an event to the application's ``zkau``
endpoint and applying what comes back. The address never moves, so the page
itself cannot say whether what it shows is the answer to the last action or to
the one before. The exchange can: it started after the action, and it was
answered.
"""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import Final
from urllib.parse import urlsplit

from ..playwright import Page, Request, Response

_EVENT_ENDPOINT: Final = "/zkau"
_POLL_SECONDS: Final = 0.025
_QUIET_SECONDS: Final = 0.15
_HTTP_OK: Final = 200


def _is_event_post(request: Request) -> bool:
    """Return whether ``request`` carries ZK events; the client's own files are GETs below the endpoint."""
    return request.method == "POST" and urlsplit(request.url).path.partition(";")[0].endswith(_EVENT_ENDPOINT)


class ZkExchanges:
    """Count one page's event posts and their answers from the moment it is attached."""

    def __init__(self, page: Page) -> None:
        """Start observing ``page``."""
        self._open: set[Request] = set()
        self._answered = 0
        self._changed_at = monotonic()
        page.on("request", self._began)
        page.on("response", self._answer)
        page.on("requestfinished", self._ended)
        page.on("requestfailed", self._ended)

    def _began(self, request: Request) -> None:
        if _is_event_post(request):
            self._open.add(request)
            self._changed_at = monotonic()

    def _answer(self, response: Response) -> None:
        if response.request in self._open and response.status == _HTTP_OK:
            self._answered += 1

    def _ended(self, request: Request) -> None:
        if request in self._open:
            self._open.discard(request)
            self._changed_at = monotonic()

    @property
    def answered(self) -> int:
        """Return how many event posts the server has answered so far."""
        return self._answered

    async def settle(self, *, answered_before: int, start_within_ms: int, finish_within_ms: int) -> bool:
        """Wait until the exchange an action started is over; return whether the server answered one.

        ``answered_before`` is :attr:`answered` as read before the action. An
        action that starts no exchange within ``start_within_ms`` settles as
        unanswered, and so does one still open after ``finish_within_ms``. A
        short quiet spell is required at the end, because an answer may itself
        make the page post again.
        """
        began = monotonic()
        while True:
            waited_ms = (monotonic() - began) * 1000
            answered = self._answered > answered_before
            if not self._open:
                if answered and monotonic() - self._changed_at >= _QUIET_SECONDS:
                    return True
                if not answered and waited_ms >= start_within_ms:
                    return False
            elif waited_ms >= finish_within_ms:
                return False
            await asyncio.sleep(_POLL_SECONDS)


__all__ = ["ZkExchanges"]
