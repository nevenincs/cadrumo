"""The command palette narrows its list for typed characters and for pasted text."""

from __future__ import annotations

import pytest
from textual import events
from textual.app import App
from textual.command import CommandList, CommandPalette
from textual.widgets import Input

from ....application.search.workbench import WorkbenchSearchService
from ....core.config import override_settings
from ....core.i18n.render import tr
from ..navigation import TuiActionCandidateV1
from ..search import WorkbenchCommandProviderV1, WorkbenchSearchProviderV1
from .settling import settle
from .test_search import SearchHostApp, _catalogue, _document

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_DIAGNOSTICS = TuiActionCandidateV1(
    action_candidate_id="ledger.tool.categorisation.diagnostics",
    destination="workbench.ledger",
    label_key="tui.ledger.categorisation.tool.diagnostics",
)
_COUNTERPARTIES = TuiActionCandidateV1(
    action_candidate_id="operator.ledger.counterparty.filing_name",
    destination="workbench.ledger",
    label_key="tui.ledger.categorisation.tool.counterparties",
)


class PaletteApp(SearchHostApp):
    """The search host with the same palette providers the workbench root registers."""

    COMMANDS = App.COMMANDS | {WorkbenchSearchProviderV1, WorkbenchCommandProviderV1}


def _app() -> SearchHostApp:
    return PaletteApp(
        service=WorkbenchSearchService([_document()]), catalogue=_catalogue(actions=(_DIAGNOSTICS, _COUNTERPARTIES))
    )


async def _visible(pilot) -> list[str]:
    await settle(pilot)
    await pilot.pause(0.5)
    palette = pilot.app.screen
    assert isinstance(palette, CommandPalette)
    listing = palette.query_one(CommandList)
    texts: list[str] = []
    for index in range(listing.option_count):
        prompt = listing.get_option_at_index(index).prompt
        texts.append(getattr(prompt, "plain", str(prompt)))
    return texts


async def _open(pilot) -> None:
    await pilot.press("ctrl+p")
    await settle(pilot)
    assert isinstance(pilot.app.screen, CommandPalette)
    assert pilot.app.screen.query_one(Input).has_focus


async def _enter(pilot, text: str, *, paste: bool) -> list[str]:
    await _open(pilot)
    if paste:
        pilot.app.screen.query_one(Input).post_message(events.Paste(text))
    else:
        await pilot.press(*text)
    return await _visible(pilot)


@pytest.mark.asyncio
@pytest.mark.parametrize("paste", [False, True], ids=["typed", "pasted"])
async def test_the_palette_narrows_to_the_commands_the_text_matches(paste: bool) -> None:
    """Typing or pasting a command's name drops the commands that do not match."""
    with override_settings(cadrumo_output_language="es"):
        name = tr("tui.ledger.categorisation.tool.diagnostics")
        other = tr("tui.ledger.categorisation.tool.counterparties")
        async with _app().run_test(size=(120, 40)) as pilot:
            await _open(pilot)
            full = await _visible(pilot)
            assert any(name in text for text in full)
            assert any(other in text for text in full)
            await pilot.press("escape")
            await settle(pilot)
            shown = await _enter(pilot, name.split()[0], paste=paste)
    assert any(name in text for text in shown)
    assert not any(other in text for text in shown)
    assert len(shown) < len(full)


@pytest.mark.asyncio
@pytest.mark.parametrize("paste", [False, True], ids=["typed", "pasted"])
async def test_the_palette_matches_without_regard_to_accents(paste: bool) -> None:
    """Text without accents finds a command whose name carries them."""
    with override_settings(cadrumo_output_language="es"):
        name = tr("tui.ledger.categorisation.tool.diagnostics")
        folded = "Diagnostico"
        assert folded not in name
        async with _app().run_test(size=(120, 40)) as pilot:
            shown = await _enter(pilot, folded, paste=paste)
    assert any(name in text for text in shown)
