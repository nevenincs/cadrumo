"""A return's documents are downloaded apart from the form and still read as the form's own capture reads them.

The form gives each document's address; the documents are then fetched from
pages of the same browser while the form goes on. The browser here is a real
one, so the page a fetch is sent from and the window a document button opens
are told apart as they are against the register.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast

import pytest
from playwright.async_api import Route, async_playwright
from pydantic import AnyHttpUrl

from ......application.live.expedientes_ports import ExpedientesDeclaration
from ......core.config import override_settings
from ......core.external_constants import BINARY_MIME_TYPE, PDF_MIME_TYPE
from ......core.hashing import sha256_hex
from ......core.period import Period
from ......core.time.clock import now
from ......domain.calculations.registry.authority import PinnedAuthorityOperation
from ......domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...playwright import BrowserContext, Locator, Page
from .. import declarations_capture
from ..declarations import LISTING_URL, row_locator_for_expediente
from ..declarations_capture import (
    capture_filed_declaration_observation_from_row,
    take_filed_declaration_documents_from_row,
)
from ..declarations_fetch import (
    COTEJO_PATH_PREFIX,
    READ_GUARD_POLICY,
    RowDocumentAddress,
    cotejo_document_url,
    fetch_row_pdf_artefact,
    origin_of,
    take_row_pdf_address,
)
from ..errors import JustificanteFetchError
from ..schema import FiledDeclaracionArtefact, FiledDeclaracionObservation
from .declarations_register_test_support import offline_aeat_session

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

_YEAR = filing_year_envelope().horizon
_ORIGIN = origin_of(LISTING_URL)
_CSVS = ("SYNTHETICCSV0001", "SYNTHETICCSV0002", "SYNTHETICCSV0003")
_EXPEDIENTES = tuple(f"{_YEAR}3030000000{n}A" for n in range(1, len(_CSVS) + 1))

_ROW = """<div class="z-listitem"><div class="z-listcell">%s</div>
<div class="z-listcell"><button class="z-button">Ver</button></div></div>"""
_PAGE = (
    "<!doctype html><html><body>"
    + "".join(_ROW % expediente for expediente in _EXPEDIENTES)
    + """<script>
  let busy = 0;
  window.zAu = {processing: () => busy > 0};
  for (const button of document.querySelectorAll("button")) button.addEventListener("click", async () => {
    busy += 1;
    try {
      const reply = await fetch("../events", {method: "POST", body: "{}"});
      for (const [name, [script]] of (await reply.json()).rs) if (name === "script") new Function(script)();
    } finally {
      busy -= 1;
    }
  });
</script></body></html>"""
)


def _receipt(csv: str) -> bytes:
    return b"%PDF-1.4 synthetic receipt " + csv.encode()


def _declaration(expediente: str, *, with_file: bool = False) -> ExpedientesDeclaration:
    return ExpedientesDeclaration(
        modelo="303",
        ejercicio=_YEAR,
        period=Period.from_year_and_code(_YEAR, "1T"),
        expediente_id=expediente,
        estado="ALTA",
        presented_at=datetime(_YEAR, 4, 20, tzinfo=UTC),
        justificante_link_text="Ver",
        justificante_cell_index=1,
        archive_link_text="Ver" if with_file else None,
        archive_cell_index=2 if with_file else None,
    )


@dataclass
class _Register:
    """Answer each press with the next row's cotejo window, and each document once it is let through."""

    let_through: asyncio.Event = field(default_factory=asyncio.Event)
    presses: int = 0
    asked_for: list[str] = field(default_factory=list)

    async def serve(self, route: Route) -> None:
        request = route.request
        documents = {cotejo_document_url(_ORIGIN, csv): csv for csv in _CSVS}
        if request.method == "POST":
            address = f"{_ORIGIN}{COTEJO_PATH_PREFIX}?COMPLETA=SI&ORIGEN=D&CSV={_CSVS[self.presses]}"
            self.presses += 1
            await route.fulfill(json={"rs": [["script", [f"window.open({json.dumps(address)})"]]]})
        elif request.url == LISTING_URL:
            await route.fulfill(content_type="text/html", body=_PAGE)
        elif request.url in documents:
            self.asked_for.append(documents[request.url])
            await self.let_through.wait()
            await route.fulfill(content_type=PDF_MIME_TYPE, body=_receipt(documents[request.url]))
        else:
            await route.fulfill(content_type="text/html", body="<html><body>cotejo</body></html>")


async def _until(holds: Callable[[], bool]) -> None:
    for _ in range(2000):
        if holds():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the browser never got there")


