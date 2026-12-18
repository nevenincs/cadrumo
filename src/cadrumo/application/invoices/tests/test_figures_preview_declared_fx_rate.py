"""The preview takes the rate the invoice prints, as add and update do, and says which rate it used.

Each case goes through the real preview, whose complete-draft verdict is the add path's own.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authority_lease_support import private_authority_lease
from ....domain.currency.models import EurRateLookup, EurRateLookupStatus
from ....domain.currency.service import ECB_RATE_SOURCE_ID, OPERATOR_DECLARED_RATE_SOURCE
from ....domain.iva.schema import InvoiceKind
from ..catalogue_creation_ports import CatalogueInvoiceRateProviderPort
from ..figures_preview_contracts import InvoiceFiguresPreviewResult
from ..figures_preview_operation import preview_invoice_figures
from .figures_preview_support import NoRate, preview_draft, preview_line, public_decimal

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with private_authority_lease() as leased:
        yield leased


class _ReferenceRate:
    """A rate source answering one synthetic reference rate for every date."""

    rate_source_id = ECB_RATE_SOURCE_ID

    def lookup_eur_rate(self, currency: str, rate_date: date) -> EurRateLookup:
        del currency
        return EurRateLookup(
            status=EurRateLookupStatus.FOUND,
            rate_date=rate_date,
            source=ECB_RATE_SOURCE_ID,
            rate=Decimal("0.92"),
            observation_date=rate_date,
        )


def _preview(
    *, currency: str, declared: str | None, operation: PinnedAuthorityOperation, rates: CatalogueInvoiceRateProviderPort
) -> InvoiceFiguresPreviewResult:
    return preview_invoice_figures(
        preview_draft(
            preview_line(iva_rate="RATE_0", subtotal="100.00", iva_amount="0"),
            kind=InvoiceKind.RECEIVED,
            counterparty_tax_id=None,
            counterparty_country="US",
            iva_category="domestic_reverse_charge",
            currency=currency,
            declared_fx_rate=public_decimal(declared),
        ),
        operation=operation,
        rate_provider=rates,
    )


def test_a_usd_invoice_previews_at_the_rate_it_prints(operation: PinnedAuthorityOperation) -> None:
    answer = _preview(currency="USD", declared="0.9", operation=operation, rates=NoRate())

    assert answer.verdict == "would_accept"
    assert answer.fx_conversion is not None
    assert (Decimal(answer.fx_conversion.rate.decimal), answer.fx_conversion.source) == (
        Decimal("0.9"),
        OPERATOR_DECLARED_RATE_SOURCE,
    )


def test_without_a_stated_rate_the_reference_rate_is_used_and_named(operation: PinnedAuthorityOperation) -> None:
    answer = _preview(currency="USD", declared=None, operation=operation, rates=_ReferenceRate())

    assert answer.verdict == "would_accept"
    assert answer.fx_conversion is not None
    assert (Decimal(answer.fx_conversion.rate.decimal), answer.fx_conversion.source) == (
        Decimal("0.92"),
        ECB_RATE_SOURCE_ID,
    )


def test_a_euro_invoice_takes_no_stated_rate(operation: PinnedAuthorityOperation) -> None:
    answer = _preview(currency="EUR", declared="0.9", operation=operation, rates=NoRate())

    assert answer.verdict != "would_accept"
    assert answer.fx_conversion is None
