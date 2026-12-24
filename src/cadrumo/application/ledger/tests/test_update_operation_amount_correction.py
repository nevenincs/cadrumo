"""Correcting a movement's amount keeps its tax split agreeing, or says why it does not.

A person changes the amount of a stored expense and leaves the base and the
IVA amount as they were. The split no longer adds up to the amount, so the
canonical writer refuses it. The refusal must reach the person as a sentence in
their language that names the figures, not as an arithmetic report, and the same
edit with an agreeing base and IVA amount must be written with its history.

The case here drives the real registered update executor against an in-memory
catalogue and event history. The refusal is the real encrypted repository's,
where the rule runs, and is proven there with its sentence and its log line.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest

from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ....core.operations import OperationEffect, profile_operation_subject
from ....domain.buckets.event import BucketEventType
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.ledger_walk import every_transaction
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ...operations.models import OperationRequest
from ...operations.owner import OperationExecutorContext
from ...operations.refusal_evidence import OperationRefusalEvidence
from .. import update_contracts as contracts
from .. import update_operation
from ..action_ports import LedgerActionPorts, LedgerActionPortsFactory
from ..own_account_ports import OwnAccountRepositoryProtocol
from ..view_operation import read_selected_manual_transaction
from .ledger_input_rule_support import Cancellation, RecordingEvents, RecordingOperands
from .test_classification_rule_plan import BUCKET, ClassificationScenario

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_NOW = datetime(filing_year_envelope().horizon, 5, 4, 9, 30, tzinfo=UTC)
_PROFILE = UUID(BUCKET)


def _office_rent() -> Transaction:
    """A stored business expense of 800.00 split into 661.16 base and 138.84 IVA at 21 %."""
    raw = RawTransaction(
        provider_transaction_id="amount-correction-row",
        booked_date=date(filing_year_envelope().horizon, 5, 2),
        value_date=date(filing_year_envelope().horizon, 5, 2),
        amount=Decimal("800.00"),
        currency="EUR",
        counterparty="Landlord SL",
        description="Office rent",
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
            "direction": TransactionDirection.OUTGOING,
            "business_classification": BusinessClassification.BUSINESS,
            "taxable_base": Decimal("661.16"),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal("138.84"),
            "source_jurisdiction": "ES",
            "group_label": None,
            "created_at": _NOW,
            "modified_at": _NOW,
        }
    )


def _unused_own_accounts(*, bucket_id: str) -> OwnAccountRepositoryProtocol:
    raise AssertionError(f"unexpected own-account lookup for {bucket_id}")


class _Run:
    """One executor run and what it left behind."""

    def __init__(self, scenario: ClassificationScenario, stored: Transaction) -> None:
        self.scenario = scenario
        self.stored = stored
        self.events = RecordingEvents()
        self.operands = RecordingOperands()
        self.result: str | OperationRefusalEvidence | None = None

    @property
    def detail(self) -> contracts.LedgerUpdateExecutionResult:
        value = self.operands.value
        assert isinstance(value, contracts.LedgerUpdateExecutionResult)
        return value


async def _correct(
    operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
    *,
    language: OutputLanguage = OutputLanguage.EN,
    **patch: str,
) -> _Run:
    stored = _office_rent()
    scenario = ClassificationScenario(
        TransactionCatalogue.from_transactions((stored,), authority=operation), operation=operation
    )
    run = _Run(scenario, stored)
    await _update(run, operation, monkeypatch, transaction_id=stored.transaction_id[:12], language=language, **patch)
    return run


async def _update(
    run: _Run,
    operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
    *,
    transaction_id: str,
    language: OutputLanguage = OutputLanguage.EN,
    **patch: str,
) -> None:
    """Send one correction of the movement ``transaction_id`` names to the run's ledger."""
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: BUCKET)
    context = SimpleNamespace(
        identity=SimpleNamespace(
            definition_id=contracts.LEDGER_UPDATE_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(BUCKET),
        ),
        authority_operation=operation,
        cancellation=Cancellation(),
        events=run.events,
        operands=run.operands,
    )
    ports: LedgerActionPorts = run.scenario.ports
    executor = update_operation.LedgerUpdateExecutor(
        cast(LedgerActionPortsFactory, lambda **_kwargs: ports),
        own_account_repository_factory=_unused_own_accounts,
    )
    request = OperationRequest[contracts.LedgerUpdateRequest](
        definition_id=contracts.LEDGER_UPDATE_OPERATION_DEFINITION_ID,
        subject_ref=context.identity.subject_ref,
        payload=contracts.LedgerUpdateRequest(
            profile_id=_PROFILE,
            transaction_id=transaction_id,
            patch=contracts.LedgerUpdatePatch.model_validate(patch),
            patch_fields=cast(tuple[contracts.LedgerUpdatePatchField, ...], tuple(sorted(patch))),
            output_language=language,
        ),
    )
    run.result = await executor.execute(request, cast(OperationExecutorContext, context))


