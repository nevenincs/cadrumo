"""The Operations destination: every registered operation, listed, searched and run."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import ClassVar, Final, override

from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from cadrumo_client.transport.frontend_client import FrontendClient

from ....core.async_cleanup import await_cancellation_complete
from ....core.i18n.render import tr
from ....core.operator_action_enums import ActionArgumentStatus
from ..components.account_chrome import AccountChromeScreen
from ..components.language import localized
from ..components.theme import BASE_CSS, tokenised
from ..navigation import TuiScreenContextV1
from .catalogue import OperationCatalogueSourceV1, OperationCatalogueV1
from .run_screen import OperationRunScreen

OPERATIONS_DESTINATION: Final = "workbench.operations"
OPERATION_FOCUS_KEY: Final = "operations.run"
"""The navigation focus that opens the destination on one named operation."""

_FAMILY_OPTION_PREFIX = "family:"


class OperationsCatalogueScreen(AccountChromeScreen):
    """List every registered operation under its family and open the one a person picks."""

    BINDINGS: ClassVar = [Binding("escape", "back", "", show=False)]
    CSS = BASE_CSS + tokenised("""
    #operations-search { width: 100%; }
    #operations-status { height: auto; padding: $cadrumo-space-0 $cadrumo-space-1; }
    #operations-list { width: 100%; height: 1fr; }
    """)

    def __init__(
        self,
        client: FrontendClient,
        source: OperationCatalogueSourceV1,
        *,
        focus_token: str | None = None,
        initial: Mapping[str, object] | None = None,
    ) -> None:
        """Retain the admitted client, the catalogue door and the operation to open first.

        ``initial`` fills the request form of that first operation, and of no other.
        """
        super().__init__(id="operations-catalogue")
        self._client = client
        self._source = source
        self._focus_token = focus_token
        self._initial = dict(initial or {})
        self._catalogue: OperationCatalogueV1 | None = None

    @override
    def compose(self) -> ComposeResult:
        yield localized(
            Static(tr("tui.operations.title"), classes="cadrumo-banner", markup=False), "tui.operations.title"
        )
        yield localized(
            Input(placeholder=tr("tui.operations.search.placeholder"), id="operations-search"),
            "tui.operations.search.placeholder",
        )
        yield localized(
            Static(tr("tui.operations.status.loading"), id="operations-status", markup=False),
            "tui.operations.status.loading",
        )
        yield OptionList(id="operations-list", markup=False)

    def on_mount(self) -> None:
        """Compose the catalogue off the event loop; the registry is large."""
        self.run_worker(self._load(), group="operations-catalogue-load")

    async def _load(self) -> None:
        try:
            catalogue = await await_cancellation_complete(
                asyncio.to_thread(self._source.load), task_name="tui-operations-catalogue"
            )
        except Exception:  # a registry that cannot compose must not end the session
            self.query_one("#operations-status", Static).update(tr("tui.operations.status.unavailable"))
            return
        self._catalogue = catalogue
        self._show(self.query_one("#operations-search", Input).value)
        focus_token, self._focus_token = self._focus_token, None
        entry = None if focus_token is None else catalogue.entry_for_token(focus_token)
        if entry is not None:
            self.app.push_screen(OperationRunScreen(self._client, entry, initial=self._initial))

    def _show(self, query: str) -> None:
        catalogue = self._catalogue
        if catalogue is None:
            return
        listed = self.query_one("#operations-list", OptionList)
        listed.clear_options()
        shown = 0
        for family, entries in catalogue.grouped(query):
            listed.add_option(
                Option(
                    f"{entries[0].family_name} ({len(entries)})", id=f"{_FAMILY_OPTION_PREFIX}{family}", disabled=True
                )
            )
            for entry in entries:
                listed.add_option(Option(f"  {entry.text}", id=entry.definition_id))
            shown += len(entries)
        self.query_one("#operations-status", Static).update(
            tr("tui.operations.status.count", shown=shown, total=len(catalogue.entries))
        )

    def on_input_changed(self, event: Input.Changed) -> None:
        """Narrow the list to the operations whose name or description matches."""
        if event.input.id == "operations-search":
            self._show(event.value)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """Open the request form of the chosen operation."""
        catalogue = self._catalogue
        option_id = event.option.id
        if catalogue is None or option_id is None:
            return
        entry = catalogue.entry(option_id)
        if entry is not None:
            self.app.push_screen(OperationRunScreen(self._client, entry))

    @override
    async def refresh_language(self) -> None:
        """Reword the catalogue without changing the query or chosen operation."""
        await super().refresh_language()
        if self._catalogue is None:
            return
        listed = self.query_one("#operations-list", OptionList)
        selected = None if listed.highlighted is None else listed.get_option_at_index(listed.highlighted).id
        self._catalogue = await asyncio.to_thread(self._source.load)
        search = self.query_one("#operations-search", Input)
        self._show(search.value)
        if selected is not None:
            index = self._option_index(listed, selected)
            if index is None and search.value and self._catalogue.entry(selected) is not None:
                # Search matches the words of the current language, so a query that
                # matched the chosen operation only in the old words would hide it.
                with search.prevent(Input.Changed):
                    search.value = ""
                self._show("")
                index = self._option_index(listed, selected)
            if index is not None:
                listed.highlighted = index

    @staticmethod
    def _option_index(listed: OptionList, option_id: str) -> int | None:
        return next(
            (index for index in range(listed.option_count) if listed.get_option_at_index(index).id == option_id),
            None,
        )

    def action_back(self) -> None:
        """Leave the destination."""
        self.dismiss(None)


class OperationsDestinationV1:
    """Open the Operations destination for one admitted session."""

    def __init__(self, client: FrontendClient, source: OperationCatalogueSourceV1) -> None:
        """Retain the admitted client and the lazily composed catalogue."""
        self._client = client
        self._source = source

    @property
    def source(self) -> OperationCatalogueSourceV1:
        """Return the catalogue door every surface offering operations shares."""
        return self._source

    def __call__(self, context: TuiScreenContextV1, /) -> Screen[None]:
        """Build the destination, opened on the operation the navigation focus names when it names one."""
        if context.destination != OPERATIONS_DESTINATION:
            raise ValueError("the operations factory requires its exact destination")
        focus = context.focus
        focus_token = None if focus is None or focus.semantic_key != OPERATION_FOCUS_KEY else focus.restore_token
        initial = {
            binding.argument_name: binding.value
            for binding in context.request_prefill
            if binding.status is ActionArgumentStatus.RESOLVED and binding.value is not None
        }
        return OperationsCatalogueScreen(self._client, self._source, focus_token=focus_token, initial=initial)


__all__ = [
    "OPERATIONS_DESTINATION",
    "OPERATION_FOCUS_KEY",
    "OperationsCatalogueScreen",
    "OperationsDestinationV1",
]
