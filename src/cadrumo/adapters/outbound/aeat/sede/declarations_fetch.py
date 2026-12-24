"""Sede declarations fetch primitives: URLs, read guards, artefact capture.

The lowest layer of the declarations register adapter — how a URL is built for
the listing and cotejo surfaces, the guards asserting a read stayed a read, the
per-interaction timeouts, and the two artefact captures that pull a row's PDF or
submitted file.

Separated from the register session so that module holds the navigation and
observation flow rather than also owning the primitives it drives. The guards
travel with the URL builders deliberately: a URL and the assertion that fetching
it did not mutate anything are one decision, and splitting them invites a new
fetch path that forgets the guard.
"""

from __future__ import annotations

import asyncio
import re
from contextlib import suppress
from dataclasses import dataclass
from http import HTTPStatus
from time import monotonic
from typing import TYPE_CHECKING, Final, Literal
from urllib.parse import urljoin, urlsplit

from pydantic import AnyHttpUrl

from .....application.live.expedientes_ports import ExpedientesDeclaration
from .....core.config import Settings, load_settings
from .....core.external_constants import BINARY_MIME_TYPE
from .....core.hashing import sha256_hex
from .....core.i18n.render import tr
from .....core.logging import get_logger
from .....core.time.clock import now
from .....domain.calculations.registry.remote_state_guard import RemoteStateGuardPolicy

# Importing the renta package registers the first-slice routing
# cross-domain snapshot check with the registry validator. build_snapshot
# of a Modelo 100 revision fails loudly if that check is unregistered, so
# the M100 routing referential-integrity gate runs on this declarations path.
from .....domain.calculations.registry.schema_base import EvidenceTier
from ..browser.api_request_guard import FetchedAnswer, GuardedApiRequests
from ..playwright import BrowserContext, Locator, Page, PlaywrightError, Response
from .adapter_utils import (
    assert_pdf_response,
    assert_query_browser_action_for,
    assert_read_http_for,
    assert_read_landing,
    is_session_not_accepted_landing,
    landed_origin,
)
from .browser_constants import (
    PLAYWRIGHT_WAIT_DOMCONTENTLOADED,
    navigation_timeout_ms,
)
from .declarations_remote import extract_csv_from_url
from .errors import (
    JustificanteFetchError,
    SedeFailureMode,
    SedeNavigationError,
    SedeParseError,
)
from .schema import (
    FiledDeclaracionArtefact,
)
from .zk_engine import engine_idle

if TYPE_CHECKING:
    pass


log = get_logger(__name__)


EXTERNAL = Settings.external_constants()
# The one numbered host still named in a live reader, and it is measured
# rather than assumed. AEAT assigns the answering host per session, so a
# named number is normally wrong -- the censal and IVA-wallet readers name
# none. This one stays because the obvious de-pin does not work: requesting
# the declarations listing on the UNNUMBERED sede origin with a valid
# session attached returns a genuine 404, landing on the requested host
# rather than bouncing. Confirmed on a live authenticated session,
# 2026-07-26.
#
# The readers that carry no number reach their surface through the Cl@ve
# access selector and let AEAT dispatch. This module has no selector entry
# and deliberately does not get one, for two measured reasons.
#
# This host is not only a navigation string: it is also a lookup key. The
# capture path resolves its read-guard policy by matching this hostname
# against the registry's declared allowed_hosts for the declarations read
# surface, and requires exactly one match. That lookup never reads the host
# a navigation actually landed on, so routing navigation through the
# selector would change no outcome -- and de-pinning the lookup as well
# matches zero declarations and raises, failing every capture at the
# guard's own resolution step.
#
# The selector's failure path also leads nowhere better than here. Its
# reference implementation refuses outright when the selector does not
# dispatch, rather than degrading to the unnumbered origin, so that path
# reaches no host at all; and a dispatch to a host that does not serve this
# listing reaches a 404 there. Neither failure mode arrives at a host known
# to serve the route, while this constant names one that does.
#
# Recorded URLs do NOT use this constant. They name the host that actually
# answered, because a recorded URL is a claim about where a read happened.
SEDE_BASE = EXTERNAL.aeat.domains.www6
_SEDE_HOST = urlsplit(SEDE_BASE).netloc
_AEAT_HOST_SUFFIX = EXTERNAL.aeat.domains.host_suffix
_LISTING_PATH = EXTERNAL.aeat.sede_paths.declarations_listing
_COTEJO_DOCUMENT_PATH = EXTERNAL.aeat.sede_paths.cotejo_document
COTEJO_PATH_PREFIX = EXTERNAL.aeat.sede_paths.cotejo_query


