"""The grouped filing portfolio and its admitted next actions."""

from __future__ import annotations

import asyncio
from typing import ClassVar, override

from rich.cells import cell_len
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.events import DescendantFocus
from textual.widgets import Button, DataTable, Input, Static

from ....application.modelo.declaration_targets import DeclarationTarget
from ....application.modelo.declarations_list import (
    DeclarationListGroup,
    DeclarationListRow,
    applicable_modelos,
    creation_targets,
    declaration_list_rows,
    existing_declaration,
    preferred_creation_target,
)
from ....application.modelo.declarations_workspace_contracts import DeclarationsWorkspaceDeclarationRefV1
from ....core.errors.hierarchy import CadrumoError
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import output_language, tr
from ....core.time.clock import today_madrid
from ..components.cell_text import longest_word
from ..components.dialogs import ConfirmScreen
from ..components.language import localized
from ..components.theme import CADRUMO_CSS_TOKENS, tokenised
from ..components.widgets import ContentDataTable, ContentScroll
from .controller import (
    NEW_DECLARATION_FOCUS_KEY,
    OPEN_DECLARATION_FOCUS_KEY,
    SEARCH_DECLARATIONS_FOCUS_KEY,
    DeclarationsRouteRequested,
    DeclarationsWorkspaceController,
    DeclarationsWorkspaceScreen,
    natural_address,
    work_create_refusal_message,
)
from .external_details import ExternalFilingDetailsScreen
from .picker import NewDeclarationPicker
from .portfolio_interactions import creation_notice, reveal_portfolio_row
from .portfolio_rendering import (
    RowAction,
    configure_portfolio_columns,
    populate_portfolio_groups,
    portfolio_key_guidance,
    portfolio_row_refusal,
    portfolio_source_lines,
    row_action,
)
from .portfolio_rows import visible_portfolio_rows

_FILTERS = ("all", "attention", "this_year", "recorded", "not_started")
_SORTS = ("deadline", "modelo", "result", "state")
_BUTTON_FRAME = 2 * int(CADRUMO_CSS_TOKENS["cadrumo-control-pad-x"]) + 2
"""The cells a button spends on its padding and its two edges around the label."""


