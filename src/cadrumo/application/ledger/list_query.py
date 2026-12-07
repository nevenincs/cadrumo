"""The canonical selection semantics behind one Ledger transaction listing.

Filtering, group selection, sort order, and paging decide WHICH ledger rows an
operator is shown and in what order. That is query policy over stored facts, so
it belongs beside the other Ledger use cases rather than inside whichever
frontend happens to ask: the CLI adapter owned all of it, which left the TUI
with no way to list transactions except by reproducing the same rules a second
time.

The split this module draws is between selecting rows and rendering them. The
page it returns carries canonical application results plus the two facts a
caller needs to describe the window truthfully -- the unfiltered total and
whether the window omits anything -- and nothing about columns, labels, or
line formatting, which stay with the surface that displays them.

Core types:
:class:`~cadrumo.domain.transactions.models.TransactionCatalogue`.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import TYPE_CHECKING, Final, override

from pydantic import BaseModel, NonNegativeInt

from ...core.ledger_sort import LedgerSortField, LedgerSortOrder
from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.buckets.event import BucketEventObjectType, BucketEventType
from ..review.filter import LedgerReviewFilterKey, LedgerReviewFilterSpec
from .actions_common import resolve_transaction_repository
from .manual_read import catalogue_member_result, list_manual_transactions
from .models import ManualLedgerTransactionResult
from .read_ports import DatedMovementPageReader, LedgerReadPorts
from .review_filter import ledger_review_query_for_spec
from .review_projection import filter_ledger_review_rows

if TYPE_CHECKING:
    from ...domain.buckets.event import BucketEventHistoryCatalogue
    from ...domain.transactions.models import Transaction, TransactionCatalogue

#: Sorts after every real group label, so ungrouped rows trail named groups.
_UNGROUPED_SENTINEL: Final[str] = "￿"

#: The two terminal model decisions on a row: an accepted (applied)
#: classification, or a rejection. The most recent of the two is the standing
#: decision. One home, so a surface reading it cannot drift from another.
LLM_DECISION_EVENT_TYPES: Final = (
    BucketEventType.LEDGER_TRANSACTION_CLASSIFIED,
    BucketEventType.LEDGER_TRANSACTION_LLM_SUGGESTION_REJECTED,
)


class LedgerTransactionListQuery(BaseModel):
    """One operator-intent request for a window over the stored ledger."""

    model_config = STRICT_FROZEN_CONFIG

    spec: LedgerReviewFilterSpec
    group: str | None = None
    by_group: bool = False
    limit: int | None = None
    offset: NonNegativeInt = 0
    sort_by: LedgerSortField | None = None
    sort_order: LedgerSortOrder = LedgerSortOrder.ASC
    exclude_llm_rejected: bool = False


class LedgerTransactionListPageV1(BaseModel):
    """The selected window plus the facts needed to describe it honestly.

    ``total`` counts every row that survived filtering, not the window, so a
    caller can say how much it is not showing. ``truncated`` is that judgement
    already made, covering both a window that starts past the first row and one
    that ends before the last.
    """

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: str
    results: tuple[ManualLedgerTransactionResult, ...]
    total: NonNegativeInt
    truncated: bool


class _DescendingKey:
    """A string whose ordering is reversed, so one composite key can mix axes.

    Descending order on the primary axis has to coexist with an ascending
    ``transaction_id`` tie-break in the same tuple. Reversing the comparison on
    this wrapper alone expresses that without sorting twice.
    """

    __slots__ = ("value",)

    def __init__(self, value: str) -> None:
        """Retain the value whose comparison this wrapper inverts."""
        self.value = value

    def __lt__(self, other: _DescendingKey) -> bool:
        """Invert the natural ordering."""
        return other.value < self.value

    @override
    def __eq__(self, other: object) -> bool:
        """Compare only against another reversed key."""
        return isinstance(other, _DescendingKey) and other.value == self.value

    @override
    def __hash__(self) -> int:
        """Hash by the wrapped value so equal keys agree."""
        return hash(self.value)


def _effective_date_sort_value(transaction: Transaction) -> str:
    """Project the effective ledger date used by the default date axis."""
    raw = transaction.raw
    return (raw.value_date or raw.booked_date).isoformat()


def _value_date_sort_value(transaction: Transaction) -> str:
    """Project the optional raw value date, leaving absence sortable last."""
    value_date = transaction.raw.value_date
    return value_date.isoformat() if value_date is not None else ""


def _amount_sort_value(transaction: Transaction) -> str:
    """Project a zero-padded amount so lexical order matches numeric order."""
    # Zero-pad the integer part so lexical order matches numeric order over
    # the non-negative magnitudes (e.g. "9.00" must sort before "10.00").
    return f"{transaction.raw.amount:020.2f}"


def _description_sort_value(transaction: Transaction) -> str:
    """Project the operator-facing description axis."""
    return transaction.raw.description


def _created_at_sort_value(transaction: Transaction) -> str:
    """Project the persistence creation timestamp axis."""
    return transaction.created_at.isoformat()


def _modified_at_sort_value(transaction: Transaction) -> str:
    """Project the persistence modification timestamp axis."""
    return transaction.modified_at.isoformat()


def _classified_at_sort_value(transaction: Transaction) -> str:
    """Project the optional classification timestamp axis."""
    return transaction.classified_at.isoformat() if transaction.classified_at is not None else ""


def _lifecycle_state_sort_value(transaction: Transaction) -> str:
    """Project the lifecycle-state token axis."""
    return transaction.lifecycle_state.value


def _classification_sort_value(transaction: Transaction) -> str:
    """Project the business-classification token axis."""
    return transaction.business_classification.value


_SORT_FIELD_PROJECTORS: Final[dict[LedgerSortField, Callable[[Transaction], str]]] = {
    LedgerSortField.DATE: _effective_date_sort_value,
    LedgerSortField.VALUE_DATE: _value_date_sort_value,
    LedgerSortField.AMOUNT: _amount_sort_value,
    LedgerSortField.DESCRIPTION: _description_sort_value,
    LedgerSortField.CREATED_AT: _created_at_sort_value,
    LedgerSortField.MODIFIED_AT: _modified_at_sort_value,
    LedgerSortField.CLASSIFIED_AT: _classified_at_sort_value,
    LedgerSortField.LIFECYCLE_STATE: _lifecycle_state_sort_value,
    LedgerSortField.CLASSIFICATION: _classification_sort_value,
}


def sort_field_value(transaction: Transaction, field: LedgerSortField) -> str:
    """Project one sort axis to a string so ordering can never raise."""
    return _SORT_FIELD_PROJECTORS.get(field, _classification_sort_value)(transaction)


def sort_ledger_results(
    results: tuple[ManualLedgerTransactionResult, ...],
    *,
    sort_by: LedgerSortField,
    sort_order: LedgerSortOrder,
) -> tuple[ManualLedgerTransactionResult, ...]:
    """Stably order ``results`` on one axis, tie-broken by transaction id.

    The composite key is ``(missing, primary, transaction_id)``: a row with no
    value on the axis always sorts last regardless of direction, and the
    content-addressed id makes the order deterministic between equal rows.
    """
    descending = sort_order is LedgerSortOrder.DESC

    def composite_key(result: ManualLedgerTransactionResult) -> tuple[bool, object, str]:
        value = sort_field_value(result.transaction, sort_by)
        primary: object = _DescendingKey(value) if descending else value
        return (not value, primary, result.transaction.transaction_id)

    return tuple(sorted(results, key=composite_key))


def latest_llm_decision_is_rejection(
    event_catalogue: BucketEventHistoryCatalogue,
    transaction_id: str,
) -> bool:
    """Report whether this transaction's most recent model decision was a rejection.

    Reads the event history only and never consults ``review_status``: a
    rejection is a decision that was made, which the current status cannot
    distinguish from a row that was never assessed.
    """
    decisions = [
        event
        for event in event_catalogue.for_object(
            object_type=BucketEventObjectType.LEDGER_TRANSACTION,
            object_id=transaction_id,
        )
        if event.event_type in LLM_DECISION_EVENT_TYPES
    ]
    if not decisions:
        return False
    decisions.sort(key=lambda event: event.occurred_at)
    return decisions[-1].event_type is BucketEventType.LEDGER_TRANSACTION_LLM_SUGGESTION_REJECTED


def _filter_by_review_spec(
    results: tuple[ManualLedgerTransactionResult, ...],
    *,
    query: LedgerTransactionListQuery,
    bucket_id: str,
    ports: LedgerReadPorts,
    catalogue: TransactionCatalogue,
) -> tuple[ManualLedgerTransactionResult, ...]:
    """Apply the canonical review-filter projection when clauses are present."""
    if not query.spec.clauses:
        return results
    matching = filter_ledger_review_rows(
        rows=tuple(catalogue.values()),
        query=ledger_review_query_for_spec(query.spec, bucket_id=bucket_id),
        bucket_event_repository=ports.bucket_event_repository,
        catalogue=catalogue,
    )
    matching_ids = {row.transaction_id for row in matching}
    return tuple(item for item in results if item.transaction.transaction_id in matching_ids)


def _exclude_rejected_results(
    results: tuple[ManualLedgerTransactionResult, ...],
    *,
    query: LedgerTransactionListQuery,
    ports: LedgerReadPorts,
) -> tuple[ManualLedgerTransactionResult, ...]:
    """Drop rows whose latest model decision is a rejection when requested."""
    if not query.exclude_llm_rejected:
        return results
    catalogue = ports.bucket_event_repository.load()
    return tuple(
        item for item in results if not latest_llm_decision_is_rejection(catalogue, item.transaction.transaction_id)
    )


def _filter_by_group(
    results: tuple[ManualLedgerTransactionResult, ...],
    *,
    group: str | None,
) -> tuple[ManualLedgerTransactionResult, ...]:
    """Keep only the requested normalized group label."""
    if group is None:
        return results
    wanted = group.strip() or None
    return tuple(item for item in results if item.transaction.group_label == wanted)


def _sort_if_requested(
    results: tuple[ManualLedgerTransactionResult, ...],
    *,
    sort_by: LedgerSortField | None,
    sort_order: LedgerSortOrder,
) -> tuple[ManualLedgerTransactionResult, ...]:
    """Apply the requested primary sort while retaining the stored order otherwise."""
    if sort_by is None:
        return results
    return sort_ledger_results(results, sort_by=sort_by, sort_order=sort_order)


def _partition_by_group(
    results: tuple[ManualLedgerTransactionResult, ...],
    *,
    by_group: bool,
    sort_by: LedgerSortField | None,
) -> tuple[ManualLedgerTransactionResult, ...]:
    """Partition named groups before ungrouped rows without changing their order."""
    if not by_group:
        return results
    return tuple(
        sorted(
            results,
            key=lambda item: (
                item.transaction.group_label or _UNGROUPED_SENTINEL,
                # Only the residual tie-break when no axis was chosen;
                # otherwise the stable sort above already holds the order.
                item.transaction.transaction_id if sort_by is None else "",
            ),
        )
    )


def _page_results(
    results: tuple[ManualLedgerTransactionResult, ...],
    *,
    bucket_id: str,
    limit: int | None,
    offset: int,
) -> LedgerTransactionListPageV1:
    """Build the truthful unpaged total and requested result window."""
    total = len(results)
    window_end = total if limit is None else min(offset + limit, total)
    return LedgerTransactionListPageV1(
        bucket_id=bucket_id,
        results=results[offset:window_end],
        total=total,
        truncated=offset > 0 or window_end < total,
    )


def _listing_catalogue(
    query: LedgerTransactionListQuery,
    *,
    bucket_id: str,
    ports: LedgerReadPorts,
) -> TransactionCatalogue:
    """Read only the stored rows this listing's filters can select.

    A period filter keys on the ledger filing date (value date, else booked
    date), which is the date the plaintext routing index records. Asking the
    repository for that window's date partition therefore decrypts only rows
    that can match instead of every row in the bucket. The partition runs its
    own completeness gate and falls back to a full scan when the index is
    stale or partial, so a period page can be slow but never silently short.

    The in-window half is a superset chosen by each row's eligible date span,
    which can reach past its filing date; the review filter's period predicate
    still narrows it to the filing date, so the page is the one a full scan
    would select. Without a date-spanned period the whole catalogue is read,
    leaving any refusal to the filter that owns it.
    """
    repository = resolve_transaction_repository(bucket_id=bucket_id, repository=ports.transaction_repository)
    period = query.spec.period
    if period is None or not period.has_date_span():
        return repository.load()
    return repository.partition_by_date_range(period.start_date, period.end_date).in_window


def _dated_page(
    query: LedgerTransactionListQuery, bucket_id: str, ports: LedgerReadPorts
) -> LedgerTransactionListPageV1 | None:
    period = query.spec.period
    if (
        (period is not None and not period.has_date_span())
        or (period is None and bool(query.spec.clauses))
        or query.limit is None
        or query.limit <= 0
        or query.group is not None
        or query.by_group
        or query.exclude_llm_rejected
        or any(
            value is not None
            for value in (
                query.spec.status,
                query.spec.issue,
                query.spec.import_id,
                query.spec.classification,
                query.spec.text,
                query.spec.direction,
                query.spec.account,
            )
        )
        or query.sort_by not in (None, LedgerSortField.DATE)
        or any(
            clause.key not in (LedgerReviewFilterKey.PERIOD, LedgerReviewFilterKey.YEAR)
            for clause in query.spec.clauses
        )
    ):
        return None
    repository = resolve_transaction_repository(bucket_id=bucket_id, repository=ports.transaction_repository)
    if not isinstance(repository, DatedMovementPageReader):
        return None
    page = repository.load_date_page(
        period.start_date if period is not None else date.min,
        period.end_date if period is not None else date.max,
        descending=query.sort_by is LedgerSortField.DATE and query.sort_order is LedgerSortOrder.DESC,
        offset=query.offset,
        limit=query.limit,
    )
    if page is None:
        return None
    transactions, total = page
    return LedgerTransactionListPageV1(
        bucket_id=bucket_id,
        results=tuple(catalogue_member_result(bucket_id, transaction) for transaction in transactions),
        total=total,
        truncated=query.offset > 0 or query.offset + len(transactions) < total,
    )


def query_ledger_transaction_list(
    query: LedgerTransactionListQuery,
    *,
    bucket_id: str,
    ports: LedgerReadPorts,
) -> LedgerTransactionListPageV1:
    """Select, order, and page one window over a bucket's stored transactions.

    Order of operations is part of the contract: filter, then group selection,
    then sort, then group partitioning, then paging. Sorting before paging is
    what makes a page mean the same thing to every caller, and partitioning
    after sorting keeps the chosen order inside each group block.

    Args:
        query: The operator's selection intent.
        bucket_id: The owning profile bucket.
        ports: The canonical bucket-scoped ledger action capabilities.

    Returns:
        The selected window with its unfiltered total and truncation flag.

    """
    dated = _dated_page(query, bucket_id, ports)
    if dated is not None:
        return dated
    # One read serves both the listing and the review filter; loading twice
    # decrypted and validated every stored row a second time per filtered list.
    catalogue = _listing_catalogue(query, bucket_id=bucket_id, ports=ports)
    results = list_manual_transactions(bucket_id=bucket_id, ports=ports, catalogue=catalogue)
    results = _filter_by_review_spec(
        results,
        query=query,
        bucket_id=bucket_id,
        ports=ports,
        catalogue=catalogue,
    )
    results = _exclude_rejected_results(
        results,
        query=query,
        ports=ports,
    )
    results = _filter_by_group(results, group=query.group)
    results = _sort_if_requested(
        results,
        sort_by=query.sort_by,
        sort_order=query.sort_order,
    )
    results = _partition_by_group(
        results,
        by_group=query.by_group,
        sort_by=query.sort_by,
    )
    return _page_results(
        results,
        bucket_id=bucket_id,
        limit=query.limit,
        offset=query.offset,
    )


__all__ = [
    "LLM_DECISION_EVENT_TYPES",
    "LedgerTransactionListPageV1",
    "LedgerTransactionListQuery",
    "latest_llm_decision_is_rejection",
    "query_ledger_transaction_list",
    "sort_ledger_results",
]