def origin_of(landed_url: str | None) -> str:
    """Return the scheme and host a read actually landed on.

    AEAT load-balances an authenticated session across its numbered sede
    hosts: the host that answers is ASSIGNED, not chosen, and a session
    minted on one may be refused by another. A URL recorded onto stored
    evidence must therefore name the host the read actually happened on.
    Reconstructing it from a fixed host writes a false provenance claim -
    the same class of defect as a casilla carrying legal refs it was not
    derived from, and for the same reason: the record is what a value is
    defended with later.

    REFUSES when the landing is unusable, rather than falling back to the
    origin the navigation was issued against.

    That fallback used to be defended as "the best true answer available",
    and the defence does not hold. Its truth is guaranteed only in the case
    where it is never needed: AEAT load-balances the authenticated session
    across its numbered pool, so precisely when the landing cannot be read is
    when there is no evidence the read stayed on the requested host. The
    fallback is therefore a guess printed in the same field as a measurement,
    and a downstream reader cannot tell the two apart.

    An origin that cannot be established is missing evidence, and missing
    evidence must read as missing. The censal reader already refused for this
    reason; this conforms to it.

    Raises:
        SedeNavigationError: When the landing carries no usable scheme + host.
    """
    origin = landed_origin(landed_url)
    if origin is None:
        raise SedeNavigationError(
            "AEAT declarations read landed on no usable origin "
            f"(landed URL: {landed_url!r}); the host that answered cannot be "
            "established, so no source URL can be recorded for this capture",
        )
    return origin


def listing_url_for(origin: str, *, modelo: str, ejercicio: int) -> str:
    """Return the declarations-listing URL for one query against ``origin``."""
    return f"{origin}{_LISTING_PATH}?MODELO={modelo}&EJERCICIO={ejercicio}"


def cotejo_document_url(origin: str, csv: str) -> str:
    """Return the cotejo document URL for ``csv`` against ``origin``."""
    return f"{origin}{_COTEJO_DOCUMENT_PATH}?CSV={csv}"


def get_form_interaction_timeout_ms() -> int:
    """Return the configured form interaction timeout in milliseconds."""
    return load_settings().cadrumo_browser_form_interaction_timeout_ms


def get_buscar_settle_ms() -> int:
    """Return the configured settle delay after the search action in milliseconds."""
    return load_settings().cadrumo_browser_buscar_settle_ms


def get_ver_click_timeout_ms() -> int:
    """Return the configured timeout for clicking a row's view button in milliseconds."""
    return load_settings().cadrumo_browser_ver_click_timeout_ms


# AEAT dispatches the authenticated sede surface across a ``www{n}``
# load-balancer pool (www1/www2/www6/www12/sede). Pinning the read guard
# to a single host (www6) refuses a live justificante/download URL served
# from a sibling subdomain — a legitimate host-mapping drift, not a write.
# The guard therefore admits any subdomain under the AEAT apex suffix while
# success detection stays on the declarations listing/cotejo PATH prefix.
READ_GUARD_POLICY = RemoteStateGuardPolicy(
    id="aeat-sede-declarations-read",
    evidence_tier=EvidenceTier.OFFICIAL_SOURCE_GUIDANCE,
    classification="authenticated_read_surface",
    allowed_hosts=(_SEDE_HOST,),
    allowed_host_suffixes=(_AEAT_HOST_SUFFIX,),
    allowed_browser_action_patterns=EXTERNAL.aeat.live_safety.declarations_browser_action_patterns,
    synthetic_data_allowed=False,
    requires_authentication=True,
    requires_aeat_authorization=True,
)


# The cotejo view a justificante popup is allowed to open on. Taken as the
# path of the configured cotejo query endpoint, which is the URL this module
# builds its own document fetch from, so the allow-list and the fetch agree
# by construction.
_COTEJO_READ_PATH_PREFIXES: tuple[str, ...] = (urlsplit(COTEJO_PATH_PREFIX).path,)


