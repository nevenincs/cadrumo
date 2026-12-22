"""A supply the place-of-supply rules locate abroad is declared in the box for it.

A service to a business customer established outside the Union is located
where that customer is (LIVA art. 69.Uno.1.º), so it is not subject in Spain.
The Modelo 303 instructions still ask for its amount: box 120, "Operaciones no
sujetas por reglas de localización (excepto las incluidas en la casilla 123)",
and the Modelo 390 asks for the year's in box 110. The ledger classified such a
sale as ``operacion_no_sujeta`` and no binding selected it, so the calculation
reported it as reaching no box.

Box 123 holds the not-subject operations declared through a one-stop-shop
scheme, so a row declared under one stays out of box 120. LIVA art. 7
operations are a separate category and stay out as well.

Oracle, at every supported year: two invoices to a business customer
established outside the Union, with bases 1.234,50 and 2.765,25, declare
3.999,75 in box 120 of the quarter and in box 110 of the year, through the typed source mesh and each year's published
bindings. No mocks, stubs, skips or xfail.

An invoice for either supply prints its lines at the not-subject slot, which
carries no rate tier. That slot declares the same base in the same box as the
exempt slot does, and an intra-Community service reaches box 59 from it. A sale
to a customer abroad recorded as an art. 7 operation reaches no box, so the
calculation names the invoice.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.period import Period
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from ....domain.invoices.models import Invoice, InvoiceLine
from ....domain.iva.classification import TransactionKind
from ....domain.iva.oss import OssIossRegime
from ....domain.iva.schema import InvoiceKind, IvaCategory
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
_BASES = (Decimal("1234.50"), Decimal("2765.25"))
_TOTAL = Decimal("3999.75")

_BOX_120 = "modelo-303-casilla-120-no-sujetas-reglas-localizacion-base"
_BOX_110 = "modelo-390-volumen-no-sujetas-reglas-localizacion-base"
_BOX_59 = "modelo-303-casilla-59-entregas-intracomunitarias-base"
_SLOTS = ("EXEMPT", "NOT_SUBJECT")


def _issued(
    number: str,
    *,
    on: date,
    base: Decimal,
    category: str,
    country: str = "GB",
    tax_id: str = "GB123456789",
    one_stop_shop: tuple[str, str] | None = None,
    slot: str = "EXEMPT",
) -> Invoice:
    line = InvoiceLine(
        description="Servicios de consultoría",
        quantity=Decimal("1"),
        unit_price=base,
        subtotal=base,
        iva_rate=IvaRate.from_registry(slot),
        iva_amount=Decimal("0"),
    )
    payload: dict[str, object] = {
        "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
        "bucket_id": BUCKET_ID,
        "kind": InvoiceKind.ISSUED,
        "invoice_number": number,
        "issued_at": on,
        "counterparty_name": "Example Customer",
        "counterparty_tax_id": tax_id,
        "counterparty_country": country,
        "base_total": base,
        "iva_total": Decimal("0"),
        "grand_total": base,
        "currency": "EUR",
        "lines": (line,),
        "payment_status": PaymentStatus.PAID,
        "iva_category": IvaCategory(category),
    }
    if one_stop_shop is not None:
        regime, kind = one_stop_shop
        payload["oss_ioss_regime"] = OssIossRegime(regime)
        payload["oss_transaction_kind"] = TransactionKind(kind)
    return Invoice.model_validate(payload)


def _uk_business_services(year: int, *, slot: str = "EXEMPT") -> tuple[Invoice, ...]:
    return tuple(
        _issued(f"F-{index}", on=date(year, 8, 12 + index), base=base, category="operacion_no_sujeta", slot=slot)
        for index, base in enumerate(_BASES)
    )


def _resolve(year: int, modelo: str, period: str, invoices: tuple[Invoice, ...]) -> CalculationSourceResolution:
    invoice_repository = InMemoryInvoiceCatalogueRepository()
    with bundled_indexed_authority().operation() as operation:
        invoice_repository.save(
            InvoiceCatalogue(invoices={invoice.invoice_id: invoice for invoice in invoices}), operation=operation
        )
        return ledger_iva_resolver(
            transaction_repository=InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID),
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


@pytest.mark.parametrize("slot", _SLOTS)
@pytest.mark.parametrize("year", _YEARS)
def test_services_to_a_business_outside_the_union_reach_box_120(year: int, slot: str) -> None:
    resolution = _resolve(year, "303", "3T", _uk_business_services(year, slot=slot))

    assert _value(resolution, _BOX_120) == _TOTAL, resolution.binding_values


@pytest.mark.parametrize("slot", _SLOTS)
@pytest.mark.parametrize("year", _YEARS)
def test_the_year_declares_them_in_box_110(year: int, slot: str) -> None:
    resolution = _resolve(year, "390", "0A", _uk_business_services(year, slot=slot))

    assert _value(resolution, _BOX_110) == _TOTAL, resolution.binding_values


@pytest.mark.parametrize("year", _YEARS)
def test_a_one_stop_shop_operation_stays_out_of_box_120(year: int) -> None:
    """Box 123 takes it; box 120 excludes it by name."""
    declared = _issued(
        "OSS-1",
        on=date(year, 8, 20),
        base=Decimal("300.00"),
        category="operacion_no_sujeta",
        country="DE",
        tax_id="DE345678901",
        one_stop_shop=("union_scheme", "oss_union_services"),
    )

    resolution = _resolve(year, "303", "3T", (*_uk_business_services(year), declared))

    assert _value(resolution, _BOX_120) == _TOTAL, resolution.binding_values


@pytest.mark.parametrize("year", _YEARS)
def test_an_art_7_operation_is_not_a_place_of_supply_one(year: int) -> None:
    domestic = _issued(
        "ART7-1",
        on=date(year, 8, 21),
        base=Decimal("900.00"),
        category="domestic_not_subject",
        country="ES",
        tax_id="B12345674",
    )

    resolution = _resolve(year, "303", "3T", (domestic,))

    assert _value(resolution, _BOX_120) == Decimal("0"), resolution.binding_values


@pytest.mark.parametrize("slot", _SLOTS)
@pytest.mark.parametrize("year", _YEARS)
def test_an_intra_community_service_reaches_box_59(year: int, slot: str) -> None:
    """Modelo 349 declares the same supply, so the return cannot leave it out."""
    service = _issued(
        "EU-1",
        on=date(year, 8, 22),
        base=Decimal("640.10"),
        category="intra_community_service_supply",
        country="DE",
        tax_id="DE345678901",
        slot=slot,
    )

    resolution = _resolve(year, "303", "3T", (service,))

    assert _value(resolution, _BOX_59) == Decimal("640.10"), resolution.binding_values


def _abroad_notes(resolution: CalculationSourceResolution) -> list[tuple[str | None, str]]:
    return [
        (diagnostic.source_ref, diagnostic.fact.sentence.value)
        for diagnostic in resolution.diagnostics
        if diagnostic.reason == "ledger_movement_incomplete" and diagnostic.fact is not None
    ]


@pytest.mark.parametrize("year", _YEARS)
def test_a_sale_abroad_recorded_as_an_art_7_operation_is_named(year: int) -> None:
    sale = _issued(
        "ART7-GB",
        on=date(year, 8, 23),
        base=Decimal("900.00"),
        category="domestic_not_subject",
        slot="NOT_SUBJECT",
    )

    resolution = _resolve(year, "303", "3T", (sale,))

    assert _value(resolution, _BOX_120) == Decimal("0"), resolution.binding_values
    assert _abroad_notes(resolution) == [(f"invoice:{sale.invoice_id}", "invoice_not_subject_customer_abroad")]


@pytest.mark.parametrize("year", _YEARS)
def test_a_domestic_art_7_operation_raises_no_note_about_its_customer(year: int) -> None:
    domestic = _issued(
        "ART7-ES",
        on=date(year, 8, 24),
        base=Decimal("900.00"),
        category="domestic_not_subject",
        country="ES",
        tax_id="B12345674",
        slot="NOT_SUBJECT",
    )

    assert _abroad_notes(_resolve(year, "303", "3T", (domestic,))) == []
