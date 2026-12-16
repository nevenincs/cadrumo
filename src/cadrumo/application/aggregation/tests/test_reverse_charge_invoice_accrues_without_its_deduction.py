"""A reverse-charge invoice declares its self-assessed cuota even before its deduction is grounded.

The recipient of a service from a supplier outside the territory is the sujeto
pasivo (LIVA art. 84.Uno.2.º) and the cuota accrues with the operation (art.
75). What the screen cannot yet establish, while no paying movement states the
deduction family and the line is above the art. 108 escaso-valor threshold, is
the deduction (art. 97): that alone is withheld and reported. The screen used
to withhold the whole invoice, so casillas 12 and 13 stayed empty.

Oracle, at every supported year: a 5.000,00 US subscription at 21 % declares
5.000,00 / 1.050,00 self-assessed, deducts nothing, and is reported as an
unresolved deduction family. With the paying movement classified, it deducts
1.050,00 as well.

Real-behaviour: the real decision table, invoice screen and binding resolver
over the published authority. No mocks, stubs, skips or xfail.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource

from ....core.iva_deduction_fact import IvaDeductionEvidenceAuthority, IvaDeductionFactKind
from ....core.period import Period
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.enums import InvoiceClass, PaymentStatus, resolve_iva_rate_token
from ....domain.invoices.models import Invoice, InvoiceLine
from ....domain.iva.deduction_facts import IvaDeductionClassificationProvenance
from ....domain.iva.schema import InvoiceKind, IvaCategory
from ....domain.transactions.models import Transaction
from ..iva_ledger_apportionment import resolve_iva_ledger_binding_values
from ..modelo_bindings_invoice_iva import ScreenedInvoiceIva, screened_invoice_iva_observations
from .ledger_source_mesh_support import machine_acquisition_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BUCKET_ID = "31531531-5315-4315-8315-315315315315"
_YEARS = tuple(filing_year_envelope().years)
_BASE = Decimal("5000.00")
_CUOTA = Decimal("1050.00")

_SELF_ASSESSED_BASE = "modelo-303-iva-autorepercutido-interior-devengado-base"
_SELF_ASSESSED_CUOTA = "modelo-303-iva-autorepercutido-interior-devengado-cuota"
_DEDUCTED_CUOTA = "modelo-303-iva-autorepercutido-interior-deducible-cuota"


def _on(year: int) -> date:
    return date(year, 5, 12)


def _invoice(year: int, *, linked: tuple[str, ...] = (), authority: GovernedFactSource) -> Invoice:
    on = _on(year)
    line = InvoiceLine(
        description="Licencia anual de software",
        quantity=Decimal("1"),
        unit_price=_BASE,
        subtotal=_BASE,
        iva_rate=resolve_iva_rate_token("RATE_21", on, authority=authority),
        iva_amount=_CUOTA,
    )
    return Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "bucket_id": _BUCKET_ID,
            "kind": InvoiceKind.RECEIVED,
            "invoice_number": "INV-US-0315",
            "issued_at": on,
            "counterparty_name": "Example Software Inc.",
            "counterparty_tax_id": "US123456789",
            "counterparty_country": "US",
            "base_total": _BASE,
            "iva_total": _CUOTA,
            "grand_total": _BASE + _CUOTA,
            "currency": "EUR",
            "lines": (line,),
            "payment_status": PaymentStatus.PENDING,
            "iva_category": IvaCategory("domestic_reverse_charge"),
            "linked_transaction_ids": linked,
        },
    )


def _paying_movement() -> Transaction:
    """The bank payment, classified as a current deduction by the operator."""
    return machine_acquisition_transaction("software", provider_id="us-licence-payment").model_copy(
        update={
            "taxable_base": None,
            "iva_rate": None,
            "iva_amount": None,
            "deduction_fact_kind": IvaDeductionFactKind.from_registry("domestic_current"),
            "deduction_provenance": IvaDeductionClassificationProvenance(
                authority=IvaDeductionEvidenceAuthority.from_registry("invoice_evidence"),
                source_locator="transaction:us-licence-payment",
                evidence_digest="c" * 64,
            ),
        }
    )


def _screen(invoice: Invoice, year: int, movements: tuple[Transaction, ...]) -> ScreenedInvoiceIva:
    with bundled_indexed_authority().operation() as operation:
        return screened_invoice_iva_observations(
            (invoice,),
            bucket_id=_BUCKET_ID,
            period=Period.from_year_and_code(year, "2T"),
            linked_movements={movement.transaction_id: movement for movement in movements},
            operation=operation,
        )


def _declared(screen: ScreenedInvoiceIva, year: int) -> dict[str, Decimal]:
    revision = published_snapshot("303", filing_year=year, period="2T").revision
    with bundled_indexed_authority().operation() as operation:
        resolved = resolve_iva_ledger_binding_values(revision, screen.observations, operation=operation)
    return {str(key): value for key, value in resolved.items() if value}


@pytest.mark.parametrize("year", _YEARS)
def test_the_self_assessment_is_declared_while_the_deduction_waits_for_its_family(
    year: int, operation: GovernedFactSource
) -> None:
    invoice = _invoice(year, authority=operation)

    screen = _screen(invoice, year, ())
    declared = _declared(screen, year)

    assert declared.get(_SELF_ASSESSED_BASE) == _BASE, declared
    assert declared.get(_SELF_ASSESSED_CUOTA) == _CUOTA, declared
    assert declared.get(_DEDUCTED_CUOTA) is None, declared
    assert [withheld.invoice_id for withheld in screen.deduction_authority_missing] == [invoice.invoice_id]


@pytest.mark.parametrize("year", _YEARS)
def test_once_the_payment_states_the_family_the_cuota_is_also_deducted(
    year: int, operation: GovernedFactSource
) -> None:
    movement = _paying_movement()
    invoice = _invoice(year, linked=(movement.transaction_id,), authority=operation)

    screen = _screen(invoice, year, (movement,))
    declared = _declared(screen, year)

    assert declared.get(_SELF_ASSESSED_CUOTA) == _CUOTA, declared
    assert declared.get(_DEDUCTED_CUOTA) == _CUOTA, declared
    assert screen.deduction_authority_missing == ()