def assert_cotejo_read_landing(
    landing_url: str,
    *,
    policy: RemoteStateGuardPolicy = READ_GUARD_POLICY,
) -> None:
    """Refuse a justificante popup that did not land on the cotejo view.

    The Ver click opens a NEW page, so the landing is chosen entirely by
    AEAT and by whatever the row's control points at. The CSV this module
    then extracts from that URL becomes the identifier it fetches the PDF
    bytes with, and those bytes are stored as filing evidence -- so a
    landing that is not the cotejo view produces evidence attributed to a
    document nobody established.

    Args:
        landing_url: The URL the popup actually served, read off the page.
        policy: The read guard policy; defaults to the module's own.

    Raises:
        SedeNavigationError: When the popup is not on the cotejo view.
    """
    assert_read_landing(
        landing_url,
        surface="justificante cotejo",
        policy=policy,
        allowed_path_prefixes=_COTEJO_READ_PATH_PREFIXES,
    )


# Event answers quote an address inside script text, so its separators may be written out.
_ANSWER_SPELLINGS: Final = (("\\/", "/"), ("\\u0026", "&"), ("\\x26", "&"), ("&amp;", "&"))
_COTEJO_ADDRESS: Final = re.compile(
    r"(?:https?://[A-Za-z0-9.:-]+)?" + re.escape(urlsplit(COTEJO_PATH_PREFIX).path) + r"""[^\s'"\\<>)]*"""
)
# How long the window a document button opens may take to appear once the engine has applied the answer.
_POP_UP_APPEARS_MS: Final = 1000
_POP_UP_POLL_SECONDS: Final = 0.005


def cotejo_address_in_answer(answer: str, *, page_url: str) -> str | None:
    """Return the one cotejo address an event answer names, or ``None`` when it names none or several.

    An address written without a host is the page's own, as the window the
    page opens would resolve it.
    """
    for written, plain in _ANSWER_SPELLINGS:
        answer = answer.replace(written, plain)
    usable: set[str] = set()
    for found in _COTEJO_ADDRESS.findall(answer):
        address = urljoin(page_url, found)
        with suppress(SedeParseError):
            extract_csv_from_url(address)
            usable.add(address)
    return usable.pop() if len(usable) == 1 else None


async def _cotejo_address_through_engine(
    *,
    page: Page,
    context: BrowserContext,
    button: Locator,
    read_policy: RemoteStateGuardPolicy,
) -> tuple[str | None, str]:
    """Have the page press a row's document button; return the cotejo address and where it was read.

    The address is read from the answer to the press. The window the page then
    opens is closed at once, without waiting for it to load; only when the
    answer named no address is the window asked where it is going. ``None``
    leaves the document to the pop-up a pointer opens.
    """
    opened: list[Page] = []
    listener = opened.append
    context.on("page", listener)
    address, read_from = None, "none"
    try:
        assert_declarations_read_browser_action("open-cotejo-pdf", policy=read_policy)
        async with page.expect_request_finished(
            lambda request: request.method == "POST", timeout=get_ver_click_timeout_ms()
        ) as posted:
            await button.evaluate("(control) => control.click()", timeout=get_form_interaction_timeout_ms())
        answer = await (await posted.value).response()
        address = None if answer is None else cotejo_address_in_answer(await answer.text(), page_url=page.url)
        if address is not None:
            read_from = "answer"
        # The engine opens the window while it applies the answer.
        await engine_idle(page, within_ms=get_form_interaction_timeout_ms())
        waited = monotonic()
        while not opened and (monotonic() - waited) * 1000 < _POP_UP_APPEARS_MS:
            await asyncio.sleep(_POP_UP_POLL_SECONDS)
        if address is None and opened:
            await opened[0].wait_for_url(
                lambda url: urlsplit(url).path.startswith(_COTEJO_READ_PATH_PREFIXES),
                wait_until="commit",
                timeout=navigation_timeout_ms(),
            )
            address, read_from = opened[0].url, "pop_up_address"
    except PlaywrightError as exc:
        log.info("declarations register engine not used step=receipt_address error=%s", exc.__class__.__name__)
        address, read_from = None, "none"
    finally:
        context.remove_listener("page", listener)
        for pop_up in opened:
            with suppress(PlaywrightError):
                await pop_up.close()
    return address, read_from