@pytest.mark.parametrize("through_engine", [True, False], ids=["engine", "pointer"])
def test_the_form_gives_the_next_addresses_while_earlier_documents_are_still_being_fetched(
    through_engine: bool,
) -> None:
    async def run() -> None:
        register = _Register()
        page_opening = asyncio.Lock()
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                context = await browser.new_context()
                await context.route("**/*", register.serve)
                page = await context.new_page()
                await page.goto(LISTING_URL)
                downloads: list[asyncio.Task[tuple[FiledDeclaracionArtefact, bytes]]] = []
                for expediente, csv in zip(_EXPEDIENTES, _CSVS, strict=True):
                    async with page_opening:
                        address = await take_row_pdf_address(
                            context=context,
                            row_locator=row_locator_for_expediente(page, expediente_id=expediente),
                            declaration=_declaration(expediente),
                            cell_index=1,
                            kind="justificante_pdf",
                            read_policy=READ_GUARD_POLICY,
                            engine_page=page if through_engine else None,
                        )
                    # Each address is the row's own, though pages fetching earlier documents are open meanwhile.
                    assert str(address.url) == cotejo_document_url(_ORIGIN, csv)
                    downloads.append(
                        asyncio.create_task(
                            fetch_row_pdf_artefact(
                                context, address, read_policy=READ_GUARD_POLICY, page_opening=page_opening
                            )
                        )
                    )
                    # The document is asked for, and not answered, before the form goes on.
                    await _until(lambda csv=csv: csv in register.asked_for)
                assert not any(download.done() for download in downloads)
                register.let_through.set()
                fetched = await asyncio.gather(*downloads)
                assert [body for _, body in fetched] == [_receipt(csv) for csv in _CSVS]
                assert [artefact.sha256 for artefact, _ in fetched] == [sha256_hex(_receipt(csv)) for csv in _CSVS]
                assert len(context.pages) == 1
            finally:
                await browser.close()

    with override_settings(cadrumo_browser_form_interaction_timeout_ms=3000, cadrumo_browser_ver_click_timeout_ms=3000):
        asyncio.run(run())


def test_a_fetch_opens_no_page_while_the_form_is_watching_for_the_window_its_button_opens() -> None:
    async def run() -> None:
        register = _Register()
        register.let_through.set()
        page_opening = asyncio.Lock()
        address = RowDocumentAddress(
            kind="justificante_pdf",
            url=AnyHttpUrl(cotejo_document_url(_ORIGIN, _CSVS[0])),
            subject="a synthetic receipt",
            read_from="answer",
            address_seconds=0.0,
        )
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                context = await browser.new_context()
                await context.route("**/*", register.serve)
                opened: list[object] = []
                context.on("page", opened.append)
                async with page_opening:
                    download = asyncio.create_task(
                        fetch_row_pdf_artefact(
                            context, address, read_policy=READ_GUARD_POLICY, page_opening=page_opening
                        )
                    )
                    await asyncio.sleep(0.5)
                    assert opened == []
                    assert register.asked_for == []
                _, body = await download
                assert body == _receipt(_CSVS[0])
                assert len(opened) == 1
            finally:
                await browser.close()

    asyncio.run(run())


