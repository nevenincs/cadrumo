"""A review names the fields its confirm would refuse as unread, for the side it opens on."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.iva.schema import InvoiceKind
from ..evidence_draft import unread_confirm_fields
from ..invoice_draft_records import InvoiceDraft

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_READ = InvoiceDraft(
    supplier_tax_id="A00010041",
    supplier_name="Suministros Iberia SA",
    customer_tax_id="12345678Z",
    customer_name="Javier Ortega Llorens",
    invoice_number="SW-8790",
    invoice_date=date(filing_year_envelope().horizon, 9, 20).isoformat(),
    taxable_base=Decimal("100.00"),
)


def test_a_reading_that_states_every_needed_field_names_none() -> None:
    assert unread_confirm_fields(_READ, kind=InvoiceKind.RECEIVED) == ()
    assert unread_confirm_fields(_READ, kind=InvoiceKind.ISSUED) == ()


def test_the_counterparty_fields_named_are_those_of_the_side_the_review_opens_on() -> None:
    draft = _READ.model_copy(update={"supplier_tax_id": None, "supplier_name": None, "invoice_number": None})

    assert unread_confirm_fields(draft, kind=InvoiceKind.RECEIVED) == (
        "supplier_tax_id",
        "supplier_name",
        "invoice_number",
    )
    assert unread_confirm_fields(draft, kind=InvoiceKind.ISSUED) == ("invoice_number",)


def test_without_a_side_no_party_field_is_named() -> None:
    draft = _READ.model_copy(update={"supplier_tax_id": None, "customer_tax_id": None, "taxable_base": None})

    assert unread_confirm_fields(draft, kind=None) == ("taxable_base",)


def test_a_blank_name_and_an_absent_date_are_unread() -> None:
    draft = _READ.model_copy(update={"supplier_name": "  ", "invoice_date": None})

    assert unread_confirm_fields(draft, kind=InvoiceKind.RECEIVED) == ("supplier_name", "invoice_date")


def test_a_reading_names_its_own_unread_figures_but_never_the_filers_party_fields() -> None:
    draft = _READ.model_copy(update={"grand_total": None, "customer_tax_id": None})
    reported = ("grand_total", "supplier_tax_id", "supplier_name", "invoice_number")

    assert unread_confirm_fields(draft, kind=InvoiceKind.ISSUED, reading_unread=reported) == (
        "customer_tax_id",
        "grand_total",
    )
    assert unread_confirm_fields(draft, kind=InvoiceKind.RECEIVED, reading_unread=reported) == ("grand_total",)
