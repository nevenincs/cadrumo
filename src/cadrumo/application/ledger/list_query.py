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

import bisect
from collections.abc import Callable, Sequence
from datetime import date
from typing import TYPE_CHECKING, Final, override

from pydantic import BaseModel, NonNegativeInt, PositiveInt

from ...core.ledger_sort import LedgerSortField, LedgerSortOrder
from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.buckets.event import BucketEventObjectType, BucketEventType
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.transactions.facets import TransactionFacet
from ...domain.transactions.ledger_walk import every_transaction
from ..operations.page_contract import PAGE_LIMIT_DEFAULT, PageCursorRefusedError, PageSortKey
from ..review.filter import LedgerReviewFilterKey, LedgerReviewFilterSpec
from .actions_common import resolve_transaction_repository
from .manual_read import catalogue_member_result, list_manual_transactions
from .models import ManualLedgerTransactionResult
from .read_ports import DatedMovementPageReader, FacetMovementPageReader, LedgerReadPorts
from .review_filter import ledger_review_query_for_spec
from .review_projection import filter_ledger_review_rows, keyed_review_event_transaction_ids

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
    limit: PositiveInt = PAGE_LIMIT_DEFAULT
    after: PageSortKey | None = None
    sort_by: LedgerSortField | None = None
    sort_order: LedgerSortOrder = LedgerSortOrder.ASC
    exclude_llm_rejected: bool = False


class LedgerTransactionListPageV1(BaseModel):
    """The selected window plus the facts needed to describe it honestly.

    ``total`` counts every row that survived filtering, not the window, so a
    caller can say how much it is not showing. ``next_after`` is the position
    of the window's last row when rows follow it, which a caller passes back
    as ``after`` to read them, and ``None`` after the last row.
    """

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: str
    results: tuple[ManualLedgerTransactionResult, ...]
    total: NonNegativeInt
    next_after: PageSortKey | None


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


def _dated_order(query: LedgerTransactionListQuery) -> bool:
    """Whether the listing runs in filing-date order alone, which a row's date and id place."""
    return not query.by_group and query.sort_by in (None, LedgerSortField.DATE)


def _date_descending(query: LedgerTransactionListQuery) -> bool:
    return query.sort_by is LedgerSortField.DATE and query.sort_order is LedgerSortOrder.DESC


def _dated_after(query: LedgerTransactionListQuery) -> tuple[date, str] | None:
    """Return the ``(filing date, transaction id)`` a date-ordered listing continues after.

    Raises:
        PageCursorRefusedError: The position names anything else.
    """
    if query.after is None:
        return None
    match query.after:
        case (str() as filed, str() as transaction_id) if transaction_id:
            try:
                return date.fromisoformat(filed), transaction_id
            except ValueError:
                raise PageCursorRefusedError from None
        case _:
            raise PageCursorRefusedError


def _order_key(
    query: LedgerTransactionListQuery,
) -> Callable[[ManualLedgerTransactionResult], tuple[str, bool, object, str]]:
    """Return the one total order of a listing: group block, rows without a value last, the axis, then the id.

    Named groups come before ungrouped rows when the listing is partitioned.
    A row with no value on the axis sorts last in both directions, and the
    content-addressed id fixes the order between equal rows. With no axis
    chosen the order is the filing date, or the id alone inside each group
    block.
    """
    descending = query.sort_by is not None and query.sort_order is LedgerSortOrder.DESC

    def key(result: ManualLedgerTransactionResult) -> tuple[str, bool, object, str]:
        transaction = result.transaction
        if query.sort_by is not None:
            value = sort_field_value(transaction, query.sort_by)
        else:
            value = "" if query.by_group else _effective_date_sort_value(transaction)
        return (
            (transaction.group_label or _UNGROUPED_SENTINEL) if query.by_group else "",
            query.sort_by is not None and not value,
            _DescendingKey(value) if descending else value,
            transaction.transaction_id,
        )

    return key