@dataclass
class _Documents:
    """Stand in for the fetch layer of one return: the same addresses and bytes whichever way they are asked for."""

    file_fails: bool = False
    asked: list[str] = field(default_factory=list)

    def _address(self, kind: str) -> RowDocumentAddress:
        return RowDocumentAddress(
            kind="submitted_file" if kind == "submitted_file" else "justificante_pdf",
            url=AnyHttpUrl(f"{_ORIGIN}/synthetic/{kind}"),
            subject=f"a synthetic {kind}",
            read_from="answer",
            address_seconds=0.0,
        )

    def _artefact(self, address: RowDocumentAddress) -> tuple[FiledDeclaracionArtefact, bytes]:
        if address.kind == "submitted_file" and self.file_fails:
            raise JustificanteFetchError("synthetic fetch failure")
        body = _receipt(_CSVS[0]) if address.kind == "justificante_pdf" else b"not a submitted file"
        return (
            FiledDeclaracionArtefact(
                kind=address.kind,
                source_url=address.url,
                content_type=PDF_MIME_TYPE if address.kind == "justificante_pdf" else BINARY_MIME_TYPE,
                byte_count=len(body),
                sha256=sha256_hex(body),
                captured_at=now(),
            ),
            body,
        )

    async def take_pdf(self, **asked: object) -> RowDocumentAddress:
        self.asked.append(f"take:{asked['kind']}")
        return self._address("justificante_pdf")

    async def take_file(self, **_asked: object) -> RowDocumentAddress:
        self.asked.append("take:submitted_file")
        return self._address("submitted_file")

    async def fetch(self, _context: object, address: RowDocumentAddress, **_asked: object) -> object:
        self.asked.append(f"fetch:{address.kind}")
        return self._artefact(address)

    async def capture_pdf(self, **asked: object) -> object:
        return await self.fetch(None, await self.take_pdf(**asked))

    async def capture_file(self, **asked: object) -> object:
        return await self.fetch(None, await self.take_file(**asked))

    def stand_in(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(declarations_capture, "take_row_pdf_address", self.take_pdf)
        monkeypatch.setattr(declarations_capture, "take_submitted_file_address", self.take_file)
        monkeypatch.setattr(declarations_capture, "fetch_row_pdf_artefact", self.fetch)
        monkeypatch.setattr(declarations_capture, "fetch_submitted_file_artefact", self.fetch)
        monkeypatch.setattr(declarations_capture, "capture_row_pdf_artefact", self.capture_pdf)
        monkeypatch.setattr(declarations_capture, "capture_submitted_file_artefact", self.capture_file)


_Staged = list[tuple[tuple[str, int, Period, str], FiledDeclaracionArtefact, bytes]]


def _read(
    documents: _Documents, operation: PinnedAuthorityOperation, *, apart: bool
) -> tuple[FiledDeclaracionObservation, _Staged]:
    """Read one return in place or with its downloads apart; return it with what it staged, in order."""
    staged: _Staged = []

    def stage(
        key: tuple[str, int, Period, str], artefact: FiledDeclaracionArtefact, body: bytes
    ) -> FiledDeclaracionArtefact:
        staged.append((key, artefact, body))
        return artefact

    declaration = _declaration(_EXPEDIENTES[0], with_file=True)
    row_locator = cast(Locator, object())
    page = cast(Page, SimpleNamespace(url=LISTING_URL))
    context = cast(BrowserContext, object())

    async def run() -> FiledDeclaracionObservation:
        if not apart:
            return await capture_filed_declaration_observation_from_row(
                offline_aeat_session(),
                declaration,
                registry_snapshot=None,
                operation=operation,
                artefact_sink=stage,
                row_locator=row_locator,
                page=page,
                context=context,
            )
        taken = await take_filed_declaration_documents_from_row(
            offline_aeat_session(),
            declaration,
            registry_snapshot=None,
            operation=operation,
            page_opening=asyncio.Lock(),
            row_locator=row_locator,
            page=page,
            context=context,
        )
        # Nothing is fetched, and nothing staged, while the form is giving addresses.
        assert [asked for asked in documents.asked if asked.startswith("fetch:")] == []
        assert staged == []
        return await taken.download(artefact_sink=stage)

    return asyncio.run(run()), staged


def _said(
    observation: FiledDeclaracionObservation, staged: _Staged
) -> tuple[str, list[tuple[str, str, str]], list[tuple[tuple[str, int, Period, str], str, str, bytes]]]:
    return (
        observation.model_dump_json(exclude={"artefacts"}),
        [(artefact.kind, str(artefact.source_url), artefact.sha256) for artefact in observation.artefacts],
        [(key, artefact.kind, artefact.sha256, body) for key, artefact, body in staged],
    )


def test_a_return_downloaded_apart_reads_and_stages_as_the_one_downloaded_in_place(
    monkeypatch: pytest.MonkeyPatch, authority_operation: PinnedAuthorityOperation
) -> None:
    in_place, apart = _Documents(), _Documents()
    in_place.stand_in(monkeypatch)
    expected = _said(*_read(in_place, authority_operation, apart=False))
    apart.stand_in(monkeypatch)

    read = _said(*_read(apart, authority_operation, apart=True))

    assert read == expected
    assert [kind for _, kind, _, _ in read[2]] == ["register_row", "justificante_pdf", "submitted_file"]
    # The form gives every address before the first document is fetched.
    assert apart.asked == [
        "take:justificante_pdf",
        "take:submitted_file",
        "fetch:justificante_pdf",
        "fetch:submitted_file",
    ]


def test_a_file_that_cannot_be_downloaded_apart_fails_the_download_so_the_return_is_taken_again_on_the_form(
    monkeypatch: pytest.MonkeyPatch, authority_operation: PinnedAuthorityOperation
) -> None:
    documents = _Documents(file_fails=True)
    documents.stand_in(monkeypatch)

    with pytest.raises(JustificanteFetchError):
        _read(documents, authority_operation, apart=True)

    # Read in place, the same failure is noted on the return, which is what the form's second reading reports.
    in_place, _ = _read(documents, authority_operation, apart=False)
    assert in_place.metadata["submitted_file_capture_error"] == "synthetic fetch failure"
