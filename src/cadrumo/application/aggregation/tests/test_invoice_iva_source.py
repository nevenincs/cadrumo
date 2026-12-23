"""The invoice is the IVA source and the movement paying it is payment evidence.

LIVA art. 75 accrues IVA on the operation and art. 97 with RIVA art. 99 makes
the factura the document that grants a deduction, so every invoice accruing in
the period contributes and the movement an invoice names contributes no IVA of
its own. These tests pin the bounds of that rule through the one shared check
calculation and ledger readiness both run.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ....core.iva_deduction_fact import IvaDeductionEvidenceAuthority, IvaDeductionFactKind
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource, governed_facts_in_scope
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices.models import Invoice
from ....domain.iva.deduction_facts import IvaDeductionClassificationProvenance
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.enums import TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ...ledger.tests.held_transaction_catalogue import HeldTransactionCatalogue
from ..contradicted_payments import ContradictedPayment, contradicted_payments
from ..invoice_iva_source import (
    InvoiceIvaFinding,
    InvoiceIvaFindingReason,
    invoices_missing_source_document,
    period_invoice_iva_findings,
    period_invoice_iva_side,
)
from .ledger_source_mesh_support import (
    BUCKET_ID,
    domestic_iva_invoice,
    machine_acquisition_transaction,
)

_YEAR = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_QUARTER = Period.from_year_and_code(_YEAR, "2T")
#: Fact 0032, LIVA art. 108.Dos.5.º: a good is a bien de inversión unless its value "sea inferior a" this.
_ESCASO_VALOR = Decimal("3005.06")


def _operation() -> PinnedAuthorityOperation:
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


def _movement(provider_id: str, *, figures: bool = False) -> Transaction:
    """An outgoing business payment, with or without IVA figures of its own."""
    movement = machine_acquisition_transaction("material_oficina", provider_id=provider_id)
    if figures:
        return movement
    return movement.model_copy(update={"taxable_base": None, "iva_rate": None, "iva_amount": None})


def _received(number: str, *, base: Decimal, paid_by: tuple[Transaction, ...] = ()) -> Invoice:
    return domestic_iva_invoice(
        number,
        kind=InvoiceKind.RECEIVED,
        issued_at=date(_YEAR, 4, 5),
        taxable_base=base,
        iva_amount=(base * Decimal("0.21")).quantize(Decimal("0.01")),
        linked_transaction_ids=tuple(movement.transaction_id for movement in paid_by),
    )


def _side(invoices: tuple[Invoice, ...], movements: tuple[Transaction, ...], *, authority: GovernedFactSource):
    window = TransactionCatalogue.from_transactions(movements, authority=authority)
    return period_invoice_iva_side(
        invoices,
        bucket_id=BUCKET_ID,
        period=_QUARTER,
        window=window,
        repository=HeldTransactionCatalogue(window),
        operation=_operation(),
    )


def test_a_paying_movement_contributes_no_iva_and_its_invoice_does(operation: PinnedAuthorityOperation) -> None:
    paid = _movement("paid")
    unlinked = _movement("unlinked")
    invoice = _received("R-1", base=Decimal("100.00"), paid_by=(paid,))

    side = _side((invoice,), (paid, unlinked), authority=operation)

    assert side.payments.paid_transaction_ids == frozenset({paid.transaction_id})
    assert {movement.transaction_id for movement in side.unpaid_window.values()} == {unlinked.transaction_id}
    assert [observation.ledger_id for observation in side.source.observations] == [f"invoice:{invoice.invoice_id}:0"]
    assert side.source.findings == ()


def test_an_unpaid_invoice_accruing_in_the_period_still_declares(operation: PinnedAuthorityOperation) -> None:
    """Art. 75 accrual does not wait for the payment."""
    invoice = _received("R-2", base=Decimal("100.00"))

    side = _side((invoice,), (), authority=operation)

    assert side.source.screen.invoice_ids == (invoice.invoice_id,)


def test_a_line_below_the_escaso_valor_threshold_is_its_own_current_deduction(
    operation: PinnedAuthorityOperation,
) -> None:
    invoice = _received("R-3", base=_ESCASO_VALOR - Decimal("0.01"))

    (observation,) = _side((invoice,), (), authority=operation).source.observations

    assert observation.deduction_fact_kind == IvaDeductionFactKind.from_registry("domestic_current")
    assert observation.deduction_provenance is not None
    assert observation.deduction_provenance.authority == IvaDeductionEvidenceAuthority.from_registry("invoice_evidence")
    assert observation.deduction_provenance.source_locator == f"invoice:{invoice.invoice_id}"


def test_a_line_at_the_threshold_needs_the_person_to_say_what_it_is(operation: PinnedAuthorityOperation) -> None:
    """ "Sea inferior a" is strict: at exactly the threshold the good may be a bien de inversión."""
    invoice = _received("R-4", base=_ESCASO_VALOR)

    side = _side((invoice,), (), authority=operation)

    assert side.source.observations == ()
    assert side.source.findings == (
        InvoiceIvaFinding(reason=InvoiceIvaFindingReason.DEDUCTION_FAMILY_UNRESOLVED, invoice_id=invoice.invoice_id),
    )


def test_a_classified_paying_movement_grounds_an_invoice_above_the_threshold(
    operation: PinnedAuthorityOperation,
) -> None:
    classified = _movement("classified").model_copy(
        update={
            "deduction_fact_kind": IvaDeductionFactKind.from_registry("domestic_current"),
            "deduction_provenance": IvaDeductionClassificationProvenance(
                authority=IvaDeductionEvidenceAuthority.from_registry("invoice_evidence"),
                source_locator="invoice:reviewed",
                evidence_digest="c" * 64,
            ),
        }
    )
    invoice = _received("R-5", base=Decimal("4000.00"), paid_by=(classified,))

    (observation,) = _side((invoice,), (classified,), authority=operation).source.observations

    assert observation.deduction_fact_kind == IvaDeductionFactKind.from_registry("domestic_current")
    assert observation.deduction_provenance == classified.deduction_provenance


def test_a_bien_de_inversion_movement_stays_the_carrier_for_its_register(operation: PinnedAuthorityOperation) -> None:
    """The register pairs each record with the acquisition movement, so that movement keeps its observation."""
    acquisition = _movement("acquisition", figures=True).model_copy(
        update={"deduction_fact_kind": IvaDeductionFactKind.from_registry("domestic_investment")}
    )
    invoice = _received("R-6", base=Decimal("4000.00"), paid_by=(acquisition,))

    side = _side((invoice,), (acquisition,), authority=operation)

    assert side.payments.source_invoices == ()
    assert side.payments.paid_transaction_ids == frozenset()
    assert [movement.transaction_id for movement in side.unpaid_window.values()] == [acquisition.transaction_id]


def test_a_paying_movement_whose_own_figures_disagree_is_reported(operation: PinnedAuthorityOperation) -> None:
    own = _movement("own-figures", figures=True)  # base 1000, cuota 210
    agreeing = _received("R-7", base=Decimal("1000.00"), paid_by=(own,))
    other = _movement("other-figures", figures=True)
    disagreeing = _received("R-8", base=Decimal("900.00"), paid_by=(other,))

    side = _side((agreeing, disagreeing), (own, other), authority=operation)

    assert side.contradicted == (ContradictedPayment.of((disagreeing,), (other,)),)


def test_a_contradicting_movement_and_its_invoice_reach_no_box_and_are_named(
    operation: PinnedAuthorityOperation,
) -> None:
    own = _movement("own-figures", figures=True)
    disagreeing = _received("R-9", base=Decimal("900.00"), paid_by=(own,))

    side = _side((disagreeing,), (own,), authority=operation)

    assert side.source.observations == ()
    assert tuple(side.unpaid_window.values()) == ()
    (payment,) = side.contradicted
    assert [invoice.number for invoice in payment.invoices] == ["R-9"]
    assert [transaction_id for transaction_id, _movement in payment.movements] == [own.transaction_id]


def test_an_instalment_paid_outside_the_period_is_read_before_the_pair_is_judged(
    operation: PinnedAuthorityOperation,
) -> None:
    inside = _eur_movement("half-inside", base="500.00", cuota="105.00")
    outside = _eur_movement("half-outside", base="500.00", cuota="105.00")
    invoice = _received("R-H", base=Decimal("1000.00"), paid_by=(inside, outside))
    held = HeldTransactionCatalogue(TransactionCatalogue.from_transactions((inside, outside), authority=operation))

    found = contradicted_payments((invoice,), {inside.transaction_id: inside}, repository=held, operation=operation)

    assert found == ()


def _contradicted(invoice: Invoice, *movements: Transaction) -> bool:
    """Whether the paying ``movements`` contradict ``invoice``, through the real partition rule."""
    return bool(_group_contradicted((invoice,), *movements))


def _foreign_invoice(
    *, base: str = "1000.00", cuota: str = "210.00", fx_rate: Decimal | None = None, paid_by: tuple[Transaction, ...]
) -> Invoice:
    """A USD received invoice, converted only when ``fx_rate`` is given."""
    stamp: dict[str, object] = (
        {}
        if fx_rate is None
        else {"fx_rate": fx_rate, "fx_rate_date": date(_YEAR, 4, 5), "fx_rate_source": "ecb_reference"}
    )
    return _received("F-1", base=Decimal(base), paid_by=paid_by).model_copy(
        update={"currency": "USD", "iva_total": Decimal(cuota), **stamp}
    )


def _usd_movement(provider_id: str, *, base: str = "1000.00", cuota: str = "210.00") -> Transaction:
    movement = _movement(provider_id, figures=True)
    return movement.model_copy(
        update={
            "raw": movement.raw.model_copy(update={"currency": "USD"}),
            "taxable_base": Decimal(base),
            "iva_amount": Decimal(cuota),
        }
    )


def _eur_movement(provider_id: str, *, base: str, cuota: str) -> Transaction:
    return _movement(provider_id, figures=True).model_copy(
        update={"taxable_base": Decimal(base), "iva_amount": Decimal(cuota)}
    )


def test_a_eur_invoice_paid_by_matching_eur_figures_is_not_contradicted() -> None:
    own = _movement("eur-match", figures=True)

    assert not _contradicted(_received("E-1", base=Decimal("1000.00"), paid_by=(own,)), own)


def test_a_eur_invoice_whose_cuota_alone_disagrees_is_contradicted() -> None:
    own = _eur_movement("eur-cuota", base="1000.00", cuota="200.00")

    assert _contradicted(_received("E-2", base=Decimal("1000.00"), paid_by=(own,)), own)


def test_the_period_side_keeps_a_foreign_invoice_paid_in_its_own_currency(operation: PinnedAuthorityOperation) -> None:
    paid = _usd_movement("usd-side")
    invoice = _foreign_invoice(fx_rate=Decimal("0.5"), paid_by=(paid,))
    wrong = _usd_movement("usd-side-wrong")
    differing = _foreign_invoice(base="1100.00", fx_rate=Decimal("0.5"), paid_by=(wrong,)).model_copy(
        update={"invoice_number": "F-2"}
    )

    side = _side((invoice, differing), (paid, wrong), authority=operation)

    assert side.contradicted == (ContradictedPayment.of((differing,), (wrong,)),)


def test_a_refund_movement_takes_off_what_the_payment_stated() -> None:
    overpaid = _eur_movement("eur-overpaid", base="1200.00", cuota="252.00")
    refund = _eur_movement("eur-refund", base="200.00", cuota="42.00").model_copy(
        update={"direction": TransactionDirection.INCOMING}
    )
    invoice = _received("E-3", base=Decimal("1000.00"), paid_by=(overpaid, refund))

    assert not _contradicted(invoice, overpaid, refund)
    assert _contradicted(_received("E-4", base=Decimal("1400.00"), paid_by=(overpaid, refund)), overpaid, refund)


def test_a_foreign_invoice_paid_in_its_own_currency_compares_as_stated() -> None:
    paid = _usd_movement("usd-match")

    assert not _contradicted(_foreign_invoice(paid_by=(paid,)), paid)


def test_a_foreign_invoice_paid_in_its_own_currency_is_contradicted_by_its_own_figures() -> None:
    wrong_base = _usd_movement("usd-base", base="900.00")
    wrong_cuota = _usd_movement("usd-cuota", cuota="200.00")

    assert _contradicted(_foreign_invoice(paid_by=(wrong_base,)), wrong_base)
    assert _contradicted(_foreign_invoice(paid_by=(wrong_cuota,)), wrong_cuota)


def test_a_foreign_invoice_paid_in_euro_compares_in_euro() -> None:
    rate = Decimal("0.5")
    matching = _eur_movement("eur-half", base="500.00", cuota="105.00")
    differing = _eur_movement("eur-differs", base="400.00", cuota="105.00")

    assert not _contradicted(_foreign_invoice(fx_rate=rate, paid_by=(matching,)), matching)
    assert _contradicted(_foreign_invoice(fx_rate=rate, paid_by=(differing,)), differing)


def test_a_eur_invoice_paid_by_a_converted_foreign_movement_compares_in_euro() -> None:
    converted = _usd_movement("usd-converted").model_copy(
        update={"fx_rate": Decimal("0.9"), "value_in_eur": Decimal("1089.00")}
    )
    invoice = _received("E-3", base=Decimal("900.00"), paid_by=(converted,))

    assert not _contradicted(invoice, converted)
    assert _contradicted(_received("E-4", base=Decimal("800.00"), paid_by=(converted,)), converted)


def test_a_side_with_no_euro_value_is_not_compared() -> None:
    unconverted_invoice = _foreign_invoice(paid_by=())
    paid_in_euro = _eur_movement("eur-vs-unconverted", base="1.00", cuota="2.00")
    unconverted_movement = _usd_movement("usd-unconverted")

    assert not _contradicted(unconverted_invoice, paid_in_euro)
    assert not _contradicted(_received("E-5", base=Decimal("5.00"), paid_by=()), unconverted_movement)


def test_an_unlinked_movement_with_figures_that_pairs_an_invoice_is_left_out_and_the_invoice_counts_alone(
    operation: PinnedAuthorityOperation,
) -> None:
    figured = _movement("figured", figures=True)
    invoice = _received("R-9", base=Decimal("1000.00"))

    side = _side((invoice,), (figured,), authority=operation)

    (counted,) = side.double_counted
    assert (counted.transaction_id, counted.invoice_id) == (figured.transaction_id, invoice.invoice_id)
    assert figured.transaction_id not in side.unpaid_window.transactions
    assert side.source.findings == ()
    (observation,) = side.source.observations
    assert observation.ledger_id == f"invoice:{invoice.invoice_id}:0"


def test_an_unlinked_movement_without_figures_is_no_double_count(operation: PinnedAuthorityOperation) -> None:
    bare = _movement("bare")
    invoice = _received("R-10", base=Decimal("1000.00"))

    side = _side((invoice,), (bare,), authority=operation)

    assert side.double_counted == ()
    assert bare.transaction_id in side.unpaid_window.transactions


@pytest.mark.parametrize(
    ("enrolled", "invoice_ids", "blocked"),
    [(True, ("a" * 64,), True), (True, (), False), (False, ("a" * 64,), False)],
)
def test_the_criterio_de_caja_blocks_only_a_period_with_invoices(
    enrolled: bool, invoice_ids: tuple[str, ...], blocked: bool
) -> None:
    findings = period_invoice_iva_findings((), invoice_ids=invoice_ids, cash_accounting_enrolled=enrolled)

    assert (InvoiceIvaFinding(reason=InvoiceIvaFindingReason.CASH_ACCOUNTING_UNMODELLED) in findings) is blocked


def test_a_link_held_on_the_movement_alone_still_makes_it_payment_evidence(operation: PinnedAuthorityOperation) -> None:
    """A record written before both sides were kept together cannot count the operation twice."""
    figured = _movement("one-way", figures=True)
    invoice = _received("R-11", base=Decimal("1000.00"))
    figured = figured.model_copy(update={"invoice_id": invoice.invoice_id})

    side = _side((invoice,), (figured,), authority=operation)

    assert side.payments.paid_transaction_ids == frozenset({figured.transaction_id})
    assert tuple(side.unpaid_window.values()) == ()
    assert [observation.ledger_id for observation in side.source.observations] == [f"invoice:{invoice.invoice_id}:0"]
    assert side.source.findings == ()


def test_a_received_invoice_without_its_factura_is_the_one_reported(operation: PinnedAuthorityOperation) -> None:
    """LIVA art. 97: a typed invoice row is not the document a deduction rests on."""
    evidenced = _movement("evidenced").model_copy(update={"purchase_invoice_evidence_id": "e" * 64})
    plain = _movement("plain")
    stored = _received("R-21", base=Decimal("100.00"))
    paid_with_evidence = _received("R-22", base=Decimal("100.00"), paid_by=(evidenced,))
    paid_without = _received("R-23", base=Decimal("100.00"), paid_by=(plain,))
    issued = domestic_iva_invoice(
        "V-21",
        kind=InvoiceKind.ISSUED,
        issued_at=date(_YEAR, 4, 5),
        taxable_base=Decimal("100.00"),
        iva_amount=Decimal("21.00"),
    )

    missing = invoices_missing_source_document(
        (stored, paid_with_evidence, paid_without, issued),
        documented=frozenset({stored.invoice_id}),
        window=TransactionCatalogue.from_transactions((evidenced, plain), authority=operation),
    )

    assert [invoice.invoice_number for invoice in missing] == ["R-23"]


def _group_contradicted(invoices: tuple[Invoice, ...], *movements: Transaction) -> tuple[str, ...]:
    """The invoices the real partition rule finds contradicted when ``movements`` pay ``invoices`` together."""
    held = TransactionCatalogue.from_transactions(movements, authority=_operation())
    found = contradicted_payments(
        invoices, held.transactions, repository=HeldTransactionCatalogue(held), operation=_operation()
    )
    return tuple(invoice.number for payment in found for invoice in payment.invoices)


def test_one_figured_payment_for_two_invoices_is_compared_with_both_together() -> None:
    shared = _eur_movement("eur-shared", base="800.00", cuota="168.00")
    first = _received("G-1", base=Decimal("500.00"), paid_by=(shared,))
    second = _received("G-2", base=Decimal("300.00"), paid_by=(shared,))

    assert _group_contradicted((first, second), shared) == ()
    wrong = _eur_movement("eur-shared-wrong", base="900.00", cuota="168.00")
    third = _received("G-3", base=Decimal("500.00"), paid_by=(wrong,))
    fourth = _received("G-4", base=Decimal("300.00"), paid_by=(wrong,))
    assert set(_group_contradicted((third, fourth), wrong)) == {"G-3", "G-4"}


def test_a_cent_of_rounding_per_invoice_is_no_contradiction() -> None:
    shared = _eur_movement("eur-rounded", base="800.01", cuota="167.99")
    first = _received("G-5", base=Decimal("500.00"), paid_by=(shared,))
    second = _received("G-6", base=Decimal("300.00"), paid_by=(shared,))

    assert _group_contradicted((first, second), shared) == ()


def test_instalments_that_together_state_the_invoice_are_no_contradiction() -> None:
    half = _eur_movement("eur-half-1", base="500.00", cuota="105.00")
    other_half = _eur_movement("eur-half-2", base="500.00", cuota="105.00")
    invoice = _received("G-7", base=Decimal("1000.00"), paid_by=(half, other_half))

    assert _group_contradicted((invoice,), half, other_half) == ()
