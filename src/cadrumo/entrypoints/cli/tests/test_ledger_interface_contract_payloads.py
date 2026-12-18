"""Pydantic construction / validation / serialisation suite for ledger payloads.

Exercises the typed CLI envelopes directly as pydantic models: the uniform
mutation quintet, typed list-row payloads that replace bare
``dict[str, object]`` boundaries, and persistence-record lifecycle timestamps.
These lock the schema shape, the strict extra-forbid contract, and the JSON
round-trip.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from ....application.export.tabular import ExportSerializationFormat, serialize_tabular_rows
from ....application.ledger.models import LedgerExportResult, LedgerExportRow, LedgerTransactionPayload
from ....domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.enums import BusinessClassification
from ..ledger_business_payloads import (
    EvidenceListResult,
    EvidenceRecordPayload,
    InventoryLedgerPayload,
    InventoryListResult,
    InventoryMovementPayload,
    InventoryStockLayerPayload,
)
from ..ledger_catalogue_invoice_results import (
    CatalogueInvoiceListResult,
    CatalogueInvoiceRecordPayload,
)
from ..ledger_diagnostic_results import LedgerPeriodPayload, LedgerPreflightIssuePayload, LedgerPreflightResult
from ..ledger_interchange_results import (
    LedgerExportPayload,
    LedgerExportRowPayload,
    LedgerImportTransactionRefPayload,
)
from ..ledger_llm_payloads import (
    LedgerClassifyLlmRejectResult,
    LedgerClassifyLlmSaturateResult,
    LedgerClassifyLlmSuggestResult,
)
from ..ledger_ratios_results import (
    RatiosEligibleResult,
    RatiosEligibleRowPayload,
    RatiosValidateFindingPayload,
    RatiosValidateResult,
)
from ..ledger_results import (
    LedgerAddResult,
    LedgerClassifyBulkResult,
    LedgerClassifySingleResult,
    LedgerHistoryEventPayload,
    LedgerHistoryResult,
    LedgerLinkResult,
    LedgerListRowPayload,
    LedgerMutationResult,
    TransactionPayload,
)
from ..ledger_rule_results import RuleApplyAppliedPayload, RuleApplyResult
from ..modelo_query_results import LedgerIssuePayload

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]


def _transaction_payload(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "transaction_id": "a" * 64,
        "date": "2024-04-10",
        "booked_date": "2024-04-10",
        "amount": "100.00",
        "currency": "EUR",
        "direction": "OUTGOING",
        "description": "Compra material",
        "business_classification": "BUSINESS",
        "lifecycle_state": "ACTIVE",
        "classified_by": "manual",
        "classification_decided_by": "manual",
        "figures_derived": False,
        "created_at": "2024-04-10T09:30:00+00:00",
        "modified_at": "2024-06-01T16:45:00+00:00",
    }
    base.update(overrides)
    return base


def _period_payload(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "filing_year": 2026,
        "code": "1T",
    }
    base.update(overrides)
    return base


def test_readiness_issue_payloads_keep_the_domain_detail_requirement() -> None:
    """Both operator projections refuse an issue the ledger preflight model rejects."""
    shared = {"transaction_id": "a" * 64, "reason": "missing_category", "detail": "category required"}
    # The two projections mirror ONE domain concept from two modules, and
    # they carry the same three fields. An earlier note here claimed the
    # readiness side additionally carried a typed operator action; it does
    # not, and passing one made this test die on `extra_forbidden` before
    # reaching the requirement it is named for. The action axis is a
    # cross-period blocker concern and lives nowhere on a ledger issue.
    readiness = dict(shared)

    # Stated, not assumed. The two are separate classes in separate
    # modules, so nothing but this stops one gaining a field the other
    # lacks -- which is exactly how the stale note above came to describe
    # a shape that had never existed on either.
    assert set(LedgerIssuePayload.model_fields) == set(LedgerPreflightIssuePayload.model_fields)

    assert LedgerPreflightIssuePayload.model_validate(shared).detail == "category required"
    assert LedgerIssuePayload.model_validate(readiness).detail == "category required"

    for payload_type, valid in ((LedgerPreflightIssuePayload, shared), (LedgerIssuePayload, readiness)):
        invalid = {**valid, "detail": ""}
        with pytest.raises(ValueError, match="at least 1 character"):
            payload_type.model_validate(invalid)


def test_add_result_subclasses_mutation_quintet_and_carries_review_status() -> None:
    """LedgerAddResult is a LedgerMutationResult and carries review_status."""
    assert issubclass(LedgerAddResult, LedgerMutationResult)
    result = LedgerAddResult.model_validate(
        {
            "bucket_id": "default",
            "transaction_id": "a" * 64,
            "bucket_event_ids": ["e" * 64],
            "review_status": "pending",
            "transaction": _transaction_payload(),
        },
    )
    assert result.review_status == "pending"
    # Round-trips through JSON without losing the quintet.
    dumped = result.model_dump(mode="json")
    assert set(dumped) >= {"bucket_id", "transaction_id", "bucket_event_ids", "review_status", "transaction"}
    assert LedgerAddResult.model_validate(dumped) == result


def test_classify_single_result_is_the_mutation_quintet() -> None:
    """The single-transaction classify path returns the mutation quintet."""
    assert issubclass(LedgerClassifySingleResult, LedgerMutationResult)
    result = LedgerClassifySingleResult.model_validate(
        {
            "bucket_id": "default",
            "transaction_id": "a" * 64,
            "bucket_event_ids": [],
            "review_status": "reviewed",
            "transaction": _transaction_payload(),
        },
    )
    assert result.transaction.created_at == "2024-04-10T09:30:00+00:00"


def test_classify_branches_are_distinct_discriminated_shapes() -> None:
    """Bulk / llm-suggest / llm-saturate are distinct, non-optional branches."""
    bulk = LedgerClassifyBulkResult.model_validate(
        {"total": 10, "applied": 7, "skipped": 2, "failures": []},
    )
    assert bulk.total == 10 and bulk.applied == 7

    suggest = LedgerClassifyLlmSuggestResult.model_validate(
        {"llm": True, "provider": "claude", "transaction_id": "a" * 64, "persisted": False},
    )
    assert suggest.persisted is False

    saturate = LedgerClassifyLlmSaturateResult.model_validate(
        {"llm": True, "provider": "claude", "transaction_id": "a" * 64, "iva_category": "DOMESTIC", "persisted": False},
    )
    assert saturate.iva_category == "DOMESTIC"

    reject = LedgerClassifyLlmRejectResult.model_validate(
        {
            "llm": True,
            "rejected": True,
            "provider": "claude",
            "transaction_id": "a" * 64,
            "suggestion_kind": "classification",
            "provenance": "llm:claude:m",
            "bucket_event_id": "e" * 64,
            "operator_reason": "wrong",
            "persisted": False,
        },
    )
    assert reject.rejected is True and reject.persisted is False
    # Strict OutputSchema base forbids unknown keys and round-trips through JSON.
    assert LedgerClassifyLlmRejectResult.model_validate_json(reject.model_dump_json()) == reject
    with pytest.raises(ValueError, match="extra"):
        LedgerClassifyLlmRejectResult.model_validate(
            {
                "llm": True,
                "rejected": True,
                "provider": "claude",
                "transaction_id": "a" * 64,
                "suggestion_kind": "classification",
                "provenance": "llm:claude:m",
                "bucket_event_id": "e" * 64,
                "bogus": "x",
            },
        )


def test_bulk_result_rejects_extra_field() -> None:
    """The strict OutputSchema base forbids unknown keys on the bulk branch."""
    with pytest.raises(ValueError):
        LedgerClassifyBulkResult.model_validate(
            {"total": 1, "applied": 1, "skipped": 0, "failures": [], "bogus": "x"},
        )


def test_link_result_is_invoice_only() -> None:
    """`ledger link` carries only invoice-link metadata; no evidence slots exist
    on the result (evidence assignment is the separate `attach` operation)."""
    result = LedgerLinkResult.model_validate(
        {
            "operation": "ledger.link",
            "bucket_id": "default",
            "transaction_id": "a" * 64,
            "invoice_id": "b" * 64,
            "actor": "operator",
        },
    )
    assert result.invoice_id == "b" * 64
    assert not hasattr(result, "evidence_id")
    assert not hasattr(result, "evidence_update")
    assert not hasattr(result, "transaction")


def test_list_row_payload_carries_full_contract_and_round_trips() -> None:
    """The typed list row carries the full field set incl. timestamps."""
    row = LedgerListRowPayload.model_validate(
        {
            "full_id": "a" * 64,
            "display_id": "aaaa",
            "transaction_id": "a" * 64,
            "date": "2024-04-10",
            "booked_date": "2024-04-10",
            "amount": "100.00",
            "currency": "EUR",
            "direction": "OUTGOING",
            "description": "Compra material",
            "business_classification": "BUSINESS",
            "lifecycle_state": "ACTIVE",
            "review_status": "pending",
            "classified_by": "manual",
            "classification_decided_by": "manual",
            "figures_derived": False,
            "created_at": "2024-04-10T09:30:00+00:00",
            "modified_at": "2024-06-01T16:45:00+00:00",
            "group_label": "Proyecto Acme",
        },
    )
    # Non-negative amount + direction (money shape fixed by C1).
    assert row.amount == "100.00"
    assert row.direction == "OUTGOING"
    assert row.created_at == "2024-04-10T09:30:00+00:00"
    assert row.group_label == "Proyecto Acme"
    assert LedgerListRowPayload.model_validate_json(row.model_dump_json()) == row


def test_history_events_are_typed_not_bare_dicts() -> None:
    """Ledger history events are a typed list, not list[dict[str, object]]."""
    event = {
        "event_id": "e" * 64,
        "bucket_id": "default",
        "event_type": "LEDGER_TRANSACTION_CREATED",
        "occurred_at": "2024-04-10T09:30:00+00:00",
        "actor": "operator",
        "object_type": "LEDGER_TRANSACTION",
        "object_id": "a" * 64,
        "payload_version": 1,
        "payload": {"source_command": "aeat app ledger add"},
    }
    result = LedgerHistoryResult.model_validate(
        {"bucket_id": "default", "transaction_id": "a" * 64, "items": [event], "next_cursor": None},
    )
    assert isinstance(result.items[0], LedgerHistoryEventPayload)
    assert result.items[0].payload == {"source_command": "aeat app ledger add"}
    assert LedgerHistoryResult.model_validate_json(result.model_dump_json()) == result


def test_import_transaction_refs_are_typed() -> None:
    """Import transaction-ref lists are typed, not list[dict[str, object]]."""
    ref = LedgerImportTransactionRefPayload.model_validate(
        {"bucket_id": "default", "transaction_id": "a" * 64},
    )
    assert ref.bucket_id == "default"
    assert ref.transaction_id == "a" * 64
    assert LedgerImportTransactionRefPayload.model_validate_json(ref.model_dump_json()) == ref


def test_export_and_preflight_payloads_use_typed_nested_rows() -> None:
    """Export rows and preflight period/issues are typed nested models."""
    export_row = {
        "bucket_id": "default",
        "transaction_id": "a" * 64,
        "lifecycle_state": "ACTIVE",
        "booked_date": "2026-04-05",
        "effective_date": "2026-04-05",
        "amount": "42.00",
        "currency": "EUR",
        "direction": "OUTGOING",
        "description": "Material",
        "business_classification": "BUSINESS",
    }
    export = LedgerExportPayload.model_validate(
        {
            "bucket_id": "default",
            "export_id": "e" * 64,
            "export_format": "csv",
            "media_type": "text/csv",
            "filename_extension": ".csv",
            "row_count": 1,
            "byte_size": 128,
            "sha256": "f" * 64,
            "fieldnames": ["transaction_id"],
            "rows": [export_row],
            "output_path": "ledger.csv",
        },
    )
    assert isinstance(export.rows[0], LedgerExportRowPayload)

    for field, value in (
        ("export_id", "not-a-digest"),
        ("sha256", "not-a-digest"),
        ("byte_size", -1),
        ("rows", [{**export_row, "booked_date": "not-a-date"}]),
        ("rows", [{**export_row, "amount": "not-a-decimal"}]),
        # "EURO" rather than "eur". A lowercase code is NORMALISED by the
        # canonical currency annotation, on the payload and on the
        # application row alike, so it is no longer a wall on either side --
        # asserting a refusal here would pin the payload as stricter than the
        # record it mirrors, which is the divergence this test exists to
        # forbid. The word "euros" is a real operator mistake the LLM
        # extraction fixtures carry, and both sides refuse it.
        ("rows", [{**export_row, "currency": "EURO"}]),
    ):
        with pytest.raises(ValidationError):
            LedgerExportPayload.model_validate({**export.model_dump(), field: value})

    preflight = LedgerPreflightResult.model_validate(
        {
            "bucket_id": "default",
            "period": _period_payload(),
            "checked_transaction_count": 1,
            "issues": [{"transaction_id": "a" * 64, "reason": "missing_category", "detail": "category required"}],
            "ready": False,
        },
    )
    assert isinstance(preflight.period, LedgerPeriodPayload)
    assert isinstance(preflight.issues[0], LedgerPreflightIssuePayload)
    assert LedgerPreflightResult.model_validate_json(preflight.model_dump_json()) == preflight


def test_export_payload_accepts_application_intracommunity_rows() -> None:
    """CLI export envelope accepts every field emitted by the application export row."""
    serialized = serialize_tabular_rows(
        ({"Descripción": "EU B2B supply", "País de la contraparte": "DE"},),
        fieldnames=("Descripción", "País de la contraparte"),
        export_format=ExportSerializationFormat.CSV,
    )
    app_result = LedgerExportResult(
        bucket_id="default",
        export_id="e" * 64,
        export_format=serialized.format,
        media_type=serialized.media_type,
        filename_extension=serialized.filename_extension,
        row_count=serialized.row_count,
        byte_size=serialized.byte_size,
        sha256=serialized.sha256,
        fieldnames=serialized.fieldnames,
        rows=(
            LedgerExportRow(
                bucket_id="default",
                transaction_id="a" * 64,
                lifecycle_state="ACTIVE",
                booked_date="2026-04-05",
                effective_date="2026-04-05",
                amount="2000.00",
                currency="EUR",
                direction="INCOMING",
                description="EU B2B supply",
                business_classification="BUSINESS",
                iva_category="intra_community_supply",
                counterparty_country="DE",
            ),
        ),
        payload=serialized.payload,
    )

    export = LedgerExportPayload.from_result(app_result, output_path="ledger.csv")

    assert export.rows[0].iva_category == "intra_community_supply"
    assert export.rows[0].counterparty_country == "DE"


def test_ratios_payloads_use_typed_rows_and_findings() -> None:
    """Ratios eligible/validate rows are typed payloads."""
    eligible = RatiosEligibleResult.model_validate(
        {
            "bucket_id": "default",
            "rows": [
                {
                    "category": "vehiculo_combustible",
                    "label": "Vehicle fuel",
                    "notes": "Deductible on proof of exclusive business use.",
                    "proportionality_kind": "usage_ratio_personal",
                    "override_present": False,
                },
            ],
            "count": 1,
        },
    )
    assert isinstance(eligible.rows[0], RatiosEligibleRowPayload)

    validate = RatiosValidateResult.model_validate(
        {
            "bucket_id": "default",
            "profile_present": True,
            "eligible_count": 1,
            "overrides_count": 1,
            "missing_overrides": ["vehiculo_combustible"],
            "findings": [
                {
                    "category": "vehiculo_combustible",
                    "kind": "missing_override",
                    "detail": "required",
                },
            ],
        },
    )
    assert isinstance(validate.findings[0], RatiosValidateFindingPayload)
    # The worker projected pinned category facts to bounded strings, so CLI
    # result parsing does not reopen ambient registry facts.
    assert RatiosValidateResult.model_validate_json(validate.model_dump_json()) == validate


def test_invoice_inventory_evidence_and_rule_apply_lists_use_typed_rows() -> None:
    """List payloads for companion ledger sub-apps are typed."""
    invoice_list = CatalogueInvoiceListResult.model_validate(
        {
            "bucket_id": "default",
            "items": [
                {
                    "invoice_id": "b" * 64,
                    "kind": InvoiceKind.RECEIVED,
                    "invoice_number": "F-001",
                    "issued_at": date(2026, 4, 5),
                    "counterparty_name": "Proveedor SL",
                    "counterparty_tax_id": "B00015016",
                    "counterparty_country": "ES",
                    "base_total": Decimal("100.00"),
                    "iva_total": Decimal("21.00"),
                    "grand_total": Decimal("121.00"),
                    "settlement_amount": Decimal("121.00"),
                    "currency": "EUR",
                    "payment_status": PaymentStatus.PENDING,
                    "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
                    "lines": [
                        {
                            "description": "Synthetic service",
                            "quantity": Decimal("1"),
                            "unit_price": Decimal("100.00"),
                            "subtotal": Decimal("100.00"),
                            "iva_rate": IvaRate.from_registry("RATE_21"),
                            "iva_amount": Decimal("21.00"),
                        },
                    ],
                },
            ],
            "next_cursor": None,
        },
    )
    assert isinstance(invoice_list.items[0], CatalogueInvoiceRecordPayload)

    inventory = InventoryListResult.model_validate(
        {
            "bucket_id": "default",
            "rows": [
                {
                    "actividad_id": "act-1",
                    "year": 2026,
                    "valuation_method": "fifo",
                    "opening_stock": "10.00",
                    "opening_layers": [
                        {
                            "sku": "default",
                            "quantity": "1",
                            "unit_cost": "10.00",
                            "source_movement_id": "opening",
                        },
                    ],
                    "period_movements": [
                        {
                            "movement_id": "m-1",
                            "movement_date": "2026-04-05",
                            "kind": "purchase",
                            "quantity": "1",
                            "unit_cost": "10.00",
                            "iva_rate": "21",
                            "deductible_iva_ratio": "1.00",
                            "schema_version": "3",
                        },
                    ],
                    "schema_version": "3",
                },
            ],
            "count": 1,
        },
    )
    assert isinstance(inventory.rows[0], InventoryLedgerPayload)
    assert isinstance(inventory.rows[0].opening_layers[0], InventoryStockLayerPayload)
    assert isinstance(inventory.rows[0].period_movements[0], InventoryMovementPayload)

    evidence = EvidenceListResult.model_validate(
        {
            "bucket_id": "default",
            "total": 1,
            "next_cursor": None,
            "items": [
                {
                    "evidence_id": "evidence-001",
                    "bucket_id": "default",
                    "source_path": "invoice.pdf",
                    "source_sha256": "e" * 64,
                    "attachment_id": "a" * 64,
                    "media_kind": "pdf",
                    "created_at": "2026-04-05T10:00:00+00:00",
                    "updated_at": "2026-04-05T10:00:00+00:00",
                },
            ],
        },
    )
    assert isinstance(evidence.items[0], EvidenceRecordPayload)

    rule_apply = RuleApplyResult.model_validate(
        {
            "rules_evaluated": 1,
            "transactions_scanned": 1,
            "matched": 1,
            "skipped_already_classified": 0,
            "no_match": 0,
            "applied": [
                {
                    "transaction_id": "a" * 64,
                    "matched_rule_id": "e" * 64,
                    "classification": BusinessClassification.BUSINESS,
                },
            ],
        },
    )
    assert rule_apply.applied is not None
    assert isinstance(rule_apply.applied[0], RuleApplyAppliedPayload)
    # See the matching comment in test_ratios_payloads_use_typed_rows_and_findings:
    # a strict enum-typed field (classification) does not survive
    # model_validate(model_dump(mode="json")); model_validate_json is the
    # round-trip that reflects the actual wire format.
    assert RuleApplyResult.model_validate_json(rule_apply.model_dump_json()) == rule_apply


def test_transaction_payload_carries_d6_timestamps() -> None:
    """The nested TransactionPayload exposes created_at / modified_at."""
    payload = TransactionPayload.model_validate(_transaction_payload())
    assert payload.created_at == "2024-04-10T09:30:00+00:00"
    assert payload.modified_at == "2024-06-01T16:45:00+00:00"
    with pytest.raises(ValueError):
        TransactionPayload.model_validate(_transaction_payload(created_at=None, modified_at=None))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("transaction_id", "bad"),
        ("date", "not-date"),
        ("currency", "X"),
    ],
)
def test_transaction_payload_rejects_malformed_values_the_canonical_model_rejects(field: str, value: object) -> None:
    """A malformed identity/date/currency crosses the same wall LedgerTransactionPayload holds."""
    with pytest.raises(ValidationError):
        TransactionPayload.model_validate(_transaction_payload(**{field: value}))


def test_transaction_payload_carries_an_empty_description_as_no_text() -> None:
    """A movement whose statement printed no text crosses with an empty description, never a placeholder."""
    canonical = LedgerTransactionPayload.model_validate(_transaction_payload(description=""))
    payload = TransactionPayload.model_validate(_transaction_payload(description=""))
    assert canonical.description == ""
    assert payload.description == ""


def test_ledger_add_result_refuses_a_malformed_nested_transaction() -> None:
    """Every mutation-quintet result reuses the same nested transaction contract as ``TransactionPayload``."""
    with pytest.raises(ValidationError):
        LedgerAddResult.model_validate(
            {
                "bucket_id": "default",
                "transaction_id": "a" * 64,
                "bucket_event_ids": ["b" * 64],
                "review_status": "reviewed",
                "transaction": _transaction_payload(currency="X"),
            },
        )


def test_ledger_add_result_accepts_a_valid_mutation_quintet_round_trip() -> None:
    """A genuine mutation-quintet payload carrying a well-formed nested transaction round-trips cleanly."""
    result = LedgerAddResult.model_validate(
        {
            "bucket_id": "default",
            "transaction_id": "a" * 64,
            "bucket_event_ids": ["b" * 64],
            "review_status": "reviewed",
            "transaction": _transaction_payload(),
        },
    )

    assert result.transaction.transaction_id == "a" * 64
    assert LedgerAddResult.model_validate_json(result.model_dump_json()) == result


def test_preflight_issue_payload_declares_every_application_issue_field() -> None:
    """The strict CLI payload forbids extras, so it must mirror every issue field the report dumps."""
    from ....application.ledger.preflight import LedgerPreflightIssue
    from ..modelo_query_results import LedgerIssuePayload

    assert set(LedgerPreflightIssuePayload.model_fields) == set(LedgerPreflightIssue.model_fields)
    assert set(LedgerIssuePayload.model_fields) == set(LedgerPreflightIssue.model_fields)


def test_a_rectificativa_preflight_issue_reaches_the_cli_payload() -> None:
    """A held rectificativa's missing facts and signed figures survive the JSON projection."""
    from ....application.ledger.preflight import LedgerPreflightIssue, LedgerPreflightIssueReason

    issue = LedgerPreflightIssue(
        transaction_id="a" * 64,
        reason=LedgerPreflightIssueReason.INVOICE_RECTIFICATIVA_PERIOD_NEEDS_FACT,
        detail="the rectificativa needs its period election",
        missing_facts=("issuer_minoracion_election",),
        derived_modification_base=Decimal("-100.00"),
        derived_modification_cuota=Decimal("-21.00"),
    )
    payload = LedgerPreflightIssuePayload.model_validate(issue.model_dump(mode="json"))
    assert payload.missing_facts == ["issuer_minoracion_election"]
    assert payload.derived_modification_base == "-100.00"
    assert payload.derived_modification_cuota == "-21.00"
    assert payload.derived_modification_recargo is None
