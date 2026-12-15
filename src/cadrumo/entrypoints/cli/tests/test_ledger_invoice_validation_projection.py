"""Contracts for the ledger invoice-validation terminal projection."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from cadrumo.core.config import override_settings
from cadrumo.core.operator_action_enums import NoRecoveryOutcome
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.domain.invoices.catalogue import InvoiceCatalogue
from cadrumo.domain.invoices.enums import PaymentStatus, resolve_iva_rate_token
from cadrumo.domain.invoices.errors import InvoiceValidationError
from cadrumo.domain.invoices.models import Invoice, InvoiceLine
from cadrumo.entrypoints.cli.common import cli_policy_refusal_projection
from cadrumo.entrypoints.cli.ledger_support import ledger_invoice_validation_no_recovery

from ....domain.iva.schema import InvoiceKind
from .served_action_expectation import served_no_recovery_words

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


_EXPECTED_ACTION = {
    "failed_condition_id": "cli.ledger.invoice.valid",
    "evidence": [
        {
            "condition_id": "cli.ledger.invoice.valid",
            "evidence_id": "cli.ledger.invoice.valid.observation",
            "provenance": "runtime_observation",
            "values": {"invoice_valid": False},
        },
    ],
    "action": None,
    "argument_bindings": [],
    "missing_argument_names": [],
    "conditionality": "not_applicable",
    "no_recovery_outcome": "operator_decision",
    **served_no_recovery_words(NoRecoveryOutcome.OPERATOR_DECISION, "en"),
}


def _assert_invoice_terminal(error: InvoiceValidationError | ValidationError) -> None:
    """Assert the exact canonical fact-only terminal projection."""
    with override_settings(cadrumo_output_language="en"):
        projected = ledger_invoice_validation_no_recovery(error)
        assert projected is not None
        refusal = cli_policy_refusal_projection(projected)
    assert refusal is not None
    assert refusal.precondition_action.model_dump(mode="json") == _EXPECTED_ACTION


def _invoice_line_validation(
    *, description: object, quantity: object, authority: GovernedFactSource
) -> ValidationError:
    """Produce a real Pydantic invoice-line validation transport."""
    with bundled_indexed_authority().operation(), pytest.raises(ValidationError) as raised:
        InvoiceLine.model_validate(
            {
                "description": description,
                "quantity": quantity,
                "unit_price": Decimal("100"),
                "subtotal": Decimal("100"),
                "iva_rate": resolve_iva_rate_token("RATE_21", date.today(), authority=authority),
                "iva_amount": Decimal("21"),
            },
        )
    return raised.value


def _nested_invoice_line_validation(authority: GovernedFactSource) -> ValidationError:
    """Produce the Pydantic transport shape that preserves a domain error."""
    return _invoice_line_validation(description="   ", quantity=Decimal("1"), authority=authority)


def _invoice_payload(*, counterparty_country: object = "DE", authority: GovernedFactSource) -> dict[str, object]:
    """Return one otherwise-valid Invoice payload for a boundary coercion test."""
    with bundled_indexed_authority().operation():
        return {
            "kind": InvoiceKind.ISSUED,
            "invoice_number": "S130-ORDINARY-COERCION",
            "issued_at": date(2026, 3, 15),
            "counterparty_name": "Test Counterparty GmbH",
            "counterparty_tax_id": "DE123456789",
            "counterparty_country": counterparty_country,
            "base_total": Decimal("100.00"),
            "iva_total": Decimal("21.00"),
            "grand_total": Decimal("121.00"),
            "currency": "EUR",
            "lines": (
                InvoiceLine(
                    description="Consultoría tecnológica",
                    quantity=Decimal("1"),
                    unit_price=Decimal("100.00"),
                    subtotal=Decimal("100.00"),
                    iva_rate=resolve_iva_rate_token("RATE_21", date.today(), authority=authority),
                    iva_amount=Decimal("21.00"),
                ),
            ),
            "payment_status": PaymentStatus.PENDING,
        }


def _invoice_validation(*, counterparty_country: object, authority: GovernedFactSource) -> ValidationError:
    """Produce a real Invoice Pydantic coercion failure without domain errors."""
    payload = _invoice_payload(counterparty_country=counterparty_country, authority=authority)
    with bundled_indexed_authority().operation(), pytest.raises(ValidationError) as raised:
        Invoice.model_validate(payload)
    return raised.value


def _nested_invoice_error_count(error: ValidationError) -> int:
    """Return the number of Pydantic details preserving the domain exception."""
    return sum(
        isinstance(
            context.get("error") if isinstance(context := detail.get("ctx"), Mapping) else None,
            InvoiceValidationError,
        )
        for detail in error.errors(include_url=False)
    )


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    """Pin one authority operation for the test, so cases resolve facts through it."""
    with bundled_indexed_authority().operation() as pinned:
        yield pinned


@pytest.mark.parametrize(
    "build_error",
    (
        lambda authority: InvoiceValidationError("invoice field violates its declared invariant"),
        lambda authority: _nested_invoice_line_validation(authority=authority),
    ),
    ids=("direct", "nested"),
)
def test_invoice_projection_accepts_direct_and_nested_domain_transport(
    build_error: Callable[[GovernedFactSource], InvoiceValidationError | ValidationError],
    operation: GovernedFactSource,
) -> None:
    """Both real transports receive the one exact ledger condition once."""
    _assert_invoice_terminal(build_error(operation))


def test_invoice_projection_does_not_reclassify_catalogue_load_corruption() -> None:
    """Persisted catalogue corruption retains its persistence owner."""
    with pytest.raises(ValidationError) as raised:
        InvoiceCatalogue.model_validate({"bare_catalogue_payload": {}})

    assert raised.value.title == "InvoiceCatalogue"
    assert ledger_invoice_validation_no_recovery(raised.value) is None


def test_invoice_projection_does_not_hide_ordinary_coercion_in_a_mixed_invoice_line(
    operation: GovernedFactSource,
) -> None:
    """A mixed wrapper retains the ordinary coercion owner rather than projecting it."""
    error = _invoice_line_validation(description=123, quantity=Decimal("-1"), authority=operation)

    assert error.title == "InvoiceLine"
    assert len(error.errors(include_url=False)) == 2
    details = error.errors(include_url=False)
    assert {detail["loc"] for detail in details} == {("description",), ("quantity",)}
    assert "quantity must be strictly positive" in str(error)
    assert ledger_invoice_validation_no_recovery(error) is None


@pytest.mark.parametrize(
    ("build_error", "title"),
    (
        (
            lambda authority: _invoice_line_validation(
                description="Valid description", quantity="not-a-decimal", authority=authority
            ),
            "InvoiceLine",
        ),
        (lambda authority: _invoice_validation(counterparty_country=123, authority=authority), "Invoice"),
    ),
    ids=("invoice_line", "invoice"),
)
def test_invoice_projection_does_not_reclassify_pure_ordinary_pydantic_coercion(
    build_error: Callable[[GovernedFactSource], ValidationError], title: str, operation: GovernedFactSource
) -> None:
    """Ordinary Invoice and InvoiceLine coercion wrappers stay unprojected."""
    error = build_error(operation)
    assert error.title == title
    assert _nested_invoice_error_count(error) == 0
    assert ledger_invoice_validation_no_recovery(error) is None
