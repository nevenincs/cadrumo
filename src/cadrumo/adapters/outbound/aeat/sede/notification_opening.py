"""Open one unread message at the AEAT, as the act of the person who accepted it.

Every other read of this surface refuses an unread message, and none of them
reaches this module. It loads the message's page with every other request
stopped, so nothing on the page can open the message by itself. Only when the
page is exactly a recorded one does it offer the control, and pressing it
lets a single request through: the one that opens this message.

The page of a notification that still waits for access asks for the taxpayer's
signature. It is deliberately not a recorded one: this application signs
nothing, so that page is left as it was.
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
    EXTERNAL,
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
    action: str
    """The ``accion`` of the one request that control sends."""


def _detail_form(*fields: str) -> tuple[PageForm, ...]:
    return (PageForm(method="post", path=EXTERNAL.aeat.sede_paths.notifications_detail, fields=fields),)


#: The pages of the unread messages that are opened without a signature: a
#: notification that already counts as notified, and a communication.
UNREAD_MESSAGE_PAGES: Final = (
    UnreadMessagePage(
        forms=_detail_form("accion", "boton_acuse", "boton_cita_not", "boton_notificacion", "boton_volver", "ncc"),
        control="#boton_notificacion",
        control_text="Ver notificación",
        action=EXTERNAL.aeat.notifications_query.detail_view_action,
    ),
    UnreadMessagePage(
        forms=_detail_form("accion", "boton_comunicacion", "boton_volver", "ncc"),
        control="#boton_comunicacion",
        control_text="Ver comunicación",
        action="vercom",
    ),
)


class _OneRequest:
    """Stops every request of a browser context except those this act is made of."""

    def __init__(self, url: str, certificado_id: str) -> None:
        self._url = url
        self._landed_url = url
        self._certificado_id = certificado_id
        self._loaded = False
        self._action: str | None = None
        self.answer: tuple[int, str, bytes] | None = None
        self.sent = False
        self.sending = asyncio.Event()
        self.answered = asyncio.Event()

    def arm(self, *, landed_url: str, action: str) -> None:
        """Let the one request that opens the message through, on the host that served its page."""
        self._landed_url = landed_url
        self._action = action

    def disarm(self) -> None:
        """Stop every request again."""
        self._action = None

    async def __call__(self, route: Route) -> None:
        request = route.request
        if request.method == "GET" and self._is_reading(request.url, request.resource_type):
            await route.continue_()
        elif self._action is not None and not self.sent and self._opens_the_message(request):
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
            and fields.get("accion") == [self._action]
            and fields.get("ncc") == [self._certificado_id]
        )


class UnreadMessageControl:
    """The recognised control of one unread message, not pressed yet."""

    def __init__(
        self, page: Page, requests: _OneRequest, *, certificado_id: str, url: str, known: UnreadMessagePage
    ) -> None:
        """Hold the loaded page and the gate that lets its one request through."""
        self._page = page
        self._requests = requests
        self._certificado_id = certificado_id
        self._url = url
        self._known = known

    async def press(self) -> NotificationDocument | None:
        """Press the control once and return the PDF the AEAT answers with.

        ``None`` means the control sent nothing that opens the message, so the
        message is as it was.

        Raises:
            SedeError: When the request was sent and no PDF came back. The message may have been opened.
        """
        if self._requests.sent:
            raise SedeNavigationError("the AEAT control of this message was pressed before")
        self._requests.arm(landed_url=self._page.url, action=self._known.action)
        try:
            await self._page.click(self._known.control, timeout=_LOAD_TIMEOUT_MS, no_wait_after=True)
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
    async with (
        open_notifications_browser(session, settings=settings) as context,
        recognised_message_page(context, certificado_id, known=UNREAD_MESSAGE_PAGES) as control,
    ):
        yield control


@asynccontextmanager
async def recognised_message_page(
    context: BrowserContext, certificado_id: str, *, known: tuple[UnreadMessagePage, ...]
) -> AsyncGenerator[UnreadMessageControl | None]:
    """Load the page with everything else stopped; yield its control only if it is one of the ``known`` pages.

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
        recognised = await _recognise(page, url=url, known=known)
        log.info("unread message page: recognised=%s", None if recognised is None else recognised.control)
        yield (
            None
            if recognised is None
            else UnreadMessageControl(page, requests, certificado_id=certificado_id, url=url, known=recognised)
        )
    finally:
        await close_async_resources(page, task_name="cadrumo-unread-message-close")
        await context.unroute("**/*", requests)


async def _recognise(page: Page, *, url: str, known: tuple[UnreadMessagePage, ...]) -> UnreadMessagePage | None:
    structure: Mapping[str, Any] = await page.evaluate(_READ_STRUCTURE)
    forms = tuple(
        PageForm(method=form["method"], path=form["path"], fields=tuple(form["fields"])) for form in structure["forms"]
    )
    landed, asked = urlsplit(page.url), urlsplit(url)
    if (landed.path, landed.query) != (asked.path, asked.query) or structure["frames"]:
        return None
    for expected in known:
        if forms != expected.forms:
            continue
        control = page.locator(expected.control)
        if await control.count() != 1 or not await control.is_visible():
            continue
        # The AEAT's control is an input, whose words are its value.
        said = str(await control.evaluate("element => element.value || element.innerText"))
        if " ".join(said.split()) == expected.control_text:
            return expected
    return None


__all__ = [
    "UNREAD_MESSAGE_PAGES",
    "PageForm",
    "UnreadMessageControl",
    "UnreadMessagePage",
    "open_unread_message_page",
    "recognised_message_page",
]
