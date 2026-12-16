"""Strict wire-contract tests for rich catalogue-invoice payloads."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from pydantic import BaseModel, ValidationError

from ....adapters.outbound.fx.tests.recorded_ecb_rates import recorded_ecb_rate_provider
from ....application.invoices.catalogue_creation import CatalogueInvoiceCreateResult, build_catalogue_invoice
from ....application.invoices.catalogue_lifecycle import CatalogueInvoiceRemoveResult, CatalogueInvoiceUpdateResult
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import InvoiceKind
from ..command_schema import command_schema_types
from ..ledger_catalogue_invoice_results import (
    BulkInvoiceImportRowFailurePayload,
    CatalogueInvoiceCreatePayload,
    CatalogueInvoiceImportResult,
    CatalogueInvoiceRecordPayload,
    CatalogueInvoiceRemovePayload,
    CatalogueInvoiceUpdatePayload,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]


def _invoice_record_payload(invoice: Invoice) -> dict[str, object]:
    """Build the independent expected wire mapping for a canonical invoice."""
    payload: dict[str, object] = {
        name: getattr(invoice, name) for name in CatalogueInvoiceRecordPayload.model_fields if hasattr(invoice, name)
    }
    payload["linked_transaction_ids"] = list(invoice.linked_transaction_ids)
    payload["settlement_amount"] = invoice.grand_total - (invoice.retention_amount or Decimal(0))
    payload["lines"] = [line.model_dump(mode="python") for line in invoice.lines]
    provenance = invoice.provenance
    payload["source_filename"] = provenance.source_path.name if provenance is not None else None
    payload["source_sha256"] = provenance.source_sha256 if provenance is not None else None
    payload["source_row_index"] = provenance.source_row_index if provenance is not None else None
    return payload


class _InvoiceMutationContractComposition(BaseModel):
    """Compose application results with their CLI transport projections."""

    create_result: CatalogueInvoiceCreateResult
    create_payload: CatalogueInvoiceCreatePayload
    update_result: CatalogueInvoiceUpdateResult
    update_payload: CatalogueInvoiceUpdatePayload
    remove_result: CatalogueInvoiceRemoveResult
    remove_payload: CatalogueInvoiceRemovePayload


def _canonical_invoice_payload() -> dict[str, object]:
    with bundled_indexed_authority().operation() as operation:
        invoice = build_catalogue_invoice(
            bucket_id="bucket-001",
            kind=InvoiceKind.RECEIVED,
            counterparty_name="Papeleria Sol SL",
            counterparty_tax_id="B00010157",
            counterparty_country="ES",
            invoice_number="2026-STRICT-001",
            issued_at=date(2026, 3, 10),
            taxable_base=Decimal("100.00"),
            iva_rate=Decimal("21"),
            currency="EUR",
            rate_provider=recorded_ecb_rate_provider(),
            operation=operation,
        )
    return _invoice_record_payload(invoice)


def test_invoice_mutation_results_and_cli_payloads_have_distinct_schema_identities() -> None:
    """Application results and transport payloads compose without definition collisions."""
    application_results = (
        CatalogueInvoiceCreateResult,
        CatalogueInvoiceUpdateResult,
        CatalogueInvoiceRemoveResult,
    )
    cli_payloads = (
        CatalogueInvoiceCreatePayload,
        CatalogueInvoiceUpdatePayload,
        CatalogueInvoiceRemovePayload,
    )

    assert {result.__name__ for result in application_results}.isdisjoint(
        {payload.__name__ for payload in cli_payloads},
    )

    definitions = _InvoiceMutationContractComposition.model_json_schema()["$defs"]
    expected_titles = {model.__name__ for model in (*application_results, *cli_payloads)}
    assert {
        title: {name for name, definition in definitions.items() if definition.get("title") == title}
        for title in expected_titles
    } == {title: {title} for title in expected_titles}
    assert {
        command: command_schema_types()[command]
        for command in (
            "ledger.invoice.add",
            "ledger.invoice.update",
            "ledger.invoice.remove",
        )
    } == {
        "ledger.invoice.add": CatalogueInvoiceCreatePayload,
        "ledger.invoice.update": CatalogueInvoiceUpdatePayload,
        "ledger.invoice.remove": CatalogueInvoiceRemovePayload,
    }


def test_catalogue_invoice_record_projects_a_canonical_invoice() -> None:
    """The rich domain invoice projects without weakening its wire types."""
    payload = CatalogueInvoiceRecordPayload.model_validate(_canonical_invoice_payload())

    assert payload.kind is InvoiceKind.RECEIVED
    assert payload.issued_at == date(2026, 3, 10)
    assert payload.grand_total == Decimal("121.00")
    assert len(payload.lines) == 1
    assert payload.lines[0].iva_rate == "RATE_21"
    assert payload.invoice_class is not None
    assert payload.series is None
    assert payload.operation_date is None
    assert payload.operation_date_role is None
    assert payload.iva_category is None
    assert payload.rectifies_invoice_number is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("invoice_id", "bad"),
        ("kind", "bogus"),
        ("issued_at", "not-a-date"),
        ("base_total", Decimal("-1")),
        ("linked_transaction_ids", ["bad"]),
        ("lines", []),
    ],
)
def test_catalogue_invoice_record_refuses_noncanonical_values(field: str, value: object) -> None:
    """Identity, enum, date, total, and linked-id regressions fail at the CLI boundary.

    The counterparty tax id is the invoice's to check against the governed catalogue, not this projection's.
    """
    payload = _canonical_invoice_payload()
    payload[field] = value

    with pytest.raises(ValidationError):
        CatalogueInvoiceRecordPayload.model_validate(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("rows", -1),
        ("created", -1),
        ("skipped_duplicate", -1),
        ("created_invoice_ids", ["bad"]),
    ],
)
def test_catalogue_import_refuses_invalid_counts_and_created_ids(field: str, value: object) -> None:
    """Bulk-import aggregates preserve their canonical non-negative and ID contracts."""
    payload: dict[str, object] = {
        "bucket_id": "bucket-001",
        "rows": 1,
        "created": 1,
        "skipped_duplicate": 0,
        "created_invoice_ids": [_canonical_invoice_payload()["invoice_id"]],
    }
    payload[field] = value

    with pytest.raises(ValidationError):
        CatalogueInvoiceImportResult.model_validate(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [("row_number", 0), ("field", ""), ("reason", "")],
)
def test_catalogue_import_refusals_require_actionable_row_details(field: str, value: object) -> None:
    """Every refused row preserves the canonical 1-based actionable failure shape."""
    payload: dict[str, object] = {"row_number": 1, "field": "invoice_date", "reason": "invalid date"}
    payload[field] = value

    with pytest.raises(ValidationError):
        BulkInvoiceImportRowFailurePayload.model_validate(payload)
