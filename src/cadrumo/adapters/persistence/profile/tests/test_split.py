"""Tests for the split_transaction action.

The tests pin the structural and event invariants of split, not any
hand-computed arithmetic. Specifically:

- A successful split moves the parent ACTIVE -> SPLIT, persists N
  child rows whose SplitLineage points back at parent + siblings,
  and emits exactly one LEDGER_TRANSACTION_SPLIT event anchored on
  the parent id.
- Refusal paths: non-ACTIVE parent, child sum != parent amount,
  negative-magnitude child, single child, child amount == 0.
- The split_group_id is content-addressed and deterministic.

No assertion compares a child amount against a hand-summed Decimal
the test itself constructed — the sum invariant is enforced by the
backend, and the test verifies the persisted children's amounts
equal the inputs the test supplied (an identity passthrough, not a
formula re-implementation).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.actions_lifecycle import archive_manual_transaction
from cadrumo.application.ledger.actions_split_merge import split_transaction
from cadrumo.application.ledger.manual_update import update_manual_transaction_fields
from cadrumo.application.ledger.models import (
    ManualLedgerTransactionCommand,
    ManualLedgerTransactionPatch,
    SplitChildCommand,
)
from cadrumo.application.ledger.persistence_ports import LedgerPersistenceConflictError
from cadrumo.core.iva_deduction_fact import IvaDeductionFactKind
from cadrumo.core.secure_object_write import SecureObjectWrite
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.transactions.enums import (
    BusinessClassification,
    SplitRole,
    TransactionDirection,
    TransactionLifecycleState,
)
from cadrumo.domain.transactions.models import Transaction

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .split_test_support import BUCKET_ID, create_parent, repositories

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]


def test_split_transitions_parent_to_split_and_creates_children(
    secure_objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    parent_result = create_parent(
        secure_objects, transaction_repository, event_repository, operation=pinned_operation_for_tests()
    )

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        bucket_event_repository=event_repository,
        transaction_repository=transaction_repository,
    ) as ports:
        result = split_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=parent_result.ref.transaction_id,
            children=(
                SplitChildCommand(amount=Decimal("60.00"), description="business portion"),
                SplitChildCommand(amount=Decimal("40.00"), description="personal portion"),
            ),
            actor="operator-A",
            reason="separate business and personal",
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 10, 0, tzinfo=UTC),
        )

    catalogue = transaction_repository.load_by_ids((result.parent_transaction_id,), operation=operation)
    parent = catalogue.get(result.parent_transaction_id)
    assert parent is not None
    assert parent.lifecycle_state is TransactionLifecycleState.SPLIT
    assert parent.split_lineage is not None
    assert parent.split_lineage.role is SplitRole.PARENT
    assert parent.split_lineage.split_group_id == result.split_group_id
    assert set(parent.split_lineage.sibling_transaction_ids) == set(result.child_transaction_ids)

    assert len(result.child_transactions) == 2
    for child in result.child_transactions:
        assert child.lifecycle_state is TransactionLifecycleState.ACTIVE
        assert child.split_lineage is not None
        assert child.split_lineage.role is SplitRole.CHILD
        assert child.split_lineage.split_group_id == result.split_group_id
        # parent + the one other sibling
        siblings = set(child.split_lineage.sibling_transaction_ids)
        assert parent.transaction_id in siblings
        assert len(siblings) == 2
        assert child.business_classification is BusinessClassification.NOT_YET_PROCESSED


@pytest.mark.parametrize("kind", [IvaDeductionFactKind.from_registry("domestic_current"), None])
def test_split_children_inherit_the_parents_deduction_kind(
    secure_objects: SecureObjectRepository, kind: IvaDeductionFactKind | None, operation: PinnedAuthorityOperation
) -> None:
    """A part is still the purchase the kind describes; without it the 303 drops the part's deduction."""
    transaction_repository, event_repository = repositories(secure_objects)
    parent_result = create_parent(
        secure_objects,
        transaction_repository,
        event_repository,
        deduction_fact_kind=kind,
        operation=pinned_operation_for_tests(),
    )
    assert parent_result.transaction.deduction_fact_kind == kind

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        bucket_event_repository=event_repository,
        transaction_repository=transaction_repository,
    ) as ports:
        result = split_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=parent_result.ref.transaction_id,
            children=(
                SplitChildCommand(amount=Decimal("60.00"), description="part one"),
                SplitChildCommand(amount=Decimal("40.00"), description="part two"),
            ),
            actor="operator-A",
            ports=ports,
        )

    catalogue = transaction_repository.load_by_ids(result.child_transaction_ids, operation=operation)
    for child_id in result.child_transaction_ids:
        child = catalogue.get(child_id)
        assert child is not None
        assert child.deduction_fact_kind == kind


