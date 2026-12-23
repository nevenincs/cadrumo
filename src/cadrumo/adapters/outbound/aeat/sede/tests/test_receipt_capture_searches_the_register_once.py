"""Capturing one return's receipt searches the register once at most.

The form that listed the row already shows it, so its receipt is reached with
no further search. A row known from the stored register reading is searched
once, by the page's own engine, to bring its button onto the form.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from ......application.live.expedientes_ports import ExpedientesDeclaration
from ......core.period import Period
from ......domain.calculations.registry.authority import bundled_indexed_authority
from .. import declarations as module
from ..declarations import DeclaracionesRegisterSession
from .declarations_register_test_support import offline_aeat_session
from .zk_register_fake import YEAR, FakeRegister, browser_page

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

_MODELO = "100"
_EXPEDIENTE = f"{YEAR}10000000001A"


def _stored_row() -> ExpedientesDeclaration:
    """Return the row as the stored register reading keeps it."""
    return ExpedientesDeclaration(
        modelo=_MODELO,
        ejercicio=YEAR,
        period=Period.from_year_and_code(YEAR, "0A"),
        expediente_id=_EXPEDIENTE,
        estado="ALTA",
        presented_at=datetime(YEAR, 2, 1, 10, tzinfo=UTC),
        justificante_link_text="Ver",
        justificante_cell_index=7,
    )


def _capture(monkeypatch: pytest.MonkeyPatch, *, listed_first: bool) -> tuple[FakeRegister, list[str]]:
    """Capture the row's receipt on a register that asks through the engine; return what the register saw."""
    register = FakeRegister(filed={(_MODELO, YEAR): (_EXPEDIENTE,)})
    fetched: list[str] = []

    async def receipt(**asked: object) -> tuple[str, bytes]:
        declaration = asked["declaration"]
        assert isinstance(declaration, ExpedientesDeclaration)
        assert asked["engine_page"] is not None
        fetched.append(declaration.expediente_id)
        return "artefact", b"synthetic receipt"

    async def on_screen(*_args: object, **_asked: object) -> bool:
        raise AssertionError("the form on screen was searched")

    monkeypatch.setattr(module, "capture_row_pdf_artefact", receipt)
    monkeypatch.setattr(module, "drive_search", on_screen)

    async def run() -> None:
        async with browser_page(register) as page:
            with bundled_indexed_authority().operation() as operation:
                session = DeclaracionesRegisterSession(
                    offline_aeat_session(), page, page.context, operation=operation, through_engine=True
                )
                row = _stored_row()
                if listed_first:
                    (row,) = await session.walk(modelo=_MODELO, ejercicio=YEAR)
                await session.capture_justificante(row)

    asyncio.run(run())
    return register, fetched


def test_the_form_that_listed_the_row_reaches_its_receipt_without_another_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register, fetched = _capture(monkeypatch, listed_first=True)

    assert register.searches == [(_MODELO, YEAR)]
    assert fetched == [_EXPEDIENTE]


def test_a_row_known_from_the_stored_reading_is_searched_once_by_the_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    register, fetched = _capture(monkeypatch, listed_first=False)

    assert register.searches == [(_MODELO, YEAR)]
    assert register.form_loads == 1
    assert fetched == [_EXPEDIENTE]
