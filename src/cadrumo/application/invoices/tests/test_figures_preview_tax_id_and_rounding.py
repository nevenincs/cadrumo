"""When the preview asks for a counterparty tax id, which ids it reads, and how far a printed cuota may round.

Each case goes through the real preview, whose complete-draft verdict is the add path's own.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authority_lease_support import private_authority_lease
from ....domain.invoices.figures import FigureFindingCode
from ....domain.invoices.rule_findings import InvoiceRuleFindingCode
from ....domain.iva.schema import InvoiceKind
from ..figures_preview_contracts import InvoiceFiguresPreviewLine, InvoiceFiguresPreviewResult
from ..figures_preview_operation import preview_invoice_figures
from .figures_preview_support import NoRate, preview_draft, preview_line

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with private_authority_lease() as leased:
        yield leased


def _codes(answer: InvoiceFiguresPreviewResult) -> set[str]:
    return {finding.code.value for finding in answer.rule_findings} | {
        finding.code.value for finding in answer.findings if finding.severity.value == "refusal"
    }


def _not_subject_line() -> InvoiceFiguresPreviewLine:
    return preview_line(quantity="1", unit_price="100.00", iva_rate="NOT_SUBJECT", subtotal="100.00", iva_amount="0")


def test_a_foreign_supplier_under_reverse_charge_needs_no_printed_tax_id(operation: PinnedAuthorityOperation) -> None:
    answer = preview_invoice_figures(
        preview_draft(
            preview_line(iva_rate="RATE_0", subtotal="100.00", iva_amount="0"),
            counterparty_tax_id=None,
            counterparty_country="US",
            iva_category="domestic_reverse_charge",
        ),
        operation=operation,
        rate_provider=NoRate(),
    )

    assert InvoiceRuleFindingCode.COUNTERPARTY_TAX_ID_REQUIRED.value not in _codes(answer)
    assert answer.verdict != "would_refuse"


def test_a_spanish_supplier_still_prints_its_tax_id(operation: PinnedAuthorityOperation) -> None:
    answer = preview_invoice_figures(
        preview_draft(counterparty_tax_id=None, counterparty_country="ES"),
        operation=operation,
        rate_provider=NoRate(),
    )

    assert InvoiceRuleFindingCode.COUNTERPARTY_TAX_ID_REQUIRED.value in _codes(answer)


def test_an_issued_invoice_outside_spanish_iva_to_a_foreign_client_needs_no_tax_id(
    operation: PinnedAuthorityOperation,
) -> None:
    answer = preview_invoice_figures(
        preview_draft(
            _not_subject_line(),
            kind=InvoiceKind.ISSUED,
            counterparty_tax_id=None,
            counterparty_country="GB",
            iva_category="domestic_not_subject",
        ),
        operation=operation,
        rate_provider=NoRate(),
    )

    assert InvoiceRuleFindingCode.COUNTERPARTY_TAX_ID_REQUIRED.value not in _codes(answer)
    assert answer.verdict != "would_refuse"


def test_an_issued_domestic_invoice_still_names_its_client(operation: PinnedAuthorityOperation) -> None:
    answer = preview_invoice_figures(
        preview_draft(kind=InvoiceKind.ISSUED, counterparty_tax_id=None, counterparty_country="ES"),
        operation=operation,
        rate_provider=NoRate(),
    )

    assert InvoiceRuleFindingCode.COUNTERPARTY_TAX_ID_REQUIRED.value in _codes(answer)


def test_an_intra_community_supply_still_names_its_client(operation: PinnedAuthorityOperation) -> None:
    answer = preview_invoice_figures(
        preview_draft(
            preview_line(iva_rate="EXEMPT", subtotal="100.00", iva_amount="0"),
            kind=InvoiceKind.ISSUED,
            counterparty_tax_id=None,
            counterparty_country="FR",
            iva_category="intra_community_supply",
        ),
        operation=operation,
        rate_provider=NoRate(),
    )

    assert InvoiceRuleFindingCode.COUNTERPARTY_TAX_ID_REQUIRED.value in _codes(answer)


def test_the_non_union_oss_identifier_is_read_as_a_tax_id(operation: PinnedAuthorityOperation) -> None:
    def preview(tax_id: str) -> InvoiceFiguresPreviewResult:
        return preview_invoice_figures(
            preview_draft(counterparty_tax_id=tax_id, counterparty_country="US"),
            operation=operation,
            rate_provider=NoRate(),
        )

    assert InvoiceRuleFindingCode.COUNTERPARTY_TAX_ID_INVALID.value not in _codes(preview("EU372041333"))
    assert InvoiceRuleFindingCode.COUNTERPARTY_TAX_ID_INVALID.value in _codes(preview("EU37204133"))


def _line_iva_answer(
    operation: PinnedAuthorityOperation, *, quantity: str, unit_price: str, subtotal: str, iva_amount: str
) -> InvoiceFiguresPreviewResult:
    return preview_invoice_figures(
        preview_draft(preview_line(quantity=quantity, unit_price=unit_price, subtotal=subtotal, iva_amount=iva_amount)),
        operation=operation,
        rate_provider=NoRate(),
    )


def test_a_cuota_within_half_a_cent_of_the_product_is_accepted(operation: PinnedAuthorityOperation) -> None:
    # 49.55 x 0.21 = 10.4055; the document prints 10.40.
    answer = _line_iva_answer(operation, quantity="1", unit_price="49.55", subtotal="49.55", iva_amount="10.40")

    assert FigureFindingCode.LINE_IVA_MISMATCH.value not in _codes(answer)
    assert answer.verdict != "would_refuse"


def test_a_cuota_rounded_per_unit_may_differ_by_half_a_cent_per_unit(operation: PinnedAuthorityOperation) -> None:
    # 4 x 10.00 = 40.00, 40.00 x 0.21 = 8.40; four units rounded on their own can print 8.42.
    answer = _line_iva_answer(operation, quantity="4", unit_price="10.00", subtotal="40.00", iva_amount="8.42")

    assert FigureFindingCode.LINE_IVA_MISMATCH.value not in _codes(answer)


def test_one_unit_cannot_round_two_cents_away(operation: PinnedAuthorityOperation) -> None:
    # 1 x 40.00 = 40.00, 40.00 x 0.21 = 8.40; 8.42 is two cents off with one unit.
    answer = _line_iva_answer(operation, quantity="1", unit_price="40.00", subtotal="40.00", iva_amount="8.42")

    assert FigureFindingCode.LINE_IVA_MISMATCH.value in _codes(answer)
