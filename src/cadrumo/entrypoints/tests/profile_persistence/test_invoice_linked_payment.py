"""A link to a movement is shown as payment of the invoice, and offered, never written, as its payment status.

The invoice's payment status is the person's statement. Linking a movement that
pays the invoice leaves it as stored; the catalogue reads serve what the linked
movements cover and the status that coverage supports. The person applies it
through the invoice correction, which records its event. A status the person set
by hand is kept and offered nothing it already states; removing the link takes
the offer away. The movement collecting an issued invoice is offered the
business classification; the payment of a received invoice is told why it still
needs the person.

Real behaviour throughout: an isolated encrypted profile, the production link,
unlink and correction writers, and the production catalogue and ledger reads.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest

from ....adapters.persistence.operations.secure_references import operation_secure_reference_repository
from ....adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ....adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from ....adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from ....adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ....adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.exchange_rate_provider import exchange_rate_provider
from ....application.invoices.catalogue_creation import build_catalogue_invoice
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
from ....application.invoices.catalogue_read_projection import InvoiceLinkedPaymentSnapshot
from ....application.invoices.catalogue_update_operation import (
    INVOICE_UPDATE_OPERATION_DEFINITION_ID,
    InvoiceUpdateExecutor,
    InvoiceUpdatePatch,
    InvoiceUpdateRequest,
    InvoiceUpdateValues,
)
from ....application.ledger.actions_manual import link_manual_transaction_invoice
from ....application.ledger.invoice_unlink import unlink_manual_transaction_invoice
from ....application.ledger.list_operation import ledger_list_row
from ....application.ledger.models import ManualLedgerTransactionCommand
from ....application.ledger.tests.manual_transaction_support import create_manual_transaction
from ....application.operations.models import OperationIdentity, OperationRequest
from ....application.operations.owner import OperationExecutorContext
from ....application.operations.public_scalar import PublicDecimal
from ....application.tests.operation_host_fakes import (
    IrreversibleSectionGrant,
    RecordingEvents,
    RecordingOperands,
    executor_context,
)
from ....core.operations import OperationEffect, profile_operation_subject
from ....domain.buckets.event import BucketEventType
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import PaymentStatus
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ...adapter_composition_ports import build_invoice_lifecycle_ports
from ...invoice_inspection_composition import build_invoice_inspection_read_ports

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
    objects: SecureObjectRepository, kind: InvoiceKind, number: str, *, status: PaymentStatus = PaymentStatus.PENDING
) -> Invoice:
    """Store an invoice of base 1.000,00 and IVA 21 %: 1.210,00 in all."""
    built = build_catalogue_invoice(
        bucket_id=_BUCKET,
        kind=kind,
        counterparty_name="Cliente Sintetico SL",
        counterparty_tax_id="B00010157",
        counterparty_country="ES",
        invoice_number=number,
        issued_at=_ISSUED_ON,
        taxable_base=Decimal("1000.00"),
        iva_rate=Decimal("21"),
        currency="EUR",
        rate_provider=exchange_rate_provider(),
    )
    invoice = built.model_copy(update={"payment_status": status})
    repository = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    held = repository.load()
    repository.save(InvoiceCatalogue.model_validate({"invoices": {**held.invoices, invoice.invoice_id: invoice}}))
    return invoice


def _movement(objects: SecureObjectRepository, amount: str, direction: TransactionDirection, key: str) -> str:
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
        )
    return created.ref.transaction_id


def _link(objects: SecureObjectRepository, transaction_id: str, invoice_id: str) -> None:
    with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
        link_manual_transaction_invoice(
            bucket_id=_BUCKET, transaction_id=transaction_id, invoice_id=invoice_id, ports=ports
        )


def _unlink(objects: SecureObjectRepository, transaction_id: str, invoice_id: str) -> None:
    movement = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects).load().get(transaction_id)
    invoice = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects).load().get(invoice_id)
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
    (found,) = (invoice for invoice in listed.invoices if invoice.invoice_id == invoice_id)
    assert found.linked_payment is not None
    assert viewed.outcome.invoice.linked_payment == found.linked_payment
    return found.linked_payment


def _stored_status(objects: SecureObjectRepository, invoice_id: str) -> PaymentStatus:
    invoice = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects).load().get(invoice_id)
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
    def __init__(self, request: OperationRequest[InvoiceUpdateRequest]) -> None:
        self.identity = OperationIdentity(
            operation_id="c" * 64, definition_id=request.definition_id, subject_ref=request.subject_ref
        )
        self.events = _Events()
        self.cancellation = IrreversibleSectionGrant()
        self.operands = operation_secure_reference_repository()


def _apply_status(invoice_id: str, status: PaymentStatus) -> None:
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
    context = _Context(request)
    asyncio.run(
        InvoiceUpdateExecutor(build_invoice_lifecycle_ports).execute(request, cast(OperationExecutorContext, context))
    )
    assert context.events.effects[-1] is OperationEffect.UPDATED


def test_linking_the_paying_transfer_offers_paid_and_applying_it_records_the_change(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    invoice = _invoice(objects, InvoiceKind.ISSUED, "2026-014")
    transfer = _movement(objects, "1210.00", TransactionDirection.INCOMING, "cobro")

    before = _payment(invoice.invoice_id, operation)
    assert (before.coverage, before.covered, before.offer, before.movements) == (
        "none",
        PublicDecimal(decimal="0"),
        None,
        (),
    )

    _link(objects, transfer, invoice.invoice_id)

    linked = _payment(invoice.invoice_id, operation)
    assert _stored_status(objects, invoice.invoice_id) is PaymentStatus.PENDING
    assert linked.coverage == "whole"
    assert Decimal(linked.covered.decimal) == Decimal("1210.00")
    assert linked.offer is PaymentStatus.PAID
    (shown,) = linked.movements
    assert (shown.transaction_id, shown.date, shown.description, Decimal(shown.amount.decimal), shown.uncounted) == (
        transfer,
        _PAID_ON,
        "TRANSFERENCIA sintetica cobro",
        Decimal("1210.00"),
        None,
    )

    _apply_status(invoice.invoice_id, PaymentStatus.PAID)

    assert _stored_status(objects, invoice.invoice_id) is PaymentStatus.PAID
    events = BucketEventHistoryRepository(objects=objects).load().events.values()
    assert any(
        event.object_id == invoice.invoice_id and event.event_type is BucketEventType.COLLECTIBLE_INVOICE_UPDATED
        for event in events
    )
    after = _payment(invoice.invoice_id, operation)
    assert (after.coverage, after.offer) == ("whole", None)


def test_a_partial_payment_shows_what_it_covers_and_offers_partly_paid(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    invoice = _invoice(objects, InvoiceKind.ISSUED, "2026-015")
    _link(objects, _movement(objects, "500.00", TransactionDirection.INCOMING, "anticipo"), invoice.invoice_id)

    found = _payment(invoice.invoice_id, operation)

    assert found.coverage == "partial"
    assert Decimal(found.covered.decimal) == Decimal("500.00")
    assert found.offer is PaymentStatus.PARTIALLY_PAID
    assert _stored_status(objects, invoice.invoice_id) is PaymentStatus.PENDING


def test_a_status_set_by_hand_is_kept_and_offered_nothing_it_already_states(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    invoice = _invoice(objects, InvoiceKind.ISSUED, "2026-016", status=PaymentStatus.PAID)
    _link(objects, _movement(objects, "500.00", TransactionDirection.INCOMING, "parte"), invoice.invoice_id)
    cancelled = _invoice(objects, InvoiceKind.ISSUED, "2026-017", status=PaymentStatus.CANCELLED)
    _link(objects, _movement(objects, "1210.00", TransactionDirection.INCOMING, "anulada"), cancelled.invoice_id)

    partly = _payment(invoice.invoice_id, operation)
    voided = _payment(cancelled.invoice_id, operation)

    assert (partly.coverage, partly.offer) == ("partial", None)
    assert (voided.coverage, voided.offer) == ("whole", None)
    assert _stored_status(objects, invoice.invoice_id) is PaymentStatus.PAID
    assert _stored_status(objects, cancelled.invoice_id) is PaymentStatus.CANCELLED


def test_removing_the_link_takes_the_offer_away(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    invoice = _invoice(objects, InvoiceKind.ISSUED, "2026-018")
    transfer = _movement(objects, "1210.00", TransactionDirection.INCOMING, "deshecho")
    _link(objects, transfer, invoice.invoice_id)
    assert _payment(invoice.invoice_id, operation).offer is PaymentStatus.PAID

    _unlink(objects, transfer, invoice.invoice_id)

    found = _payment(invoice.invoice_id, operation)
    assert (found.coverage, found.offer, found.movements) == ("none", None, ())


def test_the_collection_of_an_issued_invoice_is_offered_the_business_classification(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    del operation
    issued = _invoice(objects, InvoiceKind.ISSUED, "2026-019")
    received = _invoice(objects, InvoiceKind.RECEIVED, "P-0042")
    collection = _movement(objects, "1210.00", TransactionDirection.INCOMING, "cliente")
    payment = _movement(objects, "1210.00", TransactionDirection.OUTGOING, "proveedor")
    unlinked = _movement(objects, "1210.00", TransactionDirection.INCOMING, "suelto")
    _link(objects, collection, issued.invoice_id)
    _link(objects, payment, received.invoice_id)
    rows = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects).load()
    invoices = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects).load()

    def reading(transaction_id: str) -> tuple[str, BusinessClassification | None] | None:
        stored = rows.get(transaction_id)
        assert stored is not None
        found = ledger_list_row(stored, invoices=invoices).linked_invoice_classification
        return None if found is None else (found.cause, found.offered)

    assert reading(collection) == ("issued_invoice_collected", BusinessClassification.BUSINESS)
    assert reading(payment) == ("received_invoice_share", None)
    assert reading(unlinked) is None
    stored_collection = rows.get(collection)
    assert stored_collection is not None
    assert stored_collection.business_classification is BusinessClassification.NOT_YET_PROCESSED
