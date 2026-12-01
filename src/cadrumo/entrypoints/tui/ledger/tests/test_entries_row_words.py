"""Apuntes reads each movement in the operator's own words: the day, the signed money and the way it moved."""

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
async def test_apuntes_signs_money_in_and_out_and_names_the_direction() -> None:
    rows = dict(await _painted_rows())
    entries = {entry.transaction_id: entry for entry in ledger_projection().entries}
    by_direction = {entries[key].direction: cells for key, cells in rows.items()}

    with override_settings(cadrumo_output_language="es"):
        incoming = tr("tui.ledger.entry_tools.direction.incoming")
        outgoing = tr("tui.ledger.entry_tools.direction.outgoing")

    # The figures are written out by hand: Spanish grouping, decimal comma, a hard space before the euro.
    assert by_direction["outgoing"]["amount"] == "\u22121.250,00\u00a0\u20ac"
    assert by_direction["incoming"]["amount"] == "+480,50\u00a0\u20ac"
    assert by_direction["outgoing"]["direction"] == outgoing
    assert by_direction["incoming"]["direction"] == incoming
    for key, cells in rows.items():
        assert cells["date"] != entries[key].date


def test_an_amount_the_ledger_cannot_read_stays_as_stored() -> None:
    assert entry_amount_words("n/a", "EUR", "outgoing") == "n/a EUR"


def test_a_transfer_between_own_accounts_is_unsigned_and_a_foreign_currency_keeps_its_code() -> None:
    with override_settings(cadrumo_output_language="es"):
        assert entry_amount_words("15.5", "EUR", "INTERNAL_TRANSFER") == "15,50\u00a0\u20ac"
        assert entry_amount_words("15.5", "USD", "outgoing") == "\u221215,5 USD"
