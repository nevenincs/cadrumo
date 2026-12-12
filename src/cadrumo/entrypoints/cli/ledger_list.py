"""Render admitted ledger pages as CLI rows and text without opening custody."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ...application.ledger.id_resolution import compute_display_id_width
from ...application.ledger.transaction_projection import LedgerTransactionReviewProjection
from ...core.i18n.render import tr
from ...core.terminal_encoding import encode_terminal_field
from .ledger_results import LedgerListRowPayload
from .page_options import page_more_line


@dataclass(frozen=True)
class LedgerListProjection:
    """Rendered :class:`LedgerListRowPayload` inputs for ``ledger list``."""

    bucket_id: str
    rows: list[LedgerListRowPayload]
    total: int
    next_cursor: str | None
    lines: list[str]


def project_ledger_list(
    results: Sequence[LedgerTransactionReviewProjection],
    *,
    bucket_id: str,
    total: int,
    by_group: bool,
    next_cursor: str | None,
) -> LedgerListProjection:
    """Render the admitted rows read, and the line naming the cursor of the rows after them, without opening custody.

    ``total`` is how many rows the selection holds, of which ``results`` are
    the ones read.
    """
    rows, lines = _ledger_list_rows_and_lines(
        results=tuple(results),
        all_transaction_ids=tuple(result.transaction.transaction_id for result in results),
        by_group=by_group,
    )
    more = page_more_line(next_cursor)
    if more is not None:
        lines.append(more)
    return LedgerListProjection(bucket_id=bucket_id, rows=rows, total=total, next_cursor=next_cursor, lines=lines)


def _ledger_list_rows_and_lines(
    *,
    results: tuple[LedgerTransactionReviewProjection, ...],
    all_transaction_ids: tuple[str, ...],
    by_group: bool,
) -> tuple[list[LedgerListRowPayload], list[str]]:
    rows: list[LedgerListRowPayload] = []
    lines = [
        tr("cli.ledger.list.header"),
        _ledger_list_column_header(),
    ]
    display_width = compute_display_id_width(all_transaction_ids)
    current_group: str | None = None
    first_group_seen = False
    ungrouped = tr("cli.ledger.list.ungrouped_label")
    for result in results:
        transaction = result.transaction
        if by_group and (not first_group_seen or result.group_label != current_group):
            current_group = result.group_label
            first_group_seen = True
            lines.append(f"# {current_group or ungrouped}")
        review_status = result.review_status
        review_payload = transaction
        display_id = transaction.transaction_id[:display_width]
        # D2: project the review payload (which carries review_status, the
        # non-negative amount + direction, and the D6 timestamps) plus the three
        # id/group keys into the typed list-row schema.
        rows.append(
            LedgerListRowPayload.model_validate(
                {
                    **review_payload.model_dump(mode="json"),
                    "review_status": review_status,
                    "full_id": transaction.transaction_id,
                    "display_id": display_id,
                    "group_label": result.group_label,
                },
            ),
        )
        iva_category = review_payload.iva_category or ""
        statement_reference = review_payload.statement_reference or ""
        # The narrative and the statement reference are imported text: escape
        # their newlines and tabs so they cannot forge rows or shift the
        # tab-separated columns.
        lines.append(
            f"{display_id}\t{transaction.transaction_id}\t{review_payload.date}\t"
            f"{review_payload.amount}\t{encode_terminal_field(review_payload.description)}\t"
            f"{encode_terminal_field(statement_reference)}\t{iva_category}\t{review_status}",
        )
    return rows, lines


def _ledger_list_column_header() -> str:
    base_header = tr("cli.ledger.list.column_header")
    added = (tr("cli.ledger.labels.statement_reference"), tr("cli.ledger.labels.iva_category"))
    columns = base_header.split("\t")
    if len(columns) >= 2:
        return "\t".join((*columns[:-1], *added, columns[-1]))
    return "\t".join((base_header, *added))


__all__ = [
    "LedgerListProjection",
    "project_ledger_list",
]