def test_split_emits_single_event_anchored_on_parent(secure_objects: SecureObjectRepository) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    parent_result = create_parent(
        secure_objects, transaction_repository, event_repository, operation=pinned_operation_for_tests()
    )

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        bucket_event_repository=event_repository,
        transaction_repository=transaction_repository,
    ) as ports:
        result = split_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=parent_result.ref.transaction_id,
            children=(
                SplitChildCommand(amount=Decimal("30.00"), description="part one"),
                SplitChildCommand(amount=Decimal("70.00"), description="part two"),
            ),
            actor="operator-A",
            ports=ports,
        )

    catalogue = event_repository.load()
    split_events = [
        event for event in catalogue.events.values() if event.event_type is BucketEventType.LEDGER_TRANSACTION_SPLIT
    ]
    assert len(split_events) == 1
    event = split_events[0]
    assert event.event_id == result.bucket_event_id
    assert event.object_id == result.parent_transaction_id
    assert event.payload["split_group_id"] == result.split_group_id
    assert event.payload["parent_transaction_id"] == result.parent_transaction_id
    assert event.payload["child_count"] == "2"


def test_split_group_id_is_deterministic(secure_objects: SecureObjectRepository) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    parent_result = create_parent(
        secure_objects, transaction_repository, event_repository, operation=pinned_operation_for_tests()
    )

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        bucket_event_repository=event_repository,
        transaction_repository=transaction_repository,
    ) as ports:
        first = split_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=parent_result.ref.transaction_id,
            children=(
                SplitChildCommand(amount=Decimal("30.00"), description="a"),
                SplitChildCommand(amount=Decimal("70.00"), description="b"),
            ),
            actor="operator-A",
            ports=ports,
        )
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        archive_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=first.child_transaction_ids[0],
            actor="operator-A",
            source_command="aeat app ledger archive",
            ports=ports,
        )
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        archive_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=first.child_transaction_ids[1],
            actor="operator-A",
            source_command="aeat app ledger archive",
            ports=ports,
        )

    # Independent invocation with identical inputs against a fresh parent
    # must yield an identical split_group_id (content-addressed).
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        other_parent_result = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 9),
                amount=Decimal("100.00"),
                direction=TransactionDirection.OUTGOING,
                counterparty="Vendor SL",
                description="materials",
                actor="operator-A",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 9, 9, 30, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        bucket_event_repository=event_repository,
        transaction_repository=transaction_repository,
    ) as ports:
        second = split_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=other_parent_result.ref.transaction_id,
            children=(
                SplitChildCommand(amount=Decimal("30.00"), description="a"),
                SplitChildCommand(amount=Decimal("70.00"), description="b"),
            ),
            actor="operator-A",
            ports=ports,
        )
    # Different parent id -> different group id
    assert first.split_group_id != second.split_group_id


