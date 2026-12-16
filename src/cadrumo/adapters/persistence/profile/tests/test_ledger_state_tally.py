"""The store counts its ledger rows by plain state, and the count equals one over the decoded rows.

Each encrypted transaction row has a plain tally row naming its lifecycle,
review status, classification and direction tokens, written in the same
transaction. These tests change real rows over real encrypted storage and
compare the tally, for the whole ledger and for each month, with the count of
the decoded rows; and check that a store built without the tally answers
nothing until its one upgrade has read every row in.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event, text

from .....application.ledger import actions_manual
from .....application.ledger.actions_lifecycle import archive_manual_transaction, stash_manual_transaction
from .....application.ledger.manual_update import update_manual_transaction
from .....application.ledger.models import ManualLedgerTransactionCommand
from .....application.ledger.state_counts import read_ledger_entry_counts
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.transactions.dates import transaction_filing_date
from .....domain.transactions.enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from .....domain.transactions.ledger_walk import every_transaction
from .....domain.transactions.state_tally import tallied_count, tally_transaction_states
from ...storage.sql.secure_objects import SecureObjectRepository
from ..store_upgrade import ProfileStoreNeedsUpgradeError
from ..transactions import TransactionCatalogueRepository
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import BUCKET_ID, repositories

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_SEEDED = 36
_CLASSIFICATIONS = (
    BusinessClassification.NOT_YET_PROCESSED,
    BusinessClassification.PERSONAL,
    BusinessClassification.BUSINESS,
)


def _year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _occurred() -> datetime:
    return datetime(_year(), 12, 31, 8, 0, tzinfo=UTC)


def _command(index: int, classification: BusinessClassification | None = None) -> ManualLedgerTransactionCommand:
    return ManualLedgerTransactionCommand(
        bucket_id=BUCKET_ID,
        booked_date=date(_year(), 1, 1) + timedelta(days=index * 9),
        amount=Decimal("12.00") + index,
        direction=TransactionDirection.INCOMING if index % 2 == 0 else TransactionDirection.OUTGOING,
        description=f"synthetic tally row {index}",
        idempotency_key=f"tally-{index}",
        business_classification=classification or _CLASSIFICATIONS[index % len(_CLASSIFICATIONS)],
    )


def _seed(repository: TransactionCatalogueRepository, *, operation: PinnedAuthorityOperation) -> list[str]:
    rows = tuple(
        actions_manual.transaction_from_command(_command(index), occurred_at=_occurred(), operation=operation)
        for index in range(_SEEDED)
    )
    repository.insert_with_secure_object_writes(rows, (), operation=operation)
    return [row.transaction_id for row in rows]


def _assert_tally_is_the_decoded_count(
    repository: TransactionCatalogueRepository, *, operation: PinnedAuthorityOperation
) -> None:
    decoded = every_transaction(repository, operation=operation)
    assert repository.state_tally(operation=operation) == tally_transaction_states(decoded.values())
    for month in range(1, 13):
        start = date(_year(), month, 1)
        end = (date(_year(), month + 1, 1) if month < 12 else date(_year() + 1, 1, 1)) - timedelta(days=1)
        in_month = tuple(row for row in decoded.values() if start <= transaction_filing_date(row) <= end)
        assert repository.state_tally(start, end, operation=operation) == tally_transaction_states(in_month), month


def test_the_tally_counts_what_the_decoded_rows_count_through_every_kind_of_change(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, events = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    _assert_tally_is_the_decoded_count(transactions, operation=authority_operation)

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID, objects=secure_objects, transaction_repository=transactions, bucket_event_repository=events
    ) as ports:
        # Reclassified: a pending row becomes reviewed.
        update_manual_transaction(
            transaction_id=seeded[0],
            command=_command(0, BusinessClassification.BUSINESS),
            ports=ports,
            occurred_at=_occurred() + timedelta(hours=1),
        )
        archive_manual_transaction(
            bucket_id=BUCKET_ID, transaction_id=seeded[3], actor="tally test", ports=ports, occurred_at=_occurred()
        )
        stash_manual_transaction(
            bucket_id=BUCKET_ID, transaction_id=seeded[6], actor="tally test", ports=ports, occurred_at=_occurred()
        )
    removed = transactions.load_by_ids((seeded[9],), operation=authority_operation).transactions[seeded[9]]
    transactions.remove_if_current_with_secure_object_writes(removed, (), operation=authority_operation)

    _assert_tally_is_the_decoded_count(transactions, operation=authority_operation)
    whole = transactions.state_tally(operation=authority_operation)
    assert whole is not None
    assert tallied_count(whole) == _SEEDED - 1
    assert tallied_count(whole, lifecycle_state=TransactionLifecycleState.ARCHIVED) == 1
    assert tallied_count(whole, lifecycle_state=TransactionLifecycleState.STASHED) == 1


def test_the_tally_rows_hold_only_state_tokens_and_dates(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _ = repositories(secure_objects)
    _seed(transactions, operation=authority_operation)
    with secure_objects.engine.begin() as connection:
        columns = [row[1] for row in connection.execute(text("PRAGMA table_info(ledger_transaction_tally)"))]
        values = {
            str(value)
            for row in connection.execute(
                text(
                    "SELECT lifecycle_state, review_status, business_classification, direction"
                    " FROM ledger_transaction_tally WHERE transaction_id != ''"
                )
            )
            for value in row
        }
    assert columns == [
        "id",
        "bucket_id",
        "transaction_id",
        "filing_date",
        "lifecycle_state",
        "review_status",
        "business_classification",
        "direction",
    ]
    tokens = {
        *(state.value for state in TransactionLifecycleState),
        *(state.value for state in BusinessClassification),
        *(state.value for state in TransactionDirection),
        "pending",
        "reviewed",
        "skipped",
        "excluded",
    }
    assert values <= tokens


def test_a_store_without_the_tally_answers_nothing_until_its_upgrade_reads_every_row_in(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _ = repositories(secure_objects)
    _seed(transactions, operation=authority_operation)
    # A store built before the tally table existed holds no tally rows at all.
    with secure_objects.engine.begin() as connection:
        connection.execute(text("DELETE FROM ledger_transaction_tally"))

    with pytest.raises(ProfileStoreNeedsUpgradeError):
        transactions.state_tally(operation=authority_operation)
    with pytest.raises(ProfileStoreNeedsUpgradeError):
        read_ledger_entry_counts(transactions, operation=authority_operation)
    transactions.adopt_stored_layout(operation=authority_operation)
    transactions.adopt_stored_layout(operation=authority_operation)
    with secure_objects.engine.begin() as connection:
        rows = connection.execute(text("SELECT COUNT(*) FROM ledger_transaction_tally")).scalar_one()

    assert rows == _SEEDED + 1
    _assert_tally_is_the_decoded_count(transactions, operation=authority_operation)


def test_a_tally_missing_a_row_is_not_served_as_a_count(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _ = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    with secure_objects.engine.begin() as connection:
        connection.execute(text("DELETE FROM ledger_transaction_tally WHERE transaction_id = :row"), {"row": seeded[0]})

    with pytest.raises(ProfileStoreNeedsUpgradeError):
        transactions.state_tally(operation=authority_operation)


def test_home_entry_counts_come_from_the_tally(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _ = repositories(secure_objects)
    _seed(transactions, operation=authority_operation)
    decoded = tally_transaction_states(every_transaction(transactions, operation=authority_operation).values())

    counts = read_ledger_entry_counts(transactions, operation=authority_operation)

    assert counts is not None
    assert counts.entries == _SEEDED
    assert counts.to_classify == tallied_count(
        decoded, lifecycle_state=TransactionLifecycleState.ACTIVE, review_status="pending"
    )
    assert counts.to_classify > 0


def _seed_three_years(repository: TransactionCatalogueRepository, *, operation: PinnedAuthorityOperation) -> None:
    """Seed active rows in the horizon year and the one before, and only archived rows in the year before that."""
    rows = []
    for back, count in ((0, 12), (1, 9), (2, 5)):
        for index in range(count):
            command = _command(100 * (back + 1) + index).model_copy(
                update={"booked_date": date(_year() - back, 1 + index % 12, 1 + index)}
            )
            row = actions_manual.transaction_from_command(command, occurred_at=_occurred(), operation=operation)
            if back == 2:
                row = row.model_copy(update={"lifecycle_state": TransactionLifecycleState.ARCHIVED})
            rows.append(row)
    repository.insert_with_secure_object_writes(tuple(rows), (), operation=operation)


def test_the_whole_ledger_tally_and_its_active_years_equal_the_decoded_rows(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _ = repositories(secure_objects)
    _seed_three_years(transactions, operation=authority_operation)
    decoded = every_transaction(transactions, operation=authority_operation)

    assert transactions.state_tally(operation=authority_operation) == tally_transaction_states(decoded.values())
    active_years = tuple(
        sorted(
            {
                transaction_filing_date(row).year
                for row in decoded.values()
                if row.lifecycle_state is TransactionLifecycleState.ACTIVE
            }
        )
    )
    assert active_years == (_year() - 1, _year())
    assert (
        transactions.tallied_filing_years(TransactionLifecycleState.ACTIVE, operation=authority_operation)
        == active_years
    )
    assert transactions.tallied_filing_years(TransactionLifecycleState.ARCHIVED, operation=authority_operation) == (
        _year() - 2,
    )


def test_the_active_years_are_not_served_from_a_tally_missing_a_row(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _ = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    with secure_objects.engine.begin() as connection:
        connection.execute(text("DELETE FROM ledger_transaction_tally WHERE transaction_id = :row"), {"row": seeded[0]})

    with pytest.raises(ProfileStoreNeedsUpgradeError):
        transactions.tallied_filing_years(TransactionLifecycleState.ACTIVE, operation=authority_operation)


def test_whole_ledger_tally_reads_scan_the_table_and_a_month_reads_by_date(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """Whole-ledger reads must not go row by row through the date index; a month's read still narrows by date."""
    transactions, _ = repositories(secure_objects)
    _seed_three_years(transactions, operation=authority_operation)
    executed: list[tuple[str, tuple[object, ...]]] = []

    def record(_conn: object, _cursor: object, statement: str, parameters: Sequence[object], *_rest: object) -> None:
        if "ledger_transaction_tally" in statement and ("GROUP BY" in statement or "DISTINCT" in statement):
            executed.append((statement, tuple(parameters)))

    event.listen(secure_objects.engine, "before_cursor_execute", record)
    try:
        transactions.state_tally(operation=authority_operation)
        transactions.tallied_filing_years(TransactionLifecycleState.ACTIVE, operation=authority_operation)
        transactions.state_tally(date(_year(), 3, 1), date(_year(), 3, 31), operation=authority_operation)
    finally:
        event.remove(secure_objects.engine, "before_cursor_execute", record)

    assert len(executed) == 3, executed
    whole = executed[:2]
    month = executed[2]
    # The comparison is on an expression of ``bucket_id``, whatever plan SQLite picks for it.
    for statement, _ in whole:
        assert "ledger_transaction_tally.bucket_id || " in statement, statement
    assert "ledger_transaction_tally.bucket_id || " not in month[0]
    with secure_objects.engine.connect() as connection:
        plans = [
            " ".join(str(row[-1]) for row in connection.exec_driver_sql(f"EXPLAIN QUERY PLAN {statement}", parameters))
            for statement, parameters in executed
        ]
    assert all("ix_ledger_transaction_tally_bucket_date" not in plan for plan in plans[:2]), plans
    assert "ix_ledger_transaction_tally_bucket_date" in plans[2], plans
