"""The encrypted month objects hold what a full recomputation over the decoded rows gives.

Each month object holds, by transaction id, what each row filed in that month
adds to the business money totals and its filing fingerprint, written in the
same transaction as the row. These tests change real rows over real encrypted
storage through every write path and compare the objects, for the whole ledger
and for each month, with the totals and fingerprints computed from the decoded
rows; check that a store holding rows without the objects answers nothing until
its upgrade has read every row in; and that a month the objects do not hold
whole answers nothing rather than a short total. The objects hold no registry
answer, so a new authority generation leaves them valid.
"""

from __future__ import annotations

from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from threading import Barrier

import pytest
from sqlalchemy import text

from .....application.aggregation.ledger_filing_snapshot import (
    compute_ledger_filing_snapshot,
    evaluate_ledger_filing_staleness,
    row_fingerprint,
    stale_verdict_from_fingerprints,
)
from .....application.ledger import actions_manual
from .....application.ledger.actions_lifecycle import archive_manual_transaction, stash_manual_transaction
from .....application.ledger.business_money import MonthTotals, business_money_contribution
from .....application.ledger.manual_read import summarize_manual_transactions
from .....application.ledger.manual_update import update_manual_transaction
from .....application.ledger.models import ManualLedgerTransactionCommand
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.transactions.dates import transaction_filing_date
from .....domain.transactions.enums import BusinessClassification, TransactionDirection
from .....domain.transactions.ledger_walk import every_transaction
from .....domain.transactions.models import Transaction, TransactionCatalogue
from ...storage.secure_object_namespaces import LEDGER_MONTH_TOTALS_NAMESPACE
from ...storage.sql.secure_objects import SecureObjectRepository
from .. import ledger_month_totals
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


def _command(
    index: int,
    classification: BusinessClassification | None = None,
    *,
    amount: Decimal | None = None,
    booked: date | None = None,
) -> ManualLedgerTransactionCommand:
    return ManualLedgerTransactionCommand(
        bucket_id=BUCKET_ID,
        booked_date=booked or date(_year(), 1, 1) + timedelta(days=index * 9),
        amount=amount if amount is not None else Decimal("12.00") + index,
        direction=TransactionDirection.INCOMING if index % 2 == 0 else TransactionDirection.OUTGOING,
        description=f"synthetic month total row {index}",
        idempotency_key=f"month-total-{index}",
        business_classification=classification or _CLASSIFICATIONS[index % len(_CLASSIFICATIONS)],
    )


def _seed(repository: TransactionCatalogueRepository, *, operation: PinnedAuthorityOperation) -> list[str]:
    rows = tuple(
        actions_manual.transaction_from_command(_command(index), occurred_at=_occurred(), operation=operation)
        for index in range(_SEEDED)
    )
    repository.insert_with_secure_object_writes(rows, (), operation=operation)
    return [row.transaction_id for row in rows]


def _recomputed(rows: Iterable[Transaction]) -> MonthTotals:
    rows = tuple(rows)
    contributions = [business_money_contribution(row) for row in rows]
    return MonthTotals(
        income=sum((c.income for c in contributions), Decimal("0")),
        expense=sum((c.expense for c in contributions), Decimal("0")),
        unconverted_count=sum(int(c.unconverted) for c in contributions),
        row_count=len(rows),
        fingerprints={row.transaction_id: row_fingerprint(row) for row in rows},
    )


def _month_bounds(month: int) -> tuple[date, date]:
    start = date(_year(), month, 1)
    end = (date(_year(), month + 1, 1) if month < 12 else date(_year() + 1, 1, 1)) - timedelta(days=1)
    return start, end


def _assert_objects_are_the_recomputation(
    repository: TransactionCatalogueRepository, *, operation: PinnedAuthorityOperation
) -> None:
    decoded = tuple(every_transaction(repository, operation=operation).values())
    assert repository.month_totals(operation=operation) == _recomputed(decoded)
    for month in range(1, 13):
        start, end = _month_bounds(month)
        in_month = (row for row in decoded if start <= transaction_filing_date(row) <= end)
        assert repository.month_totals(start, end, operation=operation) == _recomputed(in_month), month


