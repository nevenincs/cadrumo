"""A service to a business identified in another Member State is an intra-community service in box 59.

LIVA art. 69.Uno.1.º locates a service supplied to a business where the
recipient is established, so a service to a business identified in another
Member State is not supplied in Spain. Modelo 303 declares it in box 59 with the
intra-community supplies, "el importe de las prestaciones de servicios
intracomunitarias", and box 120 leaves it out: "Las prestaciones de servicios
no sujetas, excepto las prestaciones de servicios intracomunitarias, incluidas
en la casilla 59". Classification rule R12 therefore names it an
intra-community service supply, and its base reaches box 59 and never box 120.

Oracle, at every supported year: a 2.000,00 service to a business identified in
Germany classifies through R12 as ``intra_community_service_supply``, and the
issued invoice declaring that category puts 2.000,00 in box 59 and nothing in
box 120. No mocks, stubs, skips or xfail.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.eu_member_state_catalogue import require_eu_member_state
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import IvaRate, PaymentStatus, invoice_class_ordinaria
from ....domain.invoices.models import Invoice, InvoiceLine
from ....domain.iva.classification import (
    CustomerTaxStatus,
    IvaInvoiceClassificationCriteria,
    TransactionKind,
    classify_iva,
    resolve_iva_classification_inputs,
)
from ....domain.iva.schema import InvoiceKind, IvaCategory, IvaTerritorialScope
from ....domain.transactions.models import TransactionCatalogue
from ..source_mesh import CalculationSourceContext, CalculationSourceResolution
from .ledger_source_mesh_support import (
    BUCKET_ID,
    InMemoryInvoiceCatalogueRepository,
    InMemoryTransactionCatalogueRepository,
    empty_prorrata_repository,
    ledger_iva_resolver,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEARS = tuple(filing_year_envelope().years)
_BASE = Decimal("2000.00")
_BOX_59 = "modelo-303-casilla-59-entregas-intracomunitarias-base"
_BOX_120 = "modelo-303-casilla-120-no-sujetas-reglas-localizacion-base"


def _classified_category(on: date, operation: PinnedAuthorityOperation) -> IvaCategory:
    criteria = IvaInvoiceClassificationCriteria(
        transaction_date=on,
        issuer_residency=IvaTerritorialScope.from_registry("es_mainland"),
        customer_residency=IvaTerritorialScope.from_registry("eu_member"),
        customer_identification_state=require_eu_member_state("DE", authority=operation),
        customer_tax_status=CustomerTaxStatus.from_registry("b2b_iva_registered"),
        kind=TransactionKind("services_general"),
        direction=InvoiceKind.ISSUED,
    )
    inputs = resolve_iva_classification_inputs(effective_date=on, operation=operation)
    result = classify_iva(
        criteria,
        rules=inputs.rules,
        rate_categories=inputs.rate_categories,
        rate_territories=inputs.rate_territories,
        operation=operation,
    )
    assert result.matched_rule_id == "R12_services_b2b_eu_outbound", result
    return result.category


def _service_invoice(on: date, category: IvaCategory, operation: PinnedAuthorityOperation) -> Invoice:
    line = InvoiceLine(
        description="Consultoría",
        quantity=Decimal("1"),
        unit_price=_BASE,
        subtotal=_BASE,
        iva_rate=IvaRate.from_registry("EXEMPT"),
        iva_amount=Decimal("0"),
    )
    return Invoice.model_validate(
        {
            "bucket_id": BUCKET_ID,
            "kind": InvoiceKind.ISSUED,
            "invoice_number": "SRV-1",
            "issued_at": on,
            "counterparty_name": "Example Client GmbH",
            "counterparty_country": "DE",
            "counterparty_tax_id": "DE345678901",
            "counterparty_identification_state": require_eu_member_state("DE", authority=operation),
            "base_total": _BASE,
            "iva_total": Decimal("0"),
            "grand_total": _BASE,
            "currency": "EUR",
            "lines": (line,),
            "payment_status": PaymentStatus.PAID,
            "iva_category": category,
            "invoice_class": invoice_class_ordinaria(authority=operation),
        }
    )


def _resolve(year: int, invoice: Invoice, *, operation: PinnedAuthorityOperation) -> CalculationSourceResolution:
    invoice_repository = InMemoryInvoiceCatalogueRepository()
    invoice_repository.save(InvoiceCatalogue(invoices={invoice.invoice_id: invoice}), operation=operation)
    transaction_repository = InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID)
    transaction_repository.save(TransactionCatalogue.from_transactions((), authority=operation), operation=operation)
    with bundled_indexed_authority().operation() as operation:
        return ledger_iva_resolver(
            transaction_repository=transaction_repository,
            invoice_repository=invoice_repository,
            prorrata_register_repository=empty_prorrata_repository(),
        ).resolve(
            CalculationSourceContext(
                bucket_id=BUCKET_ID,
                modelo="303",
                filing_year=year,
                period=Period.from_year_and_code(year, "2T"),
                revision=published_snapshot("303", filing_year=year, period="2T").revision,
                operation=operation,
            ),
        )


@pytest.mark.parametrize("year", _YEARS)
def test_the_service_is_an_intra_community_supply_declared_in_box_59(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    on = date(year, 5, 12)
    category = _classified_category(on, operation)
    resolution = _resolve(year, _service_invoice(on, category, operation), operation=operation)

    assert category == IvaCategory("intra_community_service_supply")
    assert resolution.binding_values.get(_BOX_59, Decimal("0")) == _BASE, resolution.binding_values
    assert resolution.binding_values.get(_BOX_120, Decimal("0")) == Decimal("0"), resolution.binding_values
