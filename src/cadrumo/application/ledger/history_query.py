"""What counts as one ledger transaction's history, and in what order.

Answering that is not transport work. It decides which prior identities anchor
a row's events after an id-affecting edit, whether split siblings belong to the
same story, which of the bucket's event types are history at all, and how
evidence events -- which are anchored elsewhere and reference the transaction
only through their payload -- join the chain. All of it lived in the CLI
adapter, so a second surface showing a transaction's history had no choice but
to reimplement the same four decisions.

The two event-type sets are part of the contract rather than an implementation
detail. History is a curated subset: a bucket carries events that are not this
transaction's story, and widening the set silently turns an audit trail into a
log. A :class:`TransactionCatalogue` supplies the transaction identities.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, PositiveInt

from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.buckets.event import BucketEvent, BucketEventObjectType, BucketEventType, bucket_event_order_key
from ...domain.buckets.protocols import BucketEventKeyedReaderProtocol, BucketEventPage, BucketEventSelection
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from .actions_common import resolve_bucket_event_repository, resolve_transaction_repository

if TYPE_CHECKING:
    from collections.abc import Callable

    from ...domain.transactions.models import TransactionCatalogue
    from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol

from .protocols import BucketEventHistoryCoCommitWriterProtocol, TransactionCatalogueCoCommitWriterProtocol

#: Events anchored on the transaction identity itself.
LEDGER_HISTORY_EVENT_TYPES: Final[tuple[BucketEventType, ...]] = (
    BucketEventType.LEDGER_TRANSACTION_CREATED,
    BucketEventType.LEDGER_TRANSACTION_IMPORTED,
    BucketEventType.LEDGER_TRANSACTION_UPDATED,
    BucketEventType.LEDGER_TRANSACTION_CLASSIFIED,
    BucketEventType.LEDGER_TRANSACTION_LLM_SUGGESTION_REJECTED,
    BucketEventType.LEDGER_TRANSACTION_ALLOCATED,
    BucketEventType.LEDGER_TRANSACTION_ARCHIVED,
    BucketEventType.LEDGER_TRANSACTION_STASHED,
    BucketEventType.LEDGER_TRANSACTION_RESTORED,
    BucketEventType.LEDGER_TRANSACTION_REMOVED,
    BucketEventType.LEDGER_TRANSACTION_EXPORTED,
    BucketEventType.LEDGER_TRANSACTION_SPLIT,
    BucketEventType.LEDGER_TRANSACTION_MERGED,
    BucketEventType.LEDGER_TRANSACTION_INVOICE_LINKED,
    BucketEventType.LEDGER_TRANSACTION_INVOICE_UNLINKED,
)

#: Evidence events anchored on their own object, naming the transaction only in
#: their payload. They belong to the row's story but cannot be found by
#: object-id lookup, which is why they are collected separately.
LEDGER_EVIDENCE_HISTORY_EVENT_TYPES: Final[tuple[BucketEventType, ...]] = (
    BucketEventType.PURCHASE_INVOICE_EVIDENCE_ATTACHED,
    BucketEventType.PURCHASE_INVOICE_EVIDENCE_REPLACED,
    BucketEventType.PURCHASE_INVOICE_EVIDENCE_DETACHED,
    BucketEventType.ATTACHMENT_LINKED,
    BucketEventType.ATTACHMENT_REMOVED,
)

#: Events read per page when a reader follows a whole chain.
_WHOLE_READ_PAGE: Final = 500


class LedgerHistoryQuery(BaseModel):
    """One request for a page of a transaction's event chain, newest recorded first.

    ``before`` is the position a previous page handed back, or ``None`` for
    the newest events; ``limit`` bounds the events served.
    """

    model_config = STRICT_FROZEN_CONFIG

    transaction_id: str
    include_split_siblings: bool = False
    before: int | None = None
    limit: PositiveInt = _WHOLE_READ_PAGE


class LedgerHistoryV1(BaseModel):
    """One page of the chain plus the identities it was assembled from.

    ``object_ids`` is returned rather than hidden because it is the answer to
    "why is this event here": an operator looking at events under an id they
    did not ask for is seeing the edit lineage work, not a leak.
    ``next_before`` continues after ``events`` and is ``None`` after the last.
    """

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: str
    transaction_id: str
    object_ids: tuple[str, ...]
    events: tuple[BucketEvent, ...]
    next_before: int | None = None


def ledger_history_object_ids(
    *,
    transaction_id: str,
    transaction_repository: TransactionCatalogueRepositoryProtocol,
    include_split_siblings: bool = False,
    catalogue: TransactionCatalogue | None = None,
    operation: PinnedAuthorityOperation,
) -> tuple[str, ...]:
    """Return the :class:`TransactionCatalogue` event anchors for ``transaction_id``.

    Always the id itself plus every prior id in its edit lineage. An update
    that edits an id-affecting fact anchors the pre-edit events (create,
    import) on the OLD id and everything after on the new one, so walking the
    lineage is what lets an operator holding a superseded id still see the
    whole chain instead of a truncated one.

    Split siblings are a different relationship -- rows that came from the same
    parent, not earlier names for this row -- so they are included only when
    the caller opts in.

    Both relationships are recorded on the row itself, so ``catalogue`` need
    only hold ``transaction_id``'s row: the row read on its own, or the whole
    catalogue its id was resolved against. When it is omitted the whole
    catalogue is loaded.
    """
    if catalogue is None:
        catalogue = transaction_repository.load(operation=operation)
    transaction = catalogue.get(transaction_id)
    object_ids: list[str] = [transaction_id]
    if transaction is not None:
        for entry in transaction.edit_lineage:
            if entry.previous_transaction_id not in object_ids:
                object_ids.append(entry.previous_transaction_id)
    if not include_split_siblings or transaction is None or transaction.split_lineage is None:
        return tuple(object_ids)
    for sibling in transaction.split_lineage.sibling_transaction_ids:
        if sibling not in object_ids:
            object_ids.append(sibling)
    return tuple(object_ids)


def read_ledger_history(
    query: LedgerHistoryQuery,
    *,
    bucket_id: str,
    transaction_repository: TransactionCatalogueCoCommitWriterProtocol,
    bucket_event_repository: BucketEventHistoryCoCommitWriterProtocol,
    transaction_catalogue: TransactionCatalogue | None = None,
    operation: PinnedAuthorityOperation,
) -> LedgerHistoryV1:
    """Read one page of a transaction's event chain, newest recorded first.

    The events are found by the ids that anchor or name them, so a page
    reads only its own events whatever else the history records.

    Args:
        query: The transaction, whether split siblings are included, and the page asked for.
        bucket_id: The owning profile bucket.
        transaction_repository: Explicit bucket-scoped catalogue port.
        bucket_event_repository: Explicit bucket-scoped event-history port.
        transaction_catalogue: The :class:`TransactionCatalogue` already read for prefix resolution, if
            any. It must hold the query's transaction: that row alone, or the whole catalogue.
        operation: The pinned authority operation the caller holds.

    Returns:
        The page, with the anchor ids it came from and the position of the next page.
    """
    tx_repo = resolve_transaction_repository(bucket_id=bucket_id, repository=transaction_repository)
    event_repo = resolve_bucket_event_repository(bucket_id=bucket_id, repository=bucket_event_repository)
    object_ids = ledger_history_object_ids(
        transaction_id=query.transaction_id,
        transaction_repository=tx_repo,
        include_split_siblings=query.include_split_siblings,
        catalogue=transaction_catalogue,
        operation=operation,
    )
    anchored = frozenset(object_ids)

    def keep(event: BucketEvent) -> bool:
        return (
            event.object_type is BucketEventObjectType.LEDGER_TRANSACTION
            and event.object_id in anchored
            and event.event_type in LEDGER_HISTORY_EVENT_TYPES
        ) or (
            event.event_type in LEDGER_EVIDENCE_HISTORY_EVENT_TYPES and event.payload.get("transaction_id") in anchored
        )

    if isinstance(event_repo, BucketEventKeyedReaderProtocol):
        page = event_repo.page_events(
            selection=BucketEventSelection(object_ids=frozenset(anchored), named_transaction_ids=frozenset(anchored)),
            keep=keep,
            before=query.before,
            limit=query.limit,
        )
    else:
        page = _page_of_whole_history(tuple(event_repo.load().values()), keep, query.before, query.limit)
    return LedgerHistoryV1(
        bucket_id=bucket_id,
        transaction_id=query.transaction_id,
        object_ids=object_ids,
        events=page.events,
        next_before=page.next_before,
    )


def read_whole_ledger_history(
    query: LedgerHistoryQuery,
    *,
    bucket_id: str,
    transaction_repository: TransactionCatalogueCoCommitWriterProtocol,
    bucket_event_repository: BucketEventHistoryCoCommitWriterProtocol,
    transaction_catalogue: TransactionCatalogue | None = None,
    operation: PinnedAuthorityOperation,
) -> LedgerHistoryV1:
    """Read every event of one transaction's chain, page after page, in order of occurrence.

    For a reader that needs the whole story of one row, such as the latest
    decision on it; its cost is that row's events, never the history's.

    Core type: :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`.
    """
    events: list[BucketEvent] = []
    page = query.model_copy(update={"before": None, "limit": _WHOLE_READ_PAGE})
    while True:
        read = read_ledger_history(
            page,
            bucket_id=bucket_id,
            transaction_repository=transaction_repository,
            bucket_event_repository=bucket_event_repository,
            transaction_catalogue=transaction_catalogue,
            operation=operation,
        )
        events.extend(read.events)
        if read.next_before is None:
            break
        page = page.model_copy(update={"before": read.next_before})
    events.sort(key=bucket_event_order_key)
    return read.model_copy(update={"events": tuple(events), "next_before": None})


def _page_of_whole_history(
    events: tuple[BucketEvent, ...], keep: Callable[[BucketEvent], bool], before: int | None, limit: int
) -> BucketEventPage:
    """Page a history read whole, newest first: position ``-i`` is the ``i``-th kept event."""
    kept = sorted((event for event in events if keep(event)), key=bucket_event_order_key, reverse=True)
    start = 0 if before is None or before > 0 else 1 - before
    served = kept[start : start + limit]
    more = start + limit < len(kept)
    return BucketEventPage(events=tuple(served), next_before=-(start + limit - 1) if more else None)


__all__ = [
    "LEDGER_EVIDENCE_HISTORY_EVENT_TYPES",
    "LEDGER_HISTORY_EVENT_TYPES",
    "LedgerHistoryQuery",
    "LedgerHistoryV1",
    "ledger_history_object_ids",
    "read_ledger_history",
    "read_whole_ledger_history",
]