def test_the_month_objects_hold_the_recomputation_through_every_kind_of_write(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, events = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    _assert_objects_are_the_recomputation(transactions, operation=authority_operation)

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID, objects=secure_objects, transaction_repository=transactions, bucket_event_repository=events
    ) as ports:
        # Reclassified into the business totals, and an amount changed.
        update_manual_transaction(
            transaction_id=seeded[1],
            command=_command(1, BusinessClassification.BUSINESS),
            ports=ports,
            occurred_at=_occurred() + timedelta(hours=1),
        )
        update_manual_transaction(
            transaction_id=seeded[2],
            command=_command(2, amount=Decimal("999.99")),
            ports=ports,
            occurred_at=_occurred() + timedelta(hours=2),
        )
        # Moved to another month.
        update_manual_transaction(
            transaction_id=seeded[4],
            command=_command(4, booked=date(_year(), 11, 30)),
            ports=ports,
            occurred_at=_occurred() + timedelta(hours=3),
        )
        archive_manual_transaction(
            bucket_id=BUCKET_ID, transaction_id=seeded[3], actor="month test", ports=ports, occurred_at=_occurred()
        )
        stash_manual_transaction(
            bucket_id=BUCKET_ID, transaction_id=seeded[6], actor="month test", ports=ports, occurred_at=_occurred()
        )
    _assert_objects_are_the_recomputation(transactions, operation=authority_operation)

    removed = transactions.load_by_ids((seeded[9],), operation=authority_operation).transactions[seeded[9]]
    transactions.remove_if_current_with_secure_object_writes(removed, (), operation=authority_operation)
    _assert_objects_are_the_recomputation(transactions, operation=authority_operation)

    # A whole-catalogue save that drops one row and rewrites another.
    kept = [
        row
        for row in every_transaction(transactions, operation=authority_operation).values()
        if row.transaction_id != seeded[12]
    ]
    transactions.save(
        TransactionCatalogue.from_transactions(kept, authority=authority_operation), operation=authority_operation
    )
    _assert_objects_are_the_recomputation(transactions, operation=authority_operation)

    opened = transactions.load_by_ids((seeded[15], seeded[18]), operation=authority_operation).transactions
    transactions.replace_rows_if_current_with_secure_object_writes(
        tuple(opened.values()), (opened[seeded[15]],), (), operation=authority_operation
    )
    _assert_objects_are_the_recomputation(transactions, operation=authority_operation)
    whole = transactions.month_totals(operation=authority_operation)
    assert whole is not None
    assert whole.row_count == _SEEDED - 3