def _window_start(
    ordered: Sequence[ManualLedgerTransactionResult],
    query: LedgerTransactionListQuery,
    key: Callable[[ManualLedgerTransactionResult], tuple[str, bool, object, str]],
) -> int:
    """Return where the window starts in ``ordered``: after the position the query names.

    A date-ordered listing continues after a date and an id, so rows stored,
    changed or removed since the page before neither repeat nor hide a row.
    Any other order continues after the row the position names.

    Raises:
        PageCursorRefusedError: The position does not fit this listing's
            order, or names a row the listing no longer holds.
    """
    if query.after is None:
        return 0
    if _dated_order(query):
        after = _dated_after(query)
        if after is None:
            return 0
        filed = after[0].isoformat()
        position = ("", False, _DescendingKey(filed) if _date_descending(query) else filed, after[1])
        return bisect.bisect_right(ordered, position, key=key)
    if len(query.after) == 1:
        for index, result in enumerate(ordered):
            if result.transaction.transaction_id == query.after[0]:
                return index + 1
    raise PageCursorRefusedError


def _page_results(
    results: tuple[ManualLedgerTransactionResult, ...],
    *,
    bucket_id: str,
    query: LedgerTransactionListQuery,
) -> LedgerTransactionListPageV1:
    """Order the selected rows and cut the window after the query's position."""
    key = _order_key(query)
    ordered = sorted(results, key=key)
    start = _window_start(ordered, query, key)
    window = tuple(ordered[start : start + query.limit])
    more = len(ordered) > start + query.limit
    return LedgerTransactionListPageV1(
        bucket_id=bucket_id,
        results=window,
        total=len(ordered),
        next_after=_position_of(window[-1].transaction, query) if more and window else None,
    )


def _position_of(transaction: Transaction, query: LedgerTransactionListQuery) -> PageSortKey:
    """Return the position a listing continues after ``transaction`` from."""
    if _dated_order(query):
        return (_effective_date_sort_value(transaction), transaction.transaction_id)
    return (transaction.transaction_id,)