class GroupedDeclarationsScreen(DeclarationsWorkspaceScreen):
    """Foldable filing groups with accent-insensitive search and supported choices."""

    IS_WORKSPACE_OVERVIEW: ClassVar[bool] = True
    BINDINGS: ClassVar = [
        Binding("escape", "back", show=False),
        Binding("plus", "new", show=False),
        Binding("/", "search", show=False),
        Binding("f", "filter", show=False),
        Binding("s", "sort", show=False),
        Binding("t", "technical", show=False),
    ]
    DEFAULT_CSS = tokenised("""
    /* A grid whose column count is fitted to the width, so a label wraps
       between its words and never inside one. */
    #declarations-links { layout: grid; grid-size: 4; grid-rows: auto; height: auto; }
    #declarations-links Button { width: 100%; min-width: 0; }
    #declarations-search { height: auto; }
    /* Reset the table's inherited default cap in the default CSS layer. */
    #declarations-list { max-height: initial; }
    #declarations-keys { height: auto; padding-left: $cadrumo-cell-padding; }
    #declarations-technical { height: auto; display: none; }
    """)

    def __init__(
        self, controller: DeclarationsWorkspaceController, *, id: str = "declarations-overview-screen"
    ) -> None:
        """Keep selection and presentation state beside immutable application facts."""
        super().__init__(controller, id=id)
        self.selected_work_unit_id: str | None = None
        self.filter_index = 0
        self.sort_index = 0
        self.folded: set[DeclarationListGroup] = set()
        self.rows: tuple[DeclarationListRow, ...] = ()
        self._creating = False

    @override
    def compose(self) -> ComposeResult:
        yield localized(
            Static(tr("workspace.declarations.list.title"), classes="cadrumo-banner", markup=False),
            "workspace.declarations.list.title",
        )
        yield localized(
            Input(placeholder=tr("workspace.declarations.list.search.hint"), id="declarations-search"),
            "workspace.declarations.list.search.hint",
        )
        yield Static(id="declarations-list-context", classes="cadrumo-heading", markup=False)
        yield Static(id="declarations-keys", markup=False)
        with ContentScroll(id="declarations-page", classes="cadrumo-scroll declarations-page"):
            yield ContentDataTable(id="declarations-list", cursor_type="row")
            yield Static(id="declarations-empty", markup=False)
            yield Static(id="declarations-refusal", classes="declarations-refusal", markup=False)
            yield Static(id="declarations-work-create-notice", markup=False)
            yield Static(id="declarations-technical", markup=False)
            yield Static(id="declarations-sources", markup=False)
            with Horizontal(id="declarations-links"):
                yield localized(
                    Button(tr("workspace.declarations.list.key.new"), id="declarations-new"),
                    "workspace.declarations.list.key.new",
                )
                yield localized(
                    Button(tr("workspace.declarations.destination.revisions"), id="declarations-revisions"),
                    "workspace.declarations.destination.revisions",
                )
                yield localized(
                    Button(tr("workspace.declarations.destination.filing_history"), id="declarations-filings"),
                    "workspace.declarations.destination.filing_history",
                )
                yield localized(
                    Button(tr("workspace.declarations.destination.calendar"), id="declarations-calendar"),
                    "workspace.declarations.destination.calendar",
                )

    def on_mount(self) -> None:
        """Populate the joined portfolio and restore its semantic selection."""
        self.rows = declaration_list_rows(self.controller.projection, self.controller.calendar_projection)
        opened = self.controller.restored_id(OPEN_DECLARATION_FOCUS_KEY)
        self.selected_work_unit_id = opened or self.controller.restored_id("declarations.work")
        self._populate()
        self.query_one("#declarations-new", Button).disabled = self.controller.work_create_handoff is None
        for button, destination in (
            ("revisions", "declarations.revisions"),
            ("filings", "declarations.filing_history"),
            ("calendar", "declarations.calendar"),
        ):
            self.query_one("#declarations-" + button, Button).disabled = self.controller.destination_availability(
                destination
            ).value not in {"available", "stale"}
        self._render_sources()
        self.call_after_refresh(self._fit_links)
        self._restore_declaration_focus(None)
        # Home's New and Search links land here and carry on into the act.
        focus = self.controller.context.focus
        if focus is not None and focus.semantic_key == NEW_DECLARATION_FOCUS_KEY:
            self.call_after_refresh(self.action_new)
        elif focus is not None and focus.semantic_key == SEARCH_DECLARATIONS_FOCUS_KEY:
            self.call_after_refresh(self.action_search)
        elif opened is not None:
            # Home's next action for one declaration is taken inside it.
            self.call_after_refresh(self._activate_declaration, opened)

    def _activate_declaration(self, work_unit_id: str) -> None:
        """Take the named declaration's row step, or say why it cannot be opened here."""
        row = next(
            (
                item
                for item in self.rows
                if item.declaration is not None and str(item.declaration.work_unit_id) == work_unit_id
            ),
            None,
        )
        if row is None:
            self.refuse_handoff()
            return
        self._activate_row(row)

    @override
    async def refresh_language(self) -> None:
        """Reword the portfolio without changing its query, folds or selection."""
        await super().refresh_language()
        self.query_one("#declarations-search", Input).placeholder = tr("workspace.declarations.list.search.hint")
        self._populate()
        self._render_sources()
        self.call_after_refresh(self._fit_links)

    def _render_sources(self) -> None:
        """Say which authorities were observed, including retained evidence."""
        self.query_one("#declarations-sources", Static).update("\n".join(portfolio_source_lines(self.controller)))

    def _visible_rows(self) -> list[DeclarationListRow]:
        calendar = self.controller.calendar_projection
        year = today_madrid().year if calendar is None else calendar.as_of.year
        return visible_portfolio_rows(
            self.rows,
            self.query_one("#declarations-search", Input).value,
            _FILTERS[self.filter_index],
            _SORTS[self.sort_index],
            year,
            OutputLanguage(output_language()),
        )

    def _populate(self) -> None:
        table = self.query_one("#declarations-list", ContentDataTable)
        width = max(20, (self.size.width - 14) // 2)
        selected = configure_portfolio_columns(table, width)
        visible = self._visible_rows()
        language = OutputLanguage(output_language())
        populate_portfolio_groups(table, visible, self.folded, width, language, self.controller)
        table.absorb_surplus_width()
        self.query_one("#declarations-list-context", Static).update(
            tr("workspace.declarations.list.filter." + _FILTERS[self.filter_index])
            + " · "
            + tr("workspace.declarations.list.sort." + _SORTS[self.sort_index])
        )
        empty = f"{tr('workspace.declarations.list.empty')} {tr('tui.declarations.list.start_hint')}"
        self.query_one("#declarations-empty", Static).update("" if visible else empty)
        index = next((i for i, row in enumerate(table.ordered_rows) if row.key.value == selected), None)
        if index is not None:
            table.move_cursor(row=index)
        self._render_keys()

    def _render_keys(self) -> None:
        """Keep supported shortcuts and the selected Enter action visible."""
        table = self.query_one("#declarations-list", ContentDataTable)
        self.query_one("#declarations-keys", Static).update(portfolio_key_guidance(table, self.rows, self.controller))

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        """Follow semantic row selection without promising an unavailable route."""
        if event.data_table.id == "declarations-list":
            self._render_keys()
            self.call_after_refresh(self._reveal_selected_row)

    def _reveal_selected_row(self) -> None:
        """Let the outer content scroll reveal the actual highlighted row."""
        table = self.query_one("#declarations-list", ContentDataTable)
        if not table.has_focus or not table.row_count:
            return
        reveal_portfolio_row(table, self.query_one("#declarations-page", ContentScroll))

    def on_descendant_focus(self, event: DescendantFocus) -> None:
        """Show Enter guidance only while the declaration table owns focus."""
        if self.query("#declarations-keys"):
            self._render_keys()
            self.call_after_refresh(self._reveal_selected_row)

    def on_input_changed(self, event: Input.Changed) -> None:
        """Filter the immutable rows without reading storage."""
        if event.input.id == "declarations-search" and self.is_mounted:
            self._populate()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Hand the keyboard to the filtered list, so the arrows move through what the search found."""
        if event.input.id != "declarations-search":
            return
        event.stop()
        table = self.query_one("#declarations-list", ContentDataTable)
        first = next(
            (index for index, row in enumerate(table.ordered_rows) if not str(row.key.value).startswith("group:")),
            None,
        )
        if first is not None:
            table.move_cursor(row=first)
        table.focus()

    def on_resize(self) -> None:
        """Wrap names, states and help at the current terminal width."""
        if self.is_mounted and self.query("#declarations-list"):
            self._populate()
            self.call_after_refresh(self._fit_links)

    def _fit_links(self) -> None:
        """Give the links as many columns as keep every word of every label whole."""
        links = self.query_one("#declarations-links", Horizontal)
        buttons = tuple(links.query(Button))
        width = links.content_size.width
        if not buttons or width <= 0:
            return
        widest_word = max(longest_word(str(button.label)) for button in buttons) + _BUTTON_FRAME
        widest_label = max(cell_len(str(button.label)) for button in buttons) + _BUTTON_FRAME
        if widest_label * len(buttons) <= width:
            columns = len(buttons)
        else:
            columns = max(1, min(len(buttons), width // widest_word))
        links.styles.grid_size_columns = columns

    def _activate_row(self, row: DeclarationListRow) -> None:
        """Take the row's one Enter step, the one its hint names, or say why it has none."""
        action = row_action(row, self.controller)
        if action in {RowAction.OPEN, RowAction.OPEN_LOCAL_DRAFT} and row.declaration is not None:
            self._open(row.declaration)
        elif action is RowAction.START and row.period is not None:
            target = DeclarationTarget(row.modelo, row.period)
            self.app.push_screen(
                NewDeclarationPicker((target,), frozenset({row.modelo}), preferred=target, confirmation=True),
                self._create_selected,
            )
        elif action is RowAction.EXTERNAL_DETAILS:
            self.app.push_screen(ExternalFilingDetailsScreen(row))
        elif row.declaration is not None and row.state != "unreadable":
            # Local work this session has no workspace to open it in.
            self.refuse_handoff()
        else:
            self.query_one("#declarations-refusal", Static).update(
                portfolio_row_refusal(row, OutputLanguage(output_language()))
            )

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        """Fold a group, open admitted local work, or confirm starting a due return."""
        if self.handle_navigation(event) or event.data_table.id != "declarations-list":
            return
        key = event.row_key.value
        if key is None:
            return
        if key.startswith("group:"):
            group = DeclarationListGroup(key.removeprefix("group:"))
            self.folded.symmetric_difference_update({group})
            self._populate()
            return
        row = next(item for item in self.rows if item.key == key)
        self._activate_row(row)

    def _open(self, declaration: DeclarationsWorkspaceDeclarationRefV1) -> None:
        factory = self.controller.modelo_workspace_factory
        if factory is None:
            self.refuse_handoff()
            return
        self.selected_work_unit_id = str(declaration.work_unit_id)
        try:
            self.app.push_screen(factory(declaration), self._restore_declaration_focus)
        except CadrumoError as refusal:
            self.query_one("#declarations-refusal", Static).update(work_create_refusal_message(refusal))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Open the new picker or the admitted history/calendar routes."""
        if event.button.id == "declarations-new":
            self.action_new()
        elif event.button.id == "declarations-revisions":
            self.post_message(DeclarationsRouteRequested(self.controller.target("declarations.revisions")))
        elif event.button.id == "declarations-filings":
            self.post_message(DeclarationsRouteRequested(self.controller.target("declarations.filing_history")))
        elif event.button.id == "declarations-calendar":
            self.post_message(DeclarationsRouteRequested(self.controller.target("declarations.calendar")))

    def action_new(self) -> None:
        """Offer only registry-backed Modelo/period coordinates."""
        if self._creating or self.controller.work_create_handoff is None:
            return
        applicable = applicable_modelos(self.rows)
        targets = creation_targets(self.rows, self.controller.creation_targets)
        preferred = preferred_creation_target(self.rows)
        self.app.push_screen(NewDeclarationPicker(targets, applicable, preferred=preferred), self._create_selected)

    def _create_selected(self, target: DeclarationTarget | None) -> None:
        if target is not None and not self._creating:
            existing = existing_declaration(self.rows, target)
            if existing is not None:
                self.app.push_screen(
                    ConfirmScreen(
                        title=lambda: tr("workspace.declarations.list.new.exists"),
                        message=lambda: natural_address(target.modelo, target.period.filing_year, target.period),
                        confirm_label=lambda: tr("workspace.declarations.calendar.action.open"),
                        cancel_label=lambda: tr("workspace.modelo.editor.cancel"),
                    ),
                    lambda confirmed: self._open(existing) if confirmed is True else None,
                )
                return
            self._creating = True
            self.run_worker(self._create(target), group="declarations-create")

    async def _create(self, target: DeclarationTarget) -> None:
        handoff = self.controller.work_create_handoff
        if handoff is None:
            self._creating = False
            return
        notice = self.query_one("#declarations-work-create-notice", Static)
        notice.update(tr("workspace.declarations.work_create.progress"))
        try:
            result = await asyncio.to_thread(handoff, target.modelo, target.period.filing_year, target.period)
            # Obligations the new declaration brings with it are said whether or not it opens.
            advisories = tuple(tr(key) for key in result.advisory_keys)
            if result.declaration is not None:
                if advisories:
                    notice.update("\n".join(advisories))
                self._open(result.declaration)
            else:
                notice.update(creation_notice(result, target, advisories))
        except CadrumoError as refusal:
            notice.update(work_create_refusal_message(refusal))
        finally:
            self._creating = False

    def action_search(self) -> None:
        """Focus worded-period and name search."""
        self.query_one("#declarations-search", Input).focus()

    def action_filter(self) -> None:
        """Cycle filing filters."""
        self.filter_index = (self.filter_index + 1) % len(_FILTERS)
        self._populate()

    def action_sort(self) -> None:
        """Cycle sort orders."""
        self.sort_index = (self.sort_index + 1) % len(_SORTS)
        self._populate()

    def action_technical(self) -> None:
        """Show technical identifiers only after an explicit request."""
        table = self.query_one("#declarations-list", DataTable)
        key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value if table.row_count else None
        row = next((item for item in self.rows if item.key == key), None)
        details = self.query_one("#declarations-technical", Static)
        details.display = not details.display
        if row is not None:
            summary = None if row.declaration is None else row.declaration.summary
            details.update(
                row.key
                + (
                    "\n" + summary.technical_reason
                    if summary is not None and (summary.technical_reason is not None and summary.technical_reason)
                    else ""
                )
            )

    def _restore_declaration_focus(self, _: None) -> None:
        if self.controller.refresh_from_capture():
            self.rows = declaration_list_rows(self.controller.projection, self.controller.calendar_projection)
            self._populate()
        table = self.query_one("#declarations-list", DataTable)
        index = next(
            (index for index, row in enumerate(table.ordered_rows) if row.key.value == self.selected_work_unit_id), None
        )
        if index is not None:
            table.move_cursor(row=index)
        table.focus()
