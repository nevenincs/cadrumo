"""A check of every period answered from kept months gives the verdict a check of every row gives.

The kept months are read and written over real encrypted storage. Each test
compares the two checks on the same stored ledger: with nothing kept, with
every month kept, after a row is rewritten, after a row moves to another
month, and with an invoice that names a movement. The months a check reads
again are recorded, so a check that should read none, or one, is seen to.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, override

import pytest

from .....application.export.tabular import ExportSerializationFormat
from .....application.invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts
from .....application.ledger import actions_manual, check_months
from .....application.ledger.actions_export import export_ledger_transactions
from .....application.ledger.actions_lifecycle import archive_manual_transaction
from .....application.ledger.check_months import read_whole_ledger_check
from .....application.ledger.check_query import LedgerCheckV1, read_ledger_check
from .....application.ledger.list_months import ListedRows, listed_page_from_months
from .....application.ledger.list_operation import (
    ledger_list_rows,
    listed_movement_invoices,
    listed_movement_withholding,
)
from .....application.ledger.list_query import LedgerTransactionListQuery, query_ledger_transaction_list
from .....application.ledger.manual_update import update_manual_transaction
from .....application.ledger.models import LedgerExportCommand, LedgerExportResult, ManualLedgerTransactionCommand
from .....application.ledger.read_ports import LedgerReadPorts
from .....application.ledger.transaction_projection import LedgerTransactionReviewProjection
from .....application.operations.page_contract import PageSortKey
from .....application.review.filter import LedgerReviewFilterSpec
from .....core.external_constants import OutputLanguage
from .....core.ledger_sort import LedgerSortField, LedgerSortOrder
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.invoices.catalogue import InvoiceCatalogue
from .....domain.invoices.models import Invoice
from .....domain.iva.schema import IvaCategory
from .....domain.transactions.enums import BusinessClassification, TransactionDirection
from .....domain.transactions.models import Transaction, TransactionCatalogue
from ...storage.crypto.encrypted_columns import secure_object_key_digest
from ...storage.secure_object_namespaces import LEDGER_MONTH_TOTALS_NAMESPACE
from ...storage.sql.secure_object_records import SecureObjectDeletion
from ...storage.sql.secure_objects import SecureObjectRepository
from ..buckets import BucketEventHistoryRepository
from ..invoices import InvoiceCatalogueRepository
from ..ledger_month_results import LedgerMonthResultStore
from ..ledger_month_totals import held_object_key
from ..transactions import TransactionCatalogueRepository
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import BUCKET_ID, purchase_invoice, repositories

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_SEEDED = 48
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
    index: int, classification: BusinessClassification | None = None, *, booked: date | None = None
) -> ManualLedgerTransactionCommand:
    # The rows span the year before the newest one and most of the newest.
    return ManualLedgerTransactionCommand(
        bucket_id=BUCKET_ID,
        booked_date=booked or date(_year() - 1, 9, 1) + timedelta(days=index * 9),
        amount=Decimal("12.00") + index,
        direction=TransactionDirection.INCOMING if index % 2 == 0 else TransactionDirection.OUTGOING,
        description=f"synthetic month check row {index}",
        idempotency_key=f"month-check-{index}",
        business_classification=classification or _CLASSIFICATIONS[index % len(_CLASSIFICATIONS)],
    )


def _seed(repository: TransactionCatalogueRepository, *, operation: PinnedAuthorityOperation) -> list[str]:
    rows = tuple(
        actions_manual.transaction_from_command(_command(index), occurred_at=_occurred(), operation=operation)
        for index in range(_SEEDED)
    )
    repository.insert_with_secure_object_writes(rows, (), operation=operation)
    return [row.transaction_id for row in rows]


class _RecordingStore(LedgerMonthResultStore):
    """The real store, recording the first day of each month whose rows a check reads again."""

    def __init__(self, objects: SecureObjectRepository) -> None:
        super().__init__(objects, BUCKET_ID)
        self.read_again: list[date] = []

    @override
    def transaction_ids_filed_in(self, start: date, end: date) -> tuple[str, ...]:
        self.read_again.append(start)
        return super().transaction_ids_filed_in(start, end)


class _Invoices:
    """The invoices a check reads, held in memory."""

    def __init__(self, catalogue: InvoiceCatalogue) -> None:
        self._catalogue = catalogue

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        return self._catalogue


def _ports(repository: TransactionCatalogueRepository, invoices: InvoiceCatalogue) -> InvoiceCatalogueReadPorts:
    return InvoiceCatalogueReadPorts(invoice_reader=_Invoices(invoices), transaction_reader=repository)


def _every_row(
    repository: TransactionCatalogueRepository, invoices: InvoiceCatalogue, operation: PinnedAuthorityOperation
) -> LedgerCheckV1:
    return read_ledger_check(
        bucket_id=BUCKET_ID,
        ports=_ports(repository, invoices),
        profile_record=None,
        operation=operation,
        state_tally_reader=repository,
    )


def _from_months(
    repository: TransactionCatalogueRepository,
    store: LedgerMonthResultStore | None,
    invoices: InvoiceCatalogue,
    operation: PinnedAuthorityOperation,
) -> LedgerCheckV1:
    return read_whole_ledger_check(
        bucket_id=BUCKET_ID,
        ports=_ports(repository, invoices),
        store=store,
        profile_record=None,
        operation=operation,
        state_tally_reader=repository,
    )


def test_kept_months_give_the_verdict_of_every_row_and_are_read_again_only_when_written(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, events = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    store = _RecordingStore(secure_objects)
    none = InvoiceCatalogue()
    expected = _every_row(transactions, none, authority_operation)
    assert expected.issues, "the seeded ledger must hold rows a check finds something on"
    assert len(expected.periods) == 2

    assert _from_months(transactions, store, none, authority_operation) == expected
    months = sorted(set(store.read_again))
    assert len(months) > 12
    assert store.read_again == months

    store.read_again.clear()
    assert _from_months(transactions, store, none, authority_operation) == expected
    assert store.read_again == []

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID, objects=secure_objects, transaction_repository=transactions, bucket_event_repository=events
    ) as ports:
        # A row that had nothing found on it becomes one that has.
        update_manual_transaction(
            transaction_id=seeded[1],
            command=_command(1, BusinessClassification.BUSINESS),
            ports=ports,
            occurred_at=_occurred() + timedelta(hours=1),
        )
    rewritten = _every_row(transactions, none, authority_operation)
    assert rewritten != expected
    assert _from_months(transactions, store, none, authority_operation) == rewritten
    assert store.read_again == [_command(1).booked_date.replace(day=1)]

    store.read_again.clear()
    moved_to = date(_year(), 12, 30)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID, objects=secure_objects, transaction_repository=transactions, bucket_event_repository=events
    ) as ports:
        update_manual_transaction(
            transaction_id=seeded[5],
            command=_command(5, booked=moved_to),
            ports=ports,
            occurred_at=_occurred() + timedelta(hours=2),
        )
    assert _from_months(transactions, store, none, authority_operation) == _every_row(
        transactions, none, authority_operation
    )
    assert store.read_again == [_command(5).booked_date.replace(day=1), moved_to.replace(day=1)]


def test_rows_an_invoice_names_are_checked_with_the_invoice_whatever_is_kept(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _ = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    store = _RecordingStore(secure_objects)
    # Every month is kept from a check that knew of no invoice.
    _from_months(transactions, store, InvoiceCatalogue(), authority_operation)
    store.read_again.clear()

    paid = next(
        row
        for row in transactions.load_by_ids(seeded, operation=authority_operation).values()
        if row.business_classification is BusinessClassification.BUSINESS
        and row.direction is TransactionDirection.OUTGOING
        and row.raw.booked_date.year == _year()
    )
    invoice = purchase_invoice().model_copy(
        update={"issued_at": paid.raw.booked_date, "linked_transaction_ids": (paid.transaction_id,)}
    )
    invoices = InvoiceCatalogue(invoices={invoice.invoice_id: invoice})
    expected = _every_row(transactions, invoices, authority_operation)
    assert expected != _every_row(transactions, InvoiceCatalogue(), authority_operation)
    assert expected.link_inconsistencies

    assert _from_months(transactions, store, invoices, authority_operation) == expected
    assert store.read_again == []


def test_a_ledger_whose_months_are_not_held_is_checked_row_by_row(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _ = repositories(secure_objects)
    _seed(transactions, operation=authority_operation)
    store = _RecordingStore(secure_objects)
    none = InvoiceCatalogue()
    expected = _every_row(transactions, none, authority_operation)

    assert _from_months(transactions, None, none, authority_operation) == expected

    secure_objects.apply_batch(
        (),
        (
            SecureObjectDeletion(
                namespace=LEDGER_MONTH_TOTALS_NAMESPACE.namespace,
                hashed_object_key=secure_object_key_digest(held_object_key(BUCKET_ID)),
            ),
        ),
    )
    assert store.month_stamps() is None
    assert _from_months(transactions, store, none, authority_operation) == expected
    assert store.read_again == []


def _exported(
    repository: TransactionCatalogueRepository,
    events: BucketEventHistoryRepository,
    store: LedgerMonthResultStore | None,
    invoices: InvoiceCatalogue,
    operation: PinnedAuthorityOperation,
    *,
    export_format: ExportSerializationFormat = ExportSerializationFormat.CSV,
    include_inactive: bool = False,
) -> LedgerExportResult:
    return export_ledger_transactions(
        LedgerExportCommand(
            every_period=True, bucket_id=BUCKET_ID, export_format=export_format, include_inactive=include_inactive
        ),
        transaction_repository=repository,
        ledger_state=repository,
        bucket_event_repository=events,
        occurred_at=_occurred(),
        invoices=invoices.invoices,
        own_account_labels={},
        month_results=store,
        operation=operation,
    )


def test_an_export_from_kept_months_is_the_file_every_row_gives(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, events = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID, objects=secure_objects, transaction_repository=transactions, bucket_event_repository=events
    ) as ports:
        archive_manual_transaction(
            bucket_id=BUCKET_ID, transaction_id=seeded[3], actor="month test", ports=ports, occurred_at=_occurred()
        )
    paid = next(
        row
        for row in transactions.load_by_ids(seeded, operation=authority_operation).values()
        if row.business_classification is BusinessClassification.BUSINESS
        and row.direction is TransactionDirection.OUTGOING
    )
    invoice = purchase_invoice().model_copy(
        update={"issued_at": paid.raw.booked_date, "linked_transaction_ids": (paid.transaction_id,)}
    )
    invoices = InvoiceCatalogue(invoices={invoice.invoice_id: invoice})
    store = _RecordingStore(secure_objects)

    for include_inactive in (False, True):
        expected = _exported(
            transactions, events, None, invoices, authority_operation, include_inactive=include_inactive
        )
        for _ in range(2):
            kept = _exported(
                transactions, events, store, invoices, authority_operation, include_inactive=include_inactive
            )
            assert (kept.payload, kept.export_id, kept.fieldnames) == (
                expected.payload,
                expected.export_id,
                expected.fieldnames,
            )
    # The movement the invoice names takes its tax columns from the invoice.
    assert _exported(transactions, events, None, InvoiceCatalogue(), authority_operation).payload != expected.payload

    workbook = _exported(
        transactions, events, store, invoices, authority_operation, export_format=ExportSerializationFormat.XLSX
    )
    every_row = _exported(
        transactions, events, None, invoices, authority_operation, export_format=ExportSerializationFormat.XLSX
    )
    assert (workbook.row_count, workbook.fieldnames) == (every_row.row_count, every_row.fieldnames)
    assert _sheet(workbook.payload) == _sheet(every_row.payload)


def _sheet(payload: bytes | None) -> list[tuple[object, ...]]:
    from io import BytesIO

    from openpyxl import load_workbook

    assert payload is not None
    return [tuple(row) for row in load_workbook(BytesIO(payload)).worksheets[0].iter_rows(values_only=True)]


def _list_rows(ports: LedgerReadPorts, operation: PinnedAuthorityOperation) -> ListedRows:
    def list_rows(
        movements: Sequence[Transaction], with_invoices: bool
    ) -> tuple[LedgerTransactionReviewProjection, ...]:
        if not with_invoices:
            return ledger_list_rows(movements, language=OutputLanguage.ES, operation=operation)
        invoices = listed_movement_invoices(movements, ports=ports, operation=operation)
        return ledger_list_rows(
            movements,
            withholding=listed_movement_withholding(movements, bucket_id=BUCKET_ID, ports=ports, invoices=invoices),
            invoices=invoices,
            language=OutputLanguage.ES,
            operation=operation,
        )

    return list_rows


def _page_from_rows(
    query: LedgerTransactionListQuery, ports: LedgerReadPorts, operation: PinnedAuthorityOperation
) -> tuple[tuple[LedgerTransactionReviewProjection, ...], int, PageSortKey | None]:
    page = query_ledger_transaction_list(query, bucket_id=BUCKET_ID, ports=ports, operation=operation)
    return (
        _list_rows(ports, operation)(tuple(item.transaction for item in page.results), True),
        page.total,
        page.next_after,
    )


@pytest.mark.parametrize("order", [LedgerSortOrder.ASC, LedgerSortOrder.DESC])
def test_a_walk_from_kept_months_lists_what_the_rows_list(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation, order: LedgerSortOrder
) -> None:
    transactions, events = repositories(secure_objects)
    seeded = _seed(transactions, operation=authority_operation)
    store = _RecordingStore(secure_objects)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID, objects=secure_objects, transaction_repository=transactions, bucket_event_repository=events
    ) as ports:
        linked = next(
            row
            for row in transactions.load_by_ids(seeded, operation=authority_operation).values()
            if row.business_classification is BusinessClassification.BUSINESS
            and row.direction is TransactionDirection.OUTGOING
        )
        invoice = purchase_invoice()
        InvoiceCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects).save(
            InvoiceCatalogue(invoices={invoice.invoice_id: invoice}), operation=authority_operation
        )
        actions_manual.link_manual_transaction_invoice(
            bucket_id=BUCKET_ID,
            transaction_id=linked.transaction_id,
            invoice_id=invoice.invoice_id,
            ports=ports,
            occurred_at=_occurred(),
            operation=authority_operation,
        )
        for walk in range(2):
            after: PageSortKey | None = None
            walked = 0
            while True:
                query = LedgerTransactionListQuery(
                    spec=LedgerReviewFilterSpec(), limit=7, after=after, sort_by=LedgerSortField.DATE, sort_order=order
                )
                expected = _page_from_rows(query, ports, authority_operation)
                kept = listed_page_from_months(
                    query,
                    bucket_id=BUCKET_ID,
                    ports=ports,
                    store=store,
                    language=OutputLanguage.ES,
                    list_rows=_list_rows(ports, authority_operation),
                    operation=authority_operation,
                )
                assert kept == expected, (walk, walked)
                walked += len(expected[0])
                after = expected[2]
                if after is None:
                    break
            assert walked == _SEEDED
            if walk == 0:
                assert sorted(store.read_again) == sorted(set(store.read_again))
                store.read_again.clear()
        assert store.read_again == []
        listed = _page_from_rows(
            LedgerTransactionListQuery(spec=LedgerReviewFilterSpec(), limit=_SEEDED), ports, authority_operation
        )[0]
        assert any(row.linked_invoice_classification is not None or row.transaction.invoice_id for row in listed)

        first_month = date(_year() - 1, 9, 2)
        transactions.insert_with_secure_object_writes(
            tuple(
                actions_manual.transaction_from_command(
                    _command(_SEEDED + extra, booked=first_month),
                    occurred_at=_occurred(),
                    operation=authority_operation,
                )
                for extra in range(6)
            ),
            (),
            operation=authority_operation,
        )
        for unserved in (
            # A selection the index alone cannot place, and a page that takes one row of a longer month.
            LedgerTransactionListQuery(spec=LedgerReviewFilterSpec(), group="synthetic", limit=7),
            LedgerTransactionListQuery(spec=LedgerReviewFilterSpec(), limit=1),
        ):
            assert (
                listed_page_from_months(
                    unserved,
                    bucket_id=BUCKET_ID,
                    ports=ports,
                    store=store,
                    language=OutputLanguage.ES,
                    list_rows=_list_rows(ports, authority_operation),
                    operation=authority_operation,
                )
                is None
            )


def _figured(index: int, *, direction: TransactionDirection, booked: date) -> ManualLedgerTransactionCommand:
    return _command(index, BusinessClassification.BUSINESS, booked=booked).model_copy(
        update={
            "direction": direction,
            "amount": Decimal("121.00"),
            "taxable_base": Decimal("100.00"),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal("21.00"),
            "iva_category": IvaCategory("domestic_general"),
        }
    )


def test_only_the_rows_an_invoice_involves_are_checked_again_with_the_invoices(
    secure_objects: SecureObjectRepository,
    authority_operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transactions, events = repositories(secure_objects)
    _seed(transactions, operation=authority_operation)
    # Rows carrying their own IVA figures in both years: the double-count screen reads every one of them.
    figured = tuple(
        actions_manual.transaction_from_command(
            _figured(
                _SEEDED + index,
                direction=TransactionDirection.OUTGOING if index % 2 else TransactionDirection.INCOMING,
                booked=date(_year() - index % 2, 3 + index, 10),
            ),
            occurred_at=_occurred(),
            operation=authority_operation,
        )
        for index in range(6)
    )
    transactions.insert_with_secure_object_writes(figured, (), operation=authority_operation)
    # A movement an invoice pays skips the IVA screens its kept month ran on it.
    linked = figured[3]
    cited = figured[1]
    linked_invoice = purchase_invoice()
    cited_invoice = Invoice.model_validate(
        linked_invoice.model_dump(exclude={"invoice_id"})
        | {"invoice_number": "P-cited-001", "issued_at": cited.raw.booked_date}
    )
    InvoiceCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects).save(
        InvoiceCatalogue(invoices={invoice.invoice_id: invoice for invoice in (linked_invoice, cited_invoice)}),
        operation=authority_operation,
    )
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID, objects=secure_objects, transaction_repository=transactions, bucket_event_repository=events
    ) as ports:
        for movement, invoice in ((linked, linked_invoice), (cited, cited_invoice)):
            actions_manual.link_manual_transaction_invoice(
                bucket_id=BUCKET_ID,
                transaction_id=movement.transaction_id,
                invoice_id=invoice.invoice_id,
                ports=ports,
                occurred_at=_occurred(),
                operation=authority_operation,
            )
    stored = InvoiceCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects).load(operation=authority_operation)
    # The cited invoice is read without naming its movement back: a one-sided link.
    invoices = InvoiceCatalogue(
        invoices={
            **stored.invoices,
            cited_invoice.invoice_id: stored.invoices[cited_invoice.invoice_id].model_copy(
                update={"linked_transaction_ids": ()}
            ),
        }
    )
    store = _RecordingStore(secure_objects)
    decoded: list[str] = []
    real_load = transactions.load_fully_validated_by_ids

    def recorded_load(transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        loaded = real_load(transaction_ids, operation=operation)
        decoded.extend(loaded.transactions)
        return loaded

    monkeypatch.setattr(transactions, "load_fully_validated_by_ids", recorded_load)
    cold = _from_months(transactions, store, invoices, authority_operation)
    monkeypatch.undo()
    assert sorted(decoded) == sorted(set(decoded)), "a cold check decodes each row once"

    expected = _every_row(transactions, invoices, authority_operation)
    assert cold == expected
    assert expected.link_inconsistencies, "the one-sided citation must be found"
    assert any(issue.transaction_id in {row.transaction_id for row in figured} for issue in expected.issues)
    assert len(expected.periods) == 2
    without_invoices = _every_row(transactions, InvoiceCatalogue(), authority_operation)
    assert [issue for issue in expected.issues if issue.transaction_id == linked.transaction_id] != [
        issue for issue in without_invoices.issues if issue.transaction_id == linked.transaction_id
    ], "the paid movement's kept issues must be wrong for it, or this test could not see it read again"

    gated: list[str] = []
    real_row_issues = check_months.period_row_issues

    def recorded_row_issues(transactions: TransactionCatalogue, **kwargs: Any) -> Any:
        gated.extend(transactions.transactions)
        return real_row_issues(transactions, **kwargs)

    monkeypatch.setattr(check_months, "period_row_issues", recorded_row_issues)
    store.read_again.clear()
    assert _from_months(transactions, store, invoices, authority_operation) == expected
    assert store.read_again == []
    assert sorted(set(gated)) == sorted({linked.transaction_id, cited.transaction_id})
