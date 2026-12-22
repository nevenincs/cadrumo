"""A single classify of a net-of-withholding invoice is stored with or without its IRPF category.

These cases run the single classify's registered operation against real stored
movements and read what it returns and what it stored: without the category the
row is taken as written and served marked on ``irpf_category``; with it the same
figures carry no mark.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from ....core.operations import profile_operation_subject
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.models import Transaction
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ...operations.models import OperationRequest
from ...operations.owner import OperationExecutorContext
from ..classify_operation import LedgerClassifyExecutor
from ..classify_requests import (
    LEDGER_CLASSIFY_OPERATION_DEFINITION_ID,
    LedgerClassifyPatch,
    LedgerClassifyPatchField,
    LedgerClassifyRequest,
)
from ..classify_result_contracts import LedgerClassifyExecutionResult
from .bulk_classify_operation_support import PROFILE_ID, BulkClassifySubject

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_NOW = datetime(filing_year_envelope().horizon, 5, 4, 9, 30, tzinfo=UTC)
# A received invoice of 4000.00 plus 840.00 IVA, settled net of a 600.00 withholding.
_CASH = Decimal("4240.00")
_ACTIVITY_CATEGORY = "actividad_economica"


def _received(amount: Decimal) -> Transaction:
    """One stored movement of money received, not yet classified."""
    raw = RawTransaction(
        provider_transaction_id="withholding-row",
        booked_date=_NOW.date(),
        value_date=_NOW.date(),
        amount=amount,
        currency="EUR",
        counterparty="Cliente SL",
        description="FACTURA 2026-04",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="c" * 64,
            source_row_index=1,
            source_format=SourceFormat.MANUAL,
            ingested_at=_NOW,
            provider_name="test",
        ),
        raw_fields={},
    )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.INCOMING,
            "business_classification": BusinessClassification.NOT_YET_PROCESSED,
            "source_jurisdiction": "ES",
            "group_label": None,
            "created_at": _NOW,
            "modified_at": _NOW,
        }
    )


@pytest.fixture
def subject(monkeypatch: pytest.MonkeyPatch, authority_operation: PinnedAuthorityOperation) -> BulkClassifySubject:
    """Revision-guarded classification ports around one stored received movement."""
    monkeypatch.setattr(
        "cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: str(PROFILE_ID)
    )
    return BulkClassifySubject(operation=authority_operation, transactions=(_received(_CASH),))


def _classify(
    subject: BulkClassifySubject, *, taxable_base: str, iva_amount: str, irpf_category: str | None = None
) -> LedgerClassifyExecutionResult:
    """Run the registered single classify and return the private result it stored."""
    stored = next(iter(subject.repository.current.transactions))
    fields = ["business_classification", "iva_amount", "iva_rate", "taxable_base"]
    patch = {
        "business_classification": "BUSINESS",
        "taxable_base": taxable_base,
        "iva_rate": "0.21",
        "iva_amount": iva_amount,
    }
    if irpf_category is not None:
        fields.insert(1, "irpf_category")
        patch["irpf_category"] = irpf_category
    request = OperationRequest[LedgerClassifyRequest](
        definition_id=LEDGER_CLASSIFY_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(PROFILE_ID)),
        payload=LedgerClassifyRequest(
            profile_id=PROFILE_ID,
            transaction_id=stored[:12],
            patch=LedgerClassifyPatch.model_validate(patch),
            patch_fields=cast(tuple[LedgerClassifyPatchField, ...], tuple(sorted(fields))),
        ),
    )
    # The subject's context is identified as the batch operation; this one is the single classify.
    context = cast(
        OperationExecutorContext,
        SimpleNamespace(
            identity=SimpleNamespace(
                definition_id=LEDGER_CLASSIFY_OPERATION_DEFINITION_ID,
                subject_ref=profile_operation_subject(str(PROFILE_ID)),
            ),
            authority_operation=subject.operation,
            cancellation=subject.fence,
            events=subject.events,
            operands=subject.operands,
        ),
    )
    asyncio.run(LedgerClassifyExecutor(subject.compose).execute(request, context))
    return cast(LedgerClassifyExecutionResult, subject.operands.values[-1])


def test_a_substrate_above_the_cash_is_stored_and_served_marked(subject: BulkClassifySubject) -> None:
    """4840.00 declared against the 4240.00 that moved is written, and the answer names the field to look at."""
    result = _classify(subject, taxable_base="4000", iva_amount="840")

    assert result.outcome == "classified"
    assert result.validation_kind == "none"
    stored = next(iter(subject.repository.current.transactions.values()))
    assert (stored.taxable_base, stored.iva_amount, stored.irpf_category) == (
        Decimal("4000.00"),
        Decimal("840.00"),
        None,
    )
    assert result.result is not None and result.result.transaction is not None
    mark = result.result.transaction.amount_inconsistency
    assert mark is not None
    assert mark.field == "irpf_category"


def test_the_same_substrate_carries_no_mark_once_the_withholding_category_is_named(
    subject: BulkClassifySubject,
) -> None:
    """Named, the withholding explains the gap."""
    result = _classify(subject, taxable_base="4000", iva_amount="840", irpf_category=_ACTIVITY_CATEGORY)

    assert result.outcome == "classified"
    assert result.validation_kind == "none"
    stored = next(iter(subject.repository.current.transactions.values()))
    assert (stored.taxable_base, stored.iva_amount, stored.irpf_category) == (
        Decimal("4000.00"),
        Decimal("840.00"),
        _ACTIVITY_CATEGORY,
    )
    assert result.result is not None and result.result.transaction is not None
    assert result.result.transaction.amount_inconsistency is None
