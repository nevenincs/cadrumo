"""The bounded ledger reads answer from the stored rows without reading the whole ledger first.

Each read narrows by a plain dated, keyed or paged index of the stored rows:
the rows any of whose dates lies in a window, the rows that state an accrual
date, the movements that carry an amount key, the rows of a split group, the
rows linked to a lease, a property or a savings position, the filed rows page by page and the count of rows filed on each day. These tests
write rows through the repository's own write methods over real encrypted
storage and compute every expected value from the rows they built.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import delete

from .....application.ledger import actions_manual
from .....application.ledger.actions_split_merge import split_transaction
from .....application.ledger.models import ManualLedgerTransactionCommand, SplitChildCommand
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.iva.schema import IvaCashAccountingPaymentEvidence, IvaCashAccountingTreatment, IvaCategory
from .....domain.transactions.amount_keys import movement_amount_keys_within
from .....domain.transactions.dates import TransactionDateKind, transaction_filing_date
from .....domain.transactions.enums import BusinessClassification, TransactionDirection
from .....domain.transactions.errors import StoredTransactionDriftError
from .....domain.transactions.ledger_links import LedgerLinkSubject
from .....domain.transactions.ledger_walk import every_transaction
from .....domain.transactions.models import Transaction
from .....domain.transactions.repository import transaction_object_key
from .....domain.transactions.tests.rental_link_rows import rental_row
from .....domain.transactions.tests.savings_link_rows import savings_row
from ...storage.crypto.encrypted_columns import HashedLookup
from ...storage.secure_object_namespaces import TRANSACTION_CATALOGUE_NAMESPACE
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.sql.tables import secure_object_route_table
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..store_upgrade import ProfileStoreNeedsUpgradeError
from ..transaction_row_writes import ledger_link_lookup, ledger_links_built_lookup
from ..transactions import TransactionCatalogueRepository
from . import split_test_support
from .date_index_inventory import lose_ledger_index
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import BUCKET_ID, repositories

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    """A fresh encrypted profile per test: the dated-fact index of one test must not carry into the next."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile:
        yield profile.repository


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _day(month: int, day: int) -> date:
    return date(_anchor_year(), month, day)


def _occurred() -> datetime:
    return datetime(_anchor_year(), 5, 1, 8, 0, tzinfo=UTC)


def _row(
    key: str,
    *,
    booked: date,
    value: date | None = None,
    accrual: date | None = None,
    amount: Decimal = Decimal("10.00"),
    direction: TransactionDirection = TransactionDirection.OUTGOING,
    operation: PinnedAuthorityOperation,
) -> Transaction:
    return actions_manual.transaction_from_command(
        ManualLedgerTransactionCommand(
            bucket_id=BUCKET_ID,
            booked_date=booked,
            value_date=value,
            accrual_date=accrual,
            amount=amount,
            direction=direction,
            description=f"synthetic row {key}",
            idempotency_key=key,
        ),
        occurred_at=_occurred(),
        operation=operation,
    )


def _store(
    repository: TransactionCatalogueRepository, rows: tuple[Transaction, ...], *, operation: PinnedAuthorityOperation
) -> None:
    repository.insert_with_secure_object_writes(rows, (), operation=operation)


def _five_filed_rows(*, operation: PinnedAuthorityOperation) -> tuple[Transaction, ...]:
    """Five rows on four filing days, two of them on the same day."""
    return (
        _row("five-a", booked=_day(3, 1), amount=Decimal("11.00"), operation=operation),
        _row("five-b", booked=_day(3, 9), amount=Decimal("12.00"), operation=operation),
        _row("five-c", booked=_day(3, 9), amount=Decimal("13.00"), operation=operation),
        _row("five-d", booked=_day(4, 2), amount=Decimal("14.00"), operation=operation),
        _row("five-e", booked=_day(2, 20), amount=Decimal("15.00"), operation=operation),
    )


def _cash_accounting_row(key: str, *, filed: date, devengo: date, operation: PinnedAuthorityOperation) -> Transaction:
    """A criterio-de-caja row whose devengo date lies before its filing date."""
    row = _row(key, booked=filed, amount=Decimal("1210.00"), operation=operation)
    return Transaction.model_validate(
        {
            **row.model_dump(),
            "business_classification": BusinessClassification.BUSINESS,
            "taxable_base": Decimal("1000.00"),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal("210.00"),
            "iva_category": IvaCategory("domestic_general"),
            "cash_accounting_treatment": IvaCashAccountingTreatment("supplier_regime"),
            "operation_date": devengo,
            "cash_accounting_payment_evidence": (
                IvaCashAccountingPaymentEvidence(
                    payment_date=filed,
                    taxable_base=Decimal("1000.00"),
                    iva_amount=Decimal("210.00"),
                    recargo_amount=Decimal("0.00"),
                ),
            ),
        }
    )