async def _cotejo_address_by_pop_up(
    *,
    context: BrowserContext,
    button: Locator,
    declaration: ExpedientesDeclaration,
    read_policy: RemoteStateGuardPolicy,
) -> str:
    """Click a row's document button and return the address its pop-up lands on."""
    try:
        async with context.expect_page(timeout=get_ver_click_timeout_ms()) as new_page_info:
            assert_declarations_read_browser_action("open-cotejo-pdf", policy=read_policy)
            await button.click(timeout=get_form_interaction_timeout_ms())
        cotejo_page = await new_page_info.value
    except PlaywrightError as exc:
        raise SedeNavigationError(
            f"clicking PDF artefact for {declaration.expediente_id!r} failed: {exc}",
        ) from exc

    # The pop-up is needed only for the address it lands on: the bytes are
    # fetched over the context, so it is closed before the next one opens.
    try:
        try:
            await cotejo_page.wait_for_load_state(PLAYWRIGHT_WAIT_DOMCONTENTLOADED, timeout=navigation_timeout_ms())
        except PlaywrightError as exc:
            raise SedeNavigationError(
                f"PDF artefact page did not settle for {declaration.expediente_id!r}: {exc}",
            ) from exc
        return cotejo_page.url
    finally:
        with suppress(PlaywrightError):
            await cotejo_page.close()


async def _fetched_document(
    context: BrowserContext,
    url: str,
    *,
    read_policy: RemoteStateGuardPolicy,
    subject: str,
    page_opening: asyncio.Lock | None = None,
) -> FetchedAnswer:
    """Fetch one document; say that the session ended where AEAT sent the request to its sign-in.

    The browser does not follow a redirect that leaves the document's origin
    and reports only that the request failed, so where each redirect of the
    exchange points is read from the answers the context sees meanwhile.

    Raises:
        SedeNavigationError: When AEAT answered with its access selector, its
            login or its auth gate.
        JustificanteFetchError: When the request got no answer for any other reason.
    """
    landings: list[str] = []

    def note_redirect(answer: Response) -> None:
        redirects = HTTPStatus.MULTIPLE_CHOICES <= answer.status < HTTPStatus.BAD_REQUEST
        location = answer.headers.get("location") if redirects else None
        if location is not None:
            landings.append(urljoin(answer.url, location))

    context.on("response", note_redirect)
    failure: PlaywrightError | None = None
    fetched: FetchedAnswer | None = None
    try:
        fetched = await GuardedApiRequests(context, (read_policy,), page_opening=page_opening).get(url)
    except PlaywrightError as exc:
        failure = exc
    finally:
        context.remove_listener("response", note_redirect)
    ended = next((landing for landing in landings if is_session_not_accepted_landing(landing)), None)
    if ended is not None:
        landed = urlsplit(ended)
        raise SedeNavigationError(
            f"document fetch for {subject} was sent to AEAT's sign-in; the session has ended",
            translated_message=tr("adapters.sede.errors.session_expired_nav_failed"),
            failure_mode=SedeFailureMode.SESSION_ENDED,
            context={"stage": "document_fetch", "landing_host": landed.netloc, "landing_path": landed.path},
        ) from failure
    if fetched is None:
        # Playwright's own text can quote the address asked for, so only its type travels.
        raise JustificanteFetchError(
            f"document fetch for {subject} got no answer ({type(failure).__name__})",
            context={"stage": "document_fetch", "redirects": len(landings)},
        ) from failure
    return fetched


@dataclass(frozen=True, slots=True)
class RowDocumentAddress:
    """Where one document of a register row is fetched from, as the form gave it."""

    kind: Literal["justificante_pdf", "declaration_pdf", "submitted_file"]
    url: AnyHttpUrl
    subject: str
    read_from: str
    address_seconds: float


async def capture_row_pdf_artefact(
    *,
    context: BrowserContext,
    row_locator: Locator,
    declaration: ExpedientesDeclaration,
    cell_index: int,
    kind: Literal["justificante_pdf", "declaration_pdf"],
    read_policy: RemoteStateGuardPolicy,
    engine_page: Page | None = None,
) -> tuple[FiledDeclaracionArtefact, bytes]:
    """Open a row's cotejo PDF and return its artefact record with the bytes fetched in memory."""
    address = await take_row_pdf_address(
        context=context,
        row_locator=row_locator,
        declaration=declaration,
        cell_index=cell_index,
        kind=kind,
        read_policy=read_policy,
        engine_page=engine_page,
    )
    return await fetch_row_pdf_artefact(context, address, read_policy=read_policy)


