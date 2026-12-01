"""Local Ledger invoice reconciliation and affected-declaration surface."""

from __future__ import annotations

from typing import ClassVar, cast, override

from textual.app import ComposeResult
from textual.widgets import Button, DataTable, Static

from ....application.ledger.workspace import (
    LedgerAffectedDeclarationRefV1,
    LedgerInvoiceReconciliationRefV1,
    LedgerWorkspaceArea,
)
from ....core.errors.hierarchy import CadrumoError, InternalInvariantError
from ....core.i18n.render import tr
from ....core.identity.hex_ids import InvoiceId
from ....core.identity.transaction_ids import TransactionId
from ....core.invoice_link import LinkInconsistencyDirection
from ....domain.modelos.ledger_filing_snapshot import FiledRegisterState
from ..components.language import localized, repaint_tables
from ..components.widgets import ContentDataTable
from ..operations.outcome import unknown_outcome_of
from .controller import LedgerWorkspaceController
from .models import LedgerFlowState
from .served_periods import ServedPeriodWords, served_options
from .workspace_presentation import LedgerConfirmationFlowScreen, door_refusal_text, ledger_workspace_page

#: Operator copy for each one-sided link direction, keyed by the canonical
#: value rather than a hand-typed string.
#:
#: The workspace projection flattens
#: :class:`~core.invoice_link.LinkInconsistencyDirection` to a bare ``str``
#: before it reaches this screen, so this mapping is the only place the
#: membership survives on the TUI side. A direction added to the enum and not
#: to this map reaches ``on_mount`` unrenderable and raises while the
#: reconciliation table is being built — the operator's screen fails to open
#: rather than showing the row it could not label. Keying off the enum keeps
#: that a red test instead of a render-time refusal.
DIRECTION_STATE_LOCALE_KEYS: dict[str, str] = {
    LinkInconsistencyDirection.INVOICE_ONLY.value: "tui.ledger.reconciliation.direction_state.invoice_only",
    LinkInconsistencyDirection.TRANSACTION_ONLY.value: "tui.ledger.reconciliation.direction_state.transaction_only",
}


def _register_cell(row: LedgerAffectedDeclarationRefV1) -> str:
    """State the asset-register comparison beside the ledger counts; an unread register is not a zero."""
    return "?" if row.register_state is FiledRegisterState.UNAVAILABLE else str(row.register_change_count)


def _invoice_cell(row: LedgerAffectedDeclarationRefV1) -> str:
    """State the invoice comparison beside the register; an unread catalogue is not a zero."""
    return "?" if row.invoice_state is FiledRegisterState.UNAVAILABLE else str(row.invoice_change_count)


