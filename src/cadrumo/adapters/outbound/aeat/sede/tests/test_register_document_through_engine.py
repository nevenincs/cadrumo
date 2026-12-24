"""A row's document is fetched from the address its button's answer names, without waiting for the pop-up.

The page here answers a pressed button as a ZK page does: it posts an event and
runs the script that comes back, which opens a window. Whether the live
register's answer spells the address the way this one does is not something this
page can show; the two other ways to the address are the ones used when it does
not.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlsplit

import pytest
from playwright.async_api import Route, async_playwright

from ......application.live.expedientes_ports import ExpedientesDeclaration
from ......core.config import override_settings
from ......core.external_constants import PDF_MIME_TYPE
from ......core.period import Period
from ......domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .. import declarations_fetch
from ..declarations import LISTING_URL, row_locator_for_expediente
from ..declarations_fetch import (
    COTEJO_PATH_PREFIX,
    EXTERNAL,
    READ_GUARD_POLICY,
    capture_row_pdf_artefact,
    cotejo_address_in_answer,
    cotejo_document_url,
    origin_of,
)
from ..errors import JustificanteFetchError, SedeFailureMode, SedeNavigationError

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

_YEAR = filing_year_envelope().horizon
_CSV = "SYNTHETICCSV0001"
_ORIGIN = origin_of(LISTING_URL)
_COTEJO = f"{_ORIGIN}{COTEJO_PATH_PREFIX}?COMPLETA=SI&ORIGEN=D&CSV={_CSV}"
_EXPEDIENTE = f"{_YEAR}30300000001A"
_BODY = b"%PDF-1.4 synthetic receipt"
# A redirected request is not offered to the routes, so the other host is one the browser never connects to:
# this machine, on a port browsers refuse to use.
_ANOTHER_HOST = "http://127.0.0.1:1"

_PAGE = """<!doctype html><html><body>
<div class="z-listitem"><div class="z-listcell">%(expediente)s</div>
<div class="z-listcell"><button class="z-button" id="ver">Ver</button></div></div>
<script>
  let busy = 0;
  window.zAu = {processing: () => busy > 0};
  document.getElementById("ver").addEventListener("click", async () => {
    busy += 1;
    try {
      const reply = await fetch("../events", {method: "POST", body: "{}"});
      for (const [name, [script]] of (await reply.json()).rs) if (name === "script") new Function(script)();
    } finally {
      busy -= 1;
    }
  });
