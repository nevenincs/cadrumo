"""The registered ``ledger.add`` refuses a governed token the pinned registry does not declare.

The command it builds passes the governed-fact boundary under the operation it holds, and a
refusal there is the operation's typed validation refusal that wrote nothing, not an unknown error.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from pydantic import BaseModel
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.ledger.action_ports import LedgerActionPorts
from cadrumo.application.ledger.add_operation import LEDGER_ADD_PHASE, LedgerAddExecutor
from cadrumo.application.ledger.ledger_add_contracts import (
    LEDGER_ADD_OPERATION_DEFINITION_ID,
    LEDGER_ADD_VALIDATION_REFUSAL_CODE,
    LedgerAddExecutionResult,
    LedgerAddRequest,
)
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.owner import OperationExecutorContext
from cadrumo.application.operations.refusal_evidence import OperationRefusalEvidence
from cadrumo.application.prorrata_register.ports import ProrrataRegisterServiceRepositoryProtocol
from cadrumo.core.operations import OperationEffect, profile_operation_subject
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.transactions.ledger_walk import every_transaction

from .....application.ledger.own_account_ports import OwnAccountRepositoryProtocol
from .ledger_action_create_support import ledger_ports_for_test

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE = UUID("47474747-4747-4747-8747-474747474747")
_BUCKET = str(_PROFILE)


@dataclass(frozen=True, slots=True)
class _Recorder:
    effects: list[OperationEffect]
    operands: list[BaseModel]


def _context(operation: PinnedAuthorityOperation, recorder: _Recorder) -> OperationExecutorContext:
    class Cancellation:
        @asynccontextmanager
        async def irreversible_section(self):
            yield

    class Events:
        async def phase(self, phase: str) -> None:
            assert phase == LEDGER_ADD_PHASE

        async def effect(self, effect: OperationEffect) -> None:
            recorder.effects.append(effect)

    class Operands:
        async def put(self, operand: BaseModel, *, written_at: datetime) -> str:
            assert written_at.tzinfo is not None
            recorder.operands.append(operand)
            return "d" * 64

    return cast(
        OperationExecutorContext,
        SimpleNamespace(
            identity=SimpleNamespace(
                definition_id=LEDGER_ADD_OPERATION_DEFINITION_ID, subject_ref=profile_operation_subject(_BUCKET)
            ),
            authority_operation=operation,
            cancellation=Cancellation(),
            events=Events(),
            operands=Operands(),
        ),
    )


@pytest.fixture
def objects(tmp_path: Path) -> Generator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path / "profile", bucket_id=_BUCKET) as runtime:
        yield runtime.repository


@pytest.mark.asyncio
async def test_an_undeclared_deduction_fact_kind_is_refused_as_a_validation_refusal_that_wrote_nothing(
    objects: SecureObjectRepository,
) -> None:
    transactions = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    events = BucketEventHistoryRepository(objects=objects)
    recorder = _Recorder(effects=[], operands=[])
    events_before = frozenset(events.load().events)
    with ledger_ports_for_test(
        bucket_id=_BUCKET, objects=objects, transaction_repository=transactions, bucket_event_repository=events
    ) as ports:

        def ports_factory(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerActionPorts:
            assert bucket_id == _BUCKET and operation is ports.operation
            return ports

        def unused_register(**_: object) -> ProrrataRegisterServiceRepositoryProtocol:
            raise AssertionError("a refused add must not reach the prorrata register")

        def unused_own_accounts(**_: object) -> OwnAccountRepositoryProtocol:
            raise AssertionError("a refused add must not reach own accounts")

        outcome = await LedgerAddExecutor(ports_factory, unused_register, unused_own_accounts).execute(
            OperationRequest[LedgerAddRequest](
                definition_id=LEDGER_ADD_OPERATION_DEFINITION_ID,
                subject_ref=profile_operation_subject(_BUCKET),
                payload=LedgerAddRequest(
                    profile_id=_PROFILE,
                    booked_date=date(filing_year_envelope().horizon, 4, 15).isoformat(),
                    amount="121.00",
                    direction="OUTGOING",
                    description="synthetic office materials",
                    business_classification="BUSINESS",
                    iva_category="domestic_general",
                    deduction_fact_kind="synthetic_undeclared_kind",
                ),
            ),
            _context(ports.operation, recorder),
        )

    assert isinstance(outcome, OperationRefusalEvidence)
    assert outcome.refusal_code == LEDGER_ADD_VALIDATION_REFUSAL_CODE
    (operand,) = recorder.operands
    assert isinstance(operand, LedgerAddExecutionResult)
    assert operand.outcome == "validation_error"
    assert operand.validation_code == "invalid_command"
    assert recorder.effects == []
    assert every_transaction(transactions, operation=pinned_operation_for_tests()).transactions == {}
    assert frozenset(events.load().events) == events_before