async def take_row_pdf_address(
    *,
    context: BrowserContext,
    row_locator: Locator,
    declaration: ExpedientesDeclaration,
    cell_index: int,
    kind: Literal["justificante_pdf", "declaration_pdf"],
    read_policy: RemoteStateGuardPolicy,
    engine_page: Page | None = None,
) -> RowDocumentAddress:
    """Have the form give the address of a row's cotejo PDF, admitted by the read guard.

    With ``engine_page`` the page that shows the row presses the button itself
    and the address is read from the answer; the pop-up a pointer opens stays
    the way whenever that names no address.
    """
    button = row_locator.locator(".z-listcell").nth(cell_index).locator(".z-button").first
    began = monotonic()
    cotejo_url, read_from = None, "pop_up"
    if engine_page is not None:
        cotejo_url, read_from = await _cotejo_address_through_engine(
            page=engine_page, context=context, button=button, read_policy=read_policy
        )
        if cotejo_url is None:
            log.info("declarations register engine not used step=receipt_address reason=no_address_learnt")
    if cotejo_url is None:
        cotejo_url, read_from = (
            await _cotejo_address_by_pop_up(
                context=context, button=button, declaration=declaration, read_policy=read_policy
            ),
            "pop_up",
        )
    address_seconds = monotonic() - began
    # The address becomes the identifier the bytes are fetched with, and the
    # bytes are stored as filing evidence. It is held to the cotejo path, the
    # policy's hosts and its write-token refusals wherever it was read, and an
    # unreadable one is refused.
    assert_cotejo_read_landing(cotejo_url, policy=read_policy)

    csv = extract_csv_from_url(cotejo_url)
    pdf_url = AnyHttpUrl(cotejo_document_url(origin_of(cotejo_url), csv))
    assert_declarations_read_http("GET", str(pdf_url), policy=read_policy)
    return RowDocumentAddress(
        kind=kind, url=pdf_url, subject=f"CSV={csv!r}", read_from=read_from, address_seconds=address_seconds
    )


async def fetch_row_pdf_artefact(
    context: BrowserContext,
    address: RowDocumentAddress,
    *,
    read_policy: RemoteStateGuardPolicy,
    page_opening: asyncio.Lock | None = None,
) -> tuple[FiledDeclaracionArtefact, bytes]:
    """Fetch the cotejo PDF at an address the form gave; return its artefact record with the bytes in memory."""
    began = monotonic()
    response = await _fetched_document(
        context, str(address.url), read_policy=read_policy, subject=address.subject, page_opening=page_opening
    )
    content_type = response.headers.get("content-type", "")
    body = await response.body()
    # The browser hands over the answer with its bytes already read, so one
    # duration covers the whole exchange: opening the fetching page, the
    # request, the answer and its body. It shows no first byte.
    log.info(
        "declarations register document fetched kind=%s address_from=%s address_seconds=%.2f "
        "exchange_seconds=%.2f status=%d bytes=%d",
        address.kind,
        address.read_from,
        address.address_seconds,
        monotonic() - began,
        response.status,
        len(body),
    )
    assert_pdf_response(
        status=response.status,
        content_type=content_type,
        body=body,
        subject=address.subject,
    )
    return (
        FiledDeclaracionArtefact(
            kind=address.kind,
            source_url=address.url,
            content_type=content_type,
            byte_count=len(body),
            sha256=sha256_hex(body),
            captured_at=now(),
        ),
        body,
    )


async def capture_submitted_file_artefact(
    *,
    context: BrowserContext,
    page: Page,
    row_locator: Locator,
    declaration: ExpedientesDeclaration,
    cell_index: int,
    read_policy: RemoteStateGuardPolicy,
) -> tuple[FiledDeclaracionArtefact, bytes]:
    """Download a row's submitted file and return its artefact record with the bytes fetched in memory."""
    address = await take_submitted_file_address(
        page=page, row_locator=row_locator, declaration=declaration, cell_index=cell_index, read_policy=read_policy
    )
    return await fetch_submitted_file_artefact(context, address, declaration=declaration, read_policy=read_policy)


