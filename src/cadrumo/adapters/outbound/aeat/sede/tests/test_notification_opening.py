"""An unread message's page is loaded with everything else stopped, and its control opens it with one request.

The first page here is made up. What it shows is the gate: which requests a page
can send, and that only a page equal to the expected one offers its control. The
recorded pages follow, with the buttons and fields the AEAT serves.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import override
from urllib.parse import parse_qs

import pytest
from playwright.async_api import async_playwright

from .. import notification_opening
from ..errors import SedeError, SedeNavigationError
from ..notification_opening import (
    UNREAD_MESSAGE_PAGES,
    PageForm,
    UnreadMessageControl,
    UnreadMessagePage,
    recognised_message_page,
)
from ..notifications import NotificationDocument

pytestmark = [pytest.mark.integration, pytest.mark.hex_outbound_adapter]

_MESSAGE = "2699000000001"
_PATH = "/wlpl/GNNO-JDIT/DetalleSede"
_PDF = b"%PDF-1.4 synthetic message"
_EXPECTED = UnreadMessagePage(
    forms=(PageForm(method="post", path=_PATH, fields=("accion", "ncc")),),
    control="#acceder",
    control_text="Acceder al contenido",
    action="vernotif",
)
_LOADED = [("GET", f"{_PATH}?ncc={_MESSAGE}", ""), ("GET", "/page.js", "")]
_OPENED = ("POST", f"{_PATH}?ncc={_MESSAGE}", f"accion=vernotif&ncc={_MESSAGE}")


@dataclass
class _Aeat:
    """A server that keeps every request it receives."""

    form_message: str = _MESSAGE
    script: str = ""
    press: str = "document.forms[0].submit()"
    answer: tuple[int, str, bytes] = (200, "application/pdf", _PDF)
    body: str | None = None
    port: int = 0
    received: list[tuple[str, str, str]] = field(default_factory=list)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}{_PATH}?ncc={_MESSAGE}"

    def page(self) -> bytes:
        if self.body is not None:
            return f'<!doctype html><meta charset="utf-8"><script src="/page.js"></script>{self.body}'.encode()
        return f"""<!doctype html><html><head><script src="/page.js"></script></head><body>
        <form method="post" action="{_PATH}?ncc={_MESSAGE}">
        <input type="hidden" name="accion" value="vernotif">
        <input type="hidden" name="ncc" value="{self.form_message}"></form>
        <a id="acceder" href="#" onclick="{self.press};return false">Acceder al contenido</a>
        <script>{self.script}</script></body></html>""".encode()


@contextmanager
def _served(aeat: _Aeat) -> Generator[_Aeat]:
    class Handler(BaseHTTPRequestHandler):
        def _answer(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            aeat.received.append(("GET", self.path, ""))
            if self.path.startswith(_PATH):
                self._answer(200, "text/html", aeat.page())
            else:
                self._answer(200, "text/javascript", b"")

        def do_POST(self) -> None:
            sent = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()
            aeat.received.append(("POST", self.path, sent))
            self._answer(*aeat.answer)

        @override
        def log_message(self, format: str, *args: object) -> None:
            del format, args

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    aeat.port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield aeat
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture(autouse=True)
def _a_page_on_this_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notification_opening, "assert_notifications_read_landing", lambda _url: None)
    monkeypatch.setattr(notification_opening, "_SEND_TIMEOUT_SECONDS", 1)


async def _use(
    aeat: _Aeat, monkeypatch: pytest.MonkeyPatch, *, presses: int, known: tuple[UnreadMessagePage, ...] = (_EXPECTED,)
) -> list[NotificationDocument | None] | None:
    """Load the page, press its control ``presses`` times; ``None`` when the page is not recognised."""
    monkeypatch.setattr(notification_opening, "notification_detail_url", lambda _id: aeat.url)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            context = await browser.new_context()
            async with recognised_message_page(context, _MESSAGE, known=known) as control:
                if control is None:
                    return None
                assert isinstance(control, UnreadMessageControl)
                await asyncio.sleep(0.3)
                return [await control.press() for _ in range(presses)]
        finally:
            await browser.close()


def test_loading_the_page_lets_nothing_open_the_message(monkeypatch: pytest.MonkeyPatch) -> None:
    eager = (
        "window.onload=()=>{fetch(location.href,{method:'POST',body:new URLSearchParams({accion:'vernotif',ncc:'"
        + _MESSAGE
        + "'})});new Image().src='/open?accion=vernotif';window.open('/other');document.forms[0].submit()}"
    )
    with _served(_Aeat(script=eager)) as aeat:
        assert asyncio.run(_use(aeat, monkeypatch, presses=0)) == []

    assert aeat.received == _LOADED


@pytest.mark.parametrize(
    "press", ("document.forms[0].submit()", "document.forms[0].target='_blank';document.forms[0].submit()")
)
def test_pressing_sends_one_request_and_returns_the_pdf(press: str, monkeypatch: pytest.MonkeyPatch) -> None:
    with _served(_Aeat(press=f"{press};{press}")) as aeat:
        pressed = asyncio.run(_use(aeat, monkeypatch, presses=1))

    assert pressed is not None and pressed[0] is not None
    assert (pressed[0].certificado_id, pressed[0].pdf_bytes) == (_MESSAGE, _PDF)
    assert aeat.received == [*_LOADED, _OPENED]


def test_a_control_is_not_pressed_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    with _served(_Aeat()) as aeat, pytest.raises(SedeNavigationError):
        asyncio.run(_use(aeat, monkeypatch, presses=2))

    assert aeat.received == [*_LOADED, _OPENED]


def test_an_answer_without_a_pdf_is_an_error_and_is_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    with (
        _served(_Aeat(answer=(200, "text/html", b"<p>Firme la comparecencia</p>"))) as aeat,
        pytest.raises(SedeError),
    ):
        asyncio.run(_use(aeat, monkeypatch, presses=1))

    assert aeat.received == [*_LOADED, _OPENED]


@pytest.mark.parametrize("aeat", (_Aeat(form_message="2699000000002"), _Aeat(press="void 0")))
def test_a_control_that_would_send_anything_else_sends_nothing(aeat: _Aeat, monkeypatch: pytest.MonkeyPatch) -> None:
    with _served(aeat):
        assert asyncio.run(_use(aeat, monkeypatch, presses=1)) == [None]

    assert aeat.received == _LOADED


@pytest.mark.parametrize(
    "expected",
    (
        replace(_EXPECTED, forms=()),
        replace(_EXPECTED, forms=(PageForm(method="post", path=_PATH, fields=("accion", "firma", "ncc")),)),
        replace(_EXPECTED, control="#firmar"),
        replace(_EXPECTED, control_text="Firmar"),
    ),
)
def test_a_page_that_differs_offers_no_control(expected: UnreadMessagePage, monkeypatch: pytest.MonkeyPatch) -> None:
    with _served(_Aeat()) as aeat:
        assert asyncio.run(_use(aeat, monkeypatch, presses=1, known=(expected,))) is None

    assert aeat.received == _LOADED


def _button(kind: str, name: str, says: str) -> str:
    return f'<input type="{kind}" name="{name}" id="{name}" value="{says}">'


def _recorded(action: str, *buttons: str, more: str = "") -> str:
    """Return a page as the AEAT serves it, with its form of hidden fields and buttons."""
    return (
        f'<form id="boton" method="post" action="{_PATH}"><input type="hidden" name="accion" value="{action}">'
        f"{more}{''.join(buttons)}</form>"
    )


_NCC = f'<input type="hidden" name="ncc" value="{_MESSAGE}">'
_BACK = _button("button", "boton_volver", "Volver")
_NOTIFIED = _recorded(
    "vernotif",
    _button("submit", "boton_notificacion", "Ver notificación"),
    _button("button", "boton_acuse", "Ver acuse"),
    _button("button", "boton_cita_not", "Solicitar asistencia y cita"),
    _BACK,
    more=_NCC,
)
_COMMUNICATION = _recorded("vercom", _button("submit", "boton_comunicacion", "Ver comunicación"), _BACK, more=_NCC)
_SIGNATURE = _recorded(
    "firma",
    _BACK,
    *(f'<input type="hidden" name="{name}">' for name in ("FIRNIF", "FIRNOMBRE", "FIR")),
    _button("submit", "FirmayEnvia_1", "Firmar Enviar"),
)


@pytest.mark.parametrize(("body", "action"), ((_NOTIFIED, "vernotif"), (_COMMUNICATION, "vercom")))
def test_a_recorded_page_opens_its_message_with_its_own_button(
    body: str, action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _served(_Aeat(body=body)) as aeat:
        pressed = asyncio.run(_use(aeat, monkeypatch, presses=1, known=UNREAD_MESSAGE_PAGES))

    assert pressed is not None and pressed[0] is not None
    assert pressed[0].pdf_bytes == _PDF
    assert [sent[:2] for sent in aeat.received] == [*(loaded[:2] for loaded in _LOADED), ("POST", _PATH)]
    fields = parse_qs(aeat.received[-1][2])
    assert (fields["accion"], fields["ncc"]) == ([action], [_MESSAGE])


@pytest.mark.parametrize(
    "body",
    (
        _SIGNATURE,
        _NOTIFIED.replace('name="ncc"', 'name="FIR"'),
        _NOTIFIED.replace("Ver notificación", "Firmar Enviar"),
        _NOTIFIED + _COMMUNICATION,
    ),
)
def test_a_page_that_asks_for_a_signature_or_differs_is_left_alone(body: str, monkeypatch: pytest.MonkeyPatch) -> None:
    with _served(_Aeat(body=body)) as aeat:
        assert asyncio.run(_use(aeat, monkeypatch, presses=1, known=UNREAD_MESSAGE_PAGES)) is None

    assert aeat.received == _LOADED


@pytest.mark.parametrize("body", (_NOTIFIED.replace("vernotif", "vercom"), _COMMUNICATION.replace("vercom", "firma")))
def test_a_recorded_button_sends_only_its_own_action(body: str, monkeypatch: pytest.MonkeyPatch) -> None:
    with _served(_Aeat(body=body)) as aeat:
        assert asyncio.run(_use(aeat, monkeypatch, presses=1, known=UNREAD_MESSAGE_PAGES)) == [None]

    assert aeat.received == _LOADED
