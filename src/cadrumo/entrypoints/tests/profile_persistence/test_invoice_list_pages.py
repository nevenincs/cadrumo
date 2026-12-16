"""The invoice list serves one page by reading that page alone.

A page is named by the invoice index, newest issue date first; only its
invoices and the movements linked to them are read. The pages together hold
what the whole list holds, invoice for invoice, including what the linked
movements pay when only the movement records the link.

Real behaviour throughout: an isolated encrypted profile, the production
writers, and the production catalogue read.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, event
from sqlalchemy.engine import Engine

from ....adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from ....adapters.persistence.profile.store_upgrade import ProfileStoreNeedsUpgradeError
from ....adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from ....adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ....adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ....adapters.persistence.storage.sql.tables import secure_object_route_table
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.exchange_rate_provider import exchange_rate_provider
from ....application.invoices.catalogue_creation import build_catalogue_invoice
from ....application.invoices.catalogue_read_operation import (
    INVOICE_LIST_OPERATION_DEFINITION_ID,
    InvoiceCatalogueReadExecutor,
    InvoiceListRequest,
    InvoiceListResult,
    InvoiceViewRequest,
)
from ....application.invoices.catalogue_read_projection import CatalogueInvoiceSnapshot
from ....application.ledger.actions_manual import link_manual_transaction_invoice
from ....application.ledger.models import ManualLedgerTransactionCommand
from ....application.ledger.tests.manual_transaction_support import create_manual_transaction
from ....application.operations.models import OperationRequest
from ....application.operations.page_contract import (
    PAGE_LIMIT_DEFAULT,
    PAGE_LIMIT_MAX,
    PageCursorRefusedError,
    encode_page_cursor,
)
from ....application.tests.operation_host_fakes import (
    IrreversibleSectionGrant,
    RecordingEvents,
    RecordingOperands,
    executor_context,
)
from ....core.operations import profile_operation_subject
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ...invoice_inspection_composition import build_invoice_inspection_read_ports

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_PROFILE = UUID("18018018-0180-4180-8180-180180180180")
_BUCKET = str(_PROFILE)
_FIRST_DAY = date(filing_year_envelope().horizon, 3, 1)


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


@pytest.fixture
def objects(tmp_path: Path) -> Generator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        yield profile.repository


def _built(number: int, kind: InvoiceKind) -> Invoice:
    """Invoice ``number``, issued ``number`` days after the first day: base 1.000,00 and IVA 21 %."""
    with bundled_indexed_authority().operation() as operation:
        return build_catalogue_invoice(
            bucket_id=_BUCKET,
            kind=kind,
            counterparty_name="Cliente Sintetico SL",
            counterparty_tax_id="B00010157",
            counterparty_country="ES",
            invoice_number=f"PAG-{number:04d}",
            issued_at=_FIRST_DAY + timedelta(days=number),
            taxable_base=Decimal("1000.00"),
            iva_rate=Decimal("21"),
            currency="EUR",
            rate_provider=exchange_rate_provider(),
            operation=operation,
        )


def _store(
    objects: SecureObjectRepository,
    numbers: range,
    *,
    received: frozenset[int] = frozenset(),
    operation: PinnedAuthorityOperation,
) -> list[Invoice]:
    invoices = [
        _built(number, InvoiceKind.RECEIVED if number in received else InvoiceKind.ISSUED) for number in numbers
    ]
    InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects).insert_with_secure_object_writes(
        tuple(invoices), (), operation=operation
    )
    return invoices


def _linked_transfer(
    objects: SecureObjectRepository, invoice: Invoice, key: str, *, operation: PinnedAuthorityOperation
) -> str:
    """Store the transfer that collects ``invoice`` and link the two."""
    with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
        created = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=_BUCKET,
                booked_date=invoice.issued_at + timedelta(days=10),
                amount=Decimal("1210.00"),
                direction=TransactionDirection.INCOMING,
                description=f"TRANSFERENCIA sintetica {key}",
                business_classification=BusinessClassification.NOT_YET_PROCESSED,
                idempotency_key=key,
            ),
            ports=ports,
            operation=operation,
        )
    transaction_id = created.ref.transaction_id
    with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
        link_manual_transaction_invoice(
            bucket_id=_BUCKET,
            transaction_id=transaction_id,
            invoice_id=invoice.invoice_id,
            ports=ports,
            operation=operation,
        )
    return transaction_id


def _list(payload: InvoiceListRequest, operation: PinnedAuthorityOperation) -> InvoiceListResult:
    operands = RecordingOperands("0" * 64)
    request = OperationRequest[InvoiceListRequest | InvoiceViewRequest](
        definition_id=INVOICE_LIST_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET),
        payload=payload,
    )
    context = executor_context(
        INVOICE_LIST_OPERATION_DEFINITION_ID,
        profile_id=_BUCKET,
        operation=operation,
        cancellation=IrreversibleSectionGrant(),
        events=RecordingEvents(),
        operands=operands,
    )
    asyncio.run(
        InvoiceCatalogueReadExecutor(build_invoice_inspection_read_ports, INVOICE_LIST_OPERATION_DEFINITION_ID).execute(
            request, context
        )
    )
    (stored,) = operands.stored
    assert isinstance(stored, InvoiceListResult)
    return stored


def _pages(
    operation: PinnedAuthorityOperation, *, limit: int, kind: InvoiceKind | None = None
) -> list[tuple[CatalogueInvoiceSnapshot, ...]]:
    """Every page of the list, each read with the cursor the page before it named."""
    pages: list[tuple[CatalogueInvoiceSnapshot, ...]] = []
    cursor: str | None = None
    while True:
        page = _list(InvoiceListRequest(profile_id=_PROFILE, kind=kind, limit=limit, cursor=cursor), operation)
        pages.append(page.items)
        if page.next_cursor is None:
            return pages
        cursor = page.next_cursor


@contextmanager
def _statements(engine: Engine) -> Generator[list[str]]:
    """Collect the SQL statements ``engine`` executes inside the block."""
    seen: list[str] = []

    def record(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        seen.append(statement.split(None, 1)[0].upper())

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


def test_the_pages_hold_the_whole_list_newest_issue_date_first(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    invoices = _store(objects, range(1, 6), operation=operation)
    _linked_transfer(objects, invoices[1], "cobro-2", operation=operation)
    whole = {
        snapshot.invoice_id: snapshot for snapshot in _list(InvoiceListRequest(profile_id=_PROFILE), operation).items
    }
    assert len(whole) == 5

    pages = _pages(operation, limit=2)

    assert [len(page) for page in pages] == [2, 2, 1]
    listed = [snapshot for page in pages for snapshot in page]
    assert [snapshot.invoice_number for snapshot in listed] == [f"PAG-{number:04d}" for number in (5, 4, 3, 2, 1)]
    assert all(snapshot == whole[snapshot.invoice_id] for snapshot in listed)
    paid = whole[invoices[1].invoice_id].linked_payment
    assert paid is not None
    assert paid.coverage == "whole"


def test_a_page_that_ends_the_list_exactly_names_no_further_page_with_invoices(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    _store(objects, range(1, 5), operation=operation)

    pages = _pages(operation, limit=2)

    assert [len(page) for page in pages if page] == [2, 2]
    assert sum(len(page) for page in pages) == 4


def test_a_page_of_one_kind_passes_over_the_other_kind(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    _store(objects, range(1, 10), received=frozenset({2, 5, 8}), operation=operation)

    pages = _pages(operation, limit=2, kind=InvoiceKind.RECEIVED)

    listed = [snapshot for page in pages for snapshot in page]
    assert [snapshot.invoice_number for snapshot in listed] == ["PAG-0008", "PAG-0005", "PAG-0002"]
    assert all(snapshot.kind is InvoiceKind.RECEIVED for snapshot in listed)
    assert all(len(page) <= 2 for page in pages)


def test_a_link_only_the_movement_records_still_counts_on_a_page(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    """A row stored before rows carried the lookup is refused until adoption, then found by key."""
    invoices = _store(objects, range(1, 4), operation=operation)
    cited = invoices[0]
    transfer = _linked_transfer(objects, cited, "cobro-1", operation=operation)
    repository = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    held = repository.load(operation=operation)
    repository.save(
        InvoiceCatalogue(
            invoices={
                **held.invoices,
                cited.invoice_id: held.invoices[cited.invoice_id].model_copy(update={"linked_transaction_ids": ()}),
            }
        ),
        operation=operation,
    )
    with objects._engine.begin() as connection:
        connection.execute(delete(secure_object_route_table))
    ledger = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    with pytest.raises(ProfileStoreNeedsUpgradeError):
        ledger.transaction_ids_citing_invoices((cited.invoice_id,), operation=operation)
    ledger.adopt_stored_layout(operation=operation)

    listed = {snapshot.invoice_id: snapshot for page in _pages(operation, limit=2) for snapshot in page}

    payment = listed[cited.invoice_id].linked_payment
    assert payment is not None
    assert [movement.transaction_id for movement in payment.movements] == [transfer]
    assert payment.coverage == "whole"
    assert ledger.transaction_ids_citing_invoices(
        tuple(invoice.invoice_id for invoice in invoices), operation=operation
    ) == {
        cited.invoice_id: (transfer,),
        invoices[1].invoice_id: (),
        invoices[2].invoice_id: (),
    }
    assert ledger.transaction_ids_citing_invoices((), operation=operation) == {}


def _database_bytes(objects: SecureObjectRepository) -> dict[str, bytes]:
    """Every stored byte: the database and its write-ahead log, with what was written moved into the database first.

    The shared-memory file beside them holds the readers' own lock and frame
    bookkeeping, which every connection rewrites; it stores nothing.
    """
    with objects._engine.begin() as connection:
        connection.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    database = Path(str(objects._engine.url.database))
    return {path.name: path.read_bytes() for path in (database, database.with_name(f"{database.name}-wal"))}


def test_reading_the_list_and_its_linked_movements_leaves_the_database_bytes_unchanged(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    """A read writes nothing: no index, lookup or marker is created by listing."""
    invoices = _store(objects, range(1, 6), operation=operation)
    _linked_transfer(objects, invoices[0], "cobro-1", operation=operation)
    before = _database_bytes(objects)
    assert before

    listed = [snapshot for page in _pages(operation, limit=2) for snapshot in page]

    assert len(listed) == 5
    assert _database_bytes(objects) == before


def test_a_page_executes_the_same_statements_whatever_is_stored(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    stored = _store(objects, range(1, 6), operation=operation)
    _linked_transfer(objects, stored[-1], "cobro-5", operation=operation)
    request = InvoiceListRequest(profile_id=_PROFILE, limit=3)
    _list(request, operation)
    with _statements(objects._engine) as few:
        first = _list(request, operation)

    later = _store(objects, range(6, 60), operation=operation)
    _linked_transfer(objects, later[-1], "cobro-59", operation=operation)
    with _statements(objects._engine) as many:
        second = _list(request, operation)

    assert len(first.items) == len(second.items) == 3
    assert many == few


def test_a_longer_page_executes_no_more_statements_than_a_short_one(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    """The movements linked to a page are found by one keyed read, not one for each invoice on it."""
    stored = _store(objects, range(1, 41), operation=operation)
    transfers = {
        invoice.invoice_id: _linked_transfer(objects, invoice, f"cobro-{n}", operation=operation)
        for n, invoice in enumerate(stored)
    }
    _list(InvoiceListRequest(profile_id=_PROFILE, limit=2), operation)
    with _statements(objects._engine) as short:
        two = _list(InvoiceListRequest(profile_id=_PROFILE, limit=2), operation)
    with _statements(objects._engine) as long:
        forty = _list(InvoiceListRequest(profile_id=_PROFILE, limit=40), operation)

    assert len(two.items) == 2
    assert len(long) == len(short)
    listed = {snapshot.invoice_id: snapshot.linked_payment for snapshot in forty.items}
    assert {
        invoice_id: [movement.transaction_id for movement in payment.movements] if payment is not None else None
        for invoice_id, payment in listed.items()
    } == {invoice_id: [transfer] for invoice_id, transfer in transfers.items()}


def test_a_request_naming_no_limit_reads_the_default_page_and_its_cursor_reaches_the_rest(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    stored = _store(objects, range(1, PAGE_LIMIT_DEFAULT + 8), operation=operation)

    first = _list(InvoiceListRequest(profile_id=_PROFILE), operation)

    assert len(first.items) == PAGE_LIMIT_DEFAULT
    assert first.next_cursor is not None
    rest = _list(InvoiceListRequest(profile_id=_PROFILE, cursor=first.next_cursor), operation)
    assert rest.next_cursor is None
    assert [snapshot.invoice_id for snapshot in (*first.items, *rest.items)] == [
        invoice.invoice_id for invoice in reversed(stored)
    ]


def test_every_invoice_is_served_once_while_others_are_stored_between_pages(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    stored = _store(objects, range(10, 16), operation=operation)
    arriving = [20, 1, 21]
    served: list[str] = []
    cursor: str | None = None
    while True:
        page = _list(InvoiceListRequest(profile_id=_PROFILE, limit=2, cursor=cursor), operation)
        served.extend(snapshot.invoice_id for snapshot in page.items)
        cursor = page.next_cursor
        if cursor is None:
            break
        if arriving:
            # Invoices newer and older than the rows served arrive while the listing is read.
            number = arriving.pop(0)
            _store(objects, range(number, number + 1), operation=operation)

    assert not arriving
    expected = [invoice.invoice_id for invoice in reversed(stored)]
    assert served[: len(expected)] == expected
    assert len(served) == len(set(served))


def test_a_cursor_of_another_profile_or_listing_or_an_altered_one_is_refused(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    _store(objects, range(1, 6), operation=operation)
    own = _list(InvoiceListRequest(profile_id=_PROFILE, limit=2), operation).next_cursor
    assert own is not None
    position = (_FIRST_DAY.isoformat(), "a" * 64)
    refused = (
        encode_page_cursor(position, operation="ledger.list", profile_id=_PROFILE),
        encode_page_cursor(position, operation=INVOICE_LIST_OPERATION_DEFINITION_ID, profile_id=uuid4()),
        encode_page_cursor((7,), operation=INVOICE_LIST_OPERATION_DEFINITION_ID, profile_id=_PROFILE),
        encode_page_cursor(
            ("not-a-date", "a" * 64), operation=INVOICE_LIST_OPERATION_DEFINITION_ID, profile_id=_PROFILE
        ),
        own[:-1] + ("0" if own[-1] != "0" else "1"),
    )
    for cursor in refused:
        with pytest.raises(PageCursorRefusedError):
            _list(InvoiceListRequest(profile_id=_PROFILE, limit=2, cursor=cursor), operation)


def test_a_limit_outside_the_page_bounds_is_refused() -> None:
    with pytest.raises(ValidationError):
        InvoiceListRequest(profile_id=_PROFILE, limit=0)
    with pytest.raises(ValidationError):
        InvoiceListRequest(profile_id=_PROFILE, limit=PAGE_LIMIT_MAX + 1)


def test_a_narrowing_to_named_invoices_serves_exactly_those_newest_first(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    invoices = _store(objects, range(1, 9), operation=operation)
    whole = {
        snapshot.invoice_id: snapshot for snapshot in _list(InvoiceListRequest(profile_id=_PROFILE), operation).items
    }
    named = (invoices[1].invoice_id, invoices[6].invoice_id, "f" * 64)

    page = _list(InvoiceListRequest(profile_id=_PROFILE, invoice_ids=named), operation)

    assert [snapshot.invoice_number for snapshot in page.items] == ["PAG-0007", "PAG-0002"]
    assert all(snapshot == whole[snapshot.invoice_id] for snapshot in page.items)
    assert page.next_cursor is None


def test_a_narrowing_to_movements_serves_the_invoices_that_cite_them(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    invoices = _store(objects, range(1, 7), received=frozenset({4}), operation=operation)
    first = _linked_transfer(objects, invoices[1], "cobro-2", operation=operation)
    second = _linked_transfer(objects, invoices[3], "pago-4", operation=operation)
    unlinked = "e" * 64

    both = _list(InvoiceListRequest(profile_id=_PROFILE, transaction_ids=(first, second, unlinked)), operation)
    issued = _list(
        InvoiceListRequest(profile_id=_PROFILE, transaction_ids=(first, second), kind=InvoiceKind.ISSUED), operation
    )
    none = _list(InvoiceListRequest(profile_id=_PROFILE, transaction_ids=(unlinked,)), operation)

    assert [snapshot.invoice_number for snapshot in both.items] == ["PAG-0004", "PAG-0002"]
    assert [snapshot.invoice_number for snapshot in issued.items] == ["PAG-0002"]
    assert none.items == () and none.next_cursor is None


def test_a_narrowing_to_invoice_numbers_serves_the_invoices_carrying_exactly_them(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    _store(objects, range(1, 9), received=frozenset({4}), operation=operation)
    InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects).adopt_stored_layout(operation=operation)
    numbers = ("PAG-0002", "PAG-0004", "PAG-000", "PAG-9999")

    both = _list(InvoiceListRequest(profile_id=_PROFILE, invoice_numbers=numbers), operation)
    received = _list(
        InvoiceListRequest(profile_id=_PROFILE, kind=InvoiceKind.RECEIVED, invoice_numbers=numbers), operation
    )
    with _statements(objects._engine) as few:
        _list(InvoiceListRequest(profile_id=_PROFILE, invoice_numbers=numbers), operation)
    _store(objects, range(9, 129), operation=operation)
    with _statements(objects._engine) as many:
        again = _list(InvoiceListRequest(profile_id=_PROFILE, invoice_numbers=numbers), operation)

    assert [snapshot.invoice_number for snapshot in both.items] == ["PAG-0004", "PAG-0002"]
    assert [snapshot.invoice_number for snapshot in received.items] == ["PAG-0004"]
    assert both.next_cursor is None
    assert again.items == both.items
    assert many == few


def test_invoices_stored_before_the_number_lookup_are_refused_until_adopted_once(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    _store(objects, range(1, 6), operation=operation)
    repository = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    # Invoices stored before the number lookup carry no lookup of it and no record that they do.
    with objects._engine.begin() as connection:
        connection.execute(delete(secure_object_route_table))

    with pytest.raises(ProfileStoreNeedsUpgradeError):
        repository.invoice_ids_with_numbers(("PAG-0003",))
    repository.adopt_stored_layout(operation=operation)
    with objects._engine.begin() as connection:
        adopted = len(connection.execute(secure_object_route_table.select()).all())
    repository.adopt_stored_layout(operation=operation)
    with objects._engine.begin() as connection:
        readopted = len(connection.execute(secure_object_route_table.select()).all())
    _store(objects, range(6, 8), operation=operation)
    page = _list(InvoiceListRequest(profile_id=_PROFILE, invoice_numbers=("PAG-0003", "PAG-0007")), operation)

    # One lookup per invoice, and the record that every invoice has its own.
    assert adopted == readopted == 5 + 1
    assert [snapshot.invoice_number for snapshot in page.items] == ["PAG-0007", "PAG-0003"]


def test_a_narrowing_reads_the_same_statements_whatever_else_is_stored(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    invoices = _store(objects, range(1, 4), operation=operation)
    named = (invoices[0].invoice_id, invoices[2].invoice_id)
    with _statements(objects._engine) as few:
        _list(InvoiceListRequest(profile_id=_PROFILE, invoice_ids=named), operation)

    _store(objects, range(4, 124), operation=operation)
    with _statements(objects._engine) as many:
        served = _list(InvoiceListRequest(profile_id=_PROFILE, invoice_ids=named), operation)

    assert len(served.items) == 2
    assert many == few


def test_issue_dates_bound_the_pages_on_both_days_included(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    _store(objects, range(1, 10), operation=operation)
    first, last = _FIRST_DAY + timedelta(days=3), _FIRST_DAY + timedelta(days=7)
    pages: list[tuple[CatalogueInvoiceSnapshot, ...]] = []
    cursor: str | None = None
    while True:
        page = _list(
            InvoiceListRequest(profile_id=_PROFILE, issued_from=first, issued_to=last, limit=2, cursor=cursor),
            operation,
        )
        pages.append(page.items)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor

    listed = [snapshot.invoice_number for page in pages for snapshot in page]
    assert listed == [f"PAG-{number:04d}" for number in (7, 6, 5, 4, 3)]
    assert all(len(page) <= 2 for page in pages)
    from_only = _list(InvoiceListRequest(profile_id=_PROFILE, issued_from=_FIRST_DAY + timedelta(days=8)), operation)
    assert [snapshot.invoice_number for snapshot in from_only.items] == ["PAG-0009", "PAG-0008"]


def test_a_narrowing_is_refused_with_a_cursor_a_second_narrowing_dates_or_a_repeated_key() -> None:
    one, other = "a" * 64, "b" * 64
    cursor = encode_page_cursor(
        (f"{_anchor_year() + 4}-01-01", one), operation=INVOICE_LIST_OPERATION_DEFINITION_ID, profile_id=_PROFILE
    )
    with pytest.raises(ValidationError):
        InvoiceListRequest(profile_id=_PROFILE, invoice_ids=(one,), cursor=cursor)
    with pytest.raises(ValidationError):
        InvoiceListRequest(profile_id=_PROFILE, invoice_ids=(one,), transaction_ids=(other,))
    with pytest.raises(ValidationError):
        InvoiceListRequest(profile_id=_PROFILE, invoice_numbers=("PAG-0001",), transaction_ids=(other,))
    with pytest.raises(ValidationError):
        InvoiceListRequest(profile_id=_PROFILE, invoice_numbers=("PAG-0001", "PAG-0001"))
    with pytest.raises(ValidationError):
        InvoiceListRequest(profile_id=_PROFILE, transaction_ids=(one,), issued_from=_FIRST_DAY)
    with pytest.raises(ValidationError):
        InvoiceListRequest(profile_id=_PROFILE, invoice_ids=(one, one))
    with pytest.raises(ValidationError):
        InvoiceListRequest(profile_id=_PROFILE, invoice_ids=tuple(f"{index:064x}" for index in range(65)))
    with pytest.raises(ValidationError):
        InvoiceListRequest(profile_id=_PROFILE, issued_from=_FIRST_DAY, issued_to=_FIRST_DAY - timedelta(days=1))
