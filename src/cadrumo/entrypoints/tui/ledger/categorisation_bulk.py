"""Classify a filtered page of entries at once, after reviewing exactly the rows that will be sent.

The entries are read one page at a time through the list operation's own
filters, sort and paging. The operator chooses one classification; the review
lists every row of the page, and every one of them goes into the
classification table the bulk operation receives. The operation, not the
screen, decides which rows already hold those values: a batch is not atomic,
and its result reports the rows applied, the rows left unchanged because they
already matched, and the rows refused, each refusal with its own reason.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from typing import Final, cast, override

from textual.widget import Widget
from textual.widgets import DataTable, Input, Select, Static

from ....application.ledger.bulk_classify_operation import LedgerBulkClassifyProjection, LedgerBulkClassifyRequest
from ....application.ledger.list_operation import LedgerListRequest
from ....application.ledger.transaction_projection import LedgerTransactionReviewProjection
from ....application.review.filter import LedgerReviewStatus
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import output_language, tr
from ....core.ledger_sort import LedgerSortField, LedgerSortOrder
from ....domain.transactions.enums import BusinessClassification
from ..components.widgets import ContentDataTable
from .categorisation_common import (
    OPERATOR_CLASSIFICATIONS,
    CategorisationScreen,
    StagedChangeV1,
    action,
    action_row,
    field,
    heading,
    line,
    page_label,
    short_id,
)
from .categorisation_doors import LedgerBulkClassifyDoorV1, LedgerSelectionDoorV1
from .controller import LedgerWorkspaceController
from .entries_common import classification_label, entry_amount_words, entry_date_words
from .page_trail import PageTrailV1
from .served_periods import ServedPeriodPicker, served_options
from .text_values import blank_to_none

BULK_PAGE_SIZE: Final = 200
"""The most entries the screen reads and renders at once."""

_ANY_STATUS: Final = "any"


def bulk_csv(
    rows: tuple[LedgerTransactionReviewProjection, ...],
    classification: BusinessClassification,
    *,
    business_pct: str | None,
    category_id: str | None,
) -> str:
    """The classification table for the reviewed rows, in the columns the bulk operation reads."""
    columns = ["transaction_id", "classification"]
    if business_pct is not None:
        columns.append("business_pct")
    if category_id is not None:
        columns.append("category_id")
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        values = [row.transaction.transaction_id, classification.value]
        if business_pct is not None:
            values.append(business_pct)
        if category_id is not None:
            values.append(category_id)
        writer.writerow(values)
    return buffer.getvalue()


def bulk_result_text(projection: LedgerBulkClassifyProjection) -> str:
    """Say what a batch did, row refusals included."""
    if projection.outcome == "validation_error" or projection.result is None:
        return tr("tui.ledger.categorisation.bulk.refused", messages="; ".join(projection.validation_messages))
    result = projection.result
    lines = [
        tr(
            "tui.ledger.categorisation.bulk.done",
            applied=result.applied,
            skipped=result.skipped,
            failed=len(result.failures),
        )
    ]
    lines.extend(
        tr(
            "tui.ledger.categorisation.bulk.failure",
            row=failure.row_index,
            entry=short_id(failure.transaction_id),
            reason=failure.reason,
        )
        for failure in result.failures
    )
    return "\n".join(lines)


class LedgerBulkClassifyScreen(CategorisationScreen):
    """Classify every entry of one filtered page with the chosen classification."""

    @override
    def banner(self) -> Static:
        return line("tui.ledger.categorisation.bulk.title", classes="cadrumo-banner")

    @override
    def prompt(self) -> Static:
        return line("tui.ledger.categorisation.bulk.prompt")

    def __init__(
        self,
        controller: LedgerWorkspaceController,
        *,
        selection_door: LedgerSelectionDoorV1,
        bulk_door: LedgerBulkClassifyDoorV1,
    ) -> None:
        """Keep the page-reading door and the bulk classification door."""
        super().__init__(controller, id="ledger-categorisation-bulk-screen")
        self.selection_door = selection_door
        self.bulk_door = bulk_door
        self.rows: tuple[LedgerTransactionReviewProjection, ...] = ()
        self.total = 0
        self.cursor: str | None = None
        self.next_cursor: str | None = None
        self.trail = PageTrailV1()
        self.filters: tuple[str, ...] = ()
        self.reviewed: tuple[LedgerTransactionReviewProjection, ...] = ()
        """The rows the staged batch sends: the whole page that was on screen when it was reviewed."""

    @override
    def compose_body(self) -> Iterator[Widget]:
        yield heading("tui.ledger.categorisation.bulk.filter_heading")
        yield Select[str](
            (
                (tr("tui.ledger.categorisation.bulk.status_any"), _ANY_STATUS),
                *((tr(f"tui.ledger.review_status.{status.value}"), status.value) for status in LedgerReviewStatus),
            ),
            value=_ANY_STATUS,
            allow_blank=False,
            id="categorisation-bulk-status",
        )
        yield ServedPeriodPicker(served_options(self.controller), refused=self.refuse, prefix="categorisation-bulk")
        yield field("tui.ledger.categorisation.bulk.text", id="categorisation-bulk-text")
        yield action_row(action("tui.ledger.categorisation.bulk.read", id="categorisation-bulk-read"))
        yield ContentDataTable[str](id="categorisation-bulk-entries", cursor_type="row", zebra_stripes=True)
        yield Static("", id="categorisation-bulk-page", markup=False)
        yield action_row(
            action("tui.ledger.categorisation.page.previous", id="categorisation-bulk-previous"),
            action("tui.ledger.categorisation.page.next", id="categorisation-bulk-next"),
        )
        yield heading("tui.ledger.categorisation.bulk.target_heading")
        yield Select[str](
            tuple((classification_label(item.value), item.value) for item in OPERATOR_CLASSIFICATIONS),
            value=BusinessClassification.BUSINESS.value,
            allow_blank=False,
            id="categorisation-bulk-classification",
        )
        yield field("tui.ledger.categorisation.bulk.business_pct", id="categorisation-bulk-pct", max_length=32)
        yield field("tui.ledger.categorisation.bulk.category", id="categorisation-bulk-category")
        yield action_row(action("tui.ledger.categorisation.bulk.review", id="categorisation-bulk-review"))
        yield ContentDataTable[str](id="categorisation-bulk-changing", cursor_type="row", zebra_stripes=True)

    @override
    def staged_controls(self) -> tuple[str, ...]:
        return (
            "#categorisation-bulk-status",
            "#categorisation-bulk-year",
            "#categorisation-bulk-period",
            "#categorisation-bulk-text",
            "#categorisation-bulk-read",
            "#categorisation-bulk-previous",
            "#categorisation-bulk-next",
            "#categorisation-bulk-classification",
            "#categorisation-bulk-pct",
            "#categorisation-bulk-category",
            "#categorisation-bulk-review",
        )

    @override
    def mount_body(self) -> None:
        self.query_one("#categorisation-bulk-changing", DataTable).display = False
        self.run_read(self._read_page)

    @override
    def paint_tables(self) -> None:
        entries = cast("DataTable[str]", self.query_one("#categorisation-bulk-entries", DataTable))
        reviewed = cast("DataTable[str]", self.query_one("#categorisation-bulk-changing", DataTable))
        for table in (entries, reviewed):
            if not table.columns:
                table.add_columns(
                    tr("tui.ledger.categorisation.column.entry"),
                    tr("tui.ledger.categorisation.bulk.column.date"),
                    tr("tui.ledger.categorisation.bulk.column.amount"),
                    tr("tui.ledger.categorisation.column.description"),
                    tr("tui.ledger.categorisation.column.classification"),
                )
        for table, rows in ((entries, self.rows), (reviewed, self.reviewed)):
            table.clear()
            for row in rows:
                transaction = row.transaction
                table.add_row(
                    short_id(transaction.transaction_id),
                    entry_date_words(transaction.date),
                    entry_amount_words(transaction.amount, transaction.currency),
                    transaction.description,
                    classification_label(transaction.business_classification),
                    key=transaction.transaction_id,
                )
        self.query_one("#categorisation-bulk-page", Static).update(
            page_label(self.trail.rows_before, len(self.rows), self.total)
        )

    def _typed_filters(self) -> tuple[str, ...]:
        clauses: list[str] = []
        status = str(cast("Select[str]", self.query_one("#categorisation-bulk-status", Select)).value)
        if status != _ANY_STATUS:
            clauses.append(f"status={status}")
        period = self.query_one("#categorisation-bulk-when", ServedPeriodPicker).chosen()
        if period is not None:
            clauses.extend((f"period={period.code}", f"year={period.filing_year}"))
        text = blank_to_none(self.query_one("#categorisation-bulk-text", Input).value)
        if text is not None:
            clauses.append(f"text={text}")
        return tuple(clauses)

    def _page_request(self, cursor: str | None) -> LedgerListRequest:
        return LedgerListRequest(
            profile_id=self.selection_door.profile_id,
            filters=self.filters,
            limit=BULK_PAGE_SIZE,
            cursor=cursor,
            sort_by=LedgerSortField.DATE,
            sort_order=LedgerSortOrder.ASC,
            output_language=OutputLanguage(output_language()),
        )

    async def _read_page(self, cursor: str | None = None, trail: PageTrailV1 | None = None) -> None:
        """Read the page ``cursor`` names, the first one by default; ``trail`` names the pages before it."""
        result = await self.selection_door(self._page_request(cursor))
        self.rows = result.items
        self.total = result.total
        self.cursor = cursor
        self.next_cursor = result.next_cursor
        self.trail = trail or PageTrailV1()
        self.reviewed = ()
        self.query_one("#categorisation-bulk-changing", DataTable).display = False
        self.paint_tables()
        if not self.rows:
            self.show_outcome(lambda: tr("tui.ledger.categorisation.bulk.empty"))
        else:
            self.show_outcome(None)

    @override
    def on_tool_button(self, button_id: str) -> None:
        if button_id == "categorisation-bulk-read":
            try:
                filters = self._typed_filters()
                LedgerListRequest(profile_id=self.selection_door.profile_id, filters=filters)
            except ValueError as error:
                self.refuse_error(error)
                return
            self.filters = filters
            self.run_read(self._read_page)
        elif button_id == "categorisation-bulk-previous":
            turned = self.trail.back()
            self._turn(None if turned is None else (turned[1], turned[0]))
        elif button_id == "categorisation-bulk-next":
            following = self.next_cursor
            self._turn(None if following is None else (following, self.trail.forward(self.cursor, len(self.rows))))
        elif button_id == "categorisation-bulk-review":
            self.stage_from(self._stage)

    def _turn(self, page: tuple[str | None, PageTrailV1] | None) -> None:
        if page is None:
            self.status("tui.ledger.categorisation.page.none")
            return
        self.run_read(lambda: self._read_page(*page))

    def _stage(self) -> StagedChangeV1:
        classification = BusinessClassification(
            str(cast("Select[str]", self.query_one("#categorisation-bulk-classification", Select)).value)
        )
        business_pct = blank_to_none(self.query_one("#categorisation-bulk-pct", Input).value)
        if (classification is BusinessClassification.MIXED) != (business_pct is not None):
            raise ValueError(tr("tui.ledger.categorisation.bulk.share_mixed_only"))
        category_id = blank_to_none(self.query_one("#categorisation-bulk-category", Input).value)
        reviewed = self.rows
        if not reviewed:
            raise ValueError(tr("tui.ledger.categorisation.bulk.empty"))
        language = output_language()
        request = LedgerBulkClassifyRequest(
            profile_id=self.bulk_door.profile_id,
            csv_text=bulk_csv(reviewed, classification, business_pct=business_pct, category_id=category_id),
            output_language=OutputLanguage(language) if language in set(OutputLanguage) else OutputLanguage.ES,
        )
        self.reviewed = reviewed
        self.paint_tables()
        self.query_one("#categorisation-bulk-changing", DataTable).display = True
        cursor, trail = self.cursor, self.trail

        async def write() -> bool:
            projection = await self.bulk_door(request)
            self.show_outcome(lambda: bulk_result_text(projection))
            outcome = projection.result
            await self._read_page(cursor, trail)
            self.show_outcome(lambda: bulk_result_text(projection))
            return outcome is not None and outcome.applied > 0

        count = len(reviewed)
        return StagedChangeV1(
            summary=lambda: tr(
                "tui.ledger.categorisation.bulk.stage",
                count=count,
                classification=classification_label(classification.value),
                category=category_id or "-",
            ),
            write=write,
            refreshes_workspace=True,
        )

    @override
    def unstage(self) -> None:
        super().unstage()
        if self.reviewed:
            self.reviewed = ()
            self.query_one("#categorisation-bulk-changing", DataTable).display = False
            self.paint_tables()

    @override
    def clear_private_view(self) -> None:
        super().clear_private_view()
        self.rows = ()
        self.total = 0
        self.cursor = self.next_cursor = None
        self.trail = PageTrailV1()
        self.paint_tables()


__all__ = ["BULK_PAGE_SIZE", "LedgerBulkClassifyScreen", "bulk_csv", "bulk_result_text"]
