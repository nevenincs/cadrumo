"""The declarations overview keeps its door labels whole and hands the keyboard from search to the list."""

from __future__ import annotations

import pytest
from textual.screen import Screen
from textual.widgets import Button, DataTable, Input

from .....application.operator_actions.catalogue import lookup_action
from .....application.operator_actions.models import ActionReference
from .....core.config import override_settings
from ...components.cell_text import longest_word
from ...components.host import ScreenHostApp
from ...components.theme import CADRUMO_CSS_TOKENS
from ...navigation import TuiScreenContextV1
from ...tests.settling import settle
from ..controller import DeclarationsWorkspaceController
from ..models import DeclarationsWorkspaceWiringV1
from ..overview import DeclarationsOverviewScreen
from .portfolio_fixtures import portfolio_projection

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_LINE_PAD = int(CADRUMO_CSS_TOKENS["cadrumo-control-pad-x"])


def _controller() -> DeclarationsWorkspaceController:
    workspace, calendar = portfolio_projection()
    return DeclarationsWorkspaceController(
        TuiScreenContextV1(destination="workbench.declarations"),
        workspace,
        DeclarationsWorkspaceWiringV1(
            work_action=ActionReference(action_id=lookup_action("operator.modelo.work.list").action_id),
            revisions_action=ActionReference(action_id=lookup_action("operator.modelo.work.revisions").action_id),
            filing_action=ActionReference(action_id=lookup_action("operator.modelo.filing_record.list").action_id),
            calendar_projection=calendar,
            modelo_workspace_factory=lambda declaration: Screen(),
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("width", (60, 80, 140))
async def test_every_door_label_wraps_between_words_never_inside_one(width: int) -> None:
    with override_settings(cadrumo_output_language="es"):
        screen = DeclarationsOverviewScreen(_controller())
        app = ScreenHostApp(screen)
        async with app.run_test(size=(width, 60)) as pilot:
            await settle(pilot)
            buttons = tuple(screen.query_one("#declarations-links").query(Button))
            # The label pads itself inside the content box by the line pad on each side.
            room = {str(button.label): button.content_size.width - 2 * _LINE_PAD for button in buttons}
            right_edges = tuple(button.region.right for button in buttons)

    assert len(room) == 4
    assert all(edge <= width for edge in right_edges), (width, right_edges)
    for label, width_for_label in room.items():
        # Textual breaks a label only where a word is wider than the line.
        assert width_for_label >= longest_word(label), (width, label, width_for_label)


@pytest.mark.asyncio
async def test_enter_in_the_search_moves_the_keyboard_to_the_first_found_declaration() -> None:
    with override_settings(cadrumo_output_language="es"):
        screen = DeclarationsOverviewScreen(_controller())
        app = ScreenHostApp(screen)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(pilot)
            await pilot.press("/")
            await settle(pilot)
            assert app.focused is screen.query_one("#declarations-search", Input)
            await pilot.press("enter")
            await settle(pilot)
            table = screen.query_one("#declarations-list", DataTable)
            focused_table = app.focused is table
            selected = str(table.ordered_rows[table.cursor_row].key.value)
            await pilot.press("down")
            await settle(pilot)
            moved = table.cursor_row

    assert focused_table
    assert not selected.startswith("group:")
    assert moved > 0