</script></body></html>"""


@dataclass
class _Register:
    """Answer the page, each press with the next script, and count what the browser asked for."""

    scripts: list[str]
    #: Where the document's address sends the browser instead of answering.
    document_leaves_to: str | None = None
    presses: int = 0
    pop_up_loads: int = 0
    fetched: list[str] = field(default_factory=list)

    async def serve(self, route: Route) -> None:
        request = route.request
        if request.method == "POST":
            self.presses += 1
            await route.fulfill(json={"rs": [["script", [self.scripts.pop(0)]]]})
        elif request.url == LISTING_URL:
            await route.fulfill(content_type="text/html", body=_PAGE % {"expediente": _EXPEDIENTE})
        elif self.document_leaves_to is not None and request.url == cotejo_document_url(_ORIGIN, _CSV):
            await route.fulfill(status=302, headers={"Location": self.document_leaves_to})
        else:
            self.pop_up_loads += 1
            await route.fulfill(content_type="text/html", body="<html><body>cotejo</body></html>")

    def get(self, url: str) -> _Answer:
        self.fetched.append(url)
        return _Answer()


class _Answer:
    status = 200

    @property
    def headers(self) -> dict[str, str]:
        return {"content-type": PDF_MIME_TYPE}

    async def body(self) -> bytes:
        return _BODY


def _capture(
    register: _Register,
    caplog: pytest.LogCaptureFixture,
    *,
    through_engine: bool = True,
    browser_fetches: bool = False,
) -> tuple[int, str]:
    """Capture the row's receipt; return how many pages stayed open and where the address was read.

    With ``browser_fetches`` the document is asked for by the browser itself and answered by the register.
    """

    class _Requests:
        def __init__(self, *_bound: object, **_named: object) -> None:
            pass

        async def get(self, url: str) -> _Answer:
            return register.get(url)

    declaration = ExpedientesDeclaration(
        modelo="303",
        ejercicio=_YEAR,
        period=Period.from_year_and_code(_YEAR, "1T"),
        expediente_id=_EXPEDIENTE,
        estado="ALTA",
        presented_at=datetime(_YEAR, 4, 20, tzinfo=UTC),
        justificante_link_text="Ver",
        justificante_cell_index=1,
    )

    async def run() -> int:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                context = await browser.new_context()
                await context.route("**/*", register.serve)
                page = await context.new_page()
                await page.goto(LISTING_URL)
                artefact, body = await capture_row_pdf_artefact(
                    context=context,
                    row_locator=row_locator_for_expediente(page, expediente_id=_EXPEDIENTE),
                    declaration=declaration,
                    cell_index=1,
                    kind="justificante_pdf",
                    read_policy=READ_GUARD_POLICY,
                    engine_page=page if through_engine else None,
                )
                assert body == _BODY
                assert str(artefact.source_url) == cotejo_document_url(_ORIGIN, _CSV)
                return len(context.pages)
            finally:
                await browser.close()

    with (
        pytest.MonkeyPatch.context() as patched,
        override_settings(cadrumo_browser_form_interaction_timeout_ms=3000, cadrumo_browser_ver_click_timeout_ms=3000),
        caplog.at_level(logging.INFO, logger=declarations_fetch.__name__),
    ):
        if not browser_fetches:
            patched.setattr(declarations_fetch, "GuardedApiRequests", _Requests)
        pages = asyncio.run(run())
    fetched = [record.getMessage() for record in caplog.records if "document fetched" in record.getMessage()]
    assert len(fetched) == 1
    return pages, fetched[0].split("address_from=")[1].split()[0]


def _opens(address: str) -> str:
    return f"window.open({json.dumps(address)})"


def test_the_address_is_read_from_the_answer_and_the_pop_up_is_closed_at_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    register = _Register([_opens(_COTEJO)])

    assert _capture(register, caplog) == (1, "answer")
    assert register.presses == 1
    assert register.fetched == [cotejo_document_url(_ORIGIN, _CSV)]


def test_an_answer_that_spells_no_address_leaves_it_to_where_the_pop_up_is_going(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The script builds the address from pieces, so the answer's text does not hold it.
    pieces = json.dumps(_COTEJO.split("cotejo"))
    register = _Register([f"window.open({pieces}.join('cotejo'))"])

    assert _capture(register, caplog) == (1, "pop_up_address")
    assert register.presses == 1


def test_a_press_that_opens_nothing_is_followed_by_the_pointer_and_its_pop_up(
    caplog: pytest.LogCaptureFixture,
) -> None:
    register = _Register(["void 0", _opens(_COTEJO)])

    assert _capture(register, caplog) == (1, "pop_up")
    assert register.presses == 2
    assert [record.getMessage() for record in caplog.records if "engine not used" in record.getMessage()] == [
        "declarations register engine not used step=receipt_address reason=no_address_learnt"
    ]


def test_without_the_engine_the_pointer_opens_the_pop_up_as_before(caplog: pytest.LogCaptureFixture) -> None:
    register = _Register([_opens(_COTEJO)])

    assert _capture(register, caplog, through_engine=False) == (1, "pop_up")
    assert register.pop_up_loads == 1


@pytest.mark.parametrize(
    ("answer", "address"),
    [
        (json.dumps({"rs": [["script", [_opens(_COTEJO)]]]}), _COTEJO),
        (json.dumps({"rs": [["script", [_opens(_COTEJO)]], ["script", [_opens(_COTEJO)]]]}), _COTEJO),
        (_opens(_COTEJO).replace("/", "\\/").replace("&", "\\u0026"), _COTEJO),
        (_opens(f"{COTEJO_PATH_PREFIX}?CSV={_CSV}"), f"{_ORIGIN}{COTEJO_PATH_PREFIX}?CSV={_CSV}"),
        (_opens(_COTEJO) + _opens(_COTEJO.replace(_CSV, "SYNTHETICCSV0002")), None),
        (_opens(_COTEJO.replace(_CSV, "not a csv")), None),
        (_opens(f"{_ORIGIN}/wlpl/OTRO/Servicio?CSV={_CSV}"), None),
        ("", None),
    ],
    ids=["one", "twice_the_same", "written_out", "no_host", "two_documents", "no_csv", "another_service", "empty"],
)
def test_an_answer_names_a_document_only_when_it_names_exactly_one(answer: str, address: str | None) -> None:
    assert cotejo_address_in_answer(answer, page_url=LISTING_URL) == address


def test_a_document_address_that_sends_the_browser_to_the_sign_in_says_the_session_ended(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sign_in = urlsplit(EXTERNAL.aeat.sede_paths.clave_movil_login).path
    register = _Register([_opens(_COTEJO)], document_leaves_to=f"{_ANOTHER_HOST}{sign_in}")

    with pytest.raises(SedeNavigationError) as raised:
        _capture(register, caplog, browser_fetches=True)

    assert raised.value.failure_mode == SedeFailureMode.SESSION_ENDED.value
    assert _CSV not in str(raised.value.context)


def test_a_document_address_that_leaves_for_any_other_host_is_a_failed_fetch(
    caplog: pytest.LogCaptureFixture,
) -> None:
    register = _Register([_opens(_COTEJO)], document_leaves_to=f"{_ANOTHER_HOST}/elsewhere")

    with pytest.raises(JustificanteFetchError) as raised:
        _capture(register, caplog, browser_fetches=True)

    assert "elsewhere" not in str(raised.value)
    assert raised.value.context == {"stage": "document_fetch", "redirects": 1}
