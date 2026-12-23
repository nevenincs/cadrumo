"""One loaded register form answers many searches, and a doubtful answer is asked again.

Loading the form is what makes a sync slow, so the register keeps it open. The
risk that buys is a search reading the rows of the one before it. These tests
run the real walk and the real availability read in a real browser against a
page that behaves like the ZK form: it posts events to its own application and
changes only when, and as, the server answers.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, Route, async_playwright

from ......core.config import override_settings
from ......domain.calculations.registry.authority import bundled_indexed_authority
from ......domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..declarations import DeclaracionesRegisterSession, read_register_availability
from ..declarations_diagnostics import click_obstacle, impersonal_words
from ..errors import SedeNavigationError
from .declarations_register_test_support import offline_aeat_session

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

_YEAR = filing_year_envelope().horizon
_EMPTY = "No se han encontrado resultados para la consulta realizada."

_FORM = """<!doctype html><html><body>
<div id="complaint" class="z-messagebox-window" style="display:none;position:fixed;inset:0">El modelo no corresponde a PERSON NAME 00000000T</div>
<div><span>Modelo (*)</span><input class="z-combobox-input" id="modelo"><a class="z-combobox-button" href="#">v</a></div>
<div id="modelos" class="z-combobox-popup" style="display:none">%(modelos)s</div>
<div><span>Ejercicio (*)</span><input class="z-combobox-input" id="ejercicio"><a class="z-combobox-button" href="#">v</a></div>
<div id="years" class="z-combobox-popup" style="display:none"></div>
<button class="z-button">Buscar</button>
<div class="z-listbox" id="grid"></div>
<script>
  const el = (id) => document.getElementById(id);
  async function post(event) {
    const reply = await fetch("../events", {method: "POST", body: JSON.stringify(event)});
    if (!reply.ok) return;
    const answer = await reply.json();
    if (answer.close) document.querySelectorAll(".z-combobox-button").forEach((b) => b.remove());
    if (answer.years) el("years").innerHTML = answer.years
      .map((y) => `<div class="z-comboitem-text">${y}</div>`).join("");
    if (answer.rows !== undefined) el("grid").innerHTML = answer.rows;
    if (answer.complaint) el("complaint").style.display = "block";
  }
  // The button opens a closed list and closes an open one; only one list is open at a time.
  function toggle(list) {
    for (const popup of document.querySelectorAll(".z-combobox-popup")) {
      popup.style.display = popup === list && popup.style.display === "none" ? "block" : "none";
    }
  }
  document.addEventListener("click", (click) => {
    const button = click.target.closest(".z-combobox-button");
    if (button) toggle(button.parentElement.nextElementSibling);
    const option = click.target.closest(".z-comboitem-text");
    if (option) {
      toggle(null);
      const isYear = option.parentElement.id === "years";
      el(isYear ? "ejercicio" : "modelo").value = option.textContent;
      if (!isYear) post({modelo: option.textContent.split(" ")[0]});
    }
    if (click.target.closest("button")) {
      post({search: [el("modelo").value.split(" ")[0], Number(el("ejercicio").value)]});
    }
  });
