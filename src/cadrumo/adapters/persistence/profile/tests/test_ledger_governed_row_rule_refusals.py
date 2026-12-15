"""A ledger row its governed row rules refuse is refused by the real encrypted repository.

The governed cross-field rules (the gross reconstitution and the cash-accounting
axis among them) run where the transaction repository writes a row, under the
operation's pinned authority. These cases drive the registered single classify
and the catalogue replacement helper against a real active-profile store, so
each refusal below is the repository's own and the stored catalogue revision
does not move.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from pydantic import ValidationError

from .....application.ledger.action_ports import LedgerActionPorts
from .....application.ledger.actions_common import replace_transaction
from .....application.ledger.classify_operation import LedgerClassifyExecutor
from .....application.ledger.classify_requests import (
    LEDGER_CLASSIFY_OPERATION_DEFINITION_ID,
    LedgerClassifyPatch,
    LedgerClassifyPatchField,
    LedgerClassifyRequest,
)
from .....application.ledger.classify_result_contracts import LedgerClassifyExecutionResult
from .....application.ledger.persistence_ports import LedgerWriteRefusedBeforeWriteError
from .....application.ledger.tests.bulk_classify_operation_support import CommitFence, EffectEvents, PrivateOperands
from .....application.operations.models import OperationRequest
from .....application.operations.owner import OperationExecutorContext
from .....core.operations import OperationEffect, profile_operation_subject
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.iva.schema import IvaCashAccountingTreatment
from .....domain.transactions.enums import BusinessClassification, TransactionDirection
from .....domain.transactions.errors import TransactionValidationError
from .....domain.transactions.models import Transaction
from .....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..transactions import TransactionCatalogueRepository
from .ledger_action_create_support import ledger_ports_for_test

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_BUCKET_ID = "45454545-4545-4545-8545-454545454545"
_PROFILE = UUID(_BUCKET_ID)
_NOW = datetime(filing_year_envelope().horizon, 5, 4, 9, 30, tzinfo=UTC)
_BOOKED = date(filing_year_envelope().horizon, 5, 2)


def _row(
    key: str, amount: Decimal, *, direction: TransactionDirection, classification: BusinessClassification
) -> Transaction:
    """One stored movement."""
    raw = RawTransaction(
        provider_transaction_id=key,
        booked_date=_BOOKED,
        value_date=_BOOKED,
        amount=amount,
        currency="EUR",
        counterparty="Contraparte SL",
        description=f"Movement {key}",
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
            "direction": direction,
            "business_classification": classification,
            "source_jurisdiction": "ES",
            "group_label": None,
            "created_at": _NOW,
            "modified_at": _NOW,
        }
    )


class _StoredLedger:
    """One active profile whose ledger ports are the production repositories over its encrypted store."""

    def __init__(self, objects: SecureObjectRepository, ports: LedgerActionPorts) -> None:
        self.objects = objects
        self.ports = ports
        self.operation = ports.operation
        self.fence = CommitFence()
        self.events = EffectEvents()
        self.operands = PrivateOperands()

    def repository(self) -> TransactionCatalogueRepository:
        return TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=self.objects)

    def store(self, row: Transaction) -> str:
        self.repository().insert_with_secure_object_writes((row,), ())
        return row.transaction_id

    def revision(self) -> str:
        return self.repository().load_revisioned()[1]

    def row(self, transaction_id: str) -> Transaction:
        return self.repository().load().transactions[transaction_id]

    def compose(self, *, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerActionPorts:
        assert bucket_id == _BUCKET_ID
        assert operation is self.operation
        return self.ports

    def context(self, definition_id: str) -> OperationExecutorContext:
        return cast(
            OperationExecutorContext,
            SimpleNamespace(
                identity=SimpleNamespace(
                    definition_id=definition_id, subject_ref=profile_operation_subject(_BUCKET_ID)
                ),
                authority_operation=self.operation,
                cancellation=self.fence,
                events=self.events,
                operands=self.operands,
            ),
        )


@pytest.fixture
def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[_StoredLedger]:
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: _BUCKET_ID)
    with (
        isolated_runtime_profile(tmp_path=tmp_path / "profile", bucket_id=_BUCKET_ID) as runtime,
        ledger_ports_for_test(bucket_id=_BUCKET_ID, objects=runtime.repository) as ports,
    ):
        yield _StoredLedger(runtime.repository, ports)


def _classify(ledger: _StoredLedger, transaction_id: str, patch: dict[str, str]) -> LedgerClassifyExecutionResult:
    """Run the registered single classify and return the private result it stored."""
    request = OperationRequest[LedgerClassifyRequest](
        definition_id=LEDGER_CLASSIFY_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET_ID),
        payload=LedgerClassifyRequest(
            profile_id=_PROFILE,
            transaction_id=transaction_id[:12],
            patch=LedgerClassifyPatch.model_validate(patch),
            patch_fields=cast(tuple[LedgerClassifyPatchField, ...], tuple(sorted(patch))),
        ),
    )
    executor = LedgerClassifyExecutor(ledger.compose)
    asyncio.run(executor.execute(request, ledger.context(LEDGER_CLASSIFY_OPERATION_DEFINITION_ID)))
    return cast(LedgerClassifyExecutionResult, ledger.operands.values[-1])


def test_a_gap_no_category_explains_stays_the_bare_input_refusal(ledger: _StoredLedger) -> None:
    """A substrate below the cash is an unrecorded surcharge, which no IRPF category settles."""
    # A received 4240.00 classified as 1000.00 plus 210.00 IVA: the substrate stands below the cash.
    stored = ledger.store(
        _row(
            "withholding-row",
            Decimal("4240.00"),
            direction=TransactionDirection.INCOMING,
            classification=BusinessClassification.NOT_YET_PROCESSED,
        )
    )
    before = ledger.revision()

    result = _classify(
        ledger,
        stored,
        {"business_classification": "BUSINESS", "taxable_base": "1000", "iva_rate": "0.21", "iva_amount": "210"},
    )

    assert result.outcome == "validation_error"
    assert result.validation_kind == "input"
    assert ledger.events.effects[-1] is OperationEffect.NONE
    assert ledger.revision() == before


def test_a_replacement_breaking_the_cash_accounting_axis_is_refused(ledger: _StoredLedger) -> None:
    """TEETH: cross-field invariants are re-checked on the newcomer where it is written, not assumed."""
    first = _row(
        "member-check",
        Decimal("18.50"),
        direction=TransactionDirection.OUTGOING,
        classification=BusinessClassification.BUSINESS,
    )
    ledger.store(first)
    before = ledger.revision()
    forged = first.model_copy(
        update={"cash_accounting_treatment": IvaCashAccountingTreatment("supplier_regime"), "operation_date": None},
    )
    repository = ledger.repository()
    replaced = replace_transaction(repository.load(), old_transaction_id=first.transaction_id, replacement=forged)

    with pytest.raises(LedgerWriteRefusedBeforeWriteError) as refused:
        repository.save(replaced)

    assert isinstance(refused.value.__cause__, (TransactionValidationError, ValidationError))
    assert "operation_date" in str(refused.value.__cause__)
    assert ledger.revision() == before
    assert ledger.row(first.transaction_id) == first
