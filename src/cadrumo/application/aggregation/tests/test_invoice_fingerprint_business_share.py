"""Changing how much of an exempt purchase is the activity's changes what a filed calculation rested on.

The annual IVA summary declares an exempt invoice by the business share its
payments state, so a share edited after filing has to read as a ledger change.
Snapshots taken before the share was recorded keep comparing under their own
field set.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.iva.schema import InvoiceKind, IvaCategory
from ....domain.transactions.enums import BusinessClassification
from ....domain.transactions.models import Transaction
from ...ledger.tests.preflight_test_support import preflight_transaction
from ..invoice_filing_fingerprint import CURRENT_INVOICE_FIELD_SET_VERSION, invoice_row_fingerprint
from .ledger_source_mesh_support import domestic_iva_invoice

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PAID_ON = date(filing_year_envelope().horizon, 5, 4)


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as pinned:
        yield pinned


def _payment(share: str) -> Transaction:
    return preflight_transaction(
        "premium",
        amount=Decimal("300.00"),
        booked_date=_PAID_ON,
        taxable_base=Decimal("300.00"),
        iva_rate=Decimal("0"),
        iva_amount=Decimal("0"),
        iva_category=IvaCategory("domestic_exempt"),
        business_classification=BusinessClassification.MIXED,
        business_pct=Decimal(share),
        purchase_invoice_evidence_id=None,
    )


def _fingerprint(share: str, version: int, operation: PinnedAuthorityOperation) -> str:
    invoice = domestic_iva_invoice(
        "F-1",
        kind=InvoiceKind.RECEIVED,
        issued_at=_PAID_ON,
        taxable_base=Decimal("300.00"),
        iva_amount=Decimal("0"),
    )
    return invoice_row_fingerprint(
        invoice, field_set_version=version, paying_movements=(_payment(share),), authority=operation
    )


def test_a_changed_business_share_reads_as_a_changed_invoice(operation: PinnedAuthorityOperation) -> None:
    current = CURRENT_INVOICE_FIELD_SET_VERSION

    assert _fingerprint("0.50", current, operation) != _fingerprint("0.60", current, operation)
    assert _fingerprint("0.50", current, operation) == _fingerprint("0.500", current, operation)


def test_an_earlier_snapshot_keeps_comparing_under_its_own_fields(operation: PinnedAuthorityOperation) -> None:
    earlier = CURRENT_INVOICE_FIELD_SET_VERSION - 1

    assert _fingerprint("0.50", earlier, operation) == _fingerprint("0.60", earlier, operation)
