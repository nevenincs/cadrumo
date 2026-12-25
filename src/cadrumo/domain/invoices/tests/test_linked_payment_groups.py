"""A payment shared among invoices, and a payment in another currency than its invoice.

Expected values are worked out by hand: a base of 1000.00 at 21 % is 1210.00 in
all, 500.00 is 605.00, and 300.00 is 363.00. A receipt of 1040.00 GBP stamped at
1.20 is worth 1248.00 EUR.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...calculations.registry.authority import bundled_indexed_authority
from ...transactions.models import Transaction
from ..enums import PaymentStatus
from ..linked_payment import LinkedMovements, linked_payment, payment_groups, shared_payment_parts
from ..models import Invoice
from .payment_matching_support import build_invoice, build_movement

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture(autouse=True)
def _authority_operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _pinned() -> PinnedAuthorityOperation:
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


def _issued(number: str, base: str, *linked: Transaction, issued: str = f"{_HORIZON}-10-01") -> Invoice:
    return build_invoice(
        number, kind="issued", base=base, issued=issued, linked=tuple(each.transaction_id for each in linked)
    )


def _in(name: str, amount: str, *, currency: str = "EUR", invoice_id: str | None = None) -> Transaction:
    return build_movement(name, amount=amount, direction="INCOMING", currency=currency, invoice_id=invoice_id)


def _in_gbp(name: str, amount: str, rate: str) -> Transaction:
    movement = _in(name, amount, currency="GBP")
    stamped = movement.model_dump(mode="python")
    stamped.update(
        fx_rate=Decimal(rate),
        value_in_eur=(Decimal(amount) * Decimal(rate)).quantize(Decimal("0.01")),
        rate_source="ecb",
        rate_date=f"{_HORIZON}-10-03",
    )
    return Transaction.model_validate(stamped)


def _by_id(*movements: Transaction) -> dict[str, Transaction]:
    return {movement.transaction_id: movement for movement in movements}


def test_one_payment_for_two_invoices_settles_each_whole_rather_than_exceeding_both() -> None:
    payment = _in("cobro-doble", "968.00")
    older = _issued("SYN-1", "500.00", payment, issued=f"{_HORIZON}-09-01")
    newer = _issued("SYN-2", "300.00", payment)
    sharing = {older.invoice_id: older, newer.invoice_id: newer}

    for invoice, owed in ((older, "605.00"), (newer, "363.00")):
        found = linked_payment(invoice, _by_id(payment), authority=_pinned(), sharing=sharing)
        assert (found.coverage, str(found.covered), found.offer) == ("whole", owed, PaymentStatus.PAID)
    assert linked_payment(older, _by_id(payment), authority=_pinned(), sharing=sharing).shared_with == (
        newer.invoice_id,
    )


def test_a_shared_payment_a_cent_short_from_rounding_still_settles_every_invoice() -> None:
    payment = _in("cobro-redondeo", "967.99")
    older = _issued("SYN-3", "500.00", payment, issued=f"{_HORIZON}-09-01")
    newer = _issued("SYN-4", "300.00", payment)
    sharing = {older.invoice_id: older, newer.invoice_id: newer}

    assert {
        linked_payment(invoice, _by_id(payment), authority=_pinned(), sharing=sharing).coverage
        for invoice in (older, newer)
    } == {"whole"}


def test_a_shared_payment_short_of_both_pays_the_older_invoice_first() -> None:
    payment = _in("cobro-parcial", "700.00")
    older = _issued("SYN-5", "500.00", payment, issued=f"{_HORIZON}-09-01")
    newer = _issued("SYN-6", "300.00", payment)
    sharing = {older.invoice_id: older, newer.invoice_id: newer}

    first = linked_payment(older, _by_id(payment), authority=_pinned(), sharing=sharing)
    second = linked_payment(newer, _by_id(payment), authority=_pinned(), sharing=sharing)
    assert (first.coverage, str(first.covered)) == ("whole", "605.00")
    assert (second.coverage, str(second.covered)) == ("partial", "95.00")


def test_without_the_other_invoice_a_shared_payment_reads_as_before() -> None:
    payment = _in("cobro-solo", "968.00")
    newer = _issued("SYN-7", "300.00", payment)

    assert linked_payment(newer, _by_id(payment), authority=_pinned()).coverage == "exceeds"


def test_a_receipt_in_pounds_settles_a_euro_invoice_and_the_excess_is_an_exchange_gain() -> None:
    receipt = _in_gbp("cobro-libras", "1040.00", "1.20")
    invoice = _issued("SYN-8", "1000.00", receipt)

    found = linked_payment(invoice, _by_id(receipt), authority=_pinned())
    assert (found.coverage, found.in_eur, str(found.covered), str(found.exchange_difference_eur)) == (
        "whole",
        True,
        "1248.00",
        "38.00",
    )
    assert found.movements[0].uncounted is None
    assert found.offer is PaymentStatus.PAID


def test_a_receipt_in_pounds_short_of_the_invoice_is_partial_until_the_person_states_it_paid() -> None:
    receipt = _in_gbp("cobro-corto", "1000.00", "1.20")
    invoice = _issued("SYN-9", "1000.00", receipt)

    assert linked_payment(invoice, _by_id(receipt), authority=_pinned()).coverage == "partial"
    paid = invoice.model_copy(update={"payment_status": PaymentStatus.PAID})
    found = linked_payment(paid, _by_id(receipt), authority=_pinned())
    assert (found.coverage, str(found.exchange_difference_eur), found.offer) == ("whole", "-10.00", None)


def test_a_receipt_in_pounds_without_a_euro_value_is_named_uncounted_for_its_currency() -> None:
    receipt = _in("cobro-sin-cambio", "1040.00", currency="GBP")
    invoice = _issued("SYN-10", "1000.00", receipt)

    found = linked_payment(invoice, _by_id(receipt), authority=_pinned())
    assert (found.coverage, found.movements[0].uncounted, found.in_eur) == ("none", "currency", False)


def test_payment_groups_join_invoices_through_a_shared_movement_and_keep_others_apart() -> None:
    shared = _in("compartido", "968.00")
    alone = _in("propio", "1210.00")
    older = _issued("SYN-11", "500.00", shared, issued=f"{_HORIZON}-09-01")
    newer = _issued("SYN-12", "300.00", shared)
    separate = _issued("SYN-13", "1000.00", alone)

    groups = payment_groups((newer, separate, older), _by_id(shared, alone))
    assert sorted(
        (tuple(each.invoice_number for each in invoices), tuple(each.transaction_id for each in movements))
        for invoices, movements in groups
    ) == sorted(
        [
            (("SYN-11", "SYN-12"), (shared.transaction_id,)),
            (("SYN-13",), (alone.transaction_id,)),
        ]
    )


@pytest.mark.parametrize("cash", ["1815.00", "1500.00", "1900.00"])
def test_the_parts_of_a_shared_payment_are_the_shares_each_invoice_reads(cash: str) -> None:
    """1210.00 and 605.00 are owed: paid whole, 315.00 short and 85.00 over, the parts follow the coverage."""
    transfer = _in("cobro", cash)
    invoices = [_issued("2026-001", "1000.00", transfer), _issued("2026-002", "500.00", transfer)]
    held = {transfer.transaction_id: transfer}
    parts = shared_payment_parts(invoices, held, authority=_pinned())
    assert sum(part.amount for part in parts) == Decimal(cash)
    sharing = {each.invoice_id: each for each in invoices}
    assert {part.invoice_id: part.amount for part in parts} == {
        each.invoice_id: linked_payment(each, held, authority=_pinned(), sharing=sharing).covered for each in invoices
    }
    assert {part.in_eur for part in parts} == {False}


def test_a_movement_is_never_divided_onto_an_invoice_it_is_not_linked_to() -> None:
    """1500.00 for the first invoice alone would have to pay 290.00 of the second, so nothing is divided."""
    alone = _in("solo", "1500.00")
    both = _in("ambas", "315.00")
    invoices = [_issued("2026-001", "1000.00", alone, both), _issued("2026-002", "500.00", both)]
    held = {each.transaction_id: each for each in (alone, both)}
    assert shared_payment_parts(invoices, held, authority=_pinned()) == ()


def test_a_payment_of_one_invoice_has_no_parts() -> None:
    transfer = _in("cobro", "1210.00")
    assert (
        shared_payment_parts(
            [_issued("2026-001", "1000.00", transfer)], {transfer.transaction_id: transfer}, authority=_pinned()
        )
        == ()
    )


def test_movements_read_through_their_index_pay_each_invoice_as_the_plain_mapping_does() -> None:
    """One link held only by the movements: 400.00 and 205.00 name the first invoice, 363.00 the second."""
    older = _issued("SYN-21", "500.00", issued=f"{_HORIZON}-09-01")
    newer = _issued("SYN-22", "300.00")
    later_part = _in("segundo-pago", "205.00", invoice_id=older.invoice_id)
    first_part = _in("primer-pago", "400.00", invoice_id=older.invoice_id)
    other = _in("pago-otra", "363.00", invoice_id=newer.invoice_id)
    held = _by_id(later_part, other, first_part)
    indexed = LinkedMovements(held)
    sharing = {older.invoice_id: older, newer.invoice_id: newer}

    assert indexed.naming(older.invoice_id) == (later_part.transaction_id, first_part.transaction_id)
    assert indexed.naming("unnamed") == ()
    assert list(indexed) == list(held)
    for invoice in (older, newer):
        assert linked_payment(invoice, indexed, authority=_pinned(), sharing=sharing) == linked_payment(
            invoice, held, authority=_pinned(), sharing=sharing
        )
    found = linked_payment(older, indexed, authority=_pinned(), sharing=sharing)
    assert (found.coverage, str(found.covered)) == ("whole", "605.00")
    assert payment_groups((newer, older), indexed) == payment_groups((newer, older), held)
