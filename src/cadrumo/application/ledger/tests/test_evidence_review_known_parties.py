"""A review proposes the catalogue's names for a party whose identifier the reading read."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from ....domain.invoices.models import Invoice, InvoiceLine
from ....domain.iva.schema import InvoiceKind
from ..evidence_review_known_parties import known_party_names
from ..invoice_draft_records import InvoiceDraft

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_SUPPLIER_NIF = "A00010041"
_FILER_NIF = "12345678Z"


@pytest.fixture(autouse=True)
def _authority_operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _invoice(
    number: str, *, name: str, tax_id: str | None, month: int, kind: InvoiceKind = InvoiceKind.RECEIVED
) -> Invoice:
    line = InvoiceLine(
        description="Synthetic service",
        quantity=Decimal("1"),
        unit_price=Decimal("100.00"),
        subtotal=Decimal("100.00"),
        iva_rate=IvaRate.from_registry("RATE_21"),
        iva_amount=Decimal("21.00"),
    )
    return Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "bucket_id": None,
            "kind": kind.value,
            "invoice_number": number,
            "issued_at": date(filing_year_envelope().horizon, month, 15).isoformat(),
            "counterparty_name": name,
            "counterparty_tax_id": tax_id,
            "counterparty_country": "ES",
            "base_total": "100.00",
            "iva_total": "21.00",
            "grand_total": "121.00",
            "currency": "EUR",
            "payment_status": PaymentStatus.PENDING.value,
            "lines": [line.model_dump(mode="json")],
        }
    )


def _catalogue(*invoices: Invoice) -> InvoiceCatalogue:
    return InvoiceCatalogue(invoices={invoice.invoice_id: invoice for invoice in invoices})


def test_a_read_identifier_the_catalogue_holds_proposes_its_stored_names_newest_first() -> None:
    catalogue = _catalogue(
        _invoice("SW-1", name="Proveedor Ejemplo SA", tax_id=_SUPPLIER_NIF, month=3),
        _invoice("SW-2", name="Proveedor Ejemplo, S.A.", tax_id="a-00010041", month=6),
        _invoice("SW-3", name="Proveedor Ejemplo SA", tax_id=_SUPPLIER_NIF, month=9),
        _invoice("OT-1", name="Otra Empresa SL", tax_id="B00010157", month=10),
    )
    draft = InvoiceDraft(supplier_tax_id=_SUPPLIER_NIF, supplier_name="Ejemplo SA", customer_tax_id=_FILER_NIF)

    proposal = known_party_names(catalogue, draft)

    assert proposal is not None
    assert proposal.supplier == ("Proveedor Ejemplo SA", "Proveedor Ejemplo, S.A.")
    assert proposal.customer == ()
    # The proposal is served beside the reading; the draft keeps what the page printed.
    assert draft.supplier_name == "Ejemplo SA"


def test_a_party_named_on_an_issued_invoice_is_proposed_for_the_customer_side() -> None:
    catalogue = _catalogue(
        _invoice("F-1", name="Cliente Ejemplo SL", tax_id="B00010157", month=4, kind=InvoiceKind.ISSUED),
    )
    draft = InvoiceDraft(supplier_tax_id=_FILER_NIF, customer_tax_id="B00010157")

    proposal = known_party_names(catalogue, draft)

    assert proposal is not None
    assert proposal.supplier == ()
    assert proposal.customer == ("Cliente Ejemplo SL",)


@pytest.mark.parametrize(
    "draft",
    (
        InvoiceDraft(supplier_name="Proveedor Ejemplo SA"),
        InvoiceDraft(supplier_tax_id="B00010157", supplier_name="Proveedor Ejemplo SA"),
    ),
    ids=("no_identifier_read", "identifier_not_in_catalogue"),
)
def test_no_identifier_match_proposes_nothing_even_when_the_name_matches(draft: InvoiceDraft) -> None:
    catalogue = _catalogue(
        _invoice("SW-1", name="Proveedor Ejemplo SA", tax_id=_SUPPLIER_NIF, month=3),
        _invoice("SW-2", name="Proveedor Ejemplo SA", tax_id="12345678Z", month=4),
    )

    assert known_party_names(catalogue, draft) is None
