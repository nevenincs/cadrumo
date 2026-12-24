"""An id a transaction carried before an edit resolves to the row that replaced it by index.

An edit of an id-affecting fact gives the row a new id and records the old one
in the row's encrypted edit lineage. The lineage table repeats that fact so an
old handle resolves without reading every row. These tests run real edits over
real encrypted storage with the whole-ledger reads made to fail.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text

from .....application.ledger import actions_manual
from .....application.ledger.action_ports import LedgerActionPorts
from .....application.ledger.id_resolution import resolve_lineage_transaction, resolve_stored_transaction_id
from .....application.ledger.manual_update import update_manual_transaction
from .....application.ledger.models import ManualLedgerTransactionCommand
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.transactions.enums import TransactionDirection
from .....domain.transactions.errors import TransactionIdPrefixError
from ...storage.sql.secure_objects import SecureObjectRepository
from ..store_upgrade import ProfileStoreNeedsUpgradeError
from ..transactions import TransactionCatalogueRepository
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import BUCKET_ID, repositories

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_SEEDED = 30


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _occurred() -> datetime:
    return datetime(_anchor_year(), 5, 1, 8, 0, tzinfo=UTC)


def _command(index: int, *, amount: Decimal | None = None) -> ManualLedgerTransactionCommand:
    return ManualLedgerTransactionCommand(
        bucket_id=BUCKET_ID,
        booked_date=date(_anchor_year(), 1, 1) + timedelta(days=index),
        amount=amount if amount is not None else Decimal("10.00") + index,
        direction=TransactionDirection.OUTGOING,
        description=f"synthetic row {index}",
        idempotency_key=f"seed-{index}",
    )


def _seed(repository: TransactionCatalogueRepository, *, operation: PinnedAuthorityOperation) -> list[str]:
    rows = tuple(
        actions_manual.transaction_from_command(_command(index), occurred_at=_occurred(), operation=operation)
        for index in range(_SEEDED)
    )
    repository.insert_with_secure_object_writes(rows, (), operation=operation)
    return [row.transaction_id for row in rows]


def _edit_amount(ports: LedgerActionPorts, transaction_id: str, index: int) -> str:
    """Edit an id-affecting fact of one seeded row and return the id it now carries."""
    result = update_manual_transaction(
        transaction_id=transaction_id,
        command=_command(index, amount=Decimal("999.00") + index),
        ports=ports,
        occurred_at=_occurred() + timedelta(hours=1),
    )
    assert result.transaction.transaction_id != transaction_id
    return result.transaction.transaction_id


def _refuse_whole_ledger_reads(repository: TransactionCatalogueRepository, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("resolving a superseded id read the whole stored ledger")

    for reader in ("iter_filed_pages", "_load_catalogue", "_load_index_ids"):
        monkeypatch.setattr(repository, reader, refuse)


def test_a_superseded_id_resolves_to_the_row_that_replaced_it_without_reading_the_ledger(
    secure_objects: SecureObjectRepository,
    monkeypatch: pytest.MonkeyPatch,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    transactions, events = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID, objects=secure_objects, transaction_repository=transactions, bucket_event_repository=events
    ) as ports:
        _refuse_whole_ledger_reads(transactions, monkeypatch)
        heir = _edit_amount(ports, seeded[4], 4)

        by_old_id, opened = resolve_lineage_transaction(seeded[4], transactions, operation=authority_operation)
        by_old_prefix, _ = resolve_lineage_transaction(seeded[4][:14], transactions, operation=authority_operation)
        by_new_prefix, _ = resolve_lineage_transaction(heir[:14], transactions, operation=authority_operation)

    assert by_old_id == by_old_prefix == by_new_prefix == heir
    assert set(opened.transactions) == {heir}


def test_a_change_by_a_superseded_id_is_refused_naming_the_row_that_replaced_it_without_reading_the_ledger(
    secure_objects: SecureObjectRepository,
    monkeypatch: pytest.MonkeyPatch,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    transactions, events = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID, objects=secure_objects, transaction_repository=transactions, bucket_event_repository=events
    ) as ports:
        _refuse_whole_ledger_reads(transactions, monkeypatch)
        heir = _edit_amount(ports, seeded[4], 4)

        for handle in (seeded[4], seeded[4][:14]):
            with pytest.raises(TransactionIdPrefixError) as replaced:
                resolve_stored_transaction_id(handle, transactions, operation=authority_operation)
            assert replaced.value.translated_message == "application.ledger.errors.transaction_id_superseded"
            assert replaced.value.context is not None
            assert replaced.value.context["transaction_id"] == heir
        assert resolve_stored_transaction_id(heir, transactions, operation=authority_operation) == heir


def test_a_superseded_id_of_a_removed_row_and_an_unknown_id_name_nothing(
    secure_objects: SecureObjectRepository,
    monkeypatch: pytest.MonkeyPatch,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    transactions, events = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID, objects=secure_objects, transaction_repository=transactions, bucket_event_repository=events
    ) as ports:
        heir = _edit_amount(ports, seeded[7], 7)
        current = transactions.load_by_ids((heir,), operation=authority_operation).transactions[heir]
        transactions.remove_if_current_with_secure_object_writes(current, (), operation=authority_operation)
        _refuse_whole_ledger_reads(transactions, monkeypatch)

        for handle in (seeded[7], "0" * 64):
            with pytest.raises(TransactionIdPrefixError) as unknown:
                resolve_lineage_transaction(handle, transactions, operation=authority_operation)
            with pytest.raises(TransactionIdPrefixError) as unchangeable:
                resolve_stored_transaction_id(handle, transactions, operation=authority_operation)
            assert unchangeable.value.translated_message == unknown.value.translated_message
            assert unknown.value.translated_message == "application.ledger.errors.transaction_id_prefix_no_match"


def test_a_bucket_without_lineage_rows_has_them_read_from_its_rows_once(
    secure_objects: SecureObjectRepository,
    monkeypatch: pytest.MonkeyPatch,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    transactions, events = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID, objects=secure_objects, transaction_repository=transactions, bucket_event_repository=events
    ) as ports:
        heir = _edit_amount(ports, seeded[2], 2)
        # A bucket indexed before the lineage table existed holds no lineage rows at all.
        with secure_objects.engine.begin() as connection:
            connection.execute(text("DELETE FROM ledger_transaction_lineage"))

        with pytest.raises(ProfileStoreNeedsUpgradeError):
            resolve_lineage_transaction(seeded[2], transactions, operation=authority_operation)
        transactions.adopt_stored_layout(operation=authority_operation)
        first, _ = resolve_lineage_transaction(seeded[2], transactions, operation=authority_operation)
        _refuse_whole_ledger_reads(transactions, monkeypatch)
        second, _ = resolve_lineage_transaction(seeded[2][:16], transactions, operation=authority_operation)
        later_heir = _edit_amount(ports, seeded[9], 9)
        third, _ = resolve_lineage_transaction(seeded[9], transactions, operation=authority_operation)

    assert first == second == heir
    assert third == later_heir
