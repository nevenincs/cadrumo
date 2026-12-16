"""Manual ledger transaction update tests for reaffirm/no-op handling."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.manual_update import update_manual_transaction_fields
from cadrumo.application.ledger.models import (
    ManualLedgerTransactionCommand,
    ManualLedgerTransactionPatch,
    ManualLedgerTransactionResult,
)
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.errors import TransactionValidationError

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.transactions.ledger_walk import every_transaction
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import (
    BUCKET_ID,
    repositories,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _create_classified_transaction(
    secure_objects: SecureObjectRepository,
    transaction_repository: TransactionCatalogueRepository,
    event_repository: BucketEventHistoryRepository,
    *,
    operation: PinnedAuthorityOperation,
) -> ManualLedgerTransactionResult:
    """Create a BUSINESS transaction with typical tax fields set."""
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        return create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 1),
                amount=Decimal("121.00"),
                direction=TransactionDirection.OUTGOING,
                description="office supplies",
                business_classification=BusinessClassification.BUSINESS,
                category_id="office-supplies",
                taxable_base=Decimal("100.00"),
                iva_rate=Decimal("0.21"),
                iva_amount=Decimal("21.00"),
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 1, 8, 0, tzinfo=UTC),
            operation=operation,
        )


def test_update_manual_transaction_fields_reaffirmation_noop_returns_stored_transaction(
    secure_objects: SecureObjectRepository,
) -> None:
    """Same-value classification patching returns the stored transaction."""

    transaction_repository, event_repository = repositories(secure_objects)
    created = _create_classified_transaction(
        secure_objects, transaction_repository, event_repository, operation=pinned_operation_for_tests()
    )
    event_count_before = len(list(event_repository.load().for_bucket(BUCKET_ID)))

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        result = update_manual_transaction_fields(
            bucket_id=BUCKET_ID,
            transaction_id=created.ref.transaction_id,
            patch=ManualLedgerTransactionPatch(
                business_classification=BusinessClassification.BUSINESS,
                category_id="office-supplies",
                taxable_base=Decimal("100.00"),
                iva_rate=Decimal("0.21"),
                iva_amount=Decimal("21.00"),
            ),
            actor="operator-C",
            source_command="aeat app ledger classify",
            reaffirm=False,
            ports=ports,
            occurred_at=datetime(2026, 5, 2, 10, 0, tzinfo=UTC),
        )

    assert result.transaction.transaction_id == created.ref.transaction_id
    assert result.bucket_event_ids == ()
    event_count_after = len(list(event_repository.load().for_bucket(BUCKET_ID)))
    assert event_count_after == event_count_before


def test_update_manual_transaction_fields_reaffirm_true_bypasses_outer_guard_but_inner_guard_still_applies(
    secure_objects: SecureObjectRepository,
) -> None:
    """Identical reaffirm patching still raises from the inner mutation guard."""

    transaction_repository, event_repository = repositories(secure_objects)
    created = _create_classified_transaction(
        secure_objects, transaction_repository, event_repository, operation=pinned_operation_for_tests()
    )

    with (
        pytest.raises(TransactionValidationError, match="must change at least one"),
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
        ) as ports,
    ):
        update_manual_transaction_fields(
            bucket_id=BUCKET_ID,
            transaction_id=created.ref.transaction_id,
            patch=ManualLedgerTransactionPatch(
                business_classification=BusinessClassification.BUSINESS,
                category_id="office-supplies",
                taxable_base=Decimal("100.00"),
                iva_rate=Decimal("0.21"),
                iva_amount=Decimal("21.00"),
            ),
            actor="operator-C",
            source_command="aeat app ledger classify",
            reaffirm=True,
            ports=ports,
            occurred_at=datetime(2026, 5, 2, 10, 0, tzinfo=UTC),
        )


def test_update_manual_transaction_fields_reaffirm_true_with_net_change_emits_event(
    secure_objects: SecureObjectRepository,
) -> None:
    """Reaffirming with a net-change patch succeeds and emits events."""

    transaction_repository, event_repository = repositories(secure_objects)
    created = _create_classified_transaction(
        secure_objects, transaction_repository, event_repository, operation=pinned_operation_for_tests()
    )

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        result = update_manual_transaction_fields(
            bucket_id=BUCKET_ID,
            transaction_id=created.ref.transaction_id,
            patch=ManualLedgerTransactionPatch(
                business_classification=BusinessClassification.BUSINESS,
                notes="reaffirmed with corrected notes",
            ),
            actor="operator-C",
            source_command="aeat app ledger classify",
            reaffirm=True,
            ports=ports,
            occurred_at=datetime(2026, 5, 2, 10, 0, tzinfo=UTC),
        )

    assert result.bucket_event_ids != ()
    assert result.transaction.notes == "reaffirmed with corrected notes"
    events = list(event_repository.load().for_bucket(BUCKET_ID))
    new_event_types = [e.event_type for e in events[1:]]
    assert BucketEventType.LEDGER_TRANSACTION_CLASSIFIED in new_event_types


def test_update_manual_transaction_fields_different_classification_bypasses_noop_guard(
    secure_objects: SecureObjectRepository,
) -> None:
    """Different classification patching must bypass the no-op guard."""

    transaction_repository, event_repository = repositories(secure_objects)
    created = _create_classified_transaction(
        secure_objects, transaction_repository, event_repository, operation=pinned_operation_for_tests()
    )

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        result = update_manual_transaction_fields(
            bucket_id=BUCKET_ID,
            transaction_id=created.ref.transaction_id,
            patch=ManualLedgerTransactionPatch(business_classification=BusinessClassification.PERSONAL),
            actor="operator-C",
            source_command="aeat app ledger classify",
            reaffirm=False,
            ports=ports,
            occurred_at=datetime(2026, 5, 2, 10, 0, tzinfo=UTC),
        )

    assert result.transaction.business_classification is BusinessClassification.PERSONAL
    assert result.bucket_event_ids != ()


def test_update_manual_transaction_fields_asset_link_only_patch_is_saved_not_refused(
    secure_objects: SecureObjectRepository,
) -> None:
    """A patch that only links the row to an investment asset is a change the no-op guards must see.

    Both guards run on this path: the outer re-affirmation match and the inner
    mutation check. Either one missing the link would return the stored row or
    refuse the edit, and the register identity the operator supplied would be
    dropped.
    """

    transaction_repository, event_repository = repositories(secure_objects)
    created = _create_classified_transaction(
        secure_objects, transaction_repository, event_repository, operation=pinned_operation_for_tests()
    )

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        result = update_manual_transaction_fields(
            bucket_id=BUCKET_ID,
            transaction_id=created.ref.transaction_id,
            patch=ManualLedgerTransactionPatch(investment_asset_id="bi-0001"),
            actor="operator-C",
            source_command="aeat app ledger classify",
            reaffirm=False,
            ports=ports,
            occurred_at=datetime(2026, 5, 2, 10, 0, tzinfo=UTC),
        )

    assert result.bucket_event_ids != ()
    assert result.transaction.investment_asset_id == "bi-0001"
    stored = every_transaction(transaction_repository, operation=pinned_operation_for_tests()).get(
        result.transaction.transaction_id
    )
    assert stored is not None
    assert stored.investment_asset_id == "bi-0001"
