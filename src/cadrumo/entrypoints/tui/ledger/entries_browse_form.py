"""Build a paged Ledger request from the browser's controls."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from pydantic import ValidationError
from textual.widgets import Checkbox, Input, Select

from ....application.ledger.list_operation import LedgerListRequest
from ....application.operations.public_period import PublicPeriod
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import output_language, tr
from ....core.ledger_sort import LedgerSortField, LedgerSortOrder
from ....core.period import Period, PeriodError
from .entries_browse_model import BROWSE_PAGE_SIZE
from .entries_common import selected_value


def form_request(
    *,
    profile_id: UUID,
    period: PublicPeriod | None,
    select: Callable[[str], Select[str]],
    text: Callable[[str], str],
    checkbox: Callable[[str], bool],
) -> LedgerListRequest:
    """Build one list request from the visible controls in order."""
    filters: list[str] = []
    for key, selector in (
        ("status", "#entries-browse-status"),
        ("direction", "#entries-browse-direction"),
        ("classification", "#entries-browse-classification"),
        ("issue", "#entries-browse-issue"),
    ):
        value = selected_value(select(selector))
        if value is not None:
            filters.append(f"{key}={value}")
    if period is not None:
        filters.extend((f"period={period.code}", f"year={period.filing_year}"))
    for key, selector in (
        ("text", "#entries-browse-text"),
        ("import", "#entries-browse-import"),
        ("account", "#entries-browse-account"),
    ):
        value = text(selector)
        if value:
            filters.append(f"{key}={value}")
    sort = selected_value(select("#entries-browse-sort"))
    try:
        return LedgerListRequest(
            profile_id=profile_id,
            filters=tuple(filters),
            group=text("#entries-browse-group") or None,
            by_group=checkbox("#entries-browse-by-group"),
            limit=BROWSE_PAGE_SIZE,
            offset=0,
            sort_by=None if sort is None else LedgerSortField(sort),
            sort_order=LedgerSortOrder(str(select("#entries-browse-order").value)),
            exclude_llm_rejected=checkbox("#entries-browse-hide-rejected"),
            output_language=OutputLanguage(output_language()),
        )
    except ValidationError:
        # The request's own grammar refused a clause; its message would echo the typed value.
        raise ValueError(tr("tui.ledger.entry_tools.browse.filters_invalid")) from None


def requested_period(request: LedgerListRequest) -> PublicPeriod | None:
    """The period a list request's ``period`` and ``year`` clauses name, or ``None`` when they name none."""
    clauses = dict(clause.partition("=")[::2] for clause in request.filters)
    code, year = clauses.get("period"), clauses.get("year")
    if code is None or year is None or not year.isdigit():
        return None
    try:
        return PublicPeriod.from_period(Period.from_year_and_code(int(year), code))
    except (PeriodError, ValueError):
        return None


def show_request(
    request: LedgerListRequest,
    *,
    choose_period: Callable[[PublicPeriod | None], None],
    select: Callable[[str], Select[str]],
    input_field: Callable[[str], Input],
    checkbox: Callable[[str], Checkbox],
) -> None:
    """Restore the admitted filter request into the visible controls."""
    clauses: dict[str, str] = {}
    for clause in request.filters:
        key, _, value = clause.partition("=")
        clauses[key] = value
    for key, selector in (
        ("status", "#entries-browse-status"),
        ("direction", "#entries-browse-direction"),
        ("classification", "#entries-browse-classification"),
        ("issue", "#entries-browse-issue"),
    ):
        if key in clauses:
            select(selector).value = clauses[key]
    choose_period(requested_period(request))
    for key, selector in (
        ("text", "#entries-browse-text"),
        ("import", "#entries-browse-import"),
        ("account", "#entries-browse-account"),
    ):
        input_field(selector).value = clauses.get(key, "")
    input_field("#entries-browse-group").value = request.group or ""
    if request.sort_by is not None:
        select("#entries-browse-sort").value = request.sort_by.value
    select("#entries-browse-order").value = request.sort_order.value
    checkbox("#entries-browse-by-group").value = request.by_group
    checkbox("#entries-browse-hide-rejected").value = request.exclude_llm_rejected
