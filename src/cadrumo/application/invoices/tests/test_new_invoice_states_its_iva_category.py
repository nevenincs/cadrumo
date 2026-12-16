"""A new invoice states its IVA category before it is added, and the category decides its regime.

No line fact places an operation: a 21 % slot reads the same for a peninsula
sale and for one the law places in Canarias, Ceuta or Melilla, and an invoice
without a category is counted under no regime. So the draft names the category
as a requirement, the add refuses an invoice without one, and an invoice added
with the ordinary domestic category reaches the Modelo 303 screen. A stated
``unknown`` category is still recorded and still held back by the screen.

Real-behaviour: the real preview, the add's own wire decoding and builder, and
the real Modelo 303 invoice screen over the pinned authority, for every year of
the registry envelope. No mocks.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.authority_lease_support import private_authority_lease
from ....domain.invoices.errors import InvoiceValidationError
from ....domain.invoices.models import Invoice
from ...aggregation.modelo_bindings_invoice_iva import ScreenedInvoiceIva, screened_invoice_iva_observations
from ..catalogue_add_contracts import InvoiceAddRequest
from ..catalogue_add_operation import build_invoice_from_add_request, invoice_add_lease, prepare_invoice_add
from ..figures_preview_contracts import InvoiceFiguresPreviewRequest, InvoiceFiguresPreviewResult
from ..figures_preview_operation import preview_invoice_figures
from .catalogue_creation_fakes import in_memory_catalogue_creation_ports
from .figures_preview_support import PROFILE, NoRate, preview_draft, preview_line

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEARS = tuple(filing_year_envelope().years)
#: One line of 1 x 1000.00 at 21 %: a base of 1000.00 and a cuota of 210.00.
_BASE = Decimal("1000.00")
_CUOTA = Decimal("210.00")


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with private_authority_lease() as leased:
        yield leased


def _draft(year: int, **overrides: object) -> InvoiceFiguresPreviewRequest:
    """A peninsula sale of one service at 21 %, as the new-invoice form sends it."""
    return preview_draft(
        preview_line(unit_price=str(_BASE)),
        issued_at=date(year, 5, 12),
        **overrides,
    )


def _add_body(draft: InvoiceFiguresPreviewRequest, answer: InvoiceFiguresPreviewResult) -> InvoiceAddRequest:
    """The add request the form sends for the draft, with the figures the preview served."""
    body = draft.model_dump(mode="json", exclude={"printed_total", "base_total", "stored"})
    for raw, result in zip(body["lines"], answer.lines, strict=True):
        raw.pop("key")
        assert result.subtotal.computed is not None
        assert result.iva_amount.computed is not None
        raw["subtotal"] = {"decimal": result.subtotal.computed.decimal}
        raw["iva_amount"] = {"decimal": result.iva_amount.computed.decimal}
    return InvoiceAddRequest.model_validate_json(json.dumps(body))


def _added(payload: InvoiceAddRequest, operation: PinnedAuthorityOperation) -> Invoice:
    invoice, _advisory = build_invoice_from_add_request(
        payload=payload,
        business_premises_lease=invoice_add_lease(payload, authority_operation=operation),
        profile=str(PROFILE),
        authority_operation=operation,
        rate_provider=NoRate(),
    )
    return invoice


def _screen(invoice: Invoice, year: int, operation: PinnedAuthorityOperation) -> ScreenedInvoiceIva:
    return screened_invoice_iva_observations(
        (invoice,),
        bucket_id=str(PROFILE),
        period=Period.from_year_and_code(year, "2T"),
        linked_movements={},
        operation=operation,
    )


@pytest.mark.parametrize("year", _YEARS)
def test_a_draft_without_a_category_is_incomplete_on_that_field(year: int, operation: PinnedAuthorityOperation) -> None:
    answer = preview_invoice_figures(_draft(year, iva_category=None), operation=operation, rate_provider=NoRate())

    assert "iva_category" in answer.required_fields
    assert answer.missing_fields == ("iva_category",)
    assert answer.verdict == "incomplete"
    assert answer.invoice_id is None


@pytest.mark.parametrize("year", _YEARS)
def test_the_add_refuses_an_invoice_without_a_category(year: int, operation: PinnedAuthorityOperation) -> None:
    stated = _draft(year)
    answer = preview_invoice_figures(stated, operation=operation, rate_provider=NoRate())
    payload = _add_body(stated, answer).model_copy(update={"iva_category": None})
    ports = in_memory_catalogue_creation_ports()

    with pytest.raises(InvoiceValidationError) as refused:
        prepare_invoice_add(
            factory=lambda *, bucket_id, operation: ports,
            payload=payload,
            profile=str(PROFILE),
            authority_operation=operation,
        )
    assert refused.value.translated_message == "application.invoices.add.errors.iva_category_required"
    assert len(ports.invoice_repository.load()) == 0


@pytest.mark.parametrize("year", _YEARS)
def test_a_domestic_sale_added_with_its_category_counts_in_its_regime(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    draft = _draft(year, iva_category="domestic_general")
    answer = preview_invoice_figures(draft, operation=operation, rate_provider=NoRate())
    assert answer.verdict == "would_accept"

    invoice = _added(_add_body(draft, answer), operation)
    screened = _screen(invoice, year, operation)

    assert invoice.invoice_id == answer.invoice_id
    assert screened.invoice_ids == (invoice.invoice_id,)
    assert [(observation.base_amount, observation.iva_amount) for observation in screened.observations] == [
        (_BASE, _CUOTA)
    ]
    assert screened.iva_category_unresolved == ()


@pytest.mark.parametrize("year", _YEARS)
def test_a_stated_unknown_category_is_recorded_and_still_held_back(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    draft = _draft(year, iva_category="unknown")
    answer = preview_invoice_figures(draft, operation=operation, rate_provider=NoRate())
    assert answer.verdict == "would_accept"

    invoice = _added(_add_body(draft, answer), operation)
    screened = _screen(invoice, year, operation)

    assert screened.observations == ()
    assert screened.iva_category_unresolved == (invoice,)
