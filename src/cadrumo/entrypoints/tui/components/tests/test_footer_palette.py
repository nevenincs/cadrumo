"""A key row wider than the terminal ends cleanly instead of running under the palette key."""

from __future__ import annotations

from typing import ClassVar, override

import pytest
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import Footer

from ..theme import BASE_CSS

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_KEYS = ("f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10")


class _KeyRowApp(App[None]):
    """Nine described keys and the palette key, more than a narrow footer holds."""

    CSS = BASE_CSS
    BINDINGS: ClassVar = [Binding(key, f"app.notify('{key}')", f"Action {key}") for key in _KEYS]

    @override
    def compose(self) -> ComposeResult:
        yield Footer(compact=True)


_COMPOSE_PAUSES = 50


async def _footer_row(width: int) -> str:
    app = _KeyRowApp()
    async with app.run_test(size=(width, 4)) as pilot:
        footer = app.query_one(Footer)
        # The footer composes its keys only after the screen publishes its
        # bindings, which it schedules after a refresh; one pause can land
        # before that and render an empty row.
        for _ in range(_COMPOSE_PAUSES):
            await pilot.pause()
            if footer.children:
                break
        assert footer.children, f"the footer composed no keys within {_COMPOSE_PAUSES} pauses"
        await pilot.pause()
        strips = app.screen._compositor.render_strips()
        return strips[-1].text.rstrip()


@pytest.mark.asyncio
async def test_a_narrow_footer_shows_a_clean_start_of_the_full_key_row() -> None:
    full = await _footer_row(240)
    narrow = await _footer_row(60)

    assert "palette" in full, "the wide row carries the palette key, so the narrow one proves something"
    assert full.startswith(narrow), (narrow, full)
