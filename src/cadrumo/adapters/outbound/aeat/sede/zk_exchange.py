"""Observe the server exchanges of a ZK page, so a read waits for the answer and not for a fixed delay.

A ZK control changes the page by posting an event to its own web application and
applying what comes back. The address never moves, so the page
itself cannot say whether what it shows is the answer to the last action or to
the one before. The exchange can: it started after the action, and it was
answered.
"""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import suppress
from time import monotonic
from typing import Final
from urllib.parse import urlsplit

from ..playwright import Page, PlaywrightError, Request

_APPLICATION_SEGMENTS: Final = 2
_RECENT_REQUESTS: Final = 6
_POLL_SECONDS: Final = 0.025
_QUIET_SECONDS: Final = 0.15
# The pause between two looks at an exchange whose end is waited for exactly.
_PROMPT_POLL_SECONDS: Final = 0.005
_HTTP_OK: Final = 200


def _application(url: str) -> tuple[str, tuple[str, ...]]:
    """Return the host and the leading path segments that name the web application serving ``url``."""
    parts = urlsplit(url)
    return parts.netloc, tuple(parts.path.split("/")[1 : 1 + _APPLICATION_SEGMENTS])


def _path(url: str) -> str:
    """Return the path of ``url`` without its session, query or fragment."""
    return urlsplit(url).path.partition(";")[0]


class ZkExchanges:
    """Count one page's event posts and their answers from the moment it is attached."""

    def __init__(self, page: Page) -> None:
        """Start observing ``page``."""
        self._page = page
        self._recent: deque[str] = deque(maxlen=_RECENT_REQUESTS)
        self._open: set[Request] = set()
        self._answered = 0
        self._started = 0
        self._changed_at = monotonic()
        self._finishing: set[asyncio.Task[None]] = set()
        page.on("request", self._began)
        page.on("requestfinished", self._finished)
        page.on("requestfailed", self._ended)

    def _is_event_post(self, request: Request) -> bool:
        """Return whether ``request`` posts to the application that served the page; its files are GETs."""
        return request.method == "POST" and _application(request.url) == _application(self._page.url)

    def _began(self, request: Request) -> None:
        if _application(request.url)[0] == _application(self._page.url)[0]:
            self._recent.append(f"{request.method} {request.resource_type} {_path(request.url)}")
        if self._is_event_post(request):
            self._open.add(request)
            self._started += 1
            self._changed_at = monotonic()

    def _finished(self, request: Request) -> None:
        if request in self._open:
            # The post stays open until its answer's status is known, so nobody sees it closed and uncounted.
            finishing = asyncio.ensure_future(self._count_answer(request))
            self._finishing.add(finishing)
            finishing.add_done_callback(self._finishing.discard)

    async def _count_answer(self, request: Request) -> None:
        try:
            # A page closed under the post leaves it unanswered.
            with suppress(PlaywrightError):
                answer = await request.response()
                if answer is not None and answer.status == _HTTP_OK:
                    self._answered += 1
        finally:
            self._ended(request)

    def _ended(self, request: Request) -> None:
        if request in self._open:
            self._open.discard(request)
            self._changed_at = monotonic()

    @property
    def answered(self) -> int:
        """Return how many event posts the server has answered so far."""
        return self._answered

    @property
    def started(self) -> int:
        """Return how many event posts the page has sent so far."""
        return self._started

    def in_flight(self) -> int:
        """Return how many event posts are still on their way."""
        return len(self._open)

    @property
    def recent(self) -> tuple[str, ...]:
        """Return the last requests to the page's host, as method, kind and path only."""
        return tuple(self._recent)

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

    async def exchanged(
        self, *, started_before: int, answered_before: int, start_within_ms: int, finish_within_ms: int
    ) -> bool | None:
        """Wait until every exchange an action started has ended; say whether the server answered.

        Returns ``None`` when the action started no exchange within
        ``start_within_ms``. There is no quiet spell at the end: the caller asks
        the page's own engine whether it has finished with the answer.
        """
        began = monotonic()
        while True:
            waited_ms = (monotonic() - began) * 1000
            if self._started == started_before:
                if waited_ms >= start_within_ms:
                    return None
            elif not self._open:
                return self._answered > answered_before
            elif waited_ms >= finish_within_ms:
                return False
            await asyncio.sleep(_PROMPT_POLL_SECONDS)


__all__ = ["ZkExchanges"]
