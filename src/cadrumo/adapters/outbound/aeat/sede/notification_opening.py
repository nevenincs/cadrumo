"""Open one unread message at the AEAT, as the act of the person who accepted it.

Every other read of this surface refuses an unread message, and none of them
reaches this module. It loads the message's page with every other request
stopped, so nothing on the page can open the message by itself. Only when the
page is exactly the recorded one does it offer the control, and pressing it
lets a single request through: the one that opens this message.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import parse_qs, urlsplit

from pydantic import AnyHttpUrl

from .....core.async_cleanup import close_async_resources
from .....core.config import Settings
from .....core.hashing import sha256_hex
from .....core.logging import get_logger
from ..playwright import PlaywrightError
from .adapter_utils import assert_pdf_response
from .browser_constants import PLAYWRIGHT_WAIT_DOMCONTENTLOADED
from .errors import SedeNavigationError
from .notifications import (
    NotificationDocument,
    assert_notifications_read_landing,
    notification_detail_url,
    notifications_landing_url,
    open_notifications_browser,
)

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext, Page, Request, Route

    from .....application.auth.session_types import AeatSession

log = get_logger(__name__)

_LOAD_TIMEOUT_MS: Final = 30_000
_PRESS_TIMEOUT_MS: Final = 60_000
_SEND_TIMEOUT_SECONDS: Final = 15
_STATIC_RESOURCES: Final = frozenset({"stylesheet", "script", "image", "font"})

_READ_STRUCTURE: Final = """() => ({
  forms: [...document.forms].map(form => ({
    method: form.method,
    path: new URL(form.getAttribute('action') || '', location.href).pathname,
    fields: [...form.elements].map(field => field.name).filter(Boolean).sort(),
  })),
  frames: document.querySelectorAll('iframe, frame').length,
})"""


@dataclass(frozen=True, slots=True)
class PageForm:
    """One form of the page: how and where it is sent, and the names of its fields."""

    method: str
    path: str
    fields: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class UnreadMessagePage:
    """The page of an unread message as the AEAT serves it, and the control that opens the message."""

    forms: tuple[PageForm, ...]
    control: str
    """The selector of the one control that opens the message."""
    control_text: str
    """What that control says, compared exactly."""


#: ``None`` until the page of an unread message has been seen. Without it no
#: page is recognised, so nothing is ever pressed.
UNREAD_MESSAGE_PAGE: Final[UnreadMessagePage | None] = None


class _OneRequest:
    """Stops every request of a browser context except those this act is made of."""

    def __init__(self, url: str, certificado_id: str) -> None:
        self._url = url
        self._landed_url = url
        self._certificado_id = certificado_id
        self._loaded = False
        self._armed = False
        self.answer: tuple[int, str, bytes] | None = None
        self.sent = False
        self.sending = asyncio.Event()
        self.answered = asyncio.Event()

    def arm(self, *, landed_url: str) -> None:
        """Let the one request that opens the message through, on the host that served its page."""
        self._landed_url = landed_url
        self._armed = True

    def disarm(self) -> None:
        """Stop every request again."""
        self._armed = False

    async def __call__(self, route: Route) -> None:
        request = route.request
        if request.method == "GET" and self._is_reading(request.url, request.resource_type):
            await route.continue_()
        elif self._armed and not self.sent and self._opens_the_message(request):
            # The flag is set first: whatever happens next, it is not sent again.
            self.sent = True
            self.sending.set()
            try:
                response = await route.fetch(max_redirects=0, timeout=_PRESS_TIMEOUT_MS)
                self.answer = (response.status, response.headers.get("content-type", ""), await response.body())
            finally:
                self.answered.set()
            await route.fulfill(status=204)
        else:
            log.info("unread message page: stopped method=%s type=%s", request.method, request.resource_type)
            # An empty answer keeps the browser on the page.
            await route.fulfill(status=204)

    def _is_reading(self, url: str, resource_type: str) -> bool:
        if resource_type == "document":
            first = not self._loaded and url == self._url
            self._loaded = self._loaded or first
            return first
        asked, page = urlsplit(url), urlsplit(self._url)
        return resource_type in _STATIC_RESOURCES and asked.hostname == page.hostname and not asked.query

    def _opens_the_message(self, request: Request) -> bool:
        asked, page = urlsplit(request.url), urlsplit(self._landed_url)
        fields = parse_qs(request.post_data or "")
        return (
            request.method == "POST"
            and (asked.scheme, asked.netloc, asked.path) == (page.scheme, page.netloc, page.path)
            and fields.get("accion") == [Settings.external_constants().aeat.notifications_query.detail_view_action]
            and fields.get("ncc") == [self._certificado_id]
        )


class UnreadMessageControl:
    """The recognised control of one unread message, not pressed yet."""

    def __init__(self, page: Page, requests: _OneRequest, *, certificado_id: str, url: str, control: str) -> None:
        """Hold the loaded page and the gate that lets its one request through."""
        self._page = page
        self._requests = requests
        self._certificado_id = certificado_id
        self._url = url
        self._control = control

    async def press(self) -> NotificationDocument | None:
        """Press the control once and return the PDF the AEAT answers with.

        ``None`` means the control sent nothing that opens the message, so the
        message is as it was.

        Raises:
            SedeError: When the request was sent and no PDF came back. The message may have been opened.
        """
        if self._requests.sent:
            raise SedeNavigationError("the AEAT control of this message was pressed before")
        self._requests.arm(landed_url=self._page.url)
        try:
            await self._page.click(self._control, timeout=_LOAD_TIMEOUT_MS, no_wait_after=True)
            async with asyncio.timeout(_SEND_TIMEOUT_SECONDS):
                await self._requests.sending.wait()
        except (PlaywrightError, TimeoutError) as exc:
            if not self._requests.sending.is_set():
                log.info("unread message page: the control sent nothing exc_type=%s", type(exc).__name__)
                return None
        finally:
            self._requests.disarm()
        await self._requests.answered.wait()
        if self._requests.answer is None:
            raise SedeNavigationError("the AEAT did not answer the request that opens this message")
        status, content_type, body = self._requests.answer
        assert_pdf_response(
            status=status, content_type=content_type, body=body, subject=f"notification ncc={self._certificado_id!r}"
        )
        return NotificationDocument(
            certificado_id=self._certificado_id,
            pdf_bytes=body,
            pdf_sha256=sha256_hex(body),
            source_url=AnyHttpUrl(self._url),
        )


@asynccontextmanager
async def open_unread_message_page(
    session: AeatSession, certificado_id: str, *, settings: Settings
) -> AsyncGenerator[UnreadMessageControl | None]:
    """Open the page of one unread message in a browser of its own."""
    if UNREAD_MESSAGE_PAGE is None:
        yield None
        return
    async with (
        open_notifications_browser(session, settings=settings) as context,
        recognised_message_page(context, certificado_id, expected=UNREAD_MESSAGE_PAGE) as control,
    ):
        yield control


@asynccontextmanager
async def recognised_message_page(
    context: BrowserContext, certificado_id: str, *, expected: UnreadMessagePage
) -> AsyncGenerator[UnreadMessageControl | None]:
    """Load the page with everything else stopped; yield its control only if it is the ``expected`` page.

    The gate covers the whole context, so a window the page opens is stopped
    as well, and it stays until the page is closed.
    """
    url = notification_detail_url(certificado_id)
    requests = _OneRequest(url, certificado_id)
    await context.route("**/*", requests)
    page = await context.new_page()
    try:
        await page.goto(url, wait_until=PLAYWRIGHT_WAIT_DOMCONTENTLOADED, timeout=_LOAD_TIMEOUT_MS)
        assert_notifications_read_landing(notifications_landing_url(page, requested_url=url))
        recognised = await _is_the_page(page, url=url, expected=expected)
        log.info("unread message page: recognised=%s", recognised)
        yield (
            UnreadMessageControl(page, requests, certificado_id=certificado_id, url=url, control=expected.control)
            if recognised
            else None
        )
    finally:
        await close_async_resources(page, task_name="cadrumo-unread-message-close")
        await context.unroute("**/*", requests)


async def _is_the_page(page: Page, *, url: str, expected: UnreadMessagePage) -> bool:
    structure: Mapping[str, Any] = await page.evaluate(_READ_STRUCTURE)
    forms = tuple(
        PageForm(method=form["method"], path=form["path"], fields=tuple(form["fields"])) for form in structure["forms"]
    )
    landed, asked = urlsplit(page.url), urlsplit(url)
    if (landed.path, landed.query) != (asked.path, asked.query) or structure["frames"] or forms != expected.forms:
        return False
    control = page.locator(expected.control)
    if await control.count() != 1 or not await control.is_visible():
        return False
    return " ".join((await control.inner_text()).split()) == expected.control_text


__all__ = [
    "UNREAD_MESSAGE_PAGE",
    "PageForm",
    "UnreadMessageControl",
    "UnreadMessagePage",
    "open_unread_message_page",
    "recognised_message_page",
]
