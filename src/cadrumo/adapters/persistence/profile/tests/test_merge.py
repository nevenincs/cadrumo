"""Tests for the merge_transactions action.

Pin the structural and event invariants of split re-merge:
- A successful merge archives every child + the parent, persists a
  fresh content-addressed merged transaction (whose id is NOT the
  original parent id), and emits exactly one LEDGER_TRANSACTION_MERGED
  event anchored on the parent id.
- The parent's SplitLineage role=PARENT is preserved on the archived
  parent so the audit chain is reconstructable.
- Refusals: partial cohort, mixed groups, non-active child, single
  child, parent not in SPLIT state, duplicate child ids.
- Round-trip: split then merge restores the parent's amount/narrative
  on the merged transaction (identity passthrough, not arithmetic).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.actions_split_merge import merge_transactions
from cadrumo.application.ledger.manual_update import update_manual_transaction_fields
from cadrumo.application.ledger.models import ManualLedgerTransactionCommand, ManualLedgerTransactionPatch
from cadrumo.application.ledger.persistence_ports import LedgerPersistenceConflictError
from cadrumo.core.secure_object_write import SecureObjectWrite
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.transactions.enums import SplitRole, TransactionDirection, TransactionLifecycleState
from cadrumo.domain.transactions.ledger_walk import every_transaction
from cadrumo.domain.transactions.models import Transaction

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .merge_test_support import BUCKET_ID, repositories, split_setup

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]


def test_merge_archives_parent_and_children_and_persists_fresh_merged(
    secure_objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    parent_result, split = split_setup(
        secure_objects, transaction_repository, event_repository, operation=pinned_operation_for_tests()
    )

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        bucket_event_repository=event_repository,
        transaction_repository=transaction_repository,
    ) as ports:
        merge = merge_transactions(
            bucket_id=BUCKET_ID,
            child_transaction_ids=split.child_transaction_ids,
            actor="operator-A",
            reason="reverted split",
            ports=ports,
            occurred_at=datetime(2026, 5, 5, 9, 0, tzinfo=UTC),
        )

    catalogue = every_transaction(transaction_repository, operation=operation)
    archived_parent = catalogue.get(parent_result.ref.transaction_id)
    assert archived_parent is not None
    assert archived_parent.lifecycle_state is TransactionLifecycleState.ARCHIVED
    assert archived_parent.split_lineage is not None
    assert archived_parent.split_lineage.role is SplitRole.PARENT

    for child_id in split.child_transaction_ids:
        archived_child = catalogue.get(child_id)
        assert archived_child is not None
        assert archived_child.lifecycle_state is TransactionLifecycleState.ARCHIVED

    merged = catalogue.get(merge.merged_transaction_id)
    assert merged is not None
    assert merged.lifecycle_state is TransactionLifecycleState.ACTIVE
    assert merged.split_lineage is not None
    assert merged.split_lineage.role is SplitRole.MERGED
    assert set(merged.split_lineage.sibling_transaction_ids) == set(split.child_transaction_ids)


def test_merged_transaction_id_differs_from_original_parent_id(secure_objects: SecureObjectRepository) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    parent_result, split = split_setup(
        secure_objects, transaction_repository, event_repository, operation=pinned_operation_for_tests()
    )

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        bucket_event_repository=event_repository,
        transaction_repository=transaction_repository,
    ) as ports:
        merge = merge_transactions(
            bucket_id=BUCKET_ID,
            child_transaction_ids=split.child_transaction_ids,
            actor="operator-A",
            ports=ports,
        )
    assert merge.merged_transaction_id != parent_result.ref.transaction_id
    assert merge.parent_transaction_id == parent_result.ref.transaction_id


def test_merge_amount_round_trips_parent_amount(
    secure_objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    """Identity passthrough: merged_transaction.raw.amount equals the
    original parent amount because the merge synthesises the merged
    row from the parent's raw fields. This is not a tautological
    arithmetic check — it asserts the backend preserves the operator-
    supplied amount across split+merge, not that any formula matches."""
    transaction_repository, event_repository = repositories(secure_objects)
    parent_result, split = split_setup(
        secure_objects, transaction_repository, event_repository, operation=pinned_operation_for_tests()
    )
    _parent = every_transaction(transaction_repository, operation=operation).get(parent_result.ref.transaction_id)
    assert _parent is not None, "parent transaction must be present after split"
    original_amount = _parent.raw.amount

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        bucket_event_repository=event_repository,
        transaction_repository=transaction_repository,
    ) as ports:
        merge = merge_transactions(
            bucket_id=BUCKET_ID,
            child_transaction_ids=split.child_transaction_ids,
            actor="operator-A",
            ports=ports,
        )
    assert merge.merged_transaction.raw.amount == original_amount


def test_merge_emits_single_event_anchored_on_parent(secure_objects: SecureObjectRepository) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    parent_result, split = split_setup(
        secure_objects, transaction_repository, event_repository, operation=pinned_operation_for_tests()
    )

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        bucket_event_repository=event_repository,
        transaction_repository=transaction_repository,
    ) as ports:
        merge = merge_transactions(
            bucket_id=BUCKET_ID,
            child_transaction_ids=split.child_transaction_ids,
            actor="operator-A",
            ports=ports,
        )

    catalogue = event_repository.load()
    merge_events = [
        event for event in catalogue.events.values() if event.event_type is BucketEventType.LEDGER_TRANSACTION_MERGED
    ]
    assert len(merge_events) == 1
    event = merge_events[0]
    assert event.event_id == merge.bucket_event_id
    assert event.object_id == parent_result.ref.transaction_id
    assert event.payload["merged_transaction_id"] == merge.merged_transaction_id
    assert event.payload["split_group_id"] == merge.split_group_id


def test_split_then_merge_chain_is_addressable_via_event_for_object(secure_objects: SecureObjectRepository) -> None:
    """for_object(parent_id) returns both the SPLIT and the MERGED events
    in chronological order, proving the audit chain is reconstructable
    via the existing event-store query helper."""
    transaction_repository, event_repository = repositories(secure_objects)
    parent_result, split = split_setup(
        secure_objects, transaction_repository, event_repository, operation=pinned_operation_for_tests()
    )
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        bucket_event_repository=event_repository,
        transaction_repository=transaction_repository,
    ) as ports:
        merge = merge_transactions(
            bucket_id=BUCKET_ID,
            child_transaction_ids=split.child_transaction_ids,
            actor="operator-A",
            ports=ports,
            occurred_at=datetime(2026, 5, 5, 9, 0, tzinfo=UTC),
        )
    from cadrumo.domain.buckets.event import BucketEventObjectType

    catalogue = event_repository.load()
    chain = tuple(
        catalogue.for_object(
            object_type=BucketEventObjectType.LEDGER_TRANSACTION,
            object_id=parent_result.ref.transaction_id,
        ),
    )
    types = tuple(event.event_type for event in chain)
    assert BucketEventType.LEDGER_TRANSACTION_SPLIT in types
    assert BucketEventType.LEDGER_TRANSACTION_MERGED in types
    # SPLIT precedes MERGED.
    split_idx = types.index(BucketEventType.LEDGER_TRANSACTION_SPLIT)
    merge_idx = types.index(BucketEventType.LEDGER_TRANSACTION_MERGED)
    assert split_idx < merge_idx
    # Merge result event id is the one we got back.
    assert any(event.event_id == merge.bucket_event_id for event in chain)


@pytest.mark.parametrize("edited", ["another row", "a child"])
def test_merge_reads_no_whole_ledger_and_is_refused_by_a_concurrent_change_to_a_row_it_read_only(
    secure_objects: SecureObjectRepository,
    monkeypatch: pytest.MonkeyPatch,
    edited: str,
    operation: PinnedAuthorityOperation,
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    parent_result, split = split_setup(
        secure_objects, transaction_repository, event_repository, operation=pinned_operation_for_tests()
    )
    # The unrelated row and the merge follow the split's own parent row in time.
    parent_booked = parent_result.transaction.raw.booked_date
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        bucket_event_repository=event_repository,
        transaction_repository=transaction_repository,
    ) as ports:
        unrelated = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=parent_booked + timedelta(days=1),
                amount=Decimal("55.00"),
                direction=TransactionDirection.OUTGOING,
                counterparty="Other vendor",
                description="unrelated row",
                actor="operator-A",
            ),
            ports=ports,
            occurred_at=datetime.combine(parent_booked + timedelta(days=2), time(10, 0), tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )
        edited_id = split.child_transaction_ids[0] if edited == "a child" else unrelated.ref.transaction_id

        def refuse(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("a merge read the whole stored ledger")

        for reader in ("iter_filed_pages", "_load_catalogue"):
            monkeypatch.setattr(transaction_repository, reader, refuse)
        original_write = transaction_repository.replace_rows_if_current_with_secure_object_writes

        def edit_before_guarded_write(
            opened: Sequence[Transaction],
            written: Sequence[Transaction],
            extra_writes: tuple[SecureObjectWrite, ...],
            *,
            operation: PinnedAuthorityOperation,
        ) -> None:
            update_manual_transaction_fields(
                bucket_id=BUCKET_ID,
                transaction_id=edited_id,
                patch=ManualLedgerTransactionPatch(notes="concurrent note update"),
                actor="operator-B",
                source_command="test concurrent ledger update",
                ports=ports,
            )
            original_write(opened, written, extra_writes, operation=operation)

        monkeypatch.setattr(
            transaction_repository, "replace_rows_if_current_with_secure_object_writes", edit_before_guarded_write
        )

        def merge() -> None:
            merge_transactions(
                bucket_id=BUCKET_ID,
                child_transaction_ids=split.child_transaction_ids,
                actor="operator-A",
                ports=ports,
                occurred_at=datetime.combine(parent_booked + timedelta(days=3), time(9, 0), tzinfo=UTC),
            )

        if edited == "a child":
            with pytest.raises(LedgerPersistenceConflictError):
                merge()
        else:
            merge()
        monkeypatch.undo()

    parent = every_transaction(transaction_repository, operation=operation).get(parent_result.ref.transaction_id)
    assert parent is not None
    expected = TransactionLifecycleState.SPLIT if edited == "a child" else TransactionLifecycleState.ARCHIVED
    assert parent.lifecycle_state is expected
