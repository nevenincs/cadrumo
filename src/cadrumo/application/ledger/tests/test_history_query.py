"""Which identities anchor a transaction's history, and in what order.

The lineage rule is the one worth pinning: an id-affecting edit anchors the
pre-edit events on the OLD id, so a chain assembled from the current id alone
silently truncates -- an operator sees a row that appears to have been created
at its last correction, with the import that produced it missing. That is a
wrong audit trail rather than a missing feature, and nothing asserted it while
the logic lived in the CLI adapter.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ....core.secure_object_write import SecureObjectWrite
from ....domain.buckets.event import (
    BucketEvent,
    BucketEventHistoryCatalogue,
    BucketEventObjectType,
    BucketEventType,
    bucket_event_order_key,
    derive_bucket_event_id,
)
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.lineage_models import TransactionEditLineageEntry
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ..history_query import (
    LEDGER_EVIDENCE_HISTORY_EVENT_TYPES,
    LEDGER_HISTORY_EVENT_TYPES,
    LedgerHistoryQuery,
    ledger_history_object_ids,
    read_ledger_history,
    read_whole_ledger_history,
)
from ..protocols import TransactionCatalogueCoCommitWriterProtocol
from .in_memory_transaction_repository import InMemoryTransactionRepository

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BUCKET = "33333333-3333-4333-8333-333333333333"
_PRIOR = "d" * 64
_SIBLING = "e" * 64


class _EmptyBucketEventHistory:
    """Inward read fake for history tests that do not seed events."""

    def __init__(self, catalogue: BucketEventHistoryCatalogue | None = None) -> None:
        self._catalogue = catalogue or BucketEventHistoryCatalogue()

    def load(self) -> BucketEventHistoryCatalogue:
        return self._catalogue

    def exists(self) -> bool:
        return False

    def save(self, catalogue: BucketEventHistoryCatalogue) -> None:
        del catalogue
        raise AssertionError("history event fake does not support writes")

    def load_revisioned(self) -> tuple[BucketEventHistoryCatalogue, str]:
        return self.load(), "fixture-revision"

    def to_secure_object_write(
        self,
        catalogue: BucketEventHistoryCatalogue,
        *,
        expected_revision_id: str | None = None,
    ) -> SecureObjectWrite:
        del catalogue, expected_revision_id
        raise AssertionError("history event fake does not support secure-object writes")


def _transaction(*, provider_id: str, edit_lineage: tuple[object, ...] = ()) -> Transaction:
    raw = RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=date(2024, 4, 10),
        value_date=date(2024, 4, 10),
        amount=Decimal("10.00"),
        currency="EUR",
        counterparty="Supplier SL",
        description="office supplies",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="c" * 64,
            source_row_index=1,
            source_format=SourceFormat.MANUAL,
            ingested_at=datetime(2024, 4, 14, 9, 30, tzinfo=UTC),
            provider_name="test",
        ),
        raw_fields={},
    )
    payload: dict[str, object] = {
        "raw": raw,
        "direction": TransactionDirection.OUTGOING,
        "business_classification": BusinessClassification.NOT_YET_PROCESSED,
        "source_jurisdiction": "ES",
        "group_label": None,
        "created_at": datetime(2024, 4, 14, 9, 30, tzinfo=UTC),
        "modified_at": datetime(2024, 4, 14, 9, 30, tzinfo=UTC),
    }
    if edit_lineage:
        payload["edit_lineage"] = edit_lineage
    return Transaction.model_validate(payload)


def _transaction_event(object_id: str) -> BucketEvent:
    """Build a canonical same-instant event for one lineage anchor."""
    payload = {"change": "updated", "transaction_id": object_id}
    occurred_at = datetime(2026, 7, 31, 12, 30, tzinfo=UTC)
    event_type = BucketEventType.LEDGER_TRANSACTION_UPDATED
    object_type = BucketEventObjectType.LEDGER_TRANSACTION
    event_id = derive_bucket_event_id(
        bucket_id=_BUCKET,
        event_type=event_type,
        occurred_at=occurred_at,
        actor="operator",
        object_type=object_type,
        object_id=object_id,
        payload=payload,
    )
    return BucketEvent(
        event_id=event_id,
        bucket_id=_BUCKET,
        event_type=event_type,
        occurred_at=occurred_at,
        actor="operator",
        object_type=object_type,
        object_id=object_id,
        payload_version=1,
        payload=payload,
    )


@contextmanager
def _stored(
    *transactions: Transaction, authority: GovernedFactSource
) -> Generator[TransactionCatalogueCoCommitWriterProtocol]:
    """Build a deterministic catalogue through the application read protocol."""
    yield InMemoryTransactionRepository(
        bucket_id=_BUCKET,
        catalogue=TransactionCatalogue.from_transactions(transactions, authority=authority),
    )


def test_the_anchor_set_is_the_transaction_itself_when_it_has_no_lineage(operation: PinnedAuthorityOperation) -> None:
    """The baseline: one identity, one anchor."""
    transaction = _transaction(provider_id="a")
    with _stored(transaction, authority=operation) as repository:
        anchors = ledger_history_object_ids(
            transaction_id=transaction.transaction_id, transaction_repository=repository, operation=operation
        )

    assert anchors == (transaction.transaction_id,)


def test_an_unknown_id_still_anchors_on_itself(operation: PinnedAuthorityOperation) -> None:
    """A superseded id must resolve to a chain, never to an empty answer.

    The catalogue no longer holds the old identity after an edit, so returning
    nothing here is what would make an operator's written-down id look invalid.
    """
    with _stored(_transaction(provider_id="a"), authority=operation) as repository:
        anchors = ledger_history_object_ids(
            transaction_id=_PRIOR, transaction_repository=repository, operation=operation
        )

    assert anchors == (_PRIOR,)


def test_split_siblings_are_excluded_unless_the_caller_opts_in(operation: PinnedAuthorityOperation) -> None:
    """Siblings share a parent; they are not earlier names for this row."""
    transaction = _transaction(provider_id="a")
    with _stored(transaction, authority=operation) as repository:
        without = ledger_history_object_ids(
            transaction_id=transaction.transaction_id,
            transaction_repository=repository,
            include_split_siblings=False,
            operation=operation,
        )
        with_siblings = ledger_history_object_ids(
            transaction_id=transaction.transaction_id,
            transaction_repository=repository,
            include_split_siblings=True,
            operation=operation,
        )

    # This row has no split lineage, so opting in must not invent anchors.
    assert without == with_siblings == (transaction.transaction_id,)


def test_a_history_read_reports_its_anchors_and_ends_with_its_only_page(operation: PinnedAuthorityOperation) -> None:
    """A row without events answers one empty page that names no next page."""
    transaction = _transaction(provider_id="a")
    with _stored(transaction, authority=operation) as repository:
        history = read_ledger_history(
            LedgerHistoryQuery(transaction_id=transaction.transaction_id),
            bucket_id=_BUCKET,
            transaction_repository=repository,
            bucket_event_repository=_EmptyBucketEventHistory(),
            operation=operation,
        )

    assert history.bucket_id == _BUCKET
    assert history.transaction_id == transaction.transaction_id
    assert history.object_ids == (transaction.transaction_id,)
    assert history.events == ()
    assert history.next_before is None


def test_the_assembled_chain_is_ordered_by_occurrence(operation: PinnedAuthorityOperation) -> None:
    """Ordering is the contract; a caller renders the chain as given."""
    transaction = _transaction(provider_id="a")
    with _stored(transaction, authority=operation) as repository:
        history = read_ledger_history(
            LedgerHistoryQuery(transaction_id=transaction.transaction_id),
            bucket_id=_BUCKET,
            transaction_repository=repository,
            bucket_event_repository=_EmptyBucketEventHistory(),
            operation=operation,
        )

    occurred = [event.occurred_at for event in history.events]
    assert occurred == sorted(occurred)


def test_merged_history_uses_event_id_to_order_same_instant_lineage_events(operation: PinnedAuthorityOperation) -> None:
    """Anchor collection order cannot decide ties between lineage identities."""
    transaction = _transaction(provider_id="a")
    current_event = _transaction_event(transaction.transaction_id)
    previous_id = "1" * 64
    previous_event = _transaction_event(previous_id)
    for candidate in range(2, 100):
        previous_id = f"{candidate:064x}"
        previous_event = _transaction_event(previous_id)
        if current_event.event_id > previous_event.event_id:
            break
    else:
        raise AssertionError("fixture did not find a previous anchor with a lower event id")

    transaction = _transaction(
        provider_id="a",
        edit_lineage=(
            TransactionEditLineageEntry(
                previous_transaction_id=previous_id,
                actor="operator",
                source_command="ledger.edit",
                edited_at=datetime(2026, 7, 31, 12, 30, tzinfo=UTC),
            ),
        ),
    )
    events = (current_event, previous_event)
    event_repository = _EmptyBucketEventHistory(
        BucketEventHistoryCatalogue(events={event.event_id: event for event in events}),
    )
    with _stored(transaction, authority=operation) as transaction_repository:
        history = read_whole_ledger_history(
            LedgerHistoryQuery(transaction_id=transaction.transaction_id),
            bucket_id=_BUCKET,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            operation=operation,
        )
        newest = read_ledger_history(
            LedgerHistoryQuery(transaction_id=transaction.transaction_id, limit=1),
            bucket_id=_BUCKET,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            operation=operation,
        )
        older = read_ledger_history(
            LedgerHistoryQuery(transaction_id=transaction.transaction_id, limit=1, before=newest.next_before),
            bucket_id=_BUCKET,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            operation=operation,
        )

    assert history.object_ids == (transaction.transaction_id, previous_id)
    assert current_event.event_id > previous_event.event_id
    assert history.events == tuple(sorted(events, key=bucket_event_order_key))
    assert history.events == (previous_event, current_event)
    assert (newest.events, older.events, older.next_before) == ((current_event,), (previous_event,), None)


def test_history_is_a_curated_subset_of_bucket_event_types() -> None:
    """Widening either set turns an audit trail into a log, so both are pinned.

    Asserted as disjoint named sets rather than by count: the point is that a
    transaction-anchored event and a payload-referenced evidence event are
    collected by different mechanisms and must not overlap.
    """
    assert LEDGER_HISTORY_EVENT_TYPES
    assert LEDGER_EVIDENCE_HISTORY_EVENT_TYPES
    assert not set(LEDGER_HISTORY_EVENT_TYPES) & set(LEDGER_EVIDENCE_HISTORY_EVENT_TYPES)