</script></body></html>"""


def _rows(expedientes: tuple[str, ...]) -> str:
    if not expedientes:
        return f'<div class="z-listitem"><div class="z-listcell">{_EMPTY}</div></div>'
    return "".join(
        '<div class="z-listitem">'
        + "".join(
            f'<div class="z-listcell">{text}</div>'
            for text in ("", "", "", expediente, "0A", "ALTA", f"01/02/{_YEAR} 10:00:00", "Ver", "Ver")
        )
        + "</div>"
        for expediente in expedientes
    )


@dataclass
class _Register:
    """A register that holds ``filed`` and answers the searches listed in ``trouble`` badly, once each."""

    filed: Mapping[tuple[str, int], tuple[str, ...]]
    modelos: tuple[str, ...] = ("100", "303")
    years: tuple[int, ...] = (_YEAR, _YEAR - 1, _YEAR - 2)
    trouble: dict[tuple[str, int], str] = field(default_factory=dict)
    refuses: tuple[str, ...] = ()
    yearless: tuple[str, ...] = ()
    form_loads: int = 0
    searches: list[tuple[str, int]] = field(default_factory=list)

    async def serve(self, route: Route) -> None:
        """Answer one browser request."""
        request = route.request
        if request.is_navigation_request():
            self.form_loads += 1
            options = "".join(f'<div class="z-comboitem-text">{code} - FORM</div>' for code in self.modelos)
            await route.fulfill(content_type="text/html", body=_FORM % {"modelos": options})
            return
        if request.method != "POST":
            await route.fulfill(status=204, body="")
            return
        event = json.loads(request.post_data or "{}")
        if event.get("modelo") in self.yearless:
            await route.fulfill(json={"close": True})
            return
        if "modelo" in event:
            await route.fulfill(json={"years": self.years})
            return
        pair = (event["search"][0], event["search"][1])
        self.searches.append(pair)
        trouble = self.trouble.pop(pair, None)
        if trouble == "refused":
            await route.fulfill(status=500, body="")
        elif trouble == "complaint" or pair[0] in self.refuses:
            await route.fulfill(json={"complaint": True})
        elif trouble == "previous rows":
            await route.fulfill(json={"rows": _rows(self.filed[self.searches[-2]])})
        else:
            await route.fulfill(json={"rows": _rows(self.filed.get(pair, ()))})


@asynccontextmanager
async def _browser_page(register: _Register) -> AsyncGenerator[Page]:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await (await browser.new_context()).new_page()
            await page.route("**/*", register.serve)
            with override_settings(
                cadrumo_browser_form_interaction_timeout_ms=3000, cadrumo_browser_buscar_settle_ms=300
            ):
                yield page
        finally:
            await browser.close()


async def _walk(register: _Register, *pairs: tuple[str, int]) -> list[tuple[str, ...]]:
    async with _browser_page(register) as page:
        with bundled_indexed_authority().operation() as operation:
            session = DeclaracionesRegisterSession(offline_aeat_session(), page, page.context, operation=operation)
            return [
                tuple(row.expediente_id for row in await session.walk(modelo=modelo, ejercicio=ejercicio))
                for modelo, ejercicio in pairs
            ]


_FILED = {
    ("303", _YEAR): (f"{_YEAR}30300000001A", f"{_YEAR}30300000002B"),
    ("303", _YEAR - 1): (f"{_YEAR - 1}30300000001C",),
    ("100", _YEAR - 1): (f"{_YEAR - 1}10000000001D",),
}


def test_one_form_answers_every_search_with_its_own_rows() -> None:
    register = _Register(_FILED)
    pairs = (("303", _YEAR), ("303", _YEAR - 1), ("303", _YEAR - 2), ("100", _YEAR), ("100", _YEAR - 1))

    answers = asyncio.run(_walk(register, *pairs))

    assert answers == [_FILED.get(pair, ()) for pair in pairs]
    assert register.form_loads == 1
    assert register.searches == list(pairs)


@pytest.mark.parametrize("trouble", ["refused", "complaint", "previous rows"])
def test_an_answer_that_is_not_the_searchs_own_is_asked_again_on_a_new_form(trouble: str) -> None:
    register = _Register(_FILED, trouble={("303", _YEAR - 1): trouble})

    answers = asyncio.run(_walk(register, ("303", _YEAR), ("303", _YEAR - 1)))

    assert answers == [_FILED[("303", _YEAR)], _FILED[("303", _YEAR - 1)]]
    assert register.form_loads == 2


def test_the_availability_read_counts_what_the_register_holds() -> None:
    register = _Register(_FILED, modelos=("036", "100", "303"))
    progress: list[tuple[int, int]] = []

    async def read_progress(completed: int, total: int) -> None:
        progress.append((completed, total))

    async def read():
        async with _browser_page(register) as page:
            return await read_register_availability(
                page,
                search_timeout_ms=10_000,
                modelos={"100", "303"},
                ask=lambda _modelo, ejercicio: ejercicio >= _YEAR - 1,
                on_modelo_read=read_progress,
            )

    report = asyncio.run(read())

    assert report.answered_pairs == (
        ("100", _YEAR, 0),
        ("100", _YEAR - 1, 1),
        ("303", _YEAR, 2),
        ("303", _YEAR - 1, 1),
    )
    assert {item.modelo: item.ejercicios for item in report.items} == {
        "036": (),
        "100": register.years,
        "303": register.years,
    }
    assert register.form_loads == 1
    assert progress == [(1, 2), (2, 2)]


def _read_all(register: _Register):
    async def read():
        async with _browser_page(register) as page:
            return await read_register_availability(
                page, search_timeout_ms=10_000, ask=lambda _modelo, _ejercicio: True
            )

    return asyncio.run(read())


def test_a_modelo_whose_years_cannot_be_read_is_named_and_does_not_spoil_the_next() -> None:
    report = _read_all(_Register(_FILED, modelos=("036", "303"), years=(_YEAR,), yearless=("036",)))

    assert [(item.modelo, item.years_read) for item in report.items] == [("036", False), ("303", True)]
    assert report.answered_pairs == (("303", _YEAR, 2),)


def test_a_form_that_stops_working_part_way_keeps_what_it_answered() -> None:
    broken = ("036", "100", "111")
    register = _Register(_FILED, modelos=("303", *broken, "190"), years=(_YEAR,), yearless=broken)

    report = _read_all(register)

    assert report.answered_pairs == (("303", _YEAR, 2),)
    assert [(item.modelo, item.years_read) for item in report.items] == [
        ("303", True),
        *((modelo, False) for modelo in (*broken, "190")),
    ]


def test_a_form_that_gives_no_years_at_all_fails_the_read() -> None:
    register = _Register(_FILED, modelos=("036", "100", "111", "303"), yearless=("036", "100", "111", "303"))

    with pytest.raises(SedeNavigationError):
        _read_all(register)

    assert register.form_loads < len(register.modelos) + 1


def test_a_blocked_click_is_explained_by_what_covers_it_and_never_by_its_text() -> None:
    async def blocked() -> str:
        async with _browser_page(_Register({})) as page:
            await page.set_content(
                '<button>Buscar</button><div id="notice" class="modal show" title="PERSON NAME" '
                'style="position:fixed;inset:0">PERSON NAME</div>'
            )
            with pytest.raises(PlaywrightError) as refused:
                await page.get_by_role("button").click(timeout=500)
            return click_obstacle(refused.value)

    assert asyncio.run(blocked()) == "covered by div id='notice' class='modal show'"


def test_a_sweep_stops_driving_a_form_that_no_longer_works() -> None:
    register = _Register(_FILED, modelos=("036", "303"), years=(_YEAR,), yearless=("036",))

    async def sweep() -> tuple[list[int], int]:
        async with _browser_page(register) as page:
            with bundled_indexed_authority().operation() as operation:
                session = DeclaracionesRegisterSession(offline_aeat_session(), page, page.context, operation=operation)
                loads: list[int] = []
                for _ in range(6):
                    with pytest.raises(SedeNavigationError):
                        await session.walk(modelo="036", ejercicio=_YEAR)
                    loads.append(register.form_loads)
                with pytest.raises(SedeNavigationError):
                    await session.walk(modelo="303", ejercicio=_YEAR)
                return loads, register.form_loads

    loads, after = asyncio.run(sweep())

    assert loads == [1, 2, 3, 4, 4, 4]
    assert after == 4


def test_modelos_the_form_does_not_offer_never_stop_a_sweep() -> None:
    register = _Register(_FILED, modelos=("303",), years=(_YEAR,))

    async def sweep() -> int:
        async with _browser_page(register) as page:
            with bundled_indexed_authority().operation() as operation:
                session = DeclaracionesRegisterSession(offline_aeat_session(), page, page.context, operation=operation)
                for _ in range(5):
                    with pytest.raises(SedeNavigationError):
                        await session.walk(modelo="036", ejercicio=_YEAR)
                return len(await session.walk(modelo="303", ejercicio=_YEAR))

    assert asyncio.run(sweep()) == 2


def test_a_search_answered_with_a_message_is_unanswered_and_does_not_spoil_the_next_modelo() -> None:
    register = _Register(_FILED, modelos=("184", "303"), years=(_YEAR, _YEAR - 1), refuses=("184",))

    report = _read_all(register)

    assert [(item.modelo, item.years_read) for item in report.items] == [("184", True), ("303", True)]
    assert report.answered_pairs == (
        ("184", _YEAR, None),
        ("184", _YEAR - 1, None),
        ("303", _YEAR, 2),
        ("303", _YEAR - 1, 1),
    )


def test_messages_about_one_modelo_never_stop_a_sweep() -> None:
    register = _Register(_FILED, modelos=("184", "303"), years=(_YEAR,), refuses=("184",))

    async def sweep() -> int:
        async with _browser_page(register) as page:
            with bundled_indexed_authority().operation() as operation:
                session = DeclaracionesRegisterSession(offline_aeat_session(), page, page.context, operation=operation)
                for _ in range(5):
                    with pytest.raises(SedeNavigationError):
                        await session.walk(modelo="184", ejercicio=_YEAR)
                return len(await session.walk(modelo="303", ejercicio=_YEAR))

    assert asyncio.run(sweep()) == 2


def test_a_page_message_is_recorded_without_names_or_numbers() -> None:
    message = "El modelo no corresponde a PERSON NAME, con NIF 00000000T. Consulte Ana Pérez la ayuda."

    assert impersonal_words(message) == "_ modelo no corresponde a _ con _ la ayuda."
