"""One loaded register form answers many searches, and a doubtful answer is asked again.

Loading the form is what makes a sync slow, so the register keeps it open. The
risk that buys is a search reading the rows of the one before it. These tests
run the real walk and the real availability read in a real browser against a
page that behaves like the ZK form: it posts events to its own application and
changes only when, and as, the server answers.
"""

from __future__ import annotations

import asyncio

import pytest
from playwright.async_api import Error as PlaywrightError

from ......domain.calculations.registry.authority import bundled_indexed_authority
from ..declarations import DeclaracionesRegisterSession
from ..declarations_diagnostics import click_obstacle, impersonal_words
from ..errors import SedeNavigationError
from .declarations_register_test_support import offline_aeat_session
from .zk_register_fake import YEAR as _YEAR
from .zk_register_fake import FakeRegister as _Register
from .zk_register_fake import browser_page as _browser_page

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]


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
