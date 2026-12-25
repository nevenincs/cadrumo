"""The brief view of a list result: each row cut to the fields that identify and summarise it.

An agent looking for a record reads a page of rows and needs few of their
fields, and it reads the page again on each later request of its conversation.
This is an MCP presentation of a document the runtime has already released: the
registered result, its schema and its pages stay whole. A call without a view
gets a short page whole and a long one in brief, and is told so first; a call
that names a view gets that one.

Amounts are kept as they are stored, without a sign, so the rows of one page
never add up to anything. The view says so in a member of its own, and marks
the invoice that corrects another with the way its amounts count.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from functools import cache
from types import MappingProxyType
from typing import Any, Final

from cadrumo.application.operations.contract_manifest import load_operation_contract_manifest
from cadrumo.domain.calculations.registry.authority_store import AuthorityStoreError
from cadrumo.domain.calculations.registry.errors import RegistryError

from .reply_detail import DOCUMENT_ENVELOPE
from .served_words import McpNotice, notice

VIEW_ARGUMENT: Final = "view"
"""The argument by which a call names the view its result is served in, and the reply member that describes it."""


class ResultView(StrEnum):
    """What a result can be asked for in; without one, the length of its page decides."""

    BRIEF = "brief"
    FULL = "full"


AUTOMATIC_BRIEF_ROWS: Final = 25
"""The most rows a page holds and is still served whole to a call that names no view."""


@dataclass(frozen=True, slots=True)
class BriefRows:
    """What the brief view keeps of the rows of one operation's result, and where the rest is read."""

    fields: tuple[str, ...]
    """The dotted path of each field kept, served under its last name."""
    row_operation: str
    """The operation that reads one row whole."""
    row_field: str
    """The field of that operation's request that takes the row's id."""
    totals_operation: str
    """The operation that adds such records up; named to the caller only while it is registered."""
    cut: Mapping[str, int] = field(default_factory=dict[str, int])
    """The fields served no longer than so many characters; a row says which of its own were cut."""
    corrects: bool = False
    """Whether a row may be a factura rectificativa, which is marked with its effect."""


BRIEF_ROWS: Final[Mapping[str, BriefRows]] = MappingProxyType(
    {
        "ledger.invoice.list": BriefRows(
            fields=(
                "invoice_id",
                "kind",
                "invoice_number",
                "issued_at",
                "counterparty_name",
                "base_total_eur",
                "iva_total_eur",
                "grand_total_eur",
                "currency",
                "invoice_class",
            ),
            row_operation="ledger.invoice.view",
            row_field="invoice_id",
            totals_operation="ledger.invoice.totals",
            corrects=True,
        ),
        "ledger.list": BriefRows(
            fields=(
                "transaction.transaction_id",
                "transaction.date",
                "transaction.amount",
                "transaction.currency",
                "transaction.direction",
                "transaction.counterparty",
                "transaction.description",
                "transaction.business_classification",
                "review_status",
                "transaction.invoice_id",
            ),
            row_operation="ledger.view",
            row_field="transaction_prefix",
            # Movements are never added to invoices: a payment and its invoice are the same money.
            totals_operation="ledger.status",
            cut=MappingProxyType({"description": 80}),
        ),
    }
)
"""Per registered operation id, what the brief view of its result keeps."""

EFFECT_FIELDS: Final = ("invoice_class", "issued_at", "rectification_method", "rectification_direction")
"""The fields of an invoice row its effect is read from."""


def brief_operations() -> str:
    """Name the operations whose result has a brief view, as a sentence lists them."""
    return ", ".join(sorted(BRIEF_ROWS))


def serves_brief(view: str | None, definition_id: str | None, document: Mapping[str, Any]) -> bool:
    """Whether a released document is served in brief: as the call asked, or for the length of its page."""
    if view is not None:
        return view == ResultView.BRIEF
    return definition_id in BRIEF_ROWS and len(document["projection"]["items"]) > AUTOMATIC_BRIEF_ROWS


