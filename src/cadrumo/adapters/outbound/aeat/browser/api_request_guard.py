"""The one door to requests an automated AEAT flow sends beside its pages.

Each request answers here, before it is sent, to the remote-state guard: it
goes out only when a member of the caller's declared policy set allows it, and
an empty set refuses everything.

A GET is sent by the browser itself, from an empty page of the address's own
origin that is filled in locally and never asked of the host. Playwright's API
requests resolve every name twice, for IPv4 and for IPv6, and wait for both
answers; where one lookup only fails after a timeout, the first request of each
browser session waits that long. The browser connects as soon as one answer is
usable. The request also carries the context's cookies without this module
handling them, and stays visible to ``context.route``. A redirect that leaves
the origin fails instead of being followed.

A POST still goes through ``BrowserContext.request``, which neither fires the
context's ``request`` event nor passes through ``context.route``. Its redirects
are followed by the Playwright driver after the decision, and only the first
URL of a chain is evaluated.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from pydantic import AnyUrl

from .....core.logging import get_logger
from .....domain.calculations.registry.errors import RegistryValidationError
from .....domain.calculations.registry.remote_state_guard import (
    RemoteOperation,
    RemoteStateGuardPolicy,
    evaluate_remote_operation,
)

if TYPE_CHECKING:
    from playwright.async_api import APIResponse, BrowserContext, Route

logger = get_logger(__name__)

_REQUEST_TIMEOUT_MS: Final = 30_000
_EMPTY_PAGE: Final = "<!doctype html><title></title>"
_FETCH: Final = """async ({url, timeout}) => {
  const answer = await fetch(url, {
    method: "GET", credentials: "same-origin", cache: "no-store",
    referrerPolicy: "no-referrer", signal: AbortSignal.timeout(timeout),
  });
  const content = await answer.blob();
  const encoded = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(content);
  });
  return {
    status: answer.status,
    headers: Object.fromEntries(answer.headers),
    content: encoded.slice(encoded.indexOf(",") + 1),
  };
}"""


@dataclass(frozen=True, slots=True)
class FetchedAnswer:
    """The answer to one GET, held in memory."""

    status: int
    headers: Mapping[str, str]
    content: bytes

    async def body(self) -> bytes:
        """Return the answer's bytes, as a Playwright response would."""
        return self.content


class GuardedApiRequests:
    """Send requests from one browser context under a declared policy set."""

    def __init__(
        self,
        context: BrowserContext,
        policies: Iterable[RemoteStateGuardPolicy],
        *,
        page_opening: asyncio.Lock | None = None,
    ) -> None:
        """Bind the context whose requests are sent and the policies that may allow them.

        A caller that watches the context for the windows a page opens holds
        ``page_opening`` meanwhile, so the page a request is sent from is never
        taken for one of those windows.
        """
        self._context = context
        self._policies = tuple(policies)
        self._page_opening = page_opening

    async def get(self, url: str) -> FetchedAnswer:
        """Send a GET the policy set allows, else raise ``RegistryValidationError`` without sending.

        A request that gets no answer raises Playwright's own error.
        """
        self._require_allowed("GET", url)
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}/"
        if self._page_opening is None:
            page = await self._context.new_page()
        else:
            async with self._page_opening:
                page = await self._context.new_page()
        try:
            await page.route(lambda asked: asked == origin, _serve_empty_page, times=1)
            await page.goto(origin, wait_until="commit", timeout=_REQUEST_TIMEOUT_MS)
            answer = await page.evaluate(_FETCH, {"url": url, "timeout": _REQUEST_TIMEOUT_MS})
        finally:
            await page.close()
        return FetchedAnswer(
            status=answer["status"], headers=answer["headers"], content=base64.b64decode(answer["content"])
        )

    async def post(self, url: str, *, form: Mapping[str, str]) -> APIResponse:
        """Send a form POST the policy set allows, else raise ``RegistryValidationError`` without sending."""
        self._require_allowed("POST", url)
        return await self._context.request.post(url, form=dict(form))

    def _require_allowed(self, method: str, url: str) -> None:
        if self._is_allowed(method, url):
            return
        policy_ids = tuple(policy.id for policy in self._policies)
        host, path = _redacted_target(url)
        logger.warning("aeat api request refused policies=%s method=%s host=%s path=%s", policy_ids, method, host, path)
        # The guard's own reason can quote the whole URL, query string included.
        raise RegistryValidationError(f"AEAT API request refused under policies {policy_ids!r}")

    def _is_allowed(self, method: str, url: str) -> bool:
        try:
            operation = RemoteOperation(kind="http", method=method, url=AnyUrl(url))
        except (ValueError, RegistryValidationError):
            return False
        return any(evaluate_remote_operation(policy, operation).decision == "allowed" for policy in self._policies)


async def _serve_empty_page(route: Route) -> None:
    await route.fulfill(status=200, content_type="text/html", body=_EMPTY_PAGE)


def _redacted_target(url: str) -> tuple[str, str]:
    """Return only the host and path a refusal may log; an unreadable URL yields neither."""
    try:
        parts = urlsplit(url)
        return parts.hostname or "", parts.path
    except ValueError:
        return "", ""