def test_a_row_added_to_a_month_leaves_the_month_s_stored_rows_as_they_were_read(
    secure_objects: SecureObjectRepository,
    authority_operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the added row is turned into a month entry; the month's other rows are written back as stored."""
    transactions, _ = repositories(secure_objects)
    _seed(transactions, operation=authority_operation)
    added = actions_manual.transaction_from_command(
        _command(_SEEDED, booked=date(_year(), 1, 2)), occurred_at=_occurred(), operation=authority_operation
    )
    built = 0
    constructor = ledger_month_totals.MonthEntry.__init__

    def counted(
        entry: ledger_month_totals.MonthEntry,
        income: Decimal,
        expense: Decimal,
        unconverted: bool,
        fingerprint: str,
        linked: bool,
    ) -> None:
        nonlocal built
        built += 1
        constructor(entry, income, expense, unconverted, fingerprint, linked)

    monkeypatch.setattr(ledger_month_totals.MonthEntry, "__init__", counted)
    transactions.insert_with_secure_object_writes((added,), (), operation=authority_operation)
    monkeypatch.undo()

    assert built == 1, "the month's stored rows were rebuilt as entries"
    _assert_objects_are_the_recomputation(transactions, operation=authority_operation)


def test_the_month_objects_store_no_amount_in_plain(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _ = repositories(secure_objects)
    _seed(transactions, operation=authority_operation)
    with secure_objects.engine.begin() as connection:
        stored = connection.execute(
            text("SELECT payload FROM secure_objects WHERE namespace = :namespace"),
            {"namespace": LEDGER_MONTH_TOTALS_NAMESPACE.namespace},
        ).all()
    assert stored
    for (ciphertext,) in stored:
        assert b"12.00" not in bytes(ciphertext)
        assert b"entries" not in bytes(ciphertext)


def test_a_store_without_month_objects_answers_nothing_until_its_upgrade(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _ = repositories(secure_objects)
    _seed(transactions, operation=authority_operation)
    with secure_objects.engine.begin() as connection:
        connection.execute(
            text("DELETE FROM secure_objects WHERE namespace = :namespace"),
            {"namespace": LEDGER_MONTH_TOTALS_NAMESPACE.namespace},
        )
    reopened, _ = repositories(secure_objects)
    with pytest.raises(ProfileStoreNeedsUpgradeError):
        reopened.month_totals(operation=authority_operation)
    # A write to a store whose objects do not hold every row starts none.
    reopened.insert_with_secure_object_writes(
        (
            actions_manual.transaction_from_command(
                _command(_SEEDED), occurred_at=_occurred(), operation=authority_operation
            ),
        ),
        (),
        operation=authority_operation,
    )
    with pytest.raises(ProfileStoreNeedsUpgradeError):
        reopened.month_totals(operation=authority_operation)
    reopened.adopt_stored_layout(operation=authority_operation)
    _assert_objects_are_the_recomputation(reopened, operation=authority_operation)
    reopened.adopt_stored_layout(operation=authority_operation)
    _assert_objects_are_the_recomputation(reopened, operation=authority_operation)


def test_a_month_the_objects_do_not_hold_whole_answers_nothing(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _ = repositories(secure_objects)
    _seed(transactions, operation=authority_operation)
    start, end = _month_bounds(1)
    january = transactions.month_totals(start, end, operation=authority_operation)
    assert january is not None
    assert january.row_count > 0
    # A row the index files in January that the month object does not hold.
    with secure_objects.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE ledger_transaction_day_count SET row_count = row_count + 1 "
                "WHERE bucket_id = :bucket AND filing_date = :day"
            ),
            {"bucket": BUCKET_ID, "day": start},
        )
    with pytest.raises(ProfileStoreNeedsUpgradeError):
        transactions.month_totals(start, end, operation=authority_operation)
    with pytest.raises(ProfileStoreNeedsUpgradeError):
        transactions.month_totals(operation=authority_operation)


def test_a_summary_and_staleness_from_the_stored_totals_equal_those_of_the_decoded_rows(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, events = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    snapshot = compute_ledger_filing_snapshot(
        source_transaction_ids=seeded,
        catalogue=every_transaction(transactions, operation=authority_operation),
        captured_at=_occurred(),
    )
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID, objects=secure_objects, transaction_repository=transactions, bucket_event_repository=events
    ) as ports:
        update_manual_transaction(
            transaction_id=seeded[1],
            command=_command(1, BusinessClassification.BUSINESS, amount=Decimal("41.00")),
            ports=ports,
            occurred_at=_occurred() + timedelta(hours=1),
        )
        transactions.remove_if_current_with_secure_object_writes(
            transactions.load_by_ids((seeded[2],), operation=authority_operation).transactions[seeded[2]],
            (),
            operation=authority_operation,
        )
        tally = transactions.state_tally(operation=authority_operation)
        money = transactions.month_totals(operation=authority_operation)
        assert tally is not None
        assert money is not None
        decoded = every_transaction(transactions, operation=authority_operation)
        stored = summarize_manual_transactions(
            bucket_id=BUCKET_ID, ports=ports, catalogue=TransactionCatalogue(), tally=tally, money=money
        )
        assert stored == summarize_manual_transactions(bucket_id=BUCKET_ID, ports=ports, catalogue=decoded)

    from_rows = evaluate_ledger_filing_staleness(snapshot, decoded)
    assert from_rows.is_stale
    assert stale_verdict_from_fingerprints(snapshot, money.fingerprints) == from_rows


def test_writers_of_different_rows_in_one_month_all_commit_and_the_month_holds_them_all(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _ = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    writers = 4
    together = Barrier(writers)
    january = date(_year(), 1, 2)

    rows = [
        actions_manual.transaction_from_command(
            _command(_SEEDED + index, booked=january), occurred_at=_occurred(), operation=authority_operation
        )
        for index in range(writers)
    ]

    def add(index: int) -> None:
        repository, _ = repositories(secure_objects)
        together.wait(timeout=30)
        repository.insert_with_secure_object_writes((rows[index],), (), operation=authority_operation)

    with ThreadPoolExecutor(max_workers=writers) as pool:
        # Each writer runs in a copy of this context, where the profile's key is held.
        for future in [pool.submit(copy_context().run, add, index) for index in range(writers)]:
            future.result(timeout=60)
    _assert_objects_are_the_recomputation(transactions, operation=authority_operation)
    whole = transactions.month_totals(operation=authority_operation)
    assert whole is not None
    assert whole.row_count == len(seeded) + writers


def test_first_rows_saved_as_a_catalogue_are_counted_and_totalled_without_an_upgrade(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _ = repositories(secure_objects)
    rows = [
        actions_manual.transaction_from_command(_command(index), occurred_at=_occurred(), operation=authority_operation)
        for index in range(6)
    ]
    transactions.save(
        TransactionCatalogue.from_transactions(rows, authority=authority_operation), operation=authority_operation
    )
    assert transactions.state_tally(operation=authority_operation) is not None
    _assert_objects_are_the_recomputation(transactions, operation=authority_operation)
