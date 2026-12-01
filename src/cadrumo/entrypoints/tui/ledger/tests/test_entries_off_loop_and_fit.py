"""Gates for the entry tools: every door is reached from its screen, and every screen fits.

A screen awaits a door on the event loop; the door owns its off-loop work, and
the runtime door's own tests hold that gate. Here the memory doors record which
of them the screens reached, so a tool that silently stopped calling its door
is caught.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import cast, override

import pytest
from textual.containers import VerticalScroll
from textual.pilot import Pilot
from textual.screen import Screen
from textual.widgets import Button, Collapsible, DataTable, Input, Select

from .....core.config import override_settings
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...components.dialogs import ConfirmScreen
from ...tests.frame import geometry_band
from ...tests.settling import settle
from ..controller import LedgerWorkspaceController
from ..entries_add import LedgerEntryAddScreen
from ..entries_browse import LedgerEntriesBrowseScreen
from ..entries_export import LedgerEntriesExportScreen
from ..entries_health import LedgerHealthScreen
from ..entries_reset import LedgerResetScreen
from ..entries_trace import LedgerEntryTraceScreen
from ..workspace_screen import LedgerWorkspaceScreen
from .entries_door_fixtures import (
    MemoryEntriesLedger,
    entries_controller,
    entry_id,
    served_add_form,
    synthetic_entry,
)
from .workspace_fixtures import WorkspaceHostApp

_YEAR = filing_year_envelope().horizon

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_ALL_DOORS = frozenset(
    {
        "list",
        "add",
        "remove",
        "ledger.archive",
        "ledger.stash",
        "ledger.restore",
        "ledger.exclude",
        "merge",
        "history",
        "history_typed",
        "track",
        "status",
        "check",
        "preflight",
        "reset",
        "export",
        "options",
    }
)


class _Reached(MemoryEntriesLedger):
    """A memory ledger whose doors record that a screen reached them."""

    def __init__(self, count: int) -> None:
        super().__init__(tuple(synthetic_entry(index) for index in range(count)))
        self.entered: list[str] = []

    @override
    def raise_if_configured(self, name: str) -> None:
        self.entered.append(name)
        super().raise_if_configured(name)

    @property
    def names(self) -> set[str]:
        return set(self.entered)


async def _press(pilot: Pilot[None], screen: Screen[None], button_id: str) -> None:
    screen.query_one(f"#{button_id}", Button).press()
    await settle(pilot)


async def _accept(pilot: Pilot[None]) -> None:
    dialog = pilot.app.screen
    assert isinstance(dialog, ConfirmScreen)
    dialog.query_one("#btn-confirm-accept", Button).press()
    await settle(pilot)


async def _choose(pilot: Pilot[None], screen: LedgerEntriesBrowseScreen, row: int) -> None:
    table = screen.query_one("#entries-browse", DataTable)
    table.focus()
    table.move_cursor(row=row)
    await pilot.press("enter")
    await settle(pilot)


async def _drive_browse(ledger: _Reached) -> None:
    screen = LedgerEntriesBrowseScreen(entries_controller(), ledger.doors())
    app = WorkspaceHostApp(screen)
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        await _choose(pilot, screen, 0)
        for button_id in ("entries-browse-stash", "entries-browse-restore", "entries-browse-archive"):
            await _press(pilot, screen, button_id)
            await _accept(pilot)
        await _press(pilot, screen, "entries-browse-exclude")
        await _accept(pilot)
        for row in (1, 2):
            await _choose(pilot, screen, row)
            await _press(pilot, screen, "entries-browse-mark")
        await _press(pilot, screen, "entries-browse-merge")
        await _accept(pilot)
        await _choose(pilot, screen, 0)
        await _press(pilot, screen, "entries-browse-remove")
        await _accept(pilot)
        await _choose(pilot, screen, 0)
        await _press(pilot, screen, "entries-browse-trace")
        await settle(pilot)
        trace = app.screen
        assert isinstance(trace, LedgerEntryTraceScreen)
        await _press(pilot, trace, "entries-trace-full")


async def _drive_forms(ledger: _Reached, export_path: str) -> None:
    doors = ledger.doors()
    add = LedgerEntryAddScreen(entries_controller(), doors, served_add_form())
    async with WorkspaceHostApp(add).run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        add.query_one("#entries-add-booked-date", Input).value = date(_YEAR, 3, 14).isoformat()
        add.query_one("#entries-add-amount", Input).value = "10.00"
        add.query_one("#entries-add-description", Input).value = "Synthetic"
        cast("Select[str]", add.query_one("#entries-add-direction", Select)).value = "OUTGOING"
        await _press(pilot, add, "entries-add-review")
        await _press(pilot, add, "entries-add-confirm")
    export = LedgerEntriesExportScreen(entries_controller(), doors)
    async with WorkspaceHostApp(export).run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        export.query_one("#entries-export-path", Input).value = export_path
        await _press(pilot, export, "entries-export-review")
        await _press(pilot, export, "entries-export-confirm")
    health = LedgerHealthScreen(entries_controller(), doors)
    async with WorkspaceHostApp(health).run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        cast("Select[str]", health.query_one("#entries-health-year", Select)).value = str(_YEAR)
        cast("Select[str]", health.query_one("#entries-health-period", Select)).value = "1T"
        await _press(pilot, health, "entries-health-read")
    reset = LedgerResetScreen(entries_controller(), doors)
    async with WorkspaceHostApp(reset).run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        reset.query_one("#entries-reset-reason", Input).value = "synthetic"
        await _press(pilot, reset, "entries-reset-preview-button")
        await _press(pilot, reset, "entries-reset-run")
        await _accept(pilot)


@pytest.mark.asyncio
async def test_every_entry_door_is_reached_from_its_screen(tmp_path_factory: pytest.TempPathFactory) -> None:
    ledger = _Reached(6)
    export_path = str(tmp_path_factory.mktemp("export") / "ledger.csv")
    with override_settings(cadrumo_output_language="en"):
        await _drive_browse(ledger)
        await _drive_forms(ledger, export_path)
    assert ledger.names == _ALL_DOORS


_SIZES = ((80, 24), (100, 30), (120, 40), (200, 50))
_THEMES = ("cadrumo-dark", "cadrumo-light")


def _browse(controller: LedgerWorkspaceController, ledger: MemoryEntriesLedger) -> LedgerWorkspaceScreen:
    return LedgerEntriesBrowseScreen(controller, ledger.doors())


def _trace(controller: LedgerWorkspaceController, ledger: MemoryEntriesLedger) -> LedgerWorkspaceScreen:
    return LedgerEntryTraceScreen(
        controller,
        ledger.doors(),
        transaction_id=entry_id(0),
        label=f"{date(_YEAR, 1, 1).isoformat()} · 100.00 EUR · Synthetic entry 0000",
        back_to=lambda again: LedgerEntriesBrowseScreen(again, ledger.doors()),
    )


def _add(controller: LedgerWorkspaceController, ledger: MemoryEntriesLedger) -> LedgerWorkspaceScreen:
    return LedgerEntryAddScreen(controller, ledger.doors(), served_add_form())


def _export(controller: LedgerWorkspaceController, ledger: MemoryEntriesLedger) -> LedgerWorkspaceScreen:
    return LedgerEntriesExportScreen(controller, ledger.doors())


def _health(controller: LedgerWorkspaceController, ledger: MemoryEntriesLedger) -> LedgerWorkspaceScreen:
    return LedgerHealthScreen(controller, ledger.doors())


def _reset(controller: LedgerWorkspaceController, ledger: MemoryEntriesLedger) -> LedgerWorkspaceScreen:
    return LedgerResetScreen(controller, ledger.doors())


async def _fill(pilot: Pilot[None], screen: LedgerWorkspaceScreen) -> None:
    """Bring each screen to its fullest state: findings read, preview shown, optional facts open."""
    if isinstance(screen, LedgerEntryAddScreen):
        screen.query_one("#entries-add-optional", Collapsible).collapsed = False
    elif isinstance(screen, LedgerHealthScreen):
        cast("Select[str]", screen.query_one("#entries-health-year", Select)).value = str(_YEAR)
        cast("Select[str]", screen.query_one("#entries-health-period", Select)).value = "1T"
        await _press(pilot, screen, "entries-health-read")
    elif isinstance(screen, LedgerResetScreen):
        screen.query_one("#entries-reset-reason", Input).value = "synthetic"
        await _press(pilot, screen, "entries-reset-preview-button")
    elif isinstance(screen, LedgerEntryTraceScreen):
        await _press(pilot, screen, "entries-trace-full")
    await settle(pilot)


@pytest.mark.asyncio
@pytest.mark.parametrize("theme", _THEMES)
@pytest.mark.parametrize("size", _SIZES)
@pytest.mark.parametrize("build", (_browse, _trace, _add, _export, _health, _reset))
async def test_every_entry_screen_fits_every_supported_terminal(
    build: Callable[[LedgerWorkspaceController, MemoryEntriesLedger], LedgerWorkspaceScreen],
    size: tuple[int, int],
    theme: str,
) -> None:
    ledger = MemoryEntriesLedger.with_entries(1000)
    screen = build(entries_controller(), ledger)
    app = WorkspaceHostApp(screen)
    with override_settings(cadrumo_output_language="en"):
        async with app.run_test(size=size) as pilot:
            app.theme = theme
            await settle(pilot)
            await _fill(pilot, screen)
            assert geometry_band(app, size[0]) == []
            assert all(table.max_scroll_x == 0 for table in screen.query(DataTable))
            owners = [w for w in screen.query(VerticalScroll) if w.display and w.show_vertical_scrollbar]
            assert all(owner.id == "ledger-page" for owner in owners)
