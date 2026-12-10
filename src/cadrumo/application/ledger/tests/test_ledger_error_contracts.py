"""Ledger refusals keep semantic evidence separate from registered error codes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from ....core.errors.error_codes import ErrorCategory, get_registered_error_code
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.models import Transaction
from ...aggregation.tests.ledger_transaction_support import ledger_raw_transaction
from ..evidence import PurchaseInvoiceEvidenceSnapshotConflictError
from ..ledger_add_command import SourceJurisdictionRequiredError
from ..ledger_add_contracts import LedgerAddSourceJurisdictionCode
from ..ledger_add_results import build_ledger_add_validation_messages

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.mark.parametrize(
    "jurisdiction_code", ["source_jurisdiction_required_irnr", "source_jurisdiction_required_beckham"]
)
def test_jurisdiction_refusal_retains_its_finite_code_and_prompt(
    jurisdiction_code: LedgerAddSourceJurisdictionCode,
) -> None:
    """The operation can retain its reason without shadowing the registry code."""
    prompt = "Provide the source jurisdiction before writing."
    error = SourceJurisdictionRequiredError(jurisdiction_code, prompt)

    registered = get_registered_error_code(error)

    assert error.jurisdiction_code == jurisdiction_code
    assert error.message == prompt
    assert error.code == registered
    assert registered.code == "REFUSED_LEDGER_SOURCE_JURISDICTION_REQUIRED"
    assert registered.category is ErrorCategory.REFUSED
    assert registered.retryable is False
    assert build_ledger_add_validation_messages(error) == (prompt,)


def test_evidence_snapshot_change_requires_new_review_before_retrying() -> None:
    """An identical stale witness is not declared safe to retry automatically."""
    error = PurchaseInvoiceEvidenceSnapshotConflictError("purchase invoice evidence changed after preflight")

    registered = get_registered_error_code(error)

    assert registered.code == "REFUSED_PURCHASE_INVOICE_EVIDENCE_SNAPSHOT_CHANGED"
    assert registered.category is ErrorCategory.REFUSED
    assert registered.retryable is False
    assert str(error) == "purchase invoice evidence changed after preflight"


@pytest.mark.usefixtures("authority_operation")
@pytest.mark.parametrize(
    ("direction", "category_id", "named"),
    [
        (TransactionDirection.INCOMING, None, ("irpf_category",)),
        (TransactionDirection.OUTGOING, "material_oficina", ("category_id", "irpf_category")),
    ],
)
def test_ledger_add_refusal_of_a_net_of_withholding_row_names_the_request_fields(
    direction: TransactionDirection, category_id: str | None, named: tuple[str, ...]
) -> None:
    """A row whose base and IVA stand above its cash is refused naming the fields that would settle it.

    ledger.add reports a validator's text as it is, so the caller that only reads
    text learns which request fields to fill and where the retención is declared.
    """
    with pytest.raises(ValidationError) as refused:
        Transaction.model_validate(
            {
                "raw": ledger_raw_transaction(
                    "net-of-withholding",
                    booked_date=date(filing_year_envelope().horizon, 3, 3),
                    amount=Decimal("1060.00"),
                ),
                "direction": direction,
                "group_label": None,
                "source_jurisdiction": "ES",
                "business_classification": BusinessClassification.BUSINESS,
                "category_id": category_id,
                "taxable_base": Decimal("1000.00"),
                "iva_rate": Decimal("0.21"),
                "iva_amount": Decimal("210.00"),
            },
        )

    (message,) = build_ledger_add_validation_messages(refused.value)

    assert all(field in message for field in named)
    assert "ledger.invoice.add" in message
    assert "ledger.link" in message
