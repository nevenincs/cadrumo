"""Removing a ledger transaction reads and deletes its own row and never opens the stored ledger.

The transaction is addressed through the id index, opened as one row and
deleted under that row's revision in the transaction that records the removal
event, so the cost does not depend on how many transactions the bucket holds.
These tests run the real removal over real encrypted storage with the
whole-ledger reads made to fail.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation

from .....application.ledger import actions_manual
from .....application.ledger.actions_lifecycle import remove_manual_transaction
from .....application.ledger.id_resolution import resolve_stored_transaction_id
from .....application.ledger.models import LedgerTransactionRemovalReport, ManualLedgerTransactionCommand
from .....application.ledger.persistence_ports import LedgerPersistenceConflictError
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.transactions.enums import TransactionDirection
from .....domain.transactions.errors import TransactionIdPrefixError, TransactionNotFoundError
from .....domain.transactions.ledger_walk import every_transaction
from .....domain.transactions.models import Transaction
from ...storage.sql.secure_objects import SecureObjectRepository
from ..buckets import BucketEventHistoryRepository
from ..modelos_calculation import CalculationRevisionCatalogueRepository
from ..modelos_work_units import WorkUnitCatalogueRepository
from ..transactions import TransactionCatalogueRepository
from .date_index_inventory import all_date_index_rows, day_counted_rows
from .ledger_action_persistence_support import BUCKET_ID, repositories

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_SEEDED = 60


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _occurred() -> datetime:
    return datetime(_anchor_year(), 5, 1, 8, 0, tzinfo=UTC)


def _seed(
    repository: TransactionCatalogueRepository, *, operation: PinnedAuthorityOperation
) -> tuple[Transaction, ...]:
    rows = tuple(
        actions_manual.transaction_from_command(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(_anchor_year(), 1, 1) + timedelta(days=index),
                amount=Decimal("10.00") + index,
                direction=TransactionDirection.OUTGOING,
                description=f"synthetic row {index}",
                idempotency_key=f"seed-{index}",
            ),
            occurred_at=_occurred(),
            operation=operation,
        )
        for index in range(_SEEDED)
    )
    repository.insert_with_secure_object_writes(rows, (), operation=operation)
    return rows


def _refuse_whole_ledger_reads(repository: TransactionCatalogueRepository, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a ledger removal read the whole stored ledger")

    for reader in ("iter_filed_pages", "load_revisioned", "_load_catalogue", "_load_index_ids"):
        monkeypatch.setattr(repository, reader, refuse)


def _remove(
    objects: SecureObjectRepository,
    transactions: TransactionCatalogueRepository,
    events: BucketEventHistoryRepository,
    transaction_id: str,
    *,
    dry_run: bool = False,
    operation: PinnedAuthorityOperation,
) -> LedgerTransactionRemovalReport:
    return remove_manual_transaction(
        bucket_id=BUCKET_ID,
        transaction_id=transaction_id,
        actor="operator",
        reason="synthetic removal",
        dry_run=dry_run,
        transaction_repository=transactions,
        bucket_event_repository=events,
        work_unit_repository=WorkUnitCatalogueRepository(bucket_id=BUCKET_ID, objects=objects),
        calculation_repository=CalculationRevisionCatalogueRepository(bucket_id=BUCKET_ID, objects=objects),
        occurred_at=_occurred(),
        operation=operation,
    )


def test_a_removal_deletes_its_row_index_entry_and_records_its_event_without_reading_the_ledger(
    secure_objects: SecureObjectRepository,
    monkeypatch: pytest.MonkeyPatch,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    transactions, events = repositories(secure_objects)
    rows = _seed(transactions, operation=authority_operation)
    target = rows[17]
    _refuse_whole_ledger_reads(transactions, monkeypatch)

    resolved = resolve_stored_transaction_id(target.transaction_id[:12], transactions, operation=authority_operation)
    preview = _remove(secure_objects, transactions, events, resolved, dry_run=True, operation=authority_operation)
    assert preview.removed is False
    reader = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects)
    assert len(all_date_index_rows(reader)) == _SEEDED

    report = _remove(secure_objects, transactions, events, resolved, operation=authority_operation)

    assert report.removed is True
    assert resolved == target.transaction_id
    remaining = every_transaction(reader, operation=authority_operation)
    assert set(remaining.transactions) == {row.transaction_id for row in rows} - {target.transaction_id}
    assert len(all_date_index_rows(reader)) == day_counted_rows(secure_objects, BUCKET_ID) == _SEEDED - 1
    recorded = events.load().events
    assert set(report.bucket_event_ids) <= set(recorded)
    assert {recorded[event_id].object_id for event_id in report.bucket_event_ids} == {target.transaction_id}


def test_a_removed_or_unknown_transaction_is_not_found_and_nothing_is_written(
    secure_objects: SecureObjectRepository,
    monkeypatch: pytest.MonkeyPatch,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    transactions, events = repositories(secure_objects)
    rows = _seed(transactions, operation=authority_operation)
    _remove(secure_objects, transactions, events, rows[3].transaction_id, operation=authority_operation)
    revision = transactions.load_revision()
    events_before = set(events.load().events)
    _refuse_whole_ledger_reads(transactions, monkeypatch)

    with pytest.raises(TransactionNotFoundError):
        _remove(secure_objects, transactions, events, rows[3].transaction_id, operation=authority_operation)
    with pytest.raises(TransactionIdPrefixError) as unknown:
        resolve_stored_transaction_id(rows[3].transaction_id, transactions, operation=authority_operation)

    assert unknown.value.translated_message == "application.ledger.errors.transaction_id_prefix_no_match"
    assert transactions.load_revision() == revision
    assert set(events.load().events) == events_before


def test_a_prefix_shared_by_two_stored_transactions_is_refused_naming_both(
    secure_objects: SecureObjectRepository,
    monkeypatch: pytest.MonkeyPatch,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    transactions, _events = repositories(secure_objects)
    rows = _seed(transactions, operation=authority_operation)
    by_first_character: dict[str, list[str]] = {}
    for row in rows:
        by_first_character.setdefault(row.transaction_id[0], []).append(row.transaction_id)
    prefix, sharing = next((key, ids) for key, ids in sorted(by_first_character.items()) if len(ids) > 1)
    _refuse_whole_ledger_reads(transactions, monkeypatch)

    with pytest.raises(TransactionIdPrefixError) as ambiguous:
        resolve_stored_transaction_id(prefix, transactions, operation=authority_operation)

    assert ambiguous.value.translated_message == "application.ledger.errors.transaction_id_prefix_ambiguous"
    context = ambiguous.value.context or {}
    assert context["count"] == len(sharing)
    assert context["matches"] == ", ".join(sorted(sharing))


def test_a_row_changed_since_it_was_opened_refuses_the_removal_and_keeps_the_row(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, events = repositories(secure_objects)
    rows = _seed(transactions, operation=authority_operation)
    opened = rows[5]
    changed = opened.model_copy(update={"notes": "changed by another writer"})
    transactions.replace_if_current_with_secure_object_writes(opened, changed, (), operation=authority_operation)
    events_before = set(events.load().events)

    with pytest.raises(LedgerPersistenceConflictError):
        transactions.remove_if_current_with_secure_object_writes(opened, (), operation=authority_operation)

    reader = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects)
    assert (
        reader.load_by_ids([opened.transaction_id], operation=authority_operation).get(opened.transaction_id) == changed
    )
    assert len(all_date_index_rows(reader)) == _SEEDED
    assert set(events.load().events) == events_before
