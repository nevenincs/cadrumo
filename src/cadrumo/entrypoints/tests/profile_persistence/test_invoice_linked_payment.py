"""A link to a movement is shown as payment of the invoice and records the payment status it supports.

Linking a movement that pays the invoice records the status its coverage
supports: paid when the linked movements settle it, partly paid when they pay
part. The catalogue reads serve what the linked movements cover beside it. A
status the person set by hand that says as much or more is kept, a cancelled
invoice is never paid, and removing the link leaves the stored status for the
person to correct. The movement collecting an issued invoice is offered the
business classification; the payment of a received invoice is told why it still
needs the person.

Real behaviour throughout: an isolated encrypted profile, the production link,
unlink and correction writers, and the production catalogue and ledger reads.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import cast, override
from uuid import UUID

import pytest
from pydantic import BaseModel

from ....adapters.persistence.operations.secure_references import operation_secure_reference_repository
from ....adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ....adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from ....adapters.persistence.profile.tests.governed_rule_breaking_support import rule_breaking_serialiser
from ....adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from ....adapters.persistence.profile.tests.ledger_action_persistence_support import (
    persist_verified_revision_citing_transaction,
)
from ....adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ....adapters.persistence.storage.attachment import AttachmentStore
from ....adapters.persistence.storage.secure_object_namespaces import BUCKET_EVENT_HISTORY_NAMESPACE
from ....adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.exchange_rate_provider import exchange_rate_provider
from ....application.invoices.catalogue_creation import build_catalogue_invoice
from ....application.invoices.catalogue_creation_ports import CatalogueInvoicePersistenceError
from ....application.invoices.catalogue_read_operation import (
    INVOICE_LIST_OPERATION_DEFINITION_ID,
    INVOICE_VIEW_OPERATION_DEFINITION_ID,
    InvoiceCatalogueReadExecutor,
    InvoiceListRequest,
    InvoiceListResult,
    InvoiceViewRequest,
    InvoiceViewResult,
    InvoiceViewSuccess,
)
from ....application.invoices.catalogue_read_projection import CatalogueInvoiceSnapshot, InvoiceLinkedPaymentSnapshot
from ....application.invoices.catalogue_selection import InvoiceLookupRefusedError
from ....application.invoices.catalogue_update_operation import (
    INVOICE_UPDATE_OPERATION_DEFINITION_ID,
    InvoiceUpdateExecutor,
    InvoiceUpdatePatch,
    InvoiceUpdateRequest,
    InvoiceUpdateResult,
    InvoiceUpdateValues,
    build_invoice_update_definition,
    build_invoice_update_registration,
)
from ....application.ledger.actions_manual import link_manual_transaction_invoice
from ....application.ledger.invoice_unlink import unlink_manual_transaction_invoice
from ....application.ledger.list_operation import ledger_list_rows
from ....application.ledger.models import ManualLedgerTransactionCommand
from ....application.ledger.persistence_ports import LedgerWriteRefusedBeforeWriteError
from ....application.ledger.tests.manual_transaction_support import create_manual_transaction
from ....application.operations.frontend_requests import (
    OperationResultProjectionRequestV1,
    OperationResultProjectionSuccessV1,
)
from ....application.operations.models import OperationIdentity, OperationRequest
from ....application.operations.owner import OperationExecutorContext
from ....application.operations.public_scalar import PublicDecimal
from ....application.operations.registry import OperationRegistry
from ....application.tests.operation_host_fakes import (
    IrreversibleSectionGrant,
    RecordingEvents,
    RecordingOperands,
    executor_context,
)
from ....core.errors.error_codes import get_registered_error_code
from ....core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ....core.time.clock import now
from ....domain.attachments.enums import AttachmentKind, AttachmentSource
from ....domain.attachments.models import Attachment
from ....domain.attachments.service import AttachmentBytesContent, AttachmentIngestionRequest, add_attachment
from ....domain.buckets.event import BucketEventType
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import PaymentStatus
from ....domain.invoices.errors import InvoiceValidationError
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.ledger_walk import every_transaction
from ...adapter_composition_ports import build_invoice_lifecycle_ports
from ...invoice_inspection_composition import build_invoice_inspection_read_ports
from ..supervised_operation_rig import build_supervised_operation, run_to_terminal

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_PROFILE = UUID("17017017-0170-4170-8170-170170170170")
_BUCKET = str(_PROFILE)
_YEAR = filing_year_envelope().horizon
_ISSUED_ON = date(_YEAR, 10, 20)
_PAID_ON = date(_YEAR, 11, 3)


@pytest.fixture
def objects(tmp_path: Path) -> Generator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        yield profile.repository


def _invoice(
    objects: SecureObjectRepository,
    kind: InvoiceKind,
    number: str,
    *,
    status: PaymentStatus = PaymentStatus.PENDING,
    base: str = "1000.00",
    operation: PinnedAuthorityOperation,
) -> Invoice:
    """Store an invoice of base 1.000,00 and IVA 21 %: 1.210,00 in all."""
    with bundled_indexed_authority().operation() as operation:
        built = build_catalogue_invoice(
            bucket_id=_BUCKET,
            kind=kind,
            counterparty_name="Cliente Sintetico SL",
            counterparty_tax_id="B00010157",
            counterparty_country="ES",
            invoice_number=number,
            issued_at=_ISSUED_ON,
            taxable_base=Decimal(base),
            iva_rate=Decimal("21"),
            currency="EUR",
            rate_provider=exchange_rate_provider(),
            operation=operation,
        )
    invoice = built.model_copy(update={"payment_status": status})
    repository = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    held = repository.load(operation=operation)
    repository.save(
        InvoiceCatalogue.model_validate({"invoices": {**held.invoices, invoice.invoice_id: invoice}}),
        operation=operation,
    )
    return invoice


def _movement(
    objects: SecureObjectRepository,
    amount: str,
    direction: TransactionDirection,
    key: str,
    *,
    operation: PinnedAuthorityOperation,
) -> str:
    with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
        created = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=_BUCKET,
                booked_date=_PAID_ON,
                amount=Decimal(amount),
                direction=direction,
                description=f"TRANSFERENCIA sintetica {key}",
                business_classification=BusinessClassification.NOT_YET_PROCESSED,
                idempotency_key=key,
            ),
            ports=ports,
            operation=operation,
        )
    return created.ref.transaction_id


def _link(
    objects: SecureObjectRepository, transaction_id: str, invoice_id: str, *, operation: PinnedAuthorityOperation
) -> None:
    with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
        link_manual_transaction_invoice(
            bucket_id=_BUCKET, transaction_id=transaction_id, invoice_id=invoice_id, ports=ports, operation=operation
        )


def _unlink(
    objects: SecureObjectRepository, transaction_id: str, invoice_id: str, *, operation: PinnedAuthorityOperation
) -> None:
    movement = every_transaction(
        TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects), operation=operation
    ).get(transaction_id)
    invoice = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects).load(operation=operation).get(invoice_id)
    assert movement is not None
    assert invoice is not None
    with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
        unlink_manual_transaction_invoice(
            bucket_id=_BUCKET,
            transaction_id=transaction_id,
            invoice_id=invoice_id,
            expected_modified_at=movement.modified_at,
            expected_invoice_linked_transaction_ids=invoice.linked_transaction_ids,
            actor="synthetic-person",
            source_command="desktop ledger",
            ports=ports,
            operation=operation,
        )


def _read(
    payload: InvoiceListRequest | InvoiceViewRequest, operation: PinnedAuthorityOperation
) -> InvoiceListResult | InvoiceViewResult:
    definition_id = (
        INVOICE_LIST_OPERATION_DEFINITION_ID
        if isinstance(payload, InvoiceListRequest)
        else INVOICE_VIEW_OPERATION_DEFINITION_ID
    )
    operands = RecordingOperands("0" * 64)
    request = OperationRequest[InvoiceListRequest | InvoiceViewRequest](
        definition_id=definition_id, subject_ref=profile_operation_subject(_BUCKET), payload=payload
    )
    context = executor_context(
        definition_id,
        profile_id=_BUCKET,
        operation=operation,
        cancellation=IrreversibleSectionGrant(),
        events=RecordingEvents(),
        operands=operands,
    )
    asyncio.run(
        InvoiceCatalogueReadExecutor(build_invoice_inspection_read_ports, definition_id).execute(request, context)
    )
    (stored,) = operands.stored
    assert isinstance(stored, InvoiceListResult | InvoiceViewResult)
    return stored


def _payment(invoice_id: str, operation: PinnedAuthorityOperation) -> InvoiceLinkedPaymentSnapshot:
    """What the list serves for the invoice, held to what the view serves for it."""
    listed = _read(InvoiceListRequest(profile_id=_PROFILE), operation)
    viewed = _read(InvoiceViewRequest(profile_id=_PROFILE, invoice_id=invoice_id), operation)
    assert isinstance(listed, InvoiceListResult)
    assert isinstance(viewed, InvoiceViewResult)
    assert isinstance(viewed.outcome, InvoiceViewSuccess)
    (found,) = (invoice for invoice in listed.items if invoice.invoice_id == invoice_id)
    assert found.linked_payment is not None
    assert viewed.outcome.invoice.linked_payment == found.linked_payment
    return found.linked_payment


def _stored_status(
    objects: SecureObjectRepository, invoice_id: str, *, operation: PinnedAuthorityOperation
) -> PaymentStatus:
    invoice = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects).load(operation=operation).get(invoice_id)
    assert invoice is not None
    return invoice.payment_status


class _Events:
    def __init__(self) -> None:
        self.effects: list[OperationEffect] = []

    async def phase(self, phase_code: str) -> None:
        del phase_code

    async def effect(self, effect: OperationEffect) -> None:
        self.effects.append(effect)


class _Context:
    def __init__(
        self, request: OperationRequest[InvoiceUpdateRequest], authority_operation: PinnedAuthorityOperation
    ) -> None:
        self.authority_operation = authority_operation
        self.identity = OperationIdentity(
            operation_id="c" * 64, definition_id=request.definition_id, subject_ref=request.subject_ref
        )
        self.events = _Events()
        self.cancellation = IrreversibleSectionGrant()
        self.operands = operation_secure_reference_repository()


def _apply_status(invoice_id: str, status: PaymentStatus, operation: PinnedAuthorityOperation) -> None:
    """Apply the offered status as the window does: the invoice correction, with only the status selected."""
    request = OperationRequest[InvoiceUpdateRequest](
        definition_id=INVOICE_UPDATE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET),
        payload=InvoiceUpdateRequest(
            profile_id=_PROFILE,
            invoice_id=invoice_id,
            patch=InvoiceUpdatePatch(
                values=InvoiceUpdateValues(payment_status=status), fields=frozenset({"payment_status"})
            ),
        ),
    )
    context = _Context(request, operation)
    asyncio.run(
        InvoiceUpdateExecutor(build_invoice_lifecycle_ports).execute(request, cast(OperationExecutorContext, context))
    )
    assert context.events.effects[-1] is OperationEffect.UPDATED


def test_linking_the_paying_transfer_records_the_invoice_paid(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    invoice = _invoice(objects, InvoiceKind.ISSUED, "2026-014", operation=operation)
    transfer = _movement(objects, "1210.00", TransactionDirection.INCOMING, "cobro", operation=operation)

    before = _payment(invoice.invoice_id, operation)
    assert (before.coverage, before.covered, before.offer, before.movements) == (
        "none",
        PublicDecimal(decimal="0"),
        None,
        (),
    )

    _link(objects, transfer, invoice.invoice_id, operation=operation)

    linked = _payment(invoice.invoice_id, operation)
    assert _stored_status(objects, invoice.invoice_id, operation=operation) is PaymentStatus.PAID
    assert linked.coverage == "whole"
    assert Decimal(linked.covered.decimal) == Decimal("1210.00")
    assert linked.offer is None
    (shown,) = linked.movements
    assert (shown.transaction_id, shown.date, shown.description, Decimal(shown.amount.decimal), shown.uncounted) == (
        transfer,
        _PAID_ON,
        "TRANSFERENCIA sintetica cobro",
        Decimal("1210.00"),
        None,
    )


def test_a_partial_payment_shows_what_it_covers_and_records_partly_paid(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    invoice = _invoice(objects, InvoiceKind.ISSUED, "2026-015", operation=operation)
    _link(
        objects,
        _movement(objects, "500.00", TransactionDirection.INCOMING, "anticipo", operation=operation),
        invoice.invoice_id,
        operation=operation,
    )

    found = _payment(invoice.invoice_id, operation)

    assert found.coverage == "partial"
    assert Decimal(found.covered.decimal) == Decimal("500.00")
    assert found.offer is None
    assert _stored_status(objects, invoice.invoice_id, operation=operation) is PaymentStatus.PARTIALLY_PAID


def _forget_recorded_status(
    objects: SecureObjectRepository, invoice_id: str, *, operation: PinnedAuthorityOperation
) -> None:
    """Store the invoice unpaid beside its links, as a link made before links recorded a status left it."""
    repository = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    held = repository.load(operation=operation)
    unpaid = held.invoices[invoice_id].model_copy(update={"payment_status": PaymentStatus.PENDING})
    repository.save(
        InvoiceCatalogue.model_validate({"invoices": {**held.invoices, invoice_id: unpaid}}), operation=operation
    )


@pytest.mark.parametrize(
    ("paid", "expected"), [("1210.00", PaymentStatus.PAID), ("500.00", PaymentStatus.PARTIALLY_PAID)]
)
def test_an_invoice_stored_unpaid_beside_its_links_is_served_as_its_links_pay_it(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation, paid: str, expected: PaymentStatus
) -> None:
    invoice = _invoice(objects, InvoiceKind.ISSUED, "2026-020", operation=operation)
    transfer = _movement(objects, paid, TransactionDirection.INCOMING, "antiguo", operation=operation)
    _link(objects, transfer, invoice.invoice_id, operation=operation)
    _forget_recorded_status(objects, invoice.invoice_id, operation=operation)

    listed = _read(InvoiceListRequest(profile_id=_PROFILE), operation)
    viewed = _read(InvoiceViewRequest(profile_id=_PROFILE, invoice_id=invoice.invoice_id), operation)

    assert isinstance(listed, InvoiceListResult)
    assert isinstance(viewed, InvoiceViewResult)
    assert isinstance(viewed.outcome, InvoiceViewSuccess)
    assert [row.payment_status for row in listed.items] == [expected]
    assert viewed.outcome.invoice.payment_status is expected
    assert _payment(invoice.invoice_id, operation).offer is None
    # A read writes nothing: a declaration calculated from the stored record still matches it.
    assert _stored_status(objects, invoice.invoice_id, operation=operation) is PaymentStatus.PENDING


def test_an_invoice_served_as_paid_is_corrected_from_the_record_shown(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    """The record shown states PAID and the stored one PENDING; that is no change since it was opened."""
    invoice = _invoice(objects, InvoiceKind.ISSUED, "2026-021", operation=operation)
    transfer = _movement(objects, "1210.00", TransactionDirection.INCOMING, "corregida", operation=operation)
    _link(objects, transfer, invoice.invoice_id, operation=operation)
    _forget_recorded_status(objects, invoice.invoice_id, operation=operation)
    displayed = _read(InvoiceViewRequest(profile_id=_PROFILE, invoice_id=invoice.invoice_id), operation)
    assert isinstance(displayed, InvoiceViewResult)
    assert isinstance(displayed.outcome, InvoiceViewSuccess)
    assert displayed.outcome.invoice.payment_status is PaymentStatus.PAID
    events, operands = RecordingEvents(), RecordingOperands("served-paid")

    _figure_update(
        invoice.invoice_id,
        operation=operation,
        events=events,
        operands=operands,
        baseline=displayed.outcome.invoice,
    )

    (result,) = operands.stored
    assert isinstance(result, InvoiceUpdateResult)


def test_a_status_set_by_hand_is_kept_and_offered_nothing_it_already_states(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    invoice = _invoice(objects, InvoiceKind.ISSUED, "2026-016", status=PaymentStatus.PAID, operation=operation)
    _link(
        objects,
        _movement(objects, "500.00", TransactionDirection.INCOMING, "parte", operation=operation),
        invoice.invoice_id,
        operation=operation,
    )
    cancelled = _invoice(objects, InvoiceKind.ISSUED, "2026-017", status=PaymentStatus.CANCELLED, operation=operation)
    _link(
        objects,
        _movement(objects, "1210.00", TransactionDirection.INCOMING, "anulada", operation=operation),
        cancelled.invoice_id,
        operation=operation,
    )

    partly = _payment(invoice.invoice_id, operation)
    voided = _payment(cancelled.invoice_id, operation)

    assert (partly.coverage, partly.offer) == ("partial", None)
    assert (voided.coverage, voided.offer) == ("whole", None)
    assert _stored_status(objects, invoice.invoice_id, operation=operation) is PaymentStatus.PAID
    assert _stored_status(objects, cancelled.invoice_id, operation=operation) is PaymentStatus.CANCELLED


def test_removing_the_link_leaves_the_recorded_status_beside_no_coverage(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    invoice = _invoice(objects, InvoiceKind.ISSUED, "2026-018", operation=operation)
    transfer = _movement(objects, "1210.00", TransactionDirection.INCOMING, "deshecho", operation=operation)
    _link(objects, transfer, invoice.invoice_id, operation=operation)
    assert _stored_status(objects, invoice.invoice_id, operation=operation) is PaymentStatus.PAID

    _unlink(objects, transfer, invoice.invoice_id, operation=operation)

    found = _payment(invoice.invoice_id, operation)
    assert (found.coverage, found.offer, found.movements) == ("none", None, ())
    assert _stored_status(objects, invoice.invoice_id, operation=operation) is PaymentStatus.PAID

    _apply_status(invoice.invoice_id, PaymentStatus.PENDING, operation)

    assert _stored_status(objects, invoice.invoice_id, operation=operation) is PaymentStatus.PENDING
    events = BucketEventHistoryRepository(objects=objects).load().events.values()
    assert any(
        event.object_id == invoice.invoice_id and event.event_type is BucketEventType.COLLECTIBLE_INVOICE_UPDATED
        for event in events
    )


def test_the_collection_of_an_issued_invoice_is_offered_the_business_classification(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    issued = _invoice(objects, InvoiceKind.ISSUED, "2026-019", operation=operation)
    received = _invoice(objects, InvoiceKind.RECEIVED, "P-0042", operation=operation)
    collection = _movement(objects, "1210.00", TransactionDirection.INCOMING, "cliente", operation=operation)
    payment = _movement(objects, "1210.00", TransactionDirection.OUTGOING, "proveedor", operation=operation)
    unlinked = _movement(objects, "1210.00", TransactionDirection.INCOMING, "suelto", operation=operation)
    _link(objects, collection, issued.invoice_id, operation=operation)
    _link(objects, payment, received.invoice_id, operation=operation)
    rows = every_transaction(TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects), operation=operation)
    invoices = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects).load(operation=operation)

    def reading(transaction_id: str) -> tuple[str, BusinessClassification | None] | None:
        stored = rows.get(transaction_id)
        assert stored is not None
        found = ledger_list_rows((stored,), invoices=invoices, operation=operation)[0].linked_invoice_classification
        return None if found is None else (found.cause, found.offered)

    assert reading(collection) == ("issued_invoice_collected", BusinessClassification.BUSINESS)
    assert reading(payment) == ("received_invoice_share", None)
    assert reading(unlinked) is None
    stored_collection = rows.get(collection)
    assert stored_collection is not None
    assert stored_collection.business_classification is BusinessClassification.NOT_YET_PROCESSED


def _figure_request(
    invoice_id: str, *, baseline: CatalogueInvoiceSnapshot | None = None, idempotency_key: str | None = None
) -> OperationRequest[InvoiceUpdateRequest]:
    return OperationRequest[InvoiceUpdateRequest](
        definition_id=INVOICE_UPDATE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET),
        idempotency_key=idempotency_key,
        payload=InvoiceUpdateRequest(
            profile_id=_PROFILE,
            invoice_id=invoice_id,
            patch=InvoiceUpdatePatch(
                values=InvoiceUpdateValues(taxable_base=PublicDecimal(decimal="1200.00")),
                fields=frozenset({"taxable_base"}),
            ),
            expected_invoice=baseline,
        ),
    )


def _figure_update(
    invoice_id: str,
    *,
    operation: PinnedAuthorityOperation,
    events: RecordingEvents,
    operands: RecordingOperands,
    baseline: CatalogueInvoiceSnapshot | None = None,
) -> None:
    request = _figure_request(invoice_id, baseline=baseline)
    context = executor_context(
        request.definition_id,
        profile_id=_BUCKET,
        operation=operation,
        cancellation=IrreversibleSectionGrant(),
        events=events,
        operands=operands,
    )
    asyncio.run(InvoiceUpdateExecutor(build_invoice_lifecycle_ports).execute(request, context))


def _linked_payments(objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation) -> tuple[str, str, str]:
    invoice = _invoice(objects, InvoiceKind.RECEIVED, "SYNTHETIC-CORRECTION", operation=operation)
    first = _movement(objects, "600.00", TransactionDirection.OUTGOING, "synthetic-first", operation=operation)
    second = _movement(objects, "610.00", TransactionDirection.OUTGOING, "synthetic-second", operation=operation)
    _link(objects, first, invoice.invoice_id, operation=operation)
    _link(objects, second, invoice.invoice_id, operation=operation)
    return invoice.invoice_id, first, second


_DOCUMENT = b"%PDF-1.4 synthetic linked invoice"


def _store_correction_document(store: AttachmentStore, invoice_id: str, *, data: bytes = _DOCUMENT) -> Attachment:
    return add_attachment(
        store,
        content=AttachmentBytesContent(data=data),
        request=AttachmentIngestionRequest(
            kind=AttachmentKind.INVOICE_PDF,
            source=AttachmentSource.LOCAL_FILE,
            source_reference="synthetic-linked-invoice.pdf",
            mime_type="application/pdf",
            captured_at=now(),
            bucket_id=_BUCKET,
            link_invoice_ids=(invoice_id,),
        ),
    )


def test_figure_update_replaces_every_exact_pointer_and_appends_correlated_history(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    old_id, first, second = _linked_payments(objects, operation=operation)
    store = AttachmentStore(objects=objects, bucket_id=_BUCKET)
    original_document = _store_correction_document(store, old_id)
    transactions = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    history = BucketEventHistoryRepository(objects=objects)
    before_rows = every_transaction(transactions, operation=operation)
    before_events = history.load().events
    displayed = _read(InvoiceViewRequest(profile_id=_PROFILE, invoice_id=old_id), operation)
    assert isinstance(displayed, InvoiceViewResult)
    assert isinstance(displayed.outcome, InvoiceViewSuccess)
    events, operands = RecordingEvents(), RecordingOperands("correction")

    _figure_update(old_id, operation=operation, events=events, operands=operands, baseline=displayed.outcome.invoice)

    (result,) = operands.stored
    assert isinstance(result, InvoiceUpdateResult)
    corrected = result.invoice
    assert result.corrected_from_invoice_id == old_id
    assert corrected.invoice_id != old_id
    assert corrected.linked_transaction_ids == (first, second)
    assert tuple(document.attachment_id for document in corrected.documents) == (original_document.attachment_id,)
    assert store.load_manifest(original_document.attachment_id) == original_document.model_copy(
        update={"linked_invoice_ids": (old_id, corrected.invoice_id)}
    )
    assert store.read_bytes(original_document.attachment_id) == _DOCUMENT
    assert Decimal(corrected.grand_total.decimal) == Decimal("1452.00")
    assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    readback = _read(InvoiceViewRequest(profile_id=_PROFILE, invoice_id=corrected.invoice_id), operation)
    assert isinstance(readback, InvoiceViewResult)
    assert isinstance(readback.outcome, InvoiceViewSuccess)
    assert readback.outcome.invoice == corrected
    invoices = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects).load(operation=operation)
    assert set(invoices.invoices) == {corrected.invoice_id}
    after_events = history.load().events
    assert {event_id: after_events[event_id] for event_id in before_events} == before_events
    correction, *link_changes = (after_events[event_id] for event_id in result.bucket_event_ids)
    assert (correction.object_id, correction.payload["corrected_invoice_id"]) == (old_id, corrected.invoice_id)
    assert [(event.object_id, event.event_type, event.payload["invoice_id"]) for event in link_changes] == [
        (movement_id, kind, invoice_id)
        for movement_id in (first, second)
        for kind, invoice_id in (
            (BucketEventType.LEDGER_TRANSACTION_INVOICE_UNLINKED, old_id),
            (BucketEventType.LEDGER_TRANSACTION_INVOICE_LINKED, corrected.invoice_id),
        )
    ]
    assert all(event.payload["invoice_correction_event_id"] == correction.event_id for event in link_changes)
    after_rows = every_transaction(transactions, operation=operation)
    for movement_id in (first, second):
        assert after_rows.transactions[movement_id] == before_rows.transactions[movement_id].model_copy(
            update={"invoice_id": corrected.invoice_id, "modified_at": correction.occurred_at}
        )

    after_epoch = objects.content_epoch()
    with pytest.raises(InvoiceLookupRefusedError):
        _figure_update(old_id, operation=operation, events=RecordingEvents(), operands=RecordingOperands("repeat"))
    assert objects.content_epoch() == after_epoch


def test_figure_update_corrects_an_invoice_whose_movement_a_finalized_calculation_cites(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    old_id, first, second = _linked_payments(objects, operation=operation)
    persist_verified_revision_citing_transaction(objects, transaction_id=first, bucket_id=_BUCKET, operation=operation)
    events, operands = RecordingEvents(), RecordingOperands("correction")

    _figure_update(old_id, operation=operation, events=events, operands=operands)

    (result,) = operands.stored
    assert isinstance(result, InvoiceUpdateResult)
    assert result.corrected_from_invoice_id == old_id
    assert result.invoice.invoice_id != old_id
    assert result.invoice.linked_transaction_ids == (first, second)


def test_figure_update_refuses_when_the_displayed_invoice_has_new_links(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    invoice = _invoice(objects, InvoiceKind.RECEIVED, "SYNTHETIC-STALE-BASELINE", operation=operation)
    shown = _read(InvoiceViewRequest(profile_id=_PROFILE, invoice_id=invoice.invoice_id), operation)
    assert isinstance(shown, InvoiceViewResult)
    assert isinstance(shown.outcome, InvoiceViewSuccess)
    payment = _movement(objects, "100.00", TransactionDirection.OUTGOING, "synthetic-new-payment", operation=operation)
    _link(objects, payment, invoice.invoice_id, operation=operation)
    before = objects.content_epoch()
    events, operands = RecordingEvents(), RecordingOperands("correction")

    with pytest.raises(InvoiceValidationError, match="changed since it was opened"):
        _figure_update(
            invoice.invoice_id, operation=operation, events=events, operands=operands, baseline=shown.outcome.invoice
        )

    assert objects.content_epoch() == before
    assert events.effects == []
    assert operands.stored == []


@pytest.mark.parametrize("figure_patch", [False, True], ids=["notes", "figures"])
def test_update_compares_payment_facts_even_when_invoice_and_link_ids_did_not_change(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation, figure_patch: bool
) -> None:
    old_id, first, _ = _linked_payments(objects, operation=operation)
    invoices = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    invoice = invoices.load(operation=operation).invoices[old_id].model_copy(update={"payment_id": first})
    invoices.save(InvoiceCatalogue(invoices={old_id: invoice}), operation=operation)
    movements = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    complete = every_transaction(movements, operation=operation)
    movements.save(
        complete.model_copy(
            update={"transactions": {key: value for key, value in complete.transactions.items() if key != first}}
        ),
        operation=operation,
    )
    shown = _read(InvoiceViewRequest(profile_id=_PROFILE, invoice_id=old_id), operation)
    assert isinstance(shown, InvoiceViewResult)
    assert isinstance(shown.outcome, InvoiceViewSuccess)
    assert shown.outcome.invoice.linked_payment is not None
    assert shown.outcome.invoice.linked_payment.missing == (first,)
    assert shown.outcome.invoice.payment_reference is not None
    assert shown.outcome.invoice.payment_reference.state == "missing"
    movements.save(complete, operation=operation)
    before = objects.content_epoch()
    request = _figure_request(old_id, baseline=shown.outcome.invoice)
    if not figure_patch:
        request = request.model_copy(
            update={
                "payload": request.payload.model_copy(
                    update={
                        "patch": InvoiceUpdatePatch(
                            values=InvoiceUpdateValues(notes="synthetic change"), fields=frozenset({"notes"})
                        )
                    }
                )
            }
        )
    events, operands = RecordingEvents(), RecordingOperands("correction")
    context = executor_context(
        request.definition_id,
        profile_id=_BUCKET,
        operation=operation,
        cancellation=IrreversibleSectionGrant(),
        events=events,
        operands=operands,
    )

    with pytest.raises(InvoiceValidationError, match="changed since it was opened"):
        asyncio.run(InvoiceUpdateExecutor(build_invoice_lifecycle_ports).execute(request, context))

    assert objects.content_epoch() == before
    assert events.effects == []
    assert operands.stored == []


@pytest.mark.parametrize("duplicate", (False, True), ids=["reverse-only", "duplicate-identity"])
def test_figure_update_refuses_reverse_only_links_and_duplicate_identities(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation, duplicate: bool
) -> None:
    old_id, _, _ = _linked_payments(objects, operation=operation)
    invoices = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    existing = invoices.load(operation=operation).invoices[old_id]
    if duplicate:
        _invoice(objects, existing.kind, existing.invoice_number, base="1200.00", operation=operation)
    else:
        invoices.save(
            InvoiceCatalogue(invoices={old_id: existing.model_copy(update={"linked_transaction_ids": ()})}),
            operation=operation,
        )
    before = objects.content_epoch()
    events, operands = RecordingEvents(), RecordingOperands("correction")

    with pytest.raises(InvoiceValidationError) as refusal:
        _figure_update(old_id, operation=operation, events=events, operands=operands)

    if duplicate:
        assert refusal.value.translated_message == "application.invoices.creation.errors.duplicate_invoice"
    else:
        assert refusal.value.context is not None
        assert refusal.value.context["cause"] == "ambiguous_reciprocal_links"
    assert objects.content_epoch() == before
    assert events.effects == []
    assert operands.stored == []


def test_a_rejected_figure_batch_rolls_back_every_row_and_reports_no_effect(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    old_id, _, _ = _linked_payments(objects, operation=operation)
    store = AttachmentStore(objects=objects, bucket_id=_BUCKET)
    _store_correction_document(store, old_id)
    before = objects.content_epoch()
    events, operands = RecordingEvents(), RecordingOperands("correction")
    # Skip only the last write of the batch, the recorded event, after the invoice, movements,
    # and manifest have been updated inside the still-uncommitted transaction.
    with objects.engine.begin() as connection:
        connection.exec_driver_sql(
            f"""
            CREATE TRIGGER reject_invoice_correction_event BEFORE INSERT ON secure_objects
            WHEN NEW.namespace = '{BUCKET_EVENT_HISTORY_NAMESPACE.namespace}'
            BEGIN SELECT RAISE(IGNORE); END
            """
        )

    with pytest.raises(CatalogueInvoicePersistenceError, match="commit_conflict"):
        _figure_update(old_id, operation=operation, events=events, operands=operands)

    assert objects.content_epoch() == before
    assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.NONE]
    assert operands.stored == []


def test_registered_figure_update_replays_its_exact_encrypted_commit_projection(
    objects: SecureObjectRepository,
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_id, _, _ = _linked_payments(objects, operation=operation)
    store = AttachmentStore(objects=objects, bucket_id=_BUCKET)
    original = _store_correction_document(store, old_id)
    definition = build_invoice_update_definition(build_invoice_lifecycle_ports)
    registry = OperationRegistry(
        definitions=(definition,), public_registrations=(build_invoice_update_registration(definition),)
    )
    rig = build_supervised_operation(
        tmp_path=tmp_path,
        objects=objects,
        authority=operation,
        registry=registry,
        now=now(),
    )
    request = _figure_request(old_id, idempotency_key="synthetic-linked-invoice-correction")
    apply = SecureObjectRepository.apply_batch
    read_manifests = AttachmentStore.iter_manifests
    late_document: Attachment | None = None

    def add_document_after_commit(self, writes, deletions=(), **guards):
        nonlocal late_document
        apply(self, writes, deletions, **guards)
        if guards.get("expected_content_epoch") is not None:
            (corrected_id,) = (
                InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects).load(operation=operation).invoices
            )
            late_document = _store_correction_document(
                store, corrected_id, data=b"%PDF-1.4 synthetic later invoice attachment"
            )

    def reject_read_after_commit(self):
        if late_document is not None:
            raise OSError("synthetic post-commit manifest read failed")
        return read_manifests(self)

    monkeypatch.setattr(SecureObjectRepository, "apply_batch", add_document_after_commit)
    monkeypatch.setattr(AttachmentStore, "iter_manifests", reject_read_after_commit)

    async def submit_twice() -> None:
        operation_id = await rig.supervisor.submit(request)
        terminal = await run_to_terminal(rig.supervisor, operation_id)
        assert terminal.terminal_condition is OperationTerminalCondition.SUCCEEDED
        assert terminal.effect is OperationEffect.UPDATED
        after = objects.content_epoch()
        contract = registry.lookup_public_contract(request.definition_id)
        assert contract.result_schema is not None
        readback = OperationResultProjectionRequestV1(
            operation_id=operation_id,
            terminal_revision=terminal.revision,
            definition_contract_digest=contract.definition_contract_digest,
            result_schema=contract.result_schema,
        )
        result = await rig.result_service.resolve(readback, InvoiceUpdateResult)
        assert isinstance(result, OperationResultProjectionSuccessV1)
        assert result.projection.corrected_from_invoice_id == old_id
        assert tuple(item.attachment_id for item in result.projection.invoice.documents) == (original.attachment_id,)
        assert late_document is not None
        assert store.load_manifest(late_document.attachment_id).linked_invoice_ids == (
            result.projection.invoice.invoice_id,
        )

        assert await rig.supervisor.submit(request) == operation_id
        assert await rig.journal.load(operation_id) == terminal
        assert await rig.result_service.resolve(readback, InvoiceUpdateResult) == result
        assert objects.content_epoch() == after

    asyncio.run(submit_twice())


def test_a_linked_movement_the_write_boundary_refuses_settles_the_shared_refusal_and_corrects_nothing(
    objects: SecureObjectRepository,
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_id, first, _ = _linked_payments(objects, operation=operation)
    definition = build_invoice_update_definition(build_invoice_lifecycle_ports)
    registry = OperationRegistry(
        definitions=(definition,), public_registrations=(build_invoice_update_registration(definition),)
    )
    rig = build_supervised_operation(
        tmp_path=tmp_path, objects=objects, authority=operation, registry=registry, now=now()
    )
    transactions = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    invoices = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    rows_before, invoices_before = (
        every_transaction(transactions, operation=operation),
        invoices.load(operation=operation),
    )
    monkeypatch.setattr(
        TransactionCatalogueRepository,
        "_serialise_transaction",
        rule_breaking_serialiser(TransactionCatalogueRepository._serialise_transaction, {first}),
    )

    async def settle() -> None:
        operation_id = await rig.supervisor.submit(_figure_request(old_id))
        terminal = await run_to_terminal(rig.supervisor, operation_id)
        receipt = terminal.terminal_receipt
        assert receipt is not None
        assert receipt.condition is OperationTerminalCondition.REFUSED
        assert receipt.effect is OperationEffect.NONE
        assert receipt.refusal_ref == get_registered_error_code(LedgerWriteRefusedBeforeWriteError).code

    asyncio.run(settle())

    monkeypatch.undo()
    assert every_transaction(transactions, operation=operation) == rows_before
    assert invoices.load(operation=operation) == invoices_before


@pytest.mark.parametrize("cancel", [True, False], ids=["cancel-after-commit", "operand-write-failure"])
def test_committed_effect_survives_cancellation_or_a_failed_receipt_write(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation, cancel: bool
) -> None:
    old_id, _, _ = _linked_payments(objects, operation=operation)
    request = _figure_request(old_id)
    events = RecordingEvents()

    class PausedReceipt(RecordingOperands):
        def __init__(self) -> None:
            super().__init__("correction")
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        @override
        async def put(self, operand: BaseModel, *, written_at: datetime) -> str:
            self.started.set()
            await self.release.wait()
            if not cancel:
                raise OSError("synthetic encrypted receipt failure")
            return await super().put(operand, written_at=written_at)

    async def exercise() -> None:
        operands = PausedReceipt()
        context = executor_context(
            request.definition_id,
            profile_id=_BUCKET,
            operation=operation,
            cancellation=IrreversibleSectionGrant(),
            events=events,
            operands=operands,
        )
        task = asyncio.create_task(InvoiceUpdateExecutor(build_invoice_lifecycle_ports).execute(request, context))
        await asyncio.wait_for(operands.started.wait(), timeout=5)
        assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
        if cancel:
            task.cancel()
        operands.release.set()
        with pytest.raises(asyncio.CancelledError if cancel else OSError):
            await task
        assert len(operands.stored) == int(cancel)

    asyncio.run(exercise())
    assert old_id not in InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects).load(operation=operation)
    assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]


def test_one_transfer_paying_two_invoices_settles_each_and_keeps_both_links(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    """605,00 and 363,00 paid by one transfer of 968,00: neither invoice shows it exceeded."""
    first = _invoice(objects, InvoiceKind.ISSUED, "2026-031", base="500.00", operation=operation)
    second = _invoice(objects, InvoiceKind.ISSUED, "2026-032", base="300.00", operation=operation)
    transfer = _movement(objects, "968.00", TransactionDirection.INCOMING, "cobro-doble", operation=operation)

    _link(objects, transfer, first.invoice_id, operation=operation)
    _link(objects, transfer, second.invoice_id, operation=operation)

    stored = every_transaction(
        TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects), operation=operation
    ).get(transfer)
    assert stored is not None
    assert stored.invoice_id == first.invoice_id
    for invoice, other, owed in ((first, second, "605.00"), (second, first, "363.00")):
        payment = _payment(invoice.invoice_id, operation)
        assert (payment.coverage, Decimal(payment.covered.decimal), payment.offer) == ("whole", Decimal(owed), None)
        assert _stored_status(objects, invoice.invoice_id, operation=operation) is PaymentStatus.PAID
        assert payment.shared_with == (other.invoice_id,)

    _unlink(objects, transfer, first.invoice_id, operation=operation)

    handed_on = every_transaction(
        TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects), operation=operation
    ).get(transfer)
    assert handed_on is not None
    assert handed_on.invoice_id == second.invoice_id
    assert _payment(second.invoice_id, operation).coverage == "exceeds"
