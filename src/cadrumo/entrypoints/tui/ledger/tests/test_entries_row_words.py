"""Apuntes reads each movement in the words the ledger grid and the readable export use: day, figure, direction."""

from __future__ import annotations

from typing import cast

import pytest
from textual.widgets import DataTable

from .....core.config import override_settings
from .....core.i18n.render import tr
from .....tests.terminal_sizes import TERMINAL_WIDE
from ...components.host import ScreenHostApp
from ...tests.settling import settle
from ..entries import LedgerEntriesScreen
from ..entries_common import entry_amount_words
from .workspace_fixtures import ledger_controller, ledger_projection

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


async def _painted_rows() -> tuple[tuple[str, dict[str, str]], ...]:
    projection = ledger_projection()
    # The ledger serves its entries oldest first here, so the list's own order is what is proved.
    oldest_first = projection.model_copy(
        update={"entries": tuple(sorted(projection.entries, key=lambda entry: entry.date))}
    )
    with override_settings(cadrumo_output_language="es"):
        screen = LedgerEntriesScreen(ledger_controller(oldest_first))
        app = ScreenHostApp[None](screen)
        async with app.run_test(size=TERMINAL_WIDE) as pilot:
            await settle(pilot)
            table = cast("DataTable[str]", screen.query_one("#ledger-entries", DataTable))
            columns = tuple(str(column.key.value) for column in table.ordered_columns)
            return tuple(
                (
                    str(table.ordered_rows[index].key.value),
                    dict(zip(columns, (str(cell) for cell in table.get_row_at(index)), strict=True)),
                )
                for index in range(table.row_count)
            )


@pytest.mark.asyncio
async def test_apuntes_lists_the_newest_movement_first() -> None:
    projection = ledger_projection()
    newest_first = tuple(
        entry.transaction_id for entry in sorted(projection.entries, key=lambda e: e.date, reverse=True)
    )

    rows = await _painted_rows()

    assert tuple(key for key, _cells in rows) == newest_first


@pytest.mark.asyncio
async def test_apuntes_writes_each_figure_and_says_which_way_the_money_moved() -> None:
    rows = dict(await _painted_rows())
    entries = {entry.transaction_id: entry for entry in ledger_projection().entries}
    by_direction = {entries[key].direction: cells for key, cells in rows.items()}

    with override_settings(cadrumo_output_language="es"):
        incoming = tr("desktop.ledger.direction.incoming")
        outgoing = tr("desktop.ledger.direction.outgoing")

    # The figures are written out by hand: Spanish grouping and decimal comma, then the euro sign the
    # desktop and the exports write, kept on the figure's line by a no-break space.
    assert by_direction["outgoing"]["amount"] == "1.250,00\u00a0€"
    assert by_direction["incoming"]["amount"] == "480,50\u00a0€"
    assert by_direction["outgoing"]["direction"] == outgoing
    assert by_direction["incoming"]["direction"] == incoming
    assert incoming != outgoing
    for key, cells in rows.items():
        assert cells["date"] != entries[key].date


def test_an_amount_the_ledger_cannot_read_stays_as_stored() -> None:
    assert entry_amount_words("n/a", "EUR") == "n/a EUR"


def test_a_figure_keeps_its_places_euros_take_the_sign_and_a_foreign_currency_keeps_its_code() -> None:
    with override_settings(cadrumo_output_language="es"):
        assert entry_amount_words("15.5", "USD") == "15,50 USD"
        assert entry_amount_words("0.125", "EUR") == "0,125\u00a0€"
        assert entry_amount_words("15.5", None) == "15,50"
