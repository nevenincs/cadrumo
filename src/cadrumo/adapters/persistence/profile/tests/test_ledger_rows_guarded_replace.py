"""A unit that changes several ledger rows writes those rows alone, each guarded on what was read.

The unit names the rows it opened and the rows that replace them. A row under
an opened id is replaced, a row under a new id is added, an opened row left out
is removed, and an opened row written back unchanged is only held to its
revision. These tests run over real encrypted storage with whole-ledger reads
made to fail.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from .....application.ledger import actions_manual
from .....application.ledger.models import ManualLedgerTransactionCommand
from .....application.ledger.persistence_ports import LedgerPersistenceConflictError
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.transactions.enums import TransactionDirection
from .....domain.transactions.models import Transaction
from ...storage.sql.secure_objects import SecureObjectRepository
from ..transactions import TransactionCatalogueRepository
from .date_index_inventory import all_date_index_rows, day_counted_rows
from .ledger_action_persistence_support import BUCKET_ID, repositories

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_SEEDED = 30


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _occurred() -> datetime:
    return datetime(_anchor_year(), 5, 1, 8, 0, tzinfo=UTC)


def _row(index: int, *, key: str = "seed", operation: PinnedAuthorityOperation) -> Transaction:
    return actions_manual.transaction_from_command(
        ManualLedgerTransactionCommand(
            bucket_id=BUCKET_ID,
            booked_date=date(_anchor_year(), 1, 1) + timedelta(days=index),
            amount=Decimal("10.00") + index,
            direction=TransactionDirection.OUTGOING,
            description=f"synthetic row {index}",
            idempotency_key=f"{key}-{index}",
        ),
        occurred_at=_occurred(),
        operation=operation,
    )


def _seed(
    repository: TransactionCatalogueRepository, *, operation: PinnedAuthorityOperation
) -> tuple[Transaction, ...]:
    rows = tuple(_row(index, operation=operation) for index in range(_SEEDED))
    repository.insert_with_secure_object_writes(rows, (), operation=operation)
    return rows


def _refuse_whole_ledger_reads(repository: TransactionCatalogueRepository, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a keyed multi-row write read the whole stored ledger")

    for reader in ("load", "load_revisioned", "load_fully_validated", "_load_catalogue", "_load_index_ids"):
        monkeypatch.setattr(repository, reader, refuse)


def _noted(row: Transaction, note: str) -> Transaction:
    return row.model_copy(update={"notes": note, "modified_at": _occurred() + timedelta(hours=1)})


def test_a_unit_replaces_adds_and_removes_only_the_rows_it_names(
    secure_objects: SecureObjectRepository,
    monkeypatch: pytest.MonkeyPatch,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    transactions, _events = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    others = transactions.load_by_ids(
        [row.transaction_id for row in seeded[3:]], operation=authority_operation
    ).transactions
    added = _row(200, key="added", operation=authority_operation)
    _refuse_whole_ledger_reads(transactions, monkeypatch)

    transactions.replace_rows_if_current_with_secure_object_writes(
        seeded[:3], (_noted(seeded[0], "revisado"), seeded[1], added), (), operation=authority_operation
    )

    named = transactions.load_by_ids(
        [*(row.transaction_id for row in seeded[:3]), added.transaction_id], operation=authority_operation
    ).transactions
    assert named[seeded[0].transaction_id].notes == "revisado"
    assert named[seeded[1].transaction_id] == seeded[1]
    assert seeded[2].transaction_id not in named
    assert named[added.transaction_id] == added
    assert (
        transactions.load_by_ids([row.transaction_id for row in seeded[3:]], operation=authority_operation).transactions
        == others
    )
    indexed = set(all_date_index_rows(transactions))
    assert indexed == {row.transaction_id for row in seeded if row is not seeded[2]} | {added.transaction_id}
    assert day_counted_rows(secure_objects, BUCKET_ID) == _SEEDED


def test_a_unit_is_refused_whole_when_any_row_it_opened_has_changed(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _events = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    # Another writer changes a row this unit only read.
    transactions.replace_if_current_with_secure_object_writes(
        seeded[1], _noted(seeded[1], "otro"), (), operation=authority_operation
    )

    with pytest.raises(LedgerPersistenceConflictError):
        transactions.replace_rows_if_current_with_secure_object_writes(
            seeded[:2], (_noted(seeded[0], "revisado"), seeded[1]), (), operation=authority_operation
        )

    assert (
        transactions.load_by_ids((seeded[0].transaction_id,), operation=authority_operation).transactions[
            seeded[0].transaction_id
        ]
        == seeded[0]
    )


def test_a_unit_is_refused_when_a_row_it_adds_is_already_stored(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _events = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)

    with pytest.raises(LedgerPersistenceConflictError):
        transactions.replace_rows_if_current_with_secure_object_writes(
            seeded[:1], (_noted(seeded[0], "revisado"), seeded[5]), (), operation=authority_operation
        )

    assert (
        transactions.load_by_ids((seeded[0].transaction_id,), operation=authority_operation).transactions[
            seeded[0].transaction_id
        ]
        == seeded[0]
    )