def brief_view(
    definition_id: str | None,
    operation_id: str,
    document: Mapping[str, Any],
    language: str,
    *,
    asked: bool,
    admits: Callable[[str], bool],
) -> dict[str, Any]:
    """Return the members that serve a released document in brief, or that say why it is served whole.

    ``asked`` is whether the call named the view; a view served without being
    asked for says so before anything else. ``admits`` tells whether the connection's surface keeps an operation, so
    that none it refuses is named. The document no longer has the shape of its
    registered schema, so the members naming that schema are left out.
    """
    brief = None if definition_id is None else BRIEF_ROWS.get(definition_id)
    if brief is None:
        note = notice(McpNotice.BRIEF_VIEW_NOT_OFFERED, language, operations=brief_operations())
        return {VIEW_ARGUMENT: {"name": ResultView.FULL.value, "note": note}}
    projection = document["projection"]
    rows = [_brief_row(row, brief) for row in projection["items"]]
    if brief.corrects:
        rows = _with_effects(projection["items"], rows)
    note = notice(McpNotice.BRIEF_VIEW, language)
    if brief.corrects:
        note = f"{note} {notice(McpNotice.BRIEF_VIEW_INVOICES, language)}"
    if not asked:
        note = f"{_automatic_note(projection, language)} {note}"
    view: dict[str, Any] = {
        "name": ResultView.BRIEF.value,
        "rows_summable": False,
        "full_rows": _result_call(operation_id, ResultView.FULL),
        "one_row": {"definition_id": brief.row_operation, "field": brief.row_field},
        "note": note,
    }
    if brief.totals_operation in _registered_operations() and admits(brief.totals_operation):
        view["totals_from"] = brief.totals_operation
    kept = {name: item for name, item in document.items() if name not in DOCUMENT_ENVELOPE}
    return {VIEW_ARGUMENT: view, "document": {**kept, "projection": {**projection, "items": rows}}}


def view_result_call(operation_id: str, view: ResultView) -> dict[str, Any]:
    """Return the member that says how to read, in the view a call named, a result that call could not wait for."""
    return {VIEW_ARGUMENT: {"name": view.value, "result_call": _result_call(operation_id, view)}}


def _result_call(operation_id: str, view: ResultView) -> dict[str, Any]:
    return {"tool": "result", "arguments": {"result": {"operation_id": operation_id}, VIEW_ARGUMENT: view.value}}


def _automatic_note(projection: Mapping[str, Any], language: str) -> str:
    """Say that the page is brief for its length alone, how many rows it holds and whether another may follow."""
    switched = notice(
        McpNotice.BRIEF_VIEW_AUTOMATIC, language, rows=len(projection["items"]), limit=AUTOMATIC_BRIEF_ROWS
    )
    more = projection["next_cursor"] is not None
    follows = notice(McpNotice.BRIEF_VIEW_MORE_PAGES if more else McpNotice.BRIEF_VIEW_LAST_PAGE, language)
    return f"{switched} {follows}"


@cache
def _registered_operations() -> frozenset[str]:
    return frozenset(entry.contract.definition_id for entry in load_operation_contract_manifest().operations)


def _brief_row(row: Mapping[str, Any], brief: BriefRows) -> dict[str, Any]:
    """Keep the declared fields as they were released, a null among them, and name each one that was cut."""
    kept: dict[str, Any] = {}
    for path in brief.fields:
        value: Any = row
        for name in path.split("."):
            value = value[name]
        kept[path.rpartition(".")[2]] = value
    cut = [name for name, longest in brief.cut.items() if len(kept[name]) > longest]
    for name in cut:
        kept[name] = kept[name][: brief.cut[name]]
    return {**kept, "cut": cut} if cut else kept


def _with_effects(released: list[dict[str, Any]], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mark each factura rectificativa with the way its amounts count, by the vocabulary of its issue date.

    Where the published authority cannot be read, which rows correct another
    is not known either, so every one is marked unresolved. Imported on use, so
    that serving any other result loads none of it.
    """
    from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
    from cadrumo.domain.calculations.registry.invoice_legal_classification import (
        resolve_invoice_legal_classification_catalogue,
    )
    from cadrumo.domain.invoices.rectification_modification import RectificationEffect, stated_rectification_effect

    marked: list[dict[str, Any]] = []
    try:
        with bundled_indexed_authority().operation() as operation:
            for whole, row in zip(released, rows, strict=True):
                invoice_class, issued_at, method, direction = (whole[name] for name in EFFECT_FIELDS)
                effect = stated_rectification_effect(
                    invoice_class=invoice_class,
                    method=method,
                    direction=direction,
                    catalogue=resolve_invoice_legal_classification_catalogue(
                        effective_date=date.fromisoformat(issued_at), authority=operation
                    ),
                )
                marked.append(row if effect is None else {**row, "effect": effect.value})
    except (AuthorityStoreError, RegistryError):
        return [{**row, "effect": RectificationEffect.UNRESOLVED.value} for row in rows]
    return marked
