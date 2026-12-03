"""A distance sale dispatched from Spain is located by the seller's LIVA art. 73 position.

LIVA art. 68.Tres.b) keeps in the TAI an intra-community distance sale of goods
dispatched from here by a seller established only here "que no se haya superado
el límite previsto en el artículo 73 de esta Ley, ni se haya ejercitado la
opción de tributación en destino". Otherwise art. 68.Cuatro locates it in the
Member State of arrival, so it is not subject here and Modelo 303 declares its
base in box 120. Art. 73 fixes the limit at 10.000 euros, read here from the
dated registry value rather than written into the test.

Oracle, at every supported year, for a synthetic 1.000,00 sale to a consumer in
France:

- below the limit, no option: taxed in Spain at the general rate, 1.000,00 base
  and 210,00 cuota in the repercutido general boxes, nothing in box 120;
- limit exceeded, or option exercised: not subject, 1.000,00 in box 120 and no
  Spanish cuota;
- either fact unstated: held, with one missing input naming the art. 73 facts
  and quoting the registry limit; no category is reached.

No mocks, stubs, skips or xfail.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ....core.classifier_input_source import ClassifierInputSource
from ....core.decimal.formatting import format_decimal
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import IvaRate, PaymentStatus, invoice_class_simplificada
from ....domain.invoices.models import Invoice, InvoiceLine
from ....domain.iva.classification import CustomerTaxStatus, DistanceSalePlace, distance_sale_place
from ....domain.iva.schema import InvoiceKind, IvaCategory, IvaRateKind, IvaTerritorialScope
from ....domain.iva.supply_nature import SupplyNature
from ....domain.transactions.models import TransactionCatalogue
from ...ledger.classification_assembly import (
    ClassificationAssembly,
    DeclaredFact,
    DeclaredFacts,
    assemble_classification_criteria,
    classify_from_assembled_criteria,
    distance_sales_threshold,
)
from ...ledger.classifier_inputs import ClassifierInputs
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
_BASE = Decimal("1000.00")
_CUOTA = Decimal("210.00")
_BOX_120 = "modelo-303-casilla-120-no-sujetas-reglas-localizacion-base"
_GENERAL_BASE = "modelo-303-iva-repercutido-general-base"
_GENERAL_CUOTA = "modelo-303-iva-repercutido-general-cuota"

#: (threshold exceeded, destination option) -> where art. 68 places the sale.
_STATED: dict[str, tuple[bool, bool, DistanceSalePlace]] = {
    "below-limit-no-option": (False, False, DistanceSalePlace.IN_SPAIN),
    "limit-exceeded": (True, False, DistanceSalePlace.AT_DESTINATION),
    "option-exercised": (False, True, DistanceSalePlace.AT_DESTINATION),
}
_UNSTATED: dict[str, tuple[bool | None, bool | None]] = {
    "nothing-stated": (None, None),
    "option-unstated": (False, None),
    "limit-unstated": (None, False),
}


def _assemble(on: date, place: DistanceSalePlace | None, operation: PinnedAuthorityOperation) -> ClassificationAssembly:
    profile = ClassifierInputSource.PROFILE_AUTHORITY
    return assemble_classification_criteria(
        operation=operation,
        transaction_date=on,
        direction=InvoiceKind.ISSUED,
        inputs=ClassifierInputs(),
        declared=DeclaredFacts(
            supply_nature=DeclaredFact(value=SupplyNature.GOODS, source=ClassifierInputSource.OPERATOR_ASSERTION),
            customer_tax_status=DeclaredFact(
                value=CustomerTaxStatus.from_registry("b2c_consumer"),
                source=ClassifierInputSource.OPERATOR_ASSERTION,
            ),
            issuer_scope=DeclaredFact(value=IvaTerritorialScope.from_registry("es_mainland"), source=profile),
            customer_scope=DeclaredFact(
                value=IvaTerritorialScope.from_registry("eu_member"),
                source=ClassifierInputSource.DOCUMENT_EVIDENCE,
            ),
            distance_sale_place=None if place is None else DeclaredFact(value=place, source=profile),
        ),
        rate_tier=IvaRateKind("general"),
    )


def _sale(on: date, category: IvaCategory, *, taxed_here: bool) -> Invoice:
    cuota = _CUOTA if taxed_here else Decimal("0")
    line = InvoiceLine(
        description="Lámpara de mesa",
        quantity=Decimal("1"),
        unit_price=_BASE,
        subtotal=_BASE,
        iva_rate=IvaRate.from_registry("RATE_21" if taxed_here else "EXEMPT"),
        iva_amount=cuota,
    )
    return Invoice.model_validate(
        {
            "bucket_id": BUCKET_ID,
            "kind": InvoiceKind.ISSUED,
            "invoice_number": "VD-1",
            # A consumer has no tax identifier to print, so the sale is a factura simplificada.
            "invoice_class": invoice_class_simplificada(),
            "issued_at": on,
            "counterparty_name": "Consumidor final",
            "counterparty_country": "FR",
            "base_total": _BASE,
            "iva_total": cuota,
            "grand_total": _BASE + cuota,
            "currency": "EUR",
            "lines": (line,),
            "payment_status": PaymentStatus.PAID,
            "iva_category": category,
        }
    )


def _resolve(year: int, invoice: Invoice) -> CalculationSourceResolution:
    invoice_repository = InMemoryInvoiceCatalogueRepository()
    invoice_repository.save(InvoiceCatalogue(invoices={invoice.invoice_id: invoice}))
    transaction_repository = InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID)
    transaction_repository.save(TransactionCatalogue.from_transactions(()))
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
        ),
    )


def _value(resolution: CalculationSourceResolution, binding: str) -> Decimal:
    return resolution.binding_values.get(binding, Decimal("0"))


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("case", sorted(_STATED))
def test_a_stated_art_73_position_places_the_sale_and_its_boxes(
    year: int, case: str, operation: PinnedAuthorityOperation
) -> None:
    exceeded, option, expected_place = _STATED[case]
    on = date(year, 5, 12)
    place = distance_sale_place(threshold_exceeded=exceeded, destination_option=option)
    assembly = _assemble(on, place, operation)
    result = classify_from_assembled_criteria(assembly, operation=operation)

    assert place is expected_place
    assert assembly.missing == (), assembly.missing
    assert result is not None
    taxed_here = expected_place is DistanceSalePlace.IN_SPAIN
    if taxed_here:
        assert result.matched_rule_id == "R14_distance_sales_b2c_in_spain", result
        assert result.category == IvaCategory("domestic_general"), result
    else:
        assert result.matched_rule_id == "R15_distance_sales_b2c", result
        assert result.category == IvaCategory("operacion_no_sujeta"), result

    quarter = _resolve(year, _sale(on, result.category, taxed_here=taxed_here))

    if taxed_here:
        assert _value(quarter, _GENERAL_BASE) == _BASE, quarter.binding_values
        assert _value(quarter, _GENERAL_CUOTA) == _CUOTA, quarter.binding_values
        assert _value(quarter, _BOX_120) == Decimal("0"), quarter.binding_values
    else:
        assert _value(quarter, _BOX_120) == _BASE, quarter.binding_values
        assert _value(quarter, _GENERAL_BASE) == Decimal("0"), quarter.binding_values
        assert _value(quarter, _GENERAL_CUOTA) == Decimal("0"), quarter.binding_values


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("case", sorted(_UNSTATED))
def test_an_unstated_art_73_position_holds_the_sale_with_a_named_reason(
    year: int, case: str, operation: PinnedAuthorityOperation
) -> None:
    exceeded, option = _UNSTATED[case]
    on = date(year, 5, 12)
    place = distance_sale_place(threshold_exceeded=exceeded, destination_option=option)
    assembly = _assemble(on, place, operation)

    assert place is None
    assert assembly.criteria is None
    assert classify_from_assembled_criteria(assembly, operation=operation) is None
    assert [gap.field for gap in assembly.missing] == ["distance_sale_place"], assembly.missing
    threshold = format_decimal(distance_sales_threshold(on=on, operation=operation), normalize=True)
    assert threshold in assembly.missing[0].reason, assembly.missing[0]
