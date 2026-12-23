"""A movement linked to the received invoice it pays is one purchase, observed once.

The invoice owns the IVA figures and the movement owns the payment. Linking a
movement that carries its own base, cuota and deduction classification must
either build the invoice's observation or refuse the quarter by a named
finding; it must never fail inside the observation's own construction.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from ....core.errors.record_fault import internal_record_fault_context
from ....core.iva_deduction_fact import IvaDeductionEvidenceAuthority, IvaDeductionFactKind
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource, governed_facts_in_scope
from ....domain.calculations.registry.ledger_iva_bindings import IvaLedgerObservation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices.models import Invoice
from ....domain.iva.deduction_facts import IvaDeductionClassificationProvenance
from ....domain.iva.schema import InvoiceKind, IvaCategory
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ...ledger.tests.held_transaction_catalogue import HeldTransactionCatalogue
from ..contradicted_payments import ContradictedPayment
from ..invoice_iva_source import (
    InvoiceIvaFinding,
    InvoiceIvaFindingReason,
    PeriodInvoiceIvaSide,
    period_invoice_iva_side,
)
from .ledger_source_mesh_support import BUCKET_ID, domestic_iva_invoice, machine_acquisition_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_YEARS = filing_year_envelope().years


def _operation() -> PinnedAuthorityOperation:
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


def _classified(kind: str, authority: str) -> dict[str, object]:
    return {
        "deduction_fact_kind": IvaDeductionFactKind.from_registry(kind),
        "deduction_provenance": IvaDeductionClassificationProvenance(
            authority=IvaDeductionEvidenceAuthority.from_registry(authority),
            source_locator="evidence-synthetic",
            evidence_digest="e" * 64,
        ),
    }


_DOMESTIC = ("domestic_current", "invoice_evidence")


def _purchase(
    provider_id: str, year: int, *, base: str, cuota: str, classification: tuple[str, str] = _DOMESTIC
) -> Transaction:
    """A manual purchase carrying its own base, cuota, purchase evidence and deduction classification."""
    movement = machine_acquisition_transaction(
        "material_oficina",
        provider_id=provider_id,
        amount=Decimal(base) + Decimal(cuota),
        taxable_base=Decimal(base),
        iva_amount=Decimal(cuota),
        year=year,
    )
    return Transaction.model_validate(
        {**movement.model_dump(), "purchase_invoice_evidence_id": "d" * 64, **_classified(*classification)}
    )


def _received(number: str, year: int, *, base: str, cuota: str, paid_by: tuple[Transaction, ...] = ()) -> Invoice:
    return domestic_iva_invoice(
        number,
        kind=InvoiceKind.RECEIVED,
        issued_at=date(year, 4, 5),
        taxable_base=Decimal(base),
        iva_amount=Decimal(cuota),
        linked_transaction_ids=tuple(movement.transaction_id for movement in paid_by),
    )


def _side(
    year: int, invoices: tuple[Invoice, ...], movements: tuple[Transaction, ...], *, authority: GovernedFactSource
) -> PeriodInvoiceIvaSide:
    window = TransactionCatalogue.from_transactions(movements, authority=authority)
    return period_invoice_iva_side(
        invoices,
        bucket_id=BUCKET_ID,
        period=Period.from_year_and_code(year, "2T"),
        window=window,
        repository=HeldTransactionCatalogue(window),
        operation=_operation(),
    )


@pytest.mark.parametrize("year", _YEARS)
def test_a_linked_pair_with_equal_figures_is_one_purchase_observed_once(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    movement = _purchase("pair-equal", year, base="82.64", cuota="17.35")
    invoice = _received("R-EQ", year, base="82.64", cuota="17.35", paid_by=(movement,))

    side = _side(year, (invoice,), (movement,), authority=operation)

    assert tuple(side.unpaid_window.values()) == ()
    (observation,) = side.source.observations
    assert observation.ledger_id == f"invoice:{invoice.invoice_id}:0"
    assert (observation.base_amount, observation.iva_amount) == (Decimal("82.64"), Decimal("17.35"))
    assert observation.deduction_fact_kind == IvaDeductionFactKind.from_registry("domestic_current")
    assert side.source.findings == ()
    assert side.contradicted == ()


@pytest.mark.parametrize("year", _YEARS)
def test_a_linked_pair_one_cent_apart_is_one_purchase_at_the_invoice_figures(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    """A cent is the rounding each invoice is allowed, so the invoice's own cuota is the one declared."""
    movement = _purchase("pair-cent", year, base="11.12", cuota="2.33")
    invoice = _received("R-CENT", year, base="11.12", cuota="2.34", paid_by=(movement,))

    side = _side(year, (invoice,), (movement,), authority=operation)

    assert side.contradicted == ()
    (observation,) = side.source.observations
    assert (observation.base_amount, observation.iva_amount) == (Decimal("11.12"), Decimal("2.34"))


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize(("base", "agrees"), [("100.00", True), ("90.00", False)])
def test_a_payment_stating_no_cuota_agrees_with_a_self_assessed_one_on_the_same_base(
    year: int, base: str, agrees: bool, operation: PinnedAuthorityOperation
) -> None:
    """The supplier is paid the base alone; the cuota is the recipient's own (LIVA art. 84.Uno.2.º)."""
    movement = _purchase("pair-isp", year, base=base, cuota="0.00")
    invoice = _received("R-ISP", year, base="100.00", cuota="21.00", paid_by=(movement,)).model_copy(
        update={"iva_category": IvaCategory("domestic_reverse_charge")}
    )

    side = _side(year, (invoice,), (movement,), authority=operation)

    assert (side.contradicted == ()) is agrees


