"""Ledger refusals keep semantic evidence separate from registered error codes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ....core.errors.error_codes import ErrorCategory, get_registered_error_code
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_boundary import validate_governed_model
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.gross_validation import (
    GROSS_DOES_NOT_RECONSTITUTE_LOCALE_KEY,
    GROSS_NEEDS_WITHHOLDING_CATEGORY_LOCALE_KEY,
    WITHHOLDING_ROUTE_LOCALE_KEY,
    withholding_route_context,
)
from ....domain.transactions.models import Transaction
from ...aggregation.tests.ledger_transaction_support import ledger_raw_transaction
from ...invoices.catalogue_add_contracts import INVOICE_ADD_OPERATION_DEFINITION_ID, InvoiceAddRequest
from ..evidence import PurchaseInvoiceEvidenceSnapshotConflictError
from ..ledger_add_command import SourceJurisdictionRequiredError
from ..ledger_add_contracts import LedgerAddRequest, LedgerAddSourceJurisdictionCode
from ..ledger_add_results import build_ledger_add_validation_messages
from ..link_operation import LEDGER_LINK_OPERATION_DEFINITION_ID
from ..manual_read import ledger_transaction_payload
from ..transaction_projection import LedgerTransactionProjection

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


@pytest.mark.parametrize("language", [OutputLanguage.EN, OutputLanguage.ES])
@pytest.mark.parametrize(
    ("direction", "category_id", "field", "sentence_key", "named"),
    [
        (
            TransactionDirection.INCOMING,
            None,
            "irpf_category",
            GROSS_NEEDS_WITHHOLDING_CATEGORY_LOCALE_KEY,
            ("irpf_category",),
        ),
        (
            TransactionDirection.OUTGOING,
            "material_oficina",
            "taxable_base",
            GROSS_DOES_NOT_RECONSTITUTE_LOCALE_KEY,
            ("category_id", "irpf_category"),
        ),
    ],
)
def test_the_mark_of_a_net_of_withholding_row_names_the_request_fields(
    language: OutputLanguage,
    direction: TransactionDirection,
    category_id: str | None,
    field: str,
    sentence_key: str,
    named: tuple[str, ...],
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """A row whose base and IVA stand above its cash is served marked, naming the fields that would settle it.

    ledger.add answers callers that read only its text, so the mark is said in
    the request's language from the catalogue and then names, as untranslated
    tokens, the request fields to fill and the operations that carry the
    retención to its return.
    """
    row = Transaction.model_validate(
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
    held = validate_governed_model(row, authority=authority_operation)

    payload = ledger_transaction_payload(held, authority=authority_operation)
    mark = LedgerTransactionProjection.from_payload(payload, language=language).amount_inconsistency

    assert mark is not None
    assert (mark.field, mark.words_language) == (field, language)
    assert mark.words == tr(sentence_key, locale=language.value, reconstituted="1210.00", expected="1060.00")
    assert mark.guidance[-1] == tr(
        WITHHOLDING_ROUTE_LOCALE_KEY,
        locale=language.value,
        **withholding_route_context(authority=authority_operation),
    )
    said = " ".join(mark.guidance)
    for token in (*named, "kind", "issued", "received", "retention_amount", "ledger.invoice.add", "ledger.link"):
        assert token in said
    assert "errors." not in f"{mark.words} {said}"


@pytest.mark.usefixtures("authority_operation")
def test_the_route_tokens_a_mark_carries_name_real_operations_and_request_fields(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The untranslated tokens of a retención's route resolve to the operations and fields that exist."""
    assert set(LedgerAddRequest.model_fields) >= {"category_id", "irpf_category", "recargo_amount"}
    route = withholding_route_context(authority=authority_operation)
    assert route["invoice_add_operation"] == INVOICE_ADD_OPERATION_DEFINITION_ID
    assert route["link_operation"] == LEDGER_LINK_OPERATION_DEFINITION_ID
    fields = InvoiceAddRequest.model_fields
    assert {route["kind_field"], route["retention_field"]} <= set(fields)