class LedgerReconciliationScreen(LedgerConfirmationFlowScreen):
    """Render local-only reconciliation and submit admitted visible links."""

    WORKSPACE_AREA: ClassVar[LedgerWorkspaceArea | None] = LedgerWorkspaceArea.RECONCILIATION

    def __init__(self, controller: LedgerWorkspaceController) -> None:
        """Retain the injected safe workspace projection and link door."""
        super().__init__(controller, id="ledger-reconciliation-screen")
        self.selected_pair: tuple[TransactionId, InvoiceId] | None = None
        self._words: ServedPeriodWords | None = None

    FLOW_NAME = "reconciliation"

    @override
    def compose(self) -> ComposeResult:
        yield localized(
            Static(tr("tui.ledger.reconciliation.title"), classes="cadrumo-banner"), "tui.ledger.reconciliation.title"
        )
        with ledger_workspace_page() as navigation:
            yield navigation
            yield localized(
                Static(tr("tui.ledger.reconciliation.local_only"), markup=False), "tui.ledger.reconciliation.local_only"
            )
            yield localized(
                Static(
                    tr("tui.ledger.reconciliation.suggestions"),
                    classes="cadrumo-heading cadrumo-heading-lead",
                    markup=False,
                ),
                "tui.ledger.reconciliation.suggestions",
            )
            yield ContentDataTable[str](id="ledger-suggestions", cursor_type="row", zebra_stripes=True)
            yield localized(
                Static(
                    tr("tui.ledger.reconciliation.inconsistencies"),
                    classes="cadrumo-heading",
                    markup=False,
                ),
                "tui.ledger.reconciliation.inconsistencies",
            )
            yield ContentDataTable[str](id="ledger-inconsistencies", cursor_type="row", zebra_stripes=True)
            yield localized(
                Static(
                    tr("tui.ledger.reconciliation.affected"),
                    classes="cadrumo-heading",
                    markup=False,
                ),
                "tui.ledger.reconciliation.affected",
            )
            yield ContentDataTable[str](id="ledger-affected", cursor_type="row", zebra_stripes=True)
            yield Static("", id="ledger-flow-status", markup=False)
            yield localized(
                Button(
                    tr("tui.ledger.reconciliation.confirm"),
                    id="ledger-reconciliation-confirm",
                    disabled=True,
                ),
                "tui.ledger.reconciliation.confirm",
            )
            yield localized(
                Button(tr("tui.ledger.reconciliation.cancel"), id="ledger-reconciliation-cancel"),
                "tui.ledger.reconciliation.cancel",
            )
            yield Static(id="ledger-refusal", classes="ledger-refusal", markup=False)

    @override
    async def refresh_language(self) -> None:
        """Reword the existing projection, its periods in the newly served words, preserving cursors and controls."""
        await super().refresh_language()
        await self._read_period_words()
        repaint_tables(self, self._populate_view)

    def on_mount(self) -> None:
        """Populate the initially mounted projection; the affected periods follow once their words are read."""
        self._populate_view()
        if self.controller.projection.affected_declarations:
            self.run_worker(self._show_affected(), group="ledger-reconciliation-periods", exclusive=True)

    async def _show_affected(self) -> None:
        await self._read_period_words()
        repaint_tables(self, self._populate_view)

    async def _read_period_words(self) -> None:
        """Read the served words of every affected declaration's period, or say why they cannot be read."""
        periods = tuple(row.period for row in self.controller.projection.affected_declarations)
        if not periods:
            return
        if self._words is None:
            self._words = ServedPeriodWords(served_options(self.controller))
        try:
            await self._words.fetch(periods)
        except CadrumoError as error:
            self.query_one("#ledger-refusal", Static).update(door_refusal_text(error))

    def _populate_view(self) -> None:
        """Populate all three local authorities without joining remote AEAT state."""
        self.populate_navigation()
        suggestions = cast("DataTable[str]", self.query_one("#ledger-suggestions", DataTable))
        self._populate_suggestion_table(suggestions)
        inconsistencies = cast("DataTable[str]", self.query_one("#ledger-inconsistencies", DataTable))
        self._populate_inconsistency_table(inconsistencies)
        affected = cast("DataTable[str]", self.query_one("#ledger-affected", DataTable))
        self._populate_affected_declaration_table(affected)
        self._show_empty_state_if_needed()
        self._hide_submission_controls_if_unavailable()
        self._restore_suggestion_focus(suggestions)
        self._focus_first_populated_table(suggestions, inconsistencies, affected)

    def _populate_suggestion_table(self, table: DataTable[str]) -> None:
        """Render canonical match evidence and retain each semantic pair as its row key."""
        # Fixed so the three columns fit the 80-column floor together; the
        # compared values sit on their own lines in the evidence cell instead
        # of widening it.
        table.add_column(tr("tui.ledger.reconciliation.entry"), key="entry", width=22)
        table.add_column(tr("tui.ledger.reconciliation.invoice"), key="invoice", width=20)
        table.add_column(tr("tui.ledger.reconciliation.match_evidence"), key="evidence", width=28)
        for row in self.controller.projection.invoice_reconciliations:
            table.add_row(
                self.controller.entry_label(row.transaction_id),
                # The projection carries no invoice number; the issuer and total name it.
                tr(
                    "tui.ledger.reconciliation.invoice_label",
                    counterparty=row.invoice_counterparty,
                    total=row.invoice_total,
                ),
                self._match_evidence(row),
                key=f"{row.transaction_id}:{row.invoice_id}",
                height=None,
            )

    @staticmethod
    def _match_evidence(row: LedgerInvoiceReconciliationRefV1) -> str:
        """Show both values behind each canonical match verdict."""
        yes = tr("tui.ledger.reconciliation.yes")
        no = tr("tui.ledger.reconciliation.no")
        return "\n".join(
            (
                f"{tr('tui.ledger.reconciliation.score')}: {row.score}",
                # The verdict AND the two values it was reached on. A bare
                # yes/no asks the operator to confirm a link while hiding
                # what was compared, and a bare "no" reports a
                # disagreement without saying between what and what.
                f"{tr('tui.ledger.reconciliation.amount_match')}: {yes if row.amount_match else no}",
                f"  {row.transaction_amount} / {row.invoice_total}",
                f"{tr('tui.ledger.reconciliation.counterparty_match')}: {yes if row.counterparty_match else no}",
                f"  {row.transaction_counterparty}",
                f"  {row.invoice_counterparty}",
            )
        )

    def _populate_inconsistency_table(self, table: DataTable[str]) -> None:
        """Render each one-sided link with its canonical direction label."""
        table.add_column(tr("tui.ledger.reconciliation.entry"), width=12)
        table.add_column(tr("tui.ledger.reconciliation.invoice"), width=12)
        table.add_column(tr("tui.ledger.reconciliation.direction"), width=30)
        for row in self.controller.projection.link_inconsistencies:
            direction_key = DIRECTION_STATE_LOCALE_KEYS.get(row.direction)
            if direction_key is None:
                raise ValueError("unsupported canonical link inconsistency direction")
            table.add_row(
                self.controller.entry_label(row.transaction_id),
                str(row.invoice_id)[:12],
                tr(direction_key),
                key=f"{row.transaction_id}:{row.invoice_id}",
            )

    def _populate_affected_declaration_table(self, table: DataTable[str]) -> None:
        """Render affected declaration coordinates and their change counts."""
        table.add_columns(
            tr("tui.ledger.reconciliation.modelo"),
            tr("tui.ledger.reconciliation.period"),
            tr("tui.ledger.reconciliation.changes"),
        )
        rows = self.controller.projection.affected_declarations
        words = self._words
        if words is None or not words.holds(row.period for row in rows):
            return
        for row in rows:
            table.add_row(
                str(row.modelo),
                words.label(row.period),
                f"{row.changed_count}/{row.removed_count}/{_register_cell(row)}/{_invoice_cell(row)}",
                key=str(row.calculation_revision_id),
            )

    def _show_empty_state_if_needed(self) -> None:
        """Tell the operator when all three reconciliation projections are empty."""
        projection = self.controller.projection
        if not (
            projection.invoice_reconciliations or projection.link_inconsistencies or projection.affected_declarations
        ):
            self.query_one("#ledger-flow-status", Static).update(tr("tui.ledger.reconciliation.empty"))

    def _hide_submission_controls_if_unavailable(self) -> None:
        """Keep mutation controls absent when there is no door or nothing to link."""
        if not self.controller.can_submit_links() or not self.controller.projection.invoice_reconciliations:
            self.query_one("#ledger-reconciliation-confirm", Button).display = False
            self.query_one("#ledger-reconciliation-cancel", Button).display = False

    def _restore_suggestion_focus(self, table: DataTable[str]) -> None:
        """Restore the semantic transaction focus when its suggestion is visible."""
        restored = self.controller.restored_transaction_id()
        if restored is None:
            return
        index = next(
            (
                index
                for index, row in enumerate(self.controller.projection.invoice_reconciliations)
                if row.transaction_id == restored
            ),
            None,
        )
        if index is not None:
            table.move_cursor(row=index)

    @staticmethod
    def _focus_first_populated_table(*tables: DataTable[str]) -> None:
        """Focus suggestions first, otherwise the first table containing rows."""
        next((table for table in tables if table.row_count), tables[0]).focus()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        """Admit only a semantic pair supplied by the visible suggestion projection."""
        if self.handle_navigation_selection(event):
            return
        table = cast("DataTable[str]", event.data_table)
        if self.flow_state is not LedgerFlowState.EDITING or table.id != "ledger-suggestions":
            return
        if not self.controller.can_submit_links():
            self.query_one("#ledger-flow-status", Static).update(tr("tui.ledger.refusal.submission_unavailable"))
            return
        semantic_key = str(event.row_key.value)
        source = next(
            (
                row
                for row in self.controller.projection.invoice_reconciliations
                if f"{row.transaction_id}:{row.invoice_id}" == semantic_key
            ),
            None,
        )
        if source is None:
            raise ValueError("selected reconciliation row is absent from the visible projection")
        self.selected_pair = (source.transaction_id, source.invoice_id)
        self._transition(LedgerFlowState.CONFIRMING)
        self.query_one("#ledger-flow-status", Static).update(tr("tui.ledger.reconciliation.confirming"))
        button = self.query_one("#ledger-reconciliation-confirm", Button)
        button.disabled = False
        button.focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Submit once through the injected door or cancel before persistence."""
        if event.button.id == "ledger-reconciliation-cancel" and self.can_cancel_flow:
            self._cancel_flow()
            return
        if (
            self.flow_state is not LedgerFlowState.CONFIRMING
            or event.button.id != "ledger-reconciliation-confirm"
            or self.selected_pair is None
        ):
            return
        self._transition(LedgerFlowState.SUBMITTING)
        event.button.disabled = True
        self.query_one("#ledger-reconciliation-cancel", Button).disabled = True
        self.query_one("#ledger-flow-status", Static).update(tr("tui.ledger.reconciliation.progress"))
        self.run_worker(self._submit(), exclusive=True)

    async def _submit(self) -> None:
        pair = self.selected_pair
        if pair is None:  # pragma: no cover
            raise InternalInvariantError("reconciliation selection disappeared")
        status = self.query_one("#ledger-flow-status", Static)
        try:
            await self.controller.submit_link(*pair)
        except Exception as error:
            self._transition(LedgerFlowState.FAILED)
            status.update(self.failed_write_status(error, "tui.ledger.reconciliation.failure"))
            if isinstance(error, CadrumoError) and unknown_outcome_of(error) is not None:
                # A lost session's own message names the operation too, and asks for a sign-in first.
                self.query_one("#ledger-refusal", Static).update(door_refusal_text(error))
        else:
            self._transition(LedgerFlowState.SUCCEEDED)
            status.update(tr("tui.ledger.reconciliation.success"))

    @override
    def _cancel_flow(self) -> None:
        """Cancel only before the injected mutation begins."""
        if not self.can_cancel_flow:
            return
        self._transition(LedgerFlowState.CANCELLED)
        self.selected_pair = None
        self.query_one("#ledger-reconciliation-confirm", Button).disabled = True
        self.query_one("#ledger-reconciliation-cancel", Button).disabled = True


__all__ = ["LedgerReconciliationScreen"]
