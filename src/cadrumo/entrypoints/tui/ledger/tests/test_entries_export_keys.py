"""Export entries takes Enter as the review, browses for the folder, and offers the served filing years."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest
from textual.widgets import Button, DirectoryTree, Input, Select, Static

from .....application.ledger.period_options import LedgerPeriodsQuery
from .....application.operations.public_period import PublicPeriod
from .....core.config import override_settings
from .....core.i18n.render import tr
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...tests.settling import settle, settle_until
from ..entries_export import LedgerEntriesExportScreen
from ..models import LedgerFlowState
from .entries_door_fixtures import ENTRIES_REFUSAL_KEY, MemoryEntriesLedger, entries_controller
from .workspace_fixtures import WorkspaceHostApp

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


@pytest.mark.asyncio
async def test_enter_in_the_destination_stages_the_review_and_offers_the_confirmation(tmp_path: Path) -> None:
    ledger = MemoryEntriesLedger.with_entries(1)
    screen = LedgerEntriesExportScreen(entries_controller(), ledger.doors())
    async with WorkspaceHostApp(screen).run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        field = screen.query_one("#entries-export-path", Input)
        assert screen.focused is field
        field.value = str(tmp_path / "apuntes.csv")
        await pilot.press("enter")
        await settle(pilot)
        state = screen.flow_state
        staged = screen.staged
        confirm = screen.query_one("#entries-export-confirm", Button)
        confirm_ready = not confirm.disabled and screen.focused is confirm

    assert state is LedgerFlowState.CONFIRMING
    assert staged is not None
    assert staged.output_path == str(tmp_path / "apuntes.csv")
    assert confirm_ready
    assert ledger.requested("export") == []


@pytest.mark.asyncio
async def test_enter_with_no_destination_says_why_and_stays_in_the_form() -> None:
    ledger = MemoryEntriesLedger.with_entries(1)
    with override_settings(cadrumo_output_language="es"):
        screen = LedgerEntriesExportScreen(entries_controller(), ledger.doors())
        async with WorkspaceHostApp(screen).run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            await pilot.press("enter")
            await settle(pilot)
            state = screen.flow_state
            refusal = str(screen.query_one("#ledger-refusal", Static).render())
        expected = tr("tui.ledger.entry_tools.export.path_invalid")

    assert state is LedgerFlowState.EDITING
    assert refusal == expected


@pytest.mark.asyncio
async def test_a_browsed_folder_keeps_the_typed_file_name_and_a_browsed_file_is_taken_whole(tmp_path: Path) -> None:
    folder = tmp_path / "exports"
    folder.mkdir()
    existing = folder / "previo.xlsx"
    existing.write_bytes(b"")
    ledger = MemoryEntriesLedger.with_entries(1)
    screen = LedgerEntriesExportScreen(entries_controller(), ledger.doors())
    async with WorkspaceHostApp(screen).run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        field = screen.query_one("#entries-export-path", Input)
        field.value = str(tmp_path / "apuntes.csv")
        screen.query_one("#entries-export-browse", Button).press()
        # The tree keeps its loader worker for as long as it is shown, so the wait is for the tree itself.
        await settle_until(
            pilot, lambda: bool(screen.query("#entries-export-tree")), "the browse tree to mount", workers=False
        )
        tree = screen.query_one("#entries-export-tree", DirectoryTree)
        tree_root = Path(tree.path)
        screen.post_message(DirectoryTree.DirectorySelected(tree.root, folder))
        await settle(pilot, workers=False)
        into_folder = field.value
        screen.post_message(DirectoryTree.FileSelected(tree.root, existing))
        await settle(pilot, workers=False)
        chosen_file = field.value

    assert tree_root == tmp_path
    assert Path(into_folder) == folder / "apuntes.csv"
    assert Path(chosen_file) == existing


@pytest.mark.asyncio
async def test_the_year_choice_offers_the_served_envelope_years_newest_first_and_sends_the_chosen_one(
    tmp_path: Path,
) -> None:
    envelope = filing_year_envelope()
    ledger = MemoryEntriesLedger.with_entries(1)
    screen = LedgerEntriesExportScreen(entries_controller(), ledger.doors())
    async with WorkspaceHostApp(screen).run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        year = cast("Select[str]", screen.query_one("#entries-export-year", Select))
        offered = [value for _words, value in year._options if isinstance(value, str)]
        year.value = str(envelope.floor)
        cast("Select[str]", screen.query_one("#entries-export-period", Select)).value = "0A"
        screen.query_one("#entries-export-path", Input).value = str(tmp_path / "apuntes.csv")
        await pilot.press("enter")
        await settle(pilot)
        staged = screen.staged

    assert offered == [str(served) for served in range(envelope.horizon, envelope.floor - 1, -1)]
    assert ledger.requested("options") == [None, LedgerPeriodsQuery(year=envelope.floor)]
    assert staged is not None
    assert staged.period == PublicPeriod(filing_year=envelope.floor, code="0A")


@pytest.mark.asyncio
async def test_an_unreadable_year_list_is_said_and_the_whole_ledger_still_exports(tmp_path: Path) -> None:
    ledger = MemoryEntriesLedger.with_entries(1)
    ledger.refuse_with_registered_error("options")
    screen = LedgerEntriesExportScreen(entries_controller(), ledger.doors())
    async with WorkspaceHostApp(screen).run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        year = cast("Select[str]", screen.query_one("#entries-export-year", Select))
        offered = [value for _words, value in year._options if isinstance(value, str)]
        refusal = str(screen.query_one("#ledger-refusal", Static).render())
        screen.query_one("#entries-export-path", Input).value = str(tmp_path / "apuntes.csv")
        await pilot.press("enter")
        await settle(pilot)
        state = screen.flow_state
        staged = screen.staged

    assert offered == []
    assert tr(ENTRIES_REFUSAL_KEY) in refusal
    assert state is LedgerFlowState.CONFIRMING
    assert staged is not None
    assert staged.period is None