def _filing_order(rows: tuple[Transaction, ...]) -> list[str]:
    return [
        row.transaction_id for row in sorted(rows, key=lambda row: (transaction_filing_date(row), row.transaction_id))
    ]


def test_a_window_read_returns_every_row_with_a_date_in_the_window(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _events = repositories(secure_objects)
    start, end = _day(3, 1), _day(3, 31)
    booked_in_window = _row("booked-in-window", booked=_day(3, 10), value=_day(2, 20), operation=authority_operation)
    accrued_in_window = _row(
        "accrued-in-window", booked=_day(2, 5), value=_day(2, 6), accrual=_day(3, 15), operation=authority_operation
    )
    filed_in_window = _row("filed-in-window", booked=_day(3, 12), operation=authority_operation)
    after_window = _row(
        "after-window", booked=_day(4, 20), value=_day(4, 21), accrual=_day(4, 22), operation=authority_operation
    )
    _store(
        transactions,
        (booked_in_window, accrued_in_window, filed_in_window, after_window),
        operation=authority_operation,
    )

    found = transactions.load_dated_in_range(start, end, operation=authority_operation)

    assert transaction_filing_date(booked_in_window) < start
    assert booked_in_window.raw.booked_date >= start
    assert transaction_filing_date(accrued_in_window) < start
    assert accrued_in_window.raw.booked_date < start
    assert set(found.transactions) == {
        booked_in_window.transaction_id,
        accrued_in_window.transaction_id,
        filed_in_window.transaction_id,
    }
    assert after_window.transaction_id not in found.transactions


def test_the_accrual_dates_read_names_exactly_the_rows_that_state_one(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _events = repositories(secure_objects)
    early = _row("accrual-early", booked=_day(1, 5), accrual=_day(2, 1), operation=authority_operation)
    late = _row("accrual-late", booked=_day(1, 6), accrual=_day(6, 1), operation=authority_operation)
    plain = _row("accrual-none", booked=_day(1, 7), operation=authority_operation)
    _store(transactions, (early, late, plain), operation=authority_operation)
    stated = {row.transaction_id: row.accrual_date for row in (early, late, plain) if row.accrual_date is not None}

    everything = transactions.dated_transaction_ids(TransactionDateKind.ACCRUAL, operation=authority_operation)
    windowed = transactions.dated_transaction_ids(
        TransactionDateKind.ACCRUAL, _day(1, 1), _day(3, 31), operation=authority_operation
    )

    assert dict(everything) == stated
    assert plain.transaction_id not in everything
    assert dict(windowed) == {
        transaction_id: accrued for transaction_id, accrued in stated.items() if _day(1, 1) <= accrued <= _day(3, 31)
    }
    assert set(windowed) == {early.transaction_id}


def test_an_edit_that_drops_the_accrual_date_removes_the_row_from_the_accrual_read(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _events = repositories(secure_objects)
    accrued = _row("accrual-edited", booked=_day(1, 5), accrual=_day(2, 1), operation=authority_operation)
    kept = _row("accrual-kept", booked=_day(1, 6), accrual=_day(2, 2), operation=authority_operation)
    _store(transactions, (accrued, kept), operation=authority_operation)
    assert accrued.transaction_id in transactions.dated_transaction_ids(
        TransactionDateKind.ACCRUAL, operation=authority_operation
    )
    edited = accrued.model_copy(update={"accrual_date": None, "modified_at": _occurred() + timedelta(hours=1)})

    transactions.replace_if_current_with_secure_object_writes(accrued, edited, (), operation=authority_operation)

    named = transactions.dated_transaction_ids(TransactionDateKind.ACCRUAL, operation=authority_operation)
    assert accrued.transaction_id not in named
    assert dict(named) == {kept.transaction_id: _day(2, 2)}


def test_the_amount_read_names_the_row_that_moves_that_amount_and_not_one_a_unit_away(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _events = repositories(secure_objects)
    amount = Decimal("123.45")
    direction = TransactionDirection.OUTGOING
    exact = _row("amount-exact", booked=_day(1, 5), amount=amount, direction=direction, operation=authority_operation)
    a_unit_away = _row(
        "amount-away",
        booked=_day(1, 6),
        amount=amount + Decimal("1.00"),
        direction=direction,
        operation=authority_operation,
    )
    _store(transactions, (exact, a_unit_away), operation=authority_operation)

    named = transactions.transaction_ids_moving_amounts(
        movement_amount_keys_within(direction, exact.raw.currency, amount, Decimal("0.01")),
        operation=authority_operation,
    )

    assert exact.transaction_id in named
    assert a_unit_away.transaction_id not in named


def test_filed_pages_hold_the_rows_in_filing_date_then_id_order(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _events = repositories(secure_objects)
    rows = _five_filed_rows(operation=authority_operation)
    _store(transactions, rows, operation=authority_operation)

    ascending = list(transactions.iter_filed_pages(page_size=2, operation=authority_operation))
    descending = list(transactions.iter_filed_pages(page_size=2, descending=True, operation=authority_operation))

    assert [len(page) for page in ascending] == [2, 2, 1]
    assert [row.transaction_id for page in ascending for row in page] == _filing_order(rows)
    assert [len(page) for page in descending] == [2, 2, 1]
    assert [row.transaction_id for page in descending for row in page] == [
        row.transaction_id
        for row in sorted(sorted(rows, key=lambda row: row.transaction_id), key=transaction_filing_date, reverse=True)
    ]


def test_the_day_counts_hold_the_number_of_rows_filed_on_each_day(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _events = repositories(secure_objects)
    rows = _five_filed_rows(operation=authority_operation)
    _store(transactions, rows, operation=authority_operation)

    counts = transactions.filed_day_counts(operation=authority_operation)

    assert sum(counts.values()) == len(rows)
    assert dict(counts) == dict(Counter(transaction_filing_date(row) for row in rows))


def test_the_explicit_whole_walk_holds_exactly_the_stored_rows(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _events = repositories(secure_objects)
    rows = _five_filed_rows(operation=authority_operation)
    _store(transactions, rows, operation=authority_operation)

    walked = every_transaction(transactions, operation=authority_operation)

    assert set(walked.transactions) == {row.transaction_id for row in rows}
    assert len(walked.transactions) == len(rows)


def _rewrite_stored_description(secure_objects: SecureObjectRepository, transaction_id: str) -> None:
    """Re-encrypt one row with a narrative its id was not derived from, as only a key holder could."""
    object_key = transaction_object_key(BUCKET_ID, transaction_id)
    record = secure_objects.load(
        TRANSACTION_CATALOGUE_NAMESPACE.namespace,
        object_key,
        expected_class=TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
        max_supported_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
    )
    assert record is not None
    envelope = json.loads(record.payload.decode("utf-8"))
    envelope["payload"]["raw"]["description"] = "rewritten after the id was derived"
    secure_objects.save(
        namespace=TRANSACTION_CATALOGUE_NAMESPACE.namespace,
        object_key=object_key,
        classification=record.classification,
        schema_version=record.schema_version,
        written_at=record.written_at,
        payload=json.dumps(envelope).encode("utf-8"),
    )


def test_the_fully_validated_id_read_returns_exactly_the_named_rows(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _events = repositories(secure_objects)
    rows = _five_filed_rows(operation=authority_operation)
    _store(transactions, rows, operation=authority_operation)
    named = {rows[0].transaction_id, rows[3].transaction_id}

    loaded = transactions.load_fully_validated_by_ids((*named, "f" * 64), operation=authority_operation)

    assert set(loaded.transactions) == named
    assert all(loaded.transactions[row.transaction_id] == row for row in rows if row.transaction_id in named)
    assert not transactions.load_fully_validated_by_ids((), operation=authority_operation).transactions


def test_the_fully_validated_id_read_refuses_a_row_the_ordinary_read_accepts_as_the_walk_does(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _events = repositories(secure_objects)
    rows = _five_filed_rows(operation=authority_operation)
    _store(transactions, rows, operation=authority_operation)
    drifted = rows[1]
    _rewrite_stored_description(secure_objects, drifted.transaction_id)
    reread, _events = repositories(secure_objects)

    ordinary = reread.load_by_ids((drifted.transaction_id,), operation=authority_operation)
    assert ordinary.transactions[drifted.transaction_id].raw.description == "rewritten after the id was derived"

    with pytest.raises(StoredTransactionDriftError) as walked:
        list(reread.iter_filed_pages(page_size=10, fully_validated=True, operation=authority_operation))
    with pytest.raises(StoredTransactionDriftError) as by_id:
        reread.load_fully_validated_by_ids((drifted.transaction_id,), operation=authority_operation)

    assert type(by_id.value) is type(walked.value)
    # A row that did not drift is still read in full beside it.
    assert set(
        reread.load_fully_validated_by_ids((rows[0].transaction_id,), operation=authority_operation).transactions
    ) == {rows[0].transaction_id}


def test_the_window_id_read_names_the_partitions_in_window_rows_and_decrypts_none(
    secure_objects: SecureObjectRepository,
    monkeypatch: pytest.MonkeyPatch,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    transactions, _events = repositories(secure_objects)
    start, end = _day(3, 1), _day(3, 31)
    on_start = _row("window-on-start", booked=start, operation=authority_operation)
    on_end = _row("window-on-end", booked=end, operation=authority_operation)
    day_before = _row("window-day-before", booked=start - timedelta(days=1), operation=authority_operation)
    day_after = _row("window-day-after", booked=end + timedelta(days=1), operation=authority_operation)
    devengo_inside = _cash_accounting_row(
        "window-devengo-inside", filed=_day(4, 15), devengo=_day(3, 20), operation=authority_operation
    )
    _store(transactions, (on_start, on_end, day_before, day_after, devengo_inside), operation=authority_operation)
    assert (transaction_filing_date(on_start), transaction_filing_date(on_end)) == (start, end)
    assert transaction_filing_date(devengo_inside) > end
    partition = transactions.partition_by_date_range(start, end, operation=authority_operation)

    reader = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects)

    def refuse_decryption(*_args: object, **_kwargs: object) -> list[Transaction]:
        raise AssertionError("the window id read must decrypt no row")

    monkeypatch.setattr(reader, "_load_transactions_by_ids", refuse_decryption)
    monkeypatch.setattr(reader, "_load_walk_page", refuse_decryption)
    named = reader.transaction_ids_in_window(start, end, operation=authority_operation)

    assert named == tuple(sorted(partition.in_window.transactions))
    # The selection is the partition's eligible-span superset: a criterio-de-caja row filed
    # after the window whose devengo lies in it is named; a row a day outside either edge is not.
    assert set(named) == {on_start.transaction_id, on_end.transaction_id, devengo_inside.transaction_id}


def test_the_window_id_read_refuses_a_store_whose_rows_await_their_index_as_the_partition_does(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _events = repositories(secure_objects)
    rows = _five_filed_rows(operation=authority_operation)
    _store(transactions, rows, operation=authority_operation)
    lose_ledger_index(secure_objects, BUCKET_ID)
    reopened = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects)
    start, end = _day(3, 1), _day(3, 31)

    with pytest.raises(ProfileStoreNeedsUpgradeError):
        reopened.partition_by_date_range(start, end, operation=authority_operation)
    with pytest.raises(ProfileStoreNeedsUpgradeError):
        reopened.transaction_ids_in_window(start, end, operation=authority_operation)
    reopened.adopt_stored_layout(operation=authority_operation)

    assert set(reopened.transaction_ids_in_window(start, end, operation=authority_operation)) == {
        row.transaction_id for row in rows if start <= transaction_filing_date(row) <= end
    }


def test_the_split_group_read_names_exactly_the_rows_a_split_put_in_the_group(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, events = split_test_support.repositories(secure_objects)
    parent = split_test_support.create_parent(
        secure_objects, transactions, events, amount=Decimal("100.00"), operation=authority_operation
    )
    unsplit = split_test_support.create_parent(
        secure_objects, transactions, events, amount=Decimal("55.00"), operation=authority_operation
    )
    with ledger_ports_for_test(
        bucket_id=split_test_support.BUCKET_ID,
        objects=secure_objects,
        bucket_event_repository=events,
        transaction_repository=transactions,
    ) as ports:
        result = split_transaction(
            bucket_id=split_test_support.BUCKET_ID,
            transaction_id=parent.ref.transaction_id,
            children=(
                SplitChildCommand(amount=Decimal("60.00"), description="first part"),
                SplitChildCommand(amount=Decimal("40.00"), description="second part"),
            ),
            actor="operator-A",
            reason="separate the parts",
            ports=ports,
            occurred_at=datetime(_anchor_year(), 5, 4, 10, 0, tzinfo=UTC),
        )

    named = transactions.transaction_ids_in_split_groups((result.split_group_id,), operation=authority_operation)

    assert set(named[result.split_group_id]) == {result.parent_transaction_id, *result.child_transaction_ids}
    assert unsplit.ref.transaction_id not in named[result.split_group_id]


def _linked_rows() -> tuple[Transaction, ...]:
    """Two rows of one lease, one of another, a property and a position sharing the lease's text, and a plain row."""
    return (
        rental_row(provider_id="lease-one-a", arrendamiento_ref="1"),
        rental_row(provider_id="lease-one-b", arrendamiento_ref="1"),
        rental_row(provider_id="lease-two", arrendamiento_ref="2"),
        rental_row(provider_id="property-one", inmueble_ref="1", gasto_capital_inmobiliario="comunidad"),
        savings_row(provider_id="position-one", posicion_ref="1", concepto_capital_mobiliario="intereses"),
        rental_row(provider_id="unlinked"),
    )


def _ids_linked(rows: tuple[Transaction, ...], *, lease: str | None = None, prop: str | None = None) -> set[str]:
    return {
        row.transaction_id
        for row in rows
        if (lease is not None and row.arrendamiento_ref == lease) or (prop is not None and row.inmueble_ref == prop)
    }


def test_the_ledger_link_read_names_exactly_the_rows_linked_to_each_reference_of_each_subject(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _events = repositories(secure_objects)
    rows = _linked_rows()
    _store(transactions, rows, operation=authority_operation)
    position = next(row for row in rows if row.posicion_ref is not None)

    leases = transactions.transaction_ids_linked_to(
        LedgerLinkSubject.LEASE, ("1", "2", "9"), operation=authority_operation
    )
    properties = transactions.transaction_ids_linked_to(
        LedgerLinkSubject.PROPERTY, ("1",), operation=authority_operation
    )
    positions = transactions.transaction_ids_linked_to(
        LedgerLinkSubject.POSITION, ("1",), operation=authority_operation
    )

    assert {ref: set(ids) for ref, ids in leases.items()} == {
        "1": _ids_linked(rows, lease="1"),
        "2": _ids_linked(rows, lease="2"),
        "9": set(),
    }
    assert len(leases["1"]) == 2
    assert set(properties["1"]) == _ids_linked(rows, prop="1")
    assert set(positions["1"]) == {position.transaction_id}


def test_an_edited_or_removed_row_leaves_the_ledger_link_read_of_its_former_reference(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _events = repositories(secure_objects)
    moved, unlinked, removed, kept = (
        rental_row(provider_id=f"lease-row-{name}", arrendamiento_ref="1")
        for name in ("moved", "unlinked", "removed", "kept")
    )
    _store(transactions, (moved, unlinked, removed, kept), operation=authority_operation)
    later = moved.modified_at + timedelta(hours=1)

    transactions.replace_if_current_with_secure_object_writes(
        moved,
        moved.model_copy(update={"arrendamiento_ref": "2", "modified_at": later}),
        (),
        operation=authority_operation,
    )
    transactions.replace_if_current_with_secure_object_writes(
        unlinked,
        unlinked.model_copy(update={"arrendamiento_ref": None, "modified_at": later}),
        (),
        operation=authority_operation,
    )
    transactions.remove_if_current_with_secure_object_writes(removed, (), operation=authority_operation)

    named = transactions.transaction_ids_linked_to(LedgerLinkSubject.LEASE, ("1", "2"), operation=authority_operation)
    assert named == {"1": (kept.transaction_id,), "2": (moved.transaction_id,)}


def test_rows_stored_before_they_carried_the_ledger_link_lookup_are_refused_until_adopted_and_then_found(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _events = repositories(secure_objects)
    rows = _linked_rows()
    _store(transactions, rows, operation=authority_operation)
    # A store written before rows carried the link lookup holds neither the lookups nor the record that they are built.
    lookups = (
        ledger_links_built_lookup(BUCKET_ID),
        *(ledger_link_lookup(BUCKET_ID, LedgerLinkSubject.LEASE, ref) for ref in ("1", "2")),
    )
    digests = HashedLookup.compute_many(lookups)
    with secure_objects._engine.begin() as connection:
        connection.execute(
            delete(secure_object_route_table).where(secure_object_route_table.c.lookup_key.in_(digests.values()))
        )
    reopened = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects)

    with pytest.raises(ProfileStoreNeedsUpgradeError):
        reopened.transaction_ids_linked_to(LedgerLinkSubject.LEASE, ("1",), operation=authority_operation)
    reopened.adopt_stored_layout(operation=authority_operation)

    named = reopened.transaction_ids_linked_to(LedgerLinkSubject.LEASE, ("1", "2"), operation=authority_operation)
    assert {ref: set(ids) for ref, ids in named.items()} == {
        "1": _ids_linked(rows, lease="1"),
        "2": _ids_linked(rows, lease="2"),
    }
