"""A movement that pays several invoices keeps each link: a later link never overwrites an earlier one."""

from __future__ import annotations

import pytest

from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.invoices.enums import PaymentStatus
from ....domain.invoices.tests.catalogue_support import consulting_invoice
from ....domain.transactions.models import TransactionCatalogue
from ..transaction_linking import link_invoice_transaction_catalogues, unlink_invoice_transaction_catalogues
from .bank_row_support import incoming_bank_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]


def _two_links(operation: PinnedAuthorityOperation):
    first = consulting_invoice(payment_status=PaymentStatus.PENDING, invoice_number="SYN-A")
    second = consulting_invoice(payment_status=PaymentStatus.PENDING, invoice_number="SYN-B")
    movement = incoming_bank_transaction()
    linked = link_invoice_transaction_catalogues(
        build_invoice_catalogue([first, second]),
        TransactionCatalogue.from_transactions([movement], authority=operation),
        invoice_id=first.invoice_id,
        transaction_id=movement.transaction_id,
    )
    again = link_invoice_transaction_catalogues(
        linked.invoices, linked.transactions, invoice_id=second.invoice_id, transaction_id=movement.transaction_id
    )
    return first, second, movement, again


def test_a_second_link_keeps_the_movements_first_invoice_and_both_invoices_cite_it(
    operation: PinnedAuthorityOperation,
) -> None:
    first, second, movement, again = _two_links(operation)

    stored = again.transactions.get(movement.transaction_id)
    assert stored is not None
    assert stored.invoice_id == first.invoice_id
    for invoice_id in (first.invoice_id, second.invoice_id):
        invoice = again.invoices.get(invoice_id)
        assert invoice is not None
        assert invoice.linked_transaction_ids == (movement.transaction_id,)


def test_unlinking_the_first_invoice_hands_the_movement_to_the_invoice_still_citing_it(
    operation: PinnedAuthorityOperation,
) -> None:
    first, second, movement, again = _two_links(operation)

    invoices, transactions = unlink_invoice_transaction_catalogues(
        again.invoices,
        again.transactions,
        invoice_id=first.invoice_id,
        transaction_id=movement.transaction_id,
        other_citing_invoice_ids=(second.invoice_id,),
    )

    stored = transactions.get(movement.transaction_id)
    assert stored is not None
    assert stored.invoice_id == second.invoice_id
    unlinked = invoices.get(first.invoice_id)
    assert unlinked is not None
    assert unlinked.linked_transaction_ids == ()

    _, cleared = unlink_invoice_transaction_catalogues(
        invoices, transactions, invoice_id=second.invoice_id, transaction_id=movement.transaction_id
    )
    last = cleared.get(movement.transaction_id)
    assert last is not None
    assert last.invoice_id is None


def test_unlinking_a_later_invoice_leaves_the_movement_naming_its_first(operation: PinnedAuthorityOperation) -> None:
    first, second, movement, again = _two_links(operation)

    invoices, transactions = unlink_invoice_transaction_catalogues(
        again.invoices,
        again.transactions,
        invoice_id=second.invoice_id,
        transaction_id=movement.transaction_id,
        other_citing_invoice_ids=(first.invoice_id,),
    )

    stored = transactions.get(movement.transaction_id)
    assert stored is not None
    assert stored.invoice_id == first.invoice_id
    later = invoices.get(second.invoice_id)
    assert later is not None
    assert later.linked_transaction_ids == ()