@pytest.mark.asyncio
async def test_a_new_amount_with_a_base_and_iva_amount_that_agree_is_written_with_its_history(
    operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _correct(operation, monkeypatch, amount="850", taxable_base="702.48", iva_amount="147.52")

    assert isinstance(run.result, str)
    assert run.events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    assert run.detail.outcome == "updated"
    assert run.detail.result is not None and run.detail.result.bucket_event_ids
    (saved,) = every_transaction(run.scenario.ports.transaction_repository, operation=operation).transactions.values()
    assert (saved.raw.amount, saved.taxable_base, saved.iva_amount) == (
        Decimal("850.00"),
        Decimal("702.48"),
        Decimal("147.52"),
    )
    assert saved.edit_lineage[-1].previous_transaction_id == run.stored.transaction_id
    recorded = tuple(run.scenario.ports.bucket_event_repository.load().events.values())
    assert BucketEventType.LEDGER_TRANSACTION_UPDATED in {event.event_type for event in recorded}
    assert {event.event_id for event in recorded} == set(run.detail.result.bucket_event_ids)


@pytest.mark.asyncio
async def test_the_reply_carries_the_new_id_and_the_replaced_id_leads_to_it(
    operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _correct(operation, monkeypatch, amount="850.00", taxable_base="702.48", iva_amount="147.52")
    old_id = run.stored.transaction_id
    (saved,) = every_transaction(run.scenario.ports.transaction_repository, operation=operation).transactions.values()

    reply = run.detail.result
    assert reply is not None and saved.transaction_id != old_id
    assert reply.transaction is not None
    assert (reply.source_transaction_id, reply.transaction.transaction_id) == (old_id, saved.transaction_id)
    # A read follows the replaced id to the row that now carries the movement.
    _ports, selected, _catalogue, viewed = read_selected_manual_transaction(
        cast(LedgerActionPortsFactory, lambda **_kwargs: run.scenario.ports),
        bucket_id=BUCKET,
        prefix=old_id,
        operation=operation,
    )
    assert selected == viewed.ref.transaction_id == saved.transaction_id


@pytest.mark.asyncio
@pytest.mark.parametrize("language", list(OutputLanguage))
async def test_a_change_sent_to_the_replaced_id_is_refused_with_the_id_to_use(
    language: OutputLanguage, operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _correct(operation, monkeypatch, amount="850", taxable_base="702.48", iva_amount="147.52")
    (saved,) = every_transaction(run.scenario.ports.transaction_repository, operation=operation).transactions.values()

    await _update(
        run,
        operation,
        monkeypatch,
        transaction_id=run.stored.transaction_id,
        language=language,
        description="Office rent, corrected",
    )

    assert isinstance(run.result, OperationRefusalEvidence)
    assert run.detail.outcome == "validation_error"
    (message,) = run.detail.validation_messages
    assert saved.transaction_id in message
    assert message != tr("application.ledger.errors.transaction_id_superseded", locale=language.value)
    unchanged = every_transaction(run.scenario.ports.transaction_repository, operation=operation).transactions
    assert tuple(unchanged.values()) == (saved,)
