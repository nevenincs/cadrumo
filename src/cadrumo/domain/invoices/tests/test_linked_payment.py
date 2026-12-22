"""What the movements linked to an invoice pay of it, and the status that coverage supports.

Expected values are worked out by hand: 1000.00 at 21 % is 1210.00 in all.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from ...calculations.registry.authority import bundled_indexed_authority
from ...transactions.enums import TransactionLifecycleState
from ...transactions.models import Transaction
from ..enums import InvoiceOperationDateRole, PaymentStatus
from ..linked_payment import linked_payment, supported_payment_status
from ..models import Invoice
from .payment_matching_support import build_invoice, build_movement


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture(autouse=True)
def _authority_operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _issued(*linked: Transaction, status: PaymentStatus = PaymentStatus.PENDING) -> Invoice:
    invoice = build_invoice("2026-014", kind="issued", base="1000.00", linked=tuple(m.transaction_id for m in linked))
    return invoice.model_copy(update={"payment_status": status})


def _in(
    name: str,
    amount: str = "1210.00",
    *,
    currency: str = "EUR",
    state: TransactionLifecycleState = TransactionLifecycleState.ACTIVE,
    invoice_id: str | None = None,
) -> Transaction:
    return build_movement(
        name, amount=amount, direction="INCOMING", currency=currency, state=state, invoice_id=invoice_id
    )


def _by_id(*movements: Transaction) -> dict[str, Transaction]:
    return {movement.transaction_id: movement for movement in movements}


def test_a_transfer_of_the_whole_total_covers_it_and_offers_paid() -> None:
    transfer = _in("cobro")
    found = linked_payment(_issued(transfer), _by_id(transfer), authority=_pinned_operation())
    assert (found.coverage, str(found.covered), found.offer) == ("whole", "1210.00", PaymentStatus.PAID)


def test_two_part_payments_add_up_and_one_alone_offers_partly_paid() -> None:
    first, second = _in("primero", "600.00"), _in("segundo", "610.00")
    assert (
        linked_payment(_issued(first), _by_id(first, second), authority=_pinned_operation()).offer
        is PaymentStatus.PARTIALLY_PAID
    )
    both = linked_payment(_issued(first, second), _by_id(first, second), authority=_pinned_operation())
    assert (both.coverage, str(both.covered), both.offer) == ("whole", "1210.00", PaymentStatus.PAID)


def test_a_movement_against_the_flow_in_another_currency_or_split_is_shown_and_not_counted() -> None:
    refund = build_movement("devolucion", amount="1210.00", direction="OUTGOING")
    dollars = _in("dolares", currency="USD")
    parent = _in("partido", state=TransactionLifecycleState.SPLIT)
    found = linked_payment(
        _issued(refund, dollars, parent), _by_id(refund, dollars, parent), authority=_pinned_operation()
    )
    assert {each.transaction.raw.provider_transaction_id: each.uncounted for each in found.movements} == {
        "devolucion": "direction",
        "dolares": "currency",
        "partido": "split",
    }
    assert (found.coverage, found.offer) == ("none", None)


def test_a_link_only_the_movement_records_still_counts_and_a_vanished_one_is_named() -> None:
    invoice = build_invoice("2026-015", kind="issued", base="1000.00", linked=("f" * 64,))
    held = _in("cobro", invoice_id=invoice.invoice_id)
    found = linked_payment(invoice, _by_id(held), authority=_pinned_operation())
    assert (found.coverage, found.missing) == ("whole", ("f" * 64,))


@pytest.mark.parametrize(
    ("stored", "amount", "offer"),
    [
        (PaymentStatus.PAID, "1210.00", None),
        (PaymentStatus.PAID, "500.00", None),
        (PaymentStatus.CANCELLED, "1210.00", None),
        (PaymentStatus.PARTIALLY_PAID, "500.00", None),
        (PaymentStatus.PARTIALLY_PAID, "1210.00", PaymentStatus.PAID),
        (PaymentStatus.OVERDUE, "500.00", PaymentStatus.PARTIALLY_PAID),
        (PaymentStatus.PENDING, "1300.00", PaymentStatus.PAID),
    ],
)
def test_the_offer_never_restates_or_overrules_what_the_person_stored(
    stored: PaymentStatus, amount: str, offer: PaymentStatus | None
) -> None:
    transfer = _in("cobro", amount)
    assert (
        linked_payment(_issued(transfer, status=stored), _by_id(transfer), authority=_pinned_operation()).offer is offer
    )


@pytest.mark.parametrize(
    ("stored", "amount", "status"),
    [
        (PaymentStatus.PENDING, "1210.00", PaymentStatus.PAID),
        (PaymentStatus.PENDING, "500.00", PaymentStatus.PARTIALLY_PAID),
        (PaymentStatus.PAID, "500.00", PaymentStatus.PAID),
        (PaymentStatus.CANCELLED, "1210.00", PaymentStatus.CANCELLED),
    ],
)
def test_the_supported_status_is_the_coverage_where_the_stored_one_says_less(
    stored: PaymentStatus, amount: str, status: PaymentStatus
) -> None:
    transfer = _in("cobro", amount)
    invoice = _issued(transfer, status=stored)
    found = linked_payment(invoice, _by_id(transfer), authority=_pinned_operation())
    assert supported_payment_status(invoice, found, authority=_pinned_operation()) is status


def test_an_invoice_whose_devengo_rests_on_its_collection_keeps_the_status_stated() -> None:
    """What the person stated as collected decides what the advance made due, so the coverage is only offered."""
    transfer = _in("anticipo")
    invoice = _issued(transfer, status=PaymentStatus.PARTIALLY_PAID).model_copy(
        update={"operation_date_role": InvoiceOperationDateRole.from_registry("ADVANCE_PAYMENT_RECEIVED")}
    )
    found = linked_payment(invoice, _by_id(transfer), authority=_pinned_operation())
    assert found.offer is PaymentStatus.PAID
    assert supported_payment_status(invoice, found, authority=_pinned_operation()) is PaymentStatus.PARTIALLY_PAID
