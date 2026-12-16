"""A one-stop-shop line at a destination-state rate is declared by its regime, never by a Spanish rate.

A supply under a one-stop-shop scheme is not subject to Spanish IVA by the
place-of-supply rules (LIVA arts. 68 and 70) and is taxed in the Member State
of consumption at that state's rate (art. 163 octiesdecies). Modelo 303 box 123
declares its base ("Operaciones no sujetas por reglas de localización acogidas
a los regímenes especiales de ventanilla única"), and Modelo 390 box 126 does
over the year. The tax the line charges is the destination state's, so it is
never a Spanish cuota: no repercutido box receives it, whatever rate it is
printed at.

Oracle, at every supported year: a Union-scheme invoice line with base 500,00
charging 19 % (95,00) declares 500,00 in box 123 and box 126 and nothing in
box 120 or the Spanish repercutido bases and cuotas, whichever Spanish slot
the line is entered on. No mocks, stubs, skips or xfail.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from ....domain.invoices.models import Invoice, InvoiceLine
from ....domain.iva.classification import TransactionKind
from ....domain.iva.oss import OssIossRegime
from ....domain.iva.schema import InvoiceKind, IvaCategory, IvaRateKind
from ....domain.transactions.models import TransactionCatalogue
from ..source_mesh import CalculationSourceContext, CalculationSourceResolution
from .ledger_source_mesh_support import (
    BUCKET_ID,
    InMemoryInvoiceCatalogueRepository,
    InMemoryTransactionCatalogueRepository,
    empty_prorrata_repository,
    ledger_iva_resolver,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_YEARS = tuple(filing_year_envelope().years)
_BASE = Decimal("500.00")
_DESTINATION_IVA_AMOUNT = Decimal("95.00")

_BOX_120 = "modelo-303-casilla-120-no-sujetas-reglas-localizacion-base"
_BOX_123 = "modelo-303-casilla-123-no-sujetas-ventanilla-unica-base"
_SPANISH_GENERAL = tuple(
    f"modelo-303-iva-repercutido-{tier}-{fact}" for tier in ("general", "reducido") for fact in ("base", "cuota")
)
_BOX_126 = "modelo-390-volumen-oss-no-sujetas-localizacion-base"
_ANNUAL_SPANISH_GENERAL = ("modelo-390-iva-repercutido-general-base", "modelo-390-iva-repercutido-general-cuota")

# A destination rate has no Spanish slot, so the line names its destination
# tier and sits on whichever Spanish slot was picked; neither slot may decide
# where the base goes.
_ENTRIES = {
    "general-slot": ("RATE_21", IvaRateKind("general")),
    "reduced-slot": ("RATE_10", IvaRateKind("general")),
}


def _sale_at_nineteen_percent(year: int, slot: str, tier: IvaRateKind) -> Invoice:
    line = InvoiceLine(
        description="Licencia de software",
        quantity=Decimal("1"),
        unit_price=_BASE,
        subtotal=_BASE,
        iva_rate=IvaRate.from_registry(slot),
        oss_rate_kind=tier,
        iva_amount=_DESTINATION_IVA_AMOUNT,
    )
    return Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "bucket_id": BUCKET_ID,
            "kind": InvoiceKind.ISSUED,
            "invoice_number": "OSS-19",
            "issued_at": date(year, 8, 20),
            "counterparty_name": "Example Consumer",
            "counterparty_country": "DE",
            "counterparty_tax_id": "DE345678901",
            "base_total": _BASE,
            "iva_total": _DESTINATION_IVA_AMOUNT,
            "grand_total": _BASE + _DESTINATION_IVA_AMOUNT,
            "currency": "EUR",
            "lines": (line,),
            "payment_status": PaymentStatus.PAID,
            "iva_category": IvaCategory("operacion_no_sujeta"),
            "oss_ioss_regime": OssIossRegime("union_scheme"),
            "oss_transaction_kind": TransactionKind("oss_union_services"),
        }
    )


def _resolve(
    year: int, modelo: str, period: str, invoice: Invoice, *, operation: PinnedAuthorityOperation
) -> CalculationSourceResolution:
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
                modelo=modelo,
                filing_year=year,
                period=Period.from_year_and_code(year, period),
                revision=published_snapshot(modelo, filing_year=year, period=period).revision,
                operation=operation,
            ),
        )


def _value(resolution: CalculationSourceResolution, binding: str) -> Decimal:
    return resolution.binding_values.get(binding, Decimal("0"))


@pytest.mark.parametrize("entry", sorted(_ENTRIES))
@pytest.mark.parametrize("year", _YEARS)
def test_the_base_reaches_box_123_and_box_126_and_no_spanish_cuota(
    year: int, entry: str, operation: PinnedAuthorityOperation
) -> None:
    slot, tier = _ENTRIES[entry]
    invoice = _sale_at_nineteen_percent(year, slot, tier)
    quarter = _resolve(year, "303", "3T", invoice, operation=operation)
    annual = _resolve(year, "390", "0A", invoice, operation=operation)

    assert _value(quarter, _BOX_123) == _BASE, quarter.binding_values
    assert _value(quarter, _BOX_120) == Decimal("0"), quarter.binding_values
    for binding in _SPANISH_GENERAL:
        assert _value(quarter, binding) == Decimal("0"), (binding, quarter.binding_values)
    assert _value(annual, _BOX_126) == _BASE, annual.binding_values
    for binding in _ANNUAL_SPANISH_GENERAL:
        assert _value(annual, binding) == Decimal("0"), (binding, annual.binding_values)