def _listing_catalogue(
    query: LedgerTransactionListQuery, *, bucket_id: str, ports: LedgerReadPorts, operation: PinnedAuthorityOperation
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
    would select. Without a date-spanned period the filter can keep any row by
    its private values, so the ledger is walked, leaving any refusal to the
    filter that owns it.
    """
    repository = resolve_transaction_repository(bucket_id=bucket_id, repository=ports.transaction_repository)
    period = query.spec.period
    if period is None or not period.has_date_span():
        return every_transaction(repository, operation=operation)
    return repository.partition_by_date_range(period.start_date, period.end_date, operation=operation).in_window


#: The filter clauses an index answers: the period's own, and those a keyed facet records.
_INDEXED_FILTER_KEYS: Final = frozenset(
    {
        LedgerReviewFilterKey.PERIOD,
        LedgerReviewFilterKey.YEAR,
        LedgerReviewFilterKey.STATUS,
        LedgerReviewFilterKey.CLASSIFICATION,
        LedgerReviewFilterKey.DIRECTION,
        LedgerReviewFilterKey.ACCOUNT,
        LedgerReviewFilterKey.ISSUE,
        LedgerReviewFilterKey.IMPORT,
    }
)


def _selected_facets(query: LedgerTransactionListQuery) -> tuple[tuple[TransactionFacet, str | None], ...]:
    """Return the facts the query keeps rows by, each as the facet and value a row carries."""
    spec = query.spec
    stated: list[tuple[TransactionFacet, str | None]] = [
        (facet, value)
        for facet, value in (
            (TransactionFacet.STATUS, spec.status.value if spec.status is not None else None),
            (TransactionFacet.CLASSIFICATION, spec.classification.value if spec.classification is not None else None),
            (TransactionFacet.DIRECTION, spec.direction.value if spec.direction is not None else None),
            (TransactionFacet.ACCOUNT, spec.account),
        )
        if value is not None
    ]
    if query.group is not None:
        # A blank group asks for the rows no group holds.
        stated.append((TransactionFacet.GROUP, query.group.strip() or None))
    return tuple(stated)


def _dated_page(
    query: LedgerTransactionListQuery, bucket_id: str, ports: LedgerReadPorts, *, operation: PinnedAuthorityOperation
) -> LedgerTransactionListPageV1 | None:
    """Serve a date-ordered page from the ledger's indexes, or ``None`` for a selection they cannot place.

    The filing-date index places an unfiltered page, the keyed facet rows one
    that keeps a review status, classification, direction, own account or
    group, and the keyed event routes one that keeps an import or an import
    issue; each decrypts only the page. A text search, a hidden model
    rejection, a group partition or another order reads the catalogue.
    """
    period = query.spec.period
    if (
        (period is not None and not period.has_date_span())
        or query.by_group
        or query.exclude_llm_rejected
        or query.spec.text is not None
        or query.sort_by not in (None, LedgerSortField.DATE)
        or any(clause.key not in _INDEXED_FILTER_KEYS for clause in query.spec.clauses)
    ):
        return None
    facets = _selected_facets(query)
    among = keyed_review_event_transaction_ids(
        import_id=query.spec.import_id,
        issue=query.spec.issue.value if query.spec.issue is not None else None,
        bucket_event_repository=ports.bucket_event_repository,
    )
    if among is None and (query.spec.issue is not None or query.spec.import_id is not None):
        return None
    repository = resolve_transaction_repository(bucket_id=bucket_id, repository=ports.transaction_repository)
    start = period.start_date if period is not None else date.min
    end = period.end_date if period is not None else date.max
    descending = _date_descending(query)
    after = _dated_after(query)
    # One row past the window tells whether rows follow it.
    limit = query.limit + 1
    if facets or among is not None:
        if not isinstance(repository, FacetMovementPageReader):
            return None
        page = repository.load_facet_page(
            start,
            end,
            facets=facets,
            descending=descending,
            after=after,
            limit=limit,
            among=among,
            operation=operation,
        )
    elif isinstance(repository, DatedMovementPageReader):
        page = repository.load_date_page(
            start, end, descending=descending, after=after, limit=limit, operation=operation
        )
    else:
        return None
    if page is None:
        return None
    fetched, total = page
    transactions = fetched[: query.limit]
    return LedgerTransactionListPageV1(
        bucket_id=bucket_id,
        results=tuple(catalogue_member_result(bucket_id, transaction) for transaction in transactions),
        total=total,
        next_after=_position_of(transactions[-1], query) if len(fetched) > query.limit and transactions else None,
    )


def query_ledger_transaction_list(
    query: LedgerTransactionListQuery, *, bucket_id: str, ports: LedgerReadPorts, operation: PinnedAuthorityOperation
) -> LedgerTransactionListPageV1:
    """Select, order, and page one window over a bucket's stored transactions.

    Order of operations is part of the contract: filter, then group selection,
    then one total order (group block, chosen axis, id), then the window after
    the query's position. Ordering before the window is what makes a page mean
    the same thing to every caller.

    Args:
        query: The operator's selection intent.
        bucket_id: The owning profile bucket.
        ports: The canonical bucket-scoped ledger action capabilities.
        operation: The pinned authority operation the caller holds.

    Returns:
        The selected window, how many rows the selection holds, and the
        position to continue after when rows follow the window.

    Raises:
        PageCursorRefusedError: ``query.after`` does not fit the listing's
            order, or names a row the listing no longer holds.

    """
    dated = _dated_page(query, bucket_id, ports, operation=operation)
    if dated is not None:
        return dated
    # One read serves both the listing and the review filter; loading twice
    # decrypted and validated every stored row a second time per filtered list.
    catalogue = _listing_catalogue(query, bucket_id=bucket_id, ports=ports, operation=operation)
    results = list_manual_transactions(bucket_id=bucket_id, ports=ports, catalogue=catalogue, operation=operation)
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
    return _page_results(results, bucket_id=bucket_id, query=query)


__all__ = [
    "LLM_DECISION_EVENT_TYPES",
    "LedgerTransactionListPageV1",
    "LedgerTransactionListQuery",
    "latest_llm_decision_is_rejection",
    "query_ledger_transaction_list",
]