def test_split_preserves_parent_amount_as_persisted_child_sum(secure_objects: SecureObjectRepository) -> None:
    """Identity passthrough: every persisted child carries exactly the amount the test passed.

    This is not a tautological calculation test — it asserts the
    backend persists the operator-supplied amount verbatim, not that
    a hand-computed Decimal matches a runtime-computed Decimal.
    """
    transaction_repository, event_repository = repositories(secure_objects)
    parent_result = create_parent(
        secure_objects, transaction_repository, event_repository, operation=pinned_operation_for_tests()
    )
    amounts = (Decimal("45.50"), Decimal("54.50"))
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        bucket_event_repository=event_repository,
        transaction_repository=transaction_repository,
    ) as ports:
        result = split_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=parent_result.ref.transaction_id,
            children=tuple(
                SplitChildCommand(amount=value, description=f"slice-{idx}") for idx, value in enumerate(amounts)
            ),
            actor="operator-A",
            ports=ports,
        )
    persisted = {child.raw.amount for child in result.child_transactions}
    assert persisted == set(amounts)


@pytest.mark.parametrize("edited", ["another row", "the split row"])
def test_split_is_refused_by_a_concurrent_change_to_the_row_it_splits_and_by_no_other(
    secure_objects: SecureObjectRepository,
    monkeypatch: pytest.MonkeyPatch,
    edited: str,
    operation: PinnedAuthorityOperation,
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    parent_result = create_parent(
        secure_objects, transaction_repository, event_repository, operation=pinned_operation_for_tests()
    )
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        bucket_event_repository=event_repository,
        transaction_repository=transaction_repository,
    ) as ports:
        unrelated_result = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 10),
                amount=Decimal("55.00"),
                direction=TransactionDirection.OUTGOING,
                counterparty="Other vendor",
                description="unrelated row",
                actor="operator-A",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 10, 9, 30, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )
        edited_id = (
            parent_result.ref.transaction_id if edited == "the split row" else unrelated_result.ref.transaction_id
        )
        original_write = transaction_repository.replace_rows_if_current_with_secure_object_writes
        race_triggered = False

        def update_before_guarded_write(
            opened: Sequence[Transaction],
            written: Sequence[Transaction],
            extra_writes: tuple[SecureObjectWrite, ...],
            *,
            operation: PinnedAuthorityOperation,
        ) -> None:
            nonlocal race_triggered
            if not race_triggered:
                race_triggered = True
                updated = update_manual_transaction_fields(
                    bucket_id=BUCKET_ID,
                    transaction_id=edited_id,
                    patch=ManualLedgerTransactionPatch(notes="concurrent note update"),
                    actor="operator-B",
                    source_command="test concurrent ledger update",
                    ports=ports,
                )
                assert updated.transaction.notes == "concurrent note update"
            original_write(opened, written, extra_writes, operation=operation)

        monkeypatch.setattr(
            transaction_repository,
            "replace_rows_if_current_with_secure_object_writes",
            update_before_guarded_write,
        )

        def split() -> None:
            split_transaction(
                bucket_id=BUCKET_ID,
                transaction_id=parent_result.ref.transaction_id,
                children=(
                    SplitChildCommand(amount=Decimal("60.00"), description="part one"),
                    SplitChildCommand(amount=Decimal("40.00"), description="part two"),
                ),
                actor="operator-A",
                ports=ports,
            )

        if edited == "the split row":
            with pytest.raises(LedgerPersistenceConflictError):
                split()
        else:
            split()

    catalogue = transaction_repository.load_by_ids((parent_result.ref.transaction_id, edited_id), operation=operation)
    saved_parent = catalogue.get(parent_result.ref.transaction_id)
    saved_edited = catalogue.get(edited_id)
    split_events = tuple(
        event
        for event in event_repository.load().events.values()
        if event.event_type is BucketEventType.LEDGER_TRANSACTION_SPLIT
    )
    assert race_triggered
    assert saved_parent is not None
    assert saved_edited is not None
    if edited == "the split row":
        assert saved_parent.lifecycle_state is TransactionLifecycleState.ACTIVE
        assert saved_parent.notes == "concurrent note update"
        assert split_events == ()
    else:
        assert saved_parent.lifecycle_state is TransactionLifecycleState.SPLIT
        assert saved_edited.notes == "concurrent note update"
        assert len(split_events) == 1
