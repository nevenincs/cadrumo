"""A batch edit writes a movement's taxable base and IVA cuota as a single correction does."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from typing import cast

import pytest
from pydantic import ValidationError

from ....core.operations import OperationEffect, profile_operation_subject
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.categories.spending_category_catalogue import spending_category_tokens
from ....domain.transactions.enums import BusinessClassification
from ....domain.transactions.models import Transaction
from ...operations.models import OperationRequest
from ...operations.owner import OperationExecutorContext
from .. import batch_update_operation as batch_operation
from ..batch_update_contracts import (
    LEDGER_BATCH_UPDATE_OPERATION_DEFINITION_ID,
    LEDGER_BATCH_UPDATE_PREVIEW_OPERATION_DEFINITION_ID,
    LedgerBatchUpdateExecutionResult,
    LedgerBatchUpdatePreviewRequest,
    LedgerBatchUpdateRequest,
    LedgerBatchUpdateRow,
    LedgerPropertySet,
)
from ..update_contracts import LedgerUpdatePatch
from .bulk_classify_operation_support import PROFILE_ID, BulkClassifySubject
from .test_classification_rule_plan import transaction

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]


def _context(subject: BulkClassifySubject, definition_id: str) -> OperationExecutorContext:
    return cast(
        OperationExecutorContext,
        SimpleNamespace(
            identity=SimpleNamespace(
                definition_id=definition_id, subject_ref=profile_operation_subject(str(PROFILE_ID))
            ),
            authority_operation=subject.operation,
            cancellation=subject.fence,
            events=subject.events,
            operands=subject.operands,
        ),
    )


def _row(row: Transaction, taxable_base: str, iva_amount: str, category: str) -> LedgerBatchUpdateRow:
    return LedgerBatchUpdateRow(
        transaction_id=row.transaction_id,
        expected_modified_at=row.modified_at.isoformat(),
        properties=LedgerPropertySet(
            fields=("business_classification", "category_id", "taxable_base", "iva_amount"),
            business_classification="BUSINESS",
            category_id=category,
            taxable_base=taxable_base,
            iva_amount=iva_amount,
        ),
    )


def test_a_batch_writes_the_taxable_base_and_the_cuota_of_each_movement(
    monkeypatch: pytest.MonkeyPatch, authority_operation: PinnedAuthorityOperation
) -> None:
    monkeypatch.setattr(
        "cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: str(PROFILE_ID)
    )
    transactions = (
        transaction(provider_id="figures-one", description="Synthetic figures one"),
        transaction(provider_id="figures-two", description="Synthetic figures two"),
    )
    subject = BulkClassifySubject(operation=authority_operation, transactions=transactions)
    category = spending_category_tokens(authority=authority_operation)[0].value
    rows = (_row(transactions[0], "8.26", "1.74", category), _row(transactions[1], "9.09", "0.91", category))

    preview = OperationRequest[LedgerBatchUpdatePreviewRequest](
        definition_id=LEDGER_BATCH_UPDATE_PREVIEW_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(PROFILE_ID)),
        payload=LedgerBatchUpdatePreviewRequest(profile_id=PROFILE_ID, rows=rows),
    )
    asyncio.run(
        batch_operation.LedgerBatchUpdatePreviewExecutor(subject.compose).execute(
            preview, _context(subject, LEDGER_BATCH_UPDATE_PREVIEW_OPERATION_DEFINITION_ID)
        )
    )
    planned = cast(LedgerBatchUpdateExecutionResult, subject.operands.values[-1]).result
    assert planned.counts.applied == 2, planned.rows
    for row in planned.rows:
        assert {"taxable_base", "iva_amount"} <= set(row.changed_fields)
        assert row.previous is not None
        assert (row.previous.taxable_base, row.previous.iva_amount) == (None, None)

    apply = OperationRequest[LedgerBatchUpdateRequest](
        definition_id=LEDGER_BATCH_UPDATE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(PROFILE_ID)),
        payload=LedgerBatchUpdateRequest(profile_id=PROFILE_ID, rows=rows, reviewed_plan_digest=planned.plan_digest),
    )
    asyncio.run(
        batch_operation.LedgerBatchUpdateExecutor(subject.compose).execute(
            apply, _context(subject, LEDGER_BATCH_UPDATE_OPERATION_DEFINITION_ID)
        )
    )
    applied = cast(LedgerBatchUpdateExecutionResult, subject.operands.values[-1]).result
    assert applied.outcome == "applied" and applied.counts.applied == 2
    assert subject.events.effects[-1] is OperationEffect.UPDATED

    stored = subject.repository.current.transactions
    for row, (taxable_base, iva_amount) in zip(
        applied.rows, ((Decimal("8.26"), Decimal("1.74")), (Decimal("9.09"), Decimal("0.91"))), strict=True
    ):
        assert row.result_transaction_id is not None
        written = stored[row.result_transaction_id]
        assert written.business_classification is BusinessClassification.BUSINESS
        assert (written.taxable_base, written.iva_amount) == (taxable_base, iva_amount)


def _refusals(error: ValidationError) -> list[str]:
    return [detail["msg"] for detail in error.errors()]


@pytest.mark.parametrize("field", ["taxable_base", "iva_amount"])
@pytest.mark.parametrize("value", ["12.345", "84.500", "12,5", "not a number", "1e2", " 12"])
def test_a_batch_value_a_single_correction_refuses_is_refused_the_same_way(field: str, value: str) -> None:
    with pytest.raises(ValidationError) as single:
        LedgerUpdatePatch.model_validate({field: value})
    with pytest.raises(ValidationError) as batch:
        LedgerBatchUpdateRow.model_validate(
            {
                "transaction_id": "synthetic",
                "expected_modified_at": f"{_HORIZON - 2}-04-14T09:30:00+00:00",
                "properties": LedgerPropertySet.model_validate({"fields": (field,), field: value}),
            }
        )
    assert _refusals(batch.value) == _refusals(single.value)


@pytest.mark.parametrize("field", ["taxable_base", "iva_amount"])
@pytest.mark.parametrize("value", ["12.5", "-12.34", "0", None])
def test_a_batch_takes_the_values_a_single_correction_takes(field: str, value: str | None) -> None:
    LedgerUpdatePatch.model_validate({field: value})
    row = LedgerBatchUpdateRow.model_validate(
        {
            "transaction_id": "synthetic",
            "expected_modified_at": f"{_HORIZON - 2}-04-14T09:30:00+00:00",
            "properties": LedgerPropertySet.model_validate({"fields": (field,), field: value}),
        }
    )
    assert getattr(row.properties, field) == value
