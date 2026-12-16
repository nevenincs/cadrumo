"""Manual ledger transaction application tests split by workflow."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.manual_update import update_manual_transaction
from cadrumo.application.ledger.models import ManualLedgerTransactionCommand, ManualLedgerTransactionResult
from cadrumo.domain.buckets.event import BucketEvent, BucketEventType
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.models import TransactionCatalogue

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.transactions.ledger_walk import every_transaction
from .ledger_action_create_support import (
    POST_UPDATE_EVENT_PAYLOADS,
    PRESERVED_CREATE_AUDIT_FIELDS,
    UPDATED_FIELD_EXPECTATIONS,
    ledger_ports_for_test,
)
from .ledger_action_persistence_support import (
    BUCKET_ID,
    repositories,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]


@dataclass(frozen=True, slots=True)
class _UpdateManualOutcome:
    """Bundle returned by _drive_update_manual_transaction.

    Captures the create + update results, the post-update catalogue
    state, and the loaded bucket events for the focused tests to
    share without duplicating the two-command scenario.
    """

    created: ManualLedgerTransactionResult
    updated: ManualLedgerTransactionResult
    reloaded: TransactionCatalogue
    events: tuple[BucketEvent, ...]


def _drive_update_manual_transaction(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> _UpdateManualOutcome:
    """Run the canonical create -> update scenario and bundle the observable state."""
    transaction_repository, event_repository = repositories(secure_objects)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        created = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 1),
                amount=Decimal("50.00"),
                direction=TransactionDirection.OUTGOING,
                description="draft description",
                idempotency_key="cash-row",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 1, 8, 0, tzinfo=UTC),
            operation=operation,
        )
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        updated = update_manual_transaction(
            transaction_id=created.ref.transaction_id,
            command=ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 1),
                amount=Decimal("60.00"),
                direction=TransactionDirection.OUTGOING,
                description="corrected description",
                business_classification=BusinessClassification.MIXED,
                business_pct=Decimal("0.50"),
                notes="corrected cash amount",
                actor="operator-B",
                source_command="aeat app ledger update",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 2, 10, 0, tzinfo=UTC),
        )
    reloaded = every_transaction(transaction_repository, operation=operation)
    events = tuple(event_repository.load().for_bucket(BUCKET_ID))
    return _UpdateManualOutcome(created=created, updated=updated, reloaded=reloaded, events=events)


def test_update_manual_transaction_retires_previous_transaction_id_from_catalogue(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = _drive_update_manual_transaction(secure_objects, operation=authority_operation)
    assert outcome.created.ref.transaction_id not in outcome.reloaded.transactions


def test_update_manual_transaction_persists_replacement_transaction_id(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = _drive_update_manual_transaction(secure_objects, operation=authority_operation)
    assert outcome.updated.ref.transaction_id in outcome.reloaded.transactions


def test_update_manual_transaction_replaces_field(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = _drive_update_manual_transaction(secure_objects, operation=authority_operation)
    for attr_path, expected in UPDATED_FIELD_EXPECTATIONS:
        actual: object = outcome.updated.transaction
        for segment in attr_path.split("."):
            actual = getattr(actual, segment)
        assert actual == expected, attr_path


def test_update_manual_transaction_preserves_original_audit_field(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = _drive_update_manual_transaction(secure_objects, operation=authority_operation)
    for attr in PRESERVED_CREATE_AUDIT_FIELDS:
        assert getattr(outcome.updated.transaction, attr) == getattr(outcome.created.transaction, attr), attr


def test_update_manual_transaction_records_edit_lineage_entry(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = _drive_update_manual_transaction(secure_objects, operation=authority_operation)
    entry = outcome.updated.transaction.edit_lineage[-1]
    assert entry.previous_transaction_id == outcome.created.ref.transaction_id
    assert entry.actor == "operator-B"
    assert entry.source_command == "aeat app ledger update"
    assert entry.bucket_event_id == outcome.updated.bucket_event_ids[0]


def test_update_manual_transaction_emits_expected_event_chain(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """The created event is chronologically first; the three same-instant
    update events (edit/classification/allocation) are tie-broken by
    content-addressed ``event_id`` per ``bucket_event_order_key``, so their
    relative order is not a meaningful contract — only membership is.
    """
    outcome = _drive_update_manual_transaction(secure_objects, operation=authority_operation)
    assert outcome.events[0].event_type == BucketEventType.LEDGER_TRANSACTION_CREATED
    assert {event.event_type for event in outcome.events[1:]} == {
        BucketEventType.LEDGER_TRANSACTION_UPDATED,
        BucketEventType.LEDGER_TRANSACTION_CLASSIFIED,
        BucketEventType.LEDGER_TRANSACTION_ALLOCATED,
    }


def test_update_manual_transaction_links_update_events_to_result(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = _drive_update_manual_transaction(secure_objects, operation=authority_operation)
    assert {event.event_id for event in outcome.events[1:]} == set(outcome.updated.bucket_event_ids)


def test_update_manual_transaction_event_payload_marks_mutation_kind(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = _drive_update_manual_transaction(secure_objects, operation=authority_operation)
    events_by_type = {event.event_type: event for event in outcome.events}
    for event_type, payload_key, expected in POST_UPDATE_EVENT_PAYLOADS:
        assert events_by_type[event_type].payload[payload_key] == expected, (event_type, payload_key)


def test_update_manual_transaction_edit_event_references_previous_transaction(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = _drive_update_manual_transaction(secure_objects, operation=authority_operation)
    assert outcome.events[1].payload["previous_transaction_id"] == outcome.created.ref.transaction_id


def test_update_manual_transaction_post_update_events_target_new_transaction_id(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = _drive_update_manual_transaction(secure_objects, operation=authority_operation)
    assert {event.object_id for event in outcome.events[1:]} == {outcome.updated.ref.transaction_id}
