"""An issued invoice whose lines are not subject to IVA passes the period's IVA screen.

A service supplied to a client outside Spain is stored as an issued invoice that
declares its category and prints its lines at the not-subject slot. The screen
reached the standard-case line classifier for such a line, which has no rate
tier to classify it by and refused it, so every check, preflight and readiness
of a period holding one such invoice failed without naming it.

A supply the place-of-supply rules locate abroad still declares its base, so its
line yields one observation; an art. 7 operation reaches no box and yields none.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices.enums import IvaRate
from ....domain.invoices.models import Invoice, InvoiceLine
from ....domain.iva.schema import InvoiceKind, IvaCategory
from ...exchange_rate_provider import exchange_rate_provider
from ...invoices.catalogue_creation import build_catalogue_invoice
from ..modelo_bindings_invoice_iva import screened_invoice_line_observations

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET = "77777777-7777-4777-8777-777777777777"


def _supported_years() -> tuple[int, ...]:
    envelope = filing_year_envelope()
    return tuple(range(envelope.floor, envelope.horizon + 1))


@pytest.mark.parametrize("year", _supported_years())
@pytest.mark.parametrize(
    ("category", "declared_bases"),
    [
        (IvaCategory("domestic_not_subject"), []),
        (IvaCategory("operacion_no_sujeta"), [Decimal("2101.28")]),
    ],
)
def test_an_issued_not_subject_invoice_screens_without_a_refusal(
    year: int, category: IvaCategory, declared_bases: list[Decimal]
) -> None:
    issued_at = date(year, 8, 1)
    with bundled_indexed_authority().operation() as operation:
        invoice: Invoice = build_catalogue_invoice(
            bucket_id=_BUCKET,
            kind=InvoiceKind.ISSUED,
            counterparty_name="Client Ltd",
            counterparty_tax_id="GB123456789",
            counterparty_country="GB",
            invoice_number=f"NS-{year}-1",
            issued_at=issued_at,
            currency="EUR",
            iva_category=category,
            lines=[
                InvoiceLine(
                    description="Animation services",
                    quantity=Decimal("1"),
                    unit_price=Decimal("2101.28"),
                    subtotal=Decimal("2101.28"),
                    iva_rate=IvaRate.from_registry("NOT_SUBJECT"),
                    iva_amount=Decimal("0"),
                )
            ],
            rate_provider=exchange_rate_provider(),
            operation=operation,
        )

        observations = screened_invoice_line_observations(
            invoice, devengo_date=issued_at, deduction_authority=None, operation=operation
        )

    assert [observation.base_amount for observation in observations] == declared_bases
    assert all(observation.iva_amount == Decimal("0") for observation in observations)