async def take_submitted_file_address(
    *,
    page: Page,
    row_locator: Locator,
    declaration: ExpedientesDeclaration,
    cell_index: int,
    read_policy: RemoteStateGuardPolicy,
) -> RowDocumentAddress:
    # The click triggers a real browser download (AEAT serves the archive
    # with a Content-Disposition attachment header). Two independent things
    # keep the taxpayer's bytes off disk entirely:
    #  1. `BrowserSession._build_context_kwargs` pins `accept_downloads`
    #     False on this context, so Chromium refuses to persist the
    #     attachment at all -- measured directly:
    #     `browser/tests/test_accept_downloads_disabled.py` proves
    #     `download.path()` raises on the real production context (its own
    #     error names the flag this adapter deliberately does not set).
    #     `download.cancel()` alone would NOT be enough here: Chromium
    #     starts writing bytes to its own temp folder the instant the
    #     download begins, and cancelling only stops an in-flight transfer
    #     -- it does not retroactively un-write what already landed.
    #  2. Even so, this function never reads a download via a filesystem
    #     path (defense in depth, and the honest reason it stays cheap to
    #     re-fetch): `download.url` is read, the transfer is best-effort
    #     cancelled, and the SAME URL is fetched again in-memory through the
    #     authenticated request context -- the identical shape
    #     `capture_row_pdf_artefact` uses for the cotejo PDF.
    # (sensitive-financial-data-secure-storage-only)
    """Start a row's submitted-file download only to learn its address, admitted by the read guard."""
    button = row_locator.locator(".z-listcell").nth(cell_index).locator(".z-button").first
    began = monotonic()
    try:
        async with page.expect_download(timeout=get_ver_click_timeout_ms()) as download_info:
            assert_declarations_read_browser_action("download-filed-data-file", policy=read_policy)
            await button.click(timeout=get_form_interaction_timeout_ms())
        download = await download_info.value
    except PlaywrightError as exc:
        raise SedeNavigationError(
            f"submitted-file download for {declaration.expediente_id!r} failed: {exc}",
        ) from exc

    download_url = getattr(download, "url", None)
    try:
        await download.cancel()
    except PlaywrightError as exc:
        # Best-effort: cancellation is safe to call even on a finished or
        # already-cancelled download, so a failure here is diagnostic only
        # and must never mask the real fetch below.
        log.debug(
            "submitted-file download cancel failed for %s: %s",
            declaration.expediente_id,
            exc,
            exc_info=True,
        )

    if not isinstance(download_url, str) or not download_url:
        raise SedeNavigationError(
            f"submitted-file download for {declaration.expediente_id!r} exposed no source URL",
        )
    source_url = AnyHttpUrl(download_url)
    assert_declarations_read_http("GET", str(source_url), policy=read_policy)
    return RowDocumentAddress(
        kind="submitted_file",
        url=source_url,
        subject=f"submitted file of {declaration.expediente_id!r}",
        read_from="download",
        address_seconds=monotonic() - began,
    )


async def fetch_submitted_file_artefact(
    context: BrowserContext,
    address: RowDocumentAddress,
    *,
    declaration: ExpedientesDeclaration,
    read_policy: RemoteStateGuardPolicy,
    page_opening: asyncio.Lock | None = None,
) -> tuple[FiledDeclaracionArtefact, bytes]:
    """Fetch the submitted file at the address its download gave; return its artefact record with the bytes."""
    began = monotonic()
    response = await _fetched_document(
        context, str(address.url), read_policy=read_policy, subject=address.subject, page_opening=page_opening
    )
    body = await response.body()
    # The same two durations the receipt reports, so a read's time is accounted for part by part.
    log.info(
        "declarations register document fetched kind=submitted_file address_from=download "
        "address_seconds=%.2f exchange_seconds=%.2f status=%d bytes=%d",
        address.address_seconds,
        monotonic() - began,
        response.status,
        len(body),
    )
    if not body:
        raise JustificanteFetchError(
            f"submitted-file download for {declaration.expediente_id!r} returned an empty body",
        )
    return (
        FiledDeclaracionArtefact(
            kind="submitted_file",
            source_url=address.url,
            content_type=BINARY_MIME_TYPE,
            byte_count=len(body),
            sha256=sha256_hex(body),
            captured_at=now(),
        ),
        body,
    )


def assert_declarations_read_http(
    method: str,
    url: str,
    *,
    policy: RemoteStateGuardPolicy = READ_GUARD_POLICY,
) -> None:
    """Refuse an HTTP request that the declarations read policy does not admit."""
    assert_read_http_for(policy, method, url)


def assert_declarations_read_browser_action(
    action: str,
    *,
    policy: RemoteStateGuardPolicy = READ_GUARD_POLICY,
) -> None:
    """Refuse a browser action that the declarations read policy does not admit."""
    assert_query_browser_action_for(policy, action)