@pytest.mark.parametrize("year", _YEARS)
def test_a_linked_pair_two_cents_apart_is_left_out_and_named(year: int, operation: PinnedAuthorityOperation) -> None:
    movement = _purchase("pair-cents", year, base="11.12", cuota="2.33")
    invoice = _received("R-CENTS", year, base="11.12", cuota="2.35", paid_by=(movement,))

    side = _side(year, (invoice,), (movement,), authority=operation)

    assert side.source.observations == ()
    assert side.contradicted == (ContradictedPayment.of((invoice,), (movement,)),)


@pytest.mark.parametrize("year", _YEARS)
def test_an_unlinked_movement_and_invoice_are_a_double_count(year: int, operation: PinnedAuthorityOperation) -> None:
    movement = _purchase("pair-unlinked", year, base="82.64", cuota="17.35")
    invoice = _received("R-UN", year, base="82.64", cuota="17.35")

    side = _side(year, (invoice,), (movement,), authority=operation)

    (counted,) = side.double_counted
    assert (counted.transaction_id, counted.invoice_id) == (movement.transaction_id, invoice.invoice_id)
    assert movement.transaction_id not in side.unpaid_window.transactions
    assert side.source.findings == ()
    (observation,) = side.source.observations
    assert observation.ledger_id == f"invoice:{invoice.invoice_id}:0"


@pytest.mark.parametrize("year", _YEARS)
def test_a_linked_classification_the_invoice_refutes_leaves_its_deduction_unresolved(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    """An intra-community classification cannot ground a domestic purchase (fact 0085), so the invoice is reported."""
    movement = _purchase(
        "pair-intra",
        year,
        base="82.64",
        cuota="17.35",
        classification=("intra_eu_current", "intra_eu_self_assessment"),
    )
    invoice = _received("R-IN", year, base="82.64", cuota="17.35", paid_by=(movement,))

    side = _side(year, (invoice,), (movement,), authority=operation)

    assert side.source.observations == ()
    assert side.source.findings == (
        InvoiceIvaFinding(reason=InvoiceIvaFindingReason.DEDUCTION_FAMILY_UNRESOLVED, invoice_id=invoice.invoice_id),
    )


def test_a_refused_observation_names_its_fields_and_rule_without_values(operation: PinnedAuthorityOperation) -> None:
    year = filing_year_envelope().horizon
    movement = _purchase("pair-fault", year, base="82.64", cuota="17.35")
    invoice = _received("R-FAULT", year, base="82.64", cuota="17.35", paid_by=(movement,))
    (built,) = _side(year, (invoice,), (movement,), authority=operation).source.observations
    with pytest.raises(ValidationError) as failure:
        IvaLedgerObservation.model_validate(
            {**dict(built), **_classified("intra_eu_current", "intra_eu_self_assessment")}
        )

    context = internal_record_fault_context(failure.value)

    assert context["failing_record"] == "IvaLedgerObservation"
    violations = str(context["violations"])
    assert violations.startswith("deduction_fact_kind, deduction_provenance, category, flow_direction:")
    assert "IvaValidationError" in violations
    assert "82.64" not in violations
    assert "17.35" not in violations
