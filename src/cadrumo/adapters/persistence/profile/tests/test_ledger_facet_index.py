"""A listing kept by a review status, classification, direction, own account or group is read from keyed rows.

The encrypted transaction rows cannot be searched, so each one has a keyed
facet row per such fact. These tests list real rows over real encrypted
storage with the whole-ledger reads made to fail, and compare each listing
with the rows the seeding arithmetic says it holds.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text

from .....application.ledger import actions_manual
from .....application.ledger.list_query import LedgerTransactionListQuery, query_ledger_transaction_list
from .....application.ledger.manual_update import update_manual_transaction
from .....application.ledger.models import ManualLedgerTransactionCommand
from .....application.ledger.read_ports import LedgerReadPorts
from .....application.review.filter import LedgerReviewFilterSpec
from .....core.ledger_sort import LedgerSortField, LedgerSortOrder
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.transactions.enums import BusinessClassification, TransactionDirection
from ...storage.sql.secure_objects import SecureObjectRepository
from ..invoices import InvoiceCatalogueRepository
from ..store_upgrade import ProfileStoreNeedsUpgradeError
from ..transactions import TransactionCatalogueRepository
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import BUCKET_ID, repositories

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_SEEDED = 40
_GROUP = "viaje"
_ACCOUNT = "acc-01"
_PAGE = 7


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _occurred() -> datetime:
    return datetime(_anchor_year(), 5, 1, 8, 0, tzinfo=UTC)


def _first_day() -> date:
    return date(_anchor_year(), 1, 1)


def _incoming(index: int) -> bool:
    return index % 2 == 0


def _personal(index: int) -> bool:
    return index % 3 == 0


def _grouped(index: int) -> bool:
    return index % 4 == 0


def _own_account(index: int) -> bool:
    return index % 5 == 0


def _command(index: int, *, group: str | None = None) -> ManualLedgerTransactionCommand:
    return ManualLedgerTransactionCommand(
        bucket_id=BUCKET_ID,
        booked_date=_first_day() + timedelta(days=index),
        amount=Decimal("10.00") + index,
        direction=TransactionDirection.INCOMING if _incoming(index) else TransactionDirection.OUTGOING,
        description=f"synthetic row {index}",
        idempotency_key=f"seed-{index}",
        business_classification=(
            BusinessClassification.PERSONAL if _personal(index) else BusinessClassification.NOT_YET_PROCESSED
        ),
        group_label=group if group is not None else (_GROUP if _grouped(index) else None),
        own_account_id=_ACCOUNT if _own_account(index) else None,
    )


def _seed(repository: TransactionCatalogueRepository, *, operation: PinnedAuthorityOperation) -> list[str]:
    rows = tuple(
        actions_manual.transaction_from_command(_command(index), occurred_at=_occurred(), operation=operation)
        for index in range(_SEEDED)
    )
    repository.insert_with_secure_object_writes(rows, (), operation=operation)
    return [row.transaction_id for row in rows]


def _refuse_whole_ledger_reads(repository: TransactionCatalogueRepository, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a listing kept by a facet read the whole stored ledger")

    for reader in ("load", "load_revisioned", "load_fully_validated", "_load_catalogue", "_load_index_ids"):
        monkeypatch.setattr(repository, reader, refuse)


def _read_ports(
    secure_objects: SecureObjectRepository,
    transactions: TransactionCatalogueRepository,
    operation: PinnedAuthorityOperation,
) -> LedgerReadPorts:
    _, events = repositories(secure_objects)
    return LedgerReadPorts(
        operation=operation,
        transaction_repository=transactions,
        bucket_event_repository=events,
        invoice_repository=InvoiceCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects),
    )


def _listed(
    ports: LedgerReadPorts,
    *filters: str,
    group: str | None = None,
    descending: bool = False,
    operation: PinnedAuthorityOperation,
) -> tuple[list[str], int]:
    """Follow a listing page by page and return its ids in the order served, with the total it states."""
    served: list[str] = []
    totals: set[int] = set()
    after = None
    while True:
        page = query_ledger_transaction_list(
            LedgerTransactionListQuery(
                spec=LedgerReviewFilterSpec.from_strings(filters),
                group=group,
                limit=_PAGE,
                after=after,
                sort_by=LedgerSortField.DATE if descending else None,
                sort_order=LedgerSortOrder.DESC if descending else LedgerSortOrder.ASC,
            ),
            bucket_id=BUCKET_ID,
            ports=ports,
            operation=operation,
        )
        assert len(page.results) <= _PAGE
        served.extend(item.transaction.transaction_id for item in page.results)
        totals.add(page.total)
        after = page.next_after
        if after is None:
            (total,) = totals
            return served, total


def _expected(seeded: list[str], keep: Callable[[int], bool]) -> list[str]:
    """The seeded ids a listing holds, in filing-date order: one row per day, so in seeding order."""
    return [seeded[index] for index in range(_SEEDED) if keep(index)]


@pytest.mark.parametrize(
    ("filters", "group", "keep"),
    [
        (("direction=incoming",), None, _incoming),
        (("direction=outgoing",), None, lambda index: not _incoming(index)),
        (("classification=personal",), None, _personal),
        (("status=reviewed",), None, _personal),
        (("status=pending",), None, lambda index: not _personal(index)),
        ((f"account={_ACCOUNT}",), None, _own_account),
        ((), _GROUP, _grouped),
        ((), "", lambda index: not _grouped(index)),
        (("status=pending", "direction=incoming"), _GROUP, lambda i: not _personal(i) and _incoming(i) and _grouped(i)),
        (("status=skipped",), None, lambda index: False),
        (("period=01", "year={year}", "direction=incoming"), None, lambda i: _incoming(i) and i < 31),
    ],
)
def test_a_listing_kept_by_facets_is_paged_from_keyed_rows_without_reading_the_ledger(
    secure_objects: SecureObjectRepository,
    authority_operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
    filters: tuple[str, ...],
    group: str | None,
    keep: Callable[[int], bool],
) -> None:
    transactions, _ = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    ports = _read_ports(secure_objects, transactions, authority_operation)
    _refuse_whole_ledger_reads(transactions, monkeypatch)

    filters = tuple(facet.format(year=_anchor_year()) for facet in filters)
    ascending, total = _listed(ports, *filters, group=group, operation=authority_operation)
    descending, total_descending = _listed(ports, *filters, group=group, descending=True, operation=authority_operation)

    expected = _expected(seeded, keep)
    assert ascending == expected
    assert descending == expected[::-1]
    assert total == total_descending == len(expected)


def test_the_keyed_rows_name_neither_a_fact_nor_its_value(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _ = repositories(secure_objects)
    _seed(transactions, operation=authority_operation)

    with secure_objects.engine.begin() as connection:
        keys = [str(key) for (key,) in connection.execute(text("SELECT facet_key FROM ledger_transaction_facet"))]

    # Five facts per row, and the record that the bucket's rows are all read in.
    assert len(keys) == _SEEDED * 5 + 1
    for word in ("status", "pending", "direction", "INCOMING", _GROUP, _ACCOUNT, BUCKET_ID):
        assert not any(word.casefold() in key.casefold() for key in keys)


def test_a_row_edited_or_removed_changes_the_listings_in_its_own_write(
    secure_objects: SecureObjectRepository,
    authority_operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transactions, events = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    # Row 1 is in no group and row 8 is in the group.
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID, objects=secure_objects, transaction_repository=transactions, bucket_event_repository=events
    ) as action_ports:
        regrouped = update_manual_transaction(
            transaction_id=seeded[1],
            command=_command(1, group=_GROUP),
            ports=action_ports,
            occurred_at=_occurred() + timedelta(hours=1),
        ).transaction.transaction_id
        removed = transactions.load_by_ids((seeded[8],), operation=authority_operation).transactions[seeded[8]]
        transactions.remove_if_current_with_secure_object_writes(removed, (), operation=authority_operation)
    assert regrouped == seeded[1]
    ports = _read_ports(secure_objects, transactions, authority_operation)
    _refuse_whole_ledger_reads(transactions, monkeypatch)

    grouped, grouped_total = _listed(ports, group=_GROUP, operation=authority_operation)
    ungrouped, ungrouped_total = _listed(ports, group="", operation=authority_operation)

    expected_grouped = _expected(seeded, lambda index: index == 1 or (_grouped(index) and index != 8))
    assert grouped == expected_grouped
    assert grouped_total == len(expected_grouped)
    assert ungrouped == _expected(seeded, lambda index: index != 1 and not _grouped(index))
    assert ungrouped_total == _SEEDED - 1 - len(expected_grouped)


def test_a_bucket_without_facet_rows_is_refused_until_they_are_read_from_its_rows_once(
    secure_objects: SecureObjectRepository,
    authority_operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transactions, _ = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    ports = _read_ports(secure_objects, transactions, authority_operation)
    # A bucket indexed before the facet table existed holds no facet rows at all.
    with secure_objects.engine.begin() as connection:
        connection.execute(text("DELETE FROM ledger_transaction_facet"))

    with pytest.raises(ProfileStoreNeedsUpgradeError):
        _listed(ports, "direction=incoming", operation=authority_operation)
    unfiltered, _ = _listed(ports, operation=authority_operation)
    transactions.adopt_stored_layout(operation=authority_operation)
    with secure_objects.engine.begin() as connection:
        adopted = connection.execute(text("SELECT COUNT(*) FROM ledger_transaction_facet")).scalar_one()
    transactions.adopt_stored_layout(operation=authority_operation)
    with secure_objects.engine.begin() as connection:
        readopted = connection.execute(text("SELECT COUNT(*) FROM ledger_transaction_facet")).scalar_one()
    _refuse_whole_ledger_reads(transactions, monkeypatch)
    incoming, total = _listed(ports, "direction=incoming", operation=authority_operation)

    assert unfiltered == seeded
    assert adopted == readopted == _SEEDED * 5 + 1
    assert incoming == _expected(seeded, _incoming)
    assert total == len(incoming)
