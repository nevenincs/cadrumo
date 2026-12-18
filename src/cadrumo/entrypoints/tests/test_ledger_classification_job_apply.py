"""Ledger classification jobs on the agent's lane, and the apply of accepted proposals, through the real operations.

Every operation runs through the production registry, the real supervisor,
journal and encrypted operand store, inside an enrolled profile whose jobs and
movements are stored by the production encrypted repositories. The model
boundary is the agent service behind the operation's execution authority: a
recording stand-in that resolves one lane and answers each run with a scripted
reply. A job reads on the lane the person chose for the role, on this computer
or off it, with nothing more to grant.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import BaseModel
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo_client.contracts.model_runs import ModelRunBody, ModelRunLane

from ...adapters.outbound.llm.tests.model_run_support import DEFAULT_LANE, ON_HOST_LANE
from ...adapters.persistence.profile.classification_jobs import ClassificationJobRepositoryAdapter
from ...adapters.persistence.profile.tests.governed_rule_breaking_support import rule_breaking_serialiser
from ...adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ...adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from ...application.ledger.classification_job_contracts import (
    LEDGER_CLASSIFY_JOB_APPLY_DEFINITION_ID,
    LEDGER_CLASSIFY_JOB_ENQUEUE_DEFINITION_ID,
    LEDGER_CLASSIFY_JOB_RUN_DEFINITION_ID,
    LedgerClassifyJobAcceptedProposal,
    LedgerClassifyJobApplyRefusal,
    LedgerClassifyJobApplyRequest,
    LedgerClassifyJobApplyResult,
    LedgerClassifyJobChangeResult,
    LedgerClassifyJobEnqueueRequest,
    LedgerClassifyJobRunRequest,
    LedgerClassifyJobRunResult,
)
from ...application.ledger.classification_job_errors import (
    ClassificationJobLaneChangedError,
    ClassificationJobStaleRevisionError,
)
from ...application.ledger.classification_job_run import movement_revision_id
from ...application.ledger.manual_update import update_manual_transaction_fields
from ...application.ledger.models import ManualLedgerTransactionCommand, ManualLedgerTransactionPatch
from ...application.ledger.tests.manual_transaction_support import create_manual_transaction
from ...application.operations.error_detail import OperationErrorDetailV1
from ...application.user_profile.access_errors import ProfileAccessRefusedError
from ...core.errors.error_codes import get_registered_error_code
from ...core.operations import OperationTerminalCondition
from ...core.time.clock import now
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.transactions.classification_job import (
    ClassificationItemFailureCause,
    ClassificationItemState,
    ClassificationJob,
    ClassificationJobScopeKind,
)
from ...domain.transactions.enums import BusinessClassification, TransactionDirection
from ...domain.transactions.ledger_walk import every_transaction
from ...domain.transactions.models import TransactionCatalogue
from ..ledger_action_composition import compose_ledger_action_ports
from .dependency_operation_gating_support import OperationRuntime, SettledOperation, operation_runtime

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_OTHER_PROFILE = UUID("0f1e2d3c-4b5a-4968-8776-a5b4c3d2e1f0")
_DESCRIPTION = "synthetic apply row 8c41"
"""The movements' own text: what the model reads, so it must never reach a result or a log."""
_REPLY = json.dumps({"classification": "BUSINESS", "confidence": "0.85", "reason": "synthetic office supplies"})
_MIXED_REPLY = json.dumps({"classification": "MIXED", "confidence": "0.7", "reason": "synthetic shared phone"})
_OTHER_OFF_HOST_LANE = ModelRunLane(
    provider_id=DEFAULT_LANE.provider_id, transport=DEFAULT_LANE.transport, model="example-model-2", reads_off_host=True
)


@dataclass
class _Answers:
    reply: str = _REPLY

    def __call__(self, body: ModelRunBody) -> str:
        del body
        return self.reply


@dataclass(frozen=True)
class _Queue:
    """One enrolled profile, its stored movements and its job repository."""

    runtime: OperationRuntime
    operation: PinnedAuthorityOperation
    movements: tuple[str, ...]
    answers: _Answers

    @property
    def profile_id(self) -> UUID:
        return self.runtime.profile_id

    def jobs(self) -> ClassificationJobRepositoryAdapter:
        bucket_id = str(self.profile_id)
        return ClassificationJobRepositoryAdapter(
            objects=secure_object_repository_for_bucket(bucket_id), bucket_id=bucket_id
        )

    def catalogue(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        return every_transaction(
            compose_ledger_action_ports(
                bucket_id=str(self.profile_id), operation=self.operation
            ).transaction_repository,
            operation=operation,
        )

    def settle(self, definition_id: str, payload: BaseModel, result_type: type[BaseModel]) -> SettledOperation:
        return self.runtime.settle(definition_id, payload, result_type)

    def enqueue(self, *, profile_id: UUID | None = None) -> SettledOperation:
        return self.runtime.settle(
            LEDGER_CLASSIFY_JOB_ENQUEUE_DEFINITION_ID,
            LedgerClassifyJobEnqueueRequest(
                profile_id=profile_id or self.profile_id,
                scope=ClassificationJobScopeKind.SELECTION,
                movement_ids=self.movements,
            ),
            LedgerClassifyJobChangeResult,
        )

    def enqueued(self) -> ClassificationJob:
        settled = self.enqueue()
        assert settled.condition is OperationTerminalCondition.SUCCEEDED, settled
        assert isinstance(settled.published, LedgerClassifyJobChangeResult)
        return self.jobs().get(settled.published.job.job_id)

    def run(self, job_id: str) -> SettledOperation:
        return self.runtime.settle(
            LEDGER_CLASSIFY_JOB_RUN_DEFINITION_ID,
            LedgerClassifyJobRunRequest(profile_id=self.profile_id, job_id=job_id),
            LedgerClassifyJobRunResult,
        )

    def ran(self, job_id: str) -> ClassificationJob:
        settled = self.run(job_id)
        assert settled.condition is OperationTerminalCondition.SUCCEEDED, settled
        return self.jobs().get(job_id)

    def apply(
        self,
        job: ClassificationJob,
        accepted: tuple[LedgerClassifyJobAcceptedProposal, ...],
        *,
        expected_revision: int | None = None,
        profile_id: UUID | None = None,
    ) -> SettledOperation:
        return self.runtime.settle(
            LEDGER_CLASSIFY_JOB_APPLY_DEFINITION_ID,
            LedgerClassifyJobApplyRequest(
                profile_id=profile_id or self.profile_id,
                job_id=job.job_id,
                expected_revision=job.revision if expected_revision is None else expected_revision,
                accepted=accepted,
            ),
            LedgerClassifyJobApplyResult,
        )

    def applied(
        self, job: ClassificationJob, accepted: tuple[LedgerClassifyJobAcceptedProposal, ...]
    ) -> LedgerClassifyJobApplyResult:
        settled = self.apply(job, accepted)
        assert settled.condition is OperationTerminalCondition.SUCCEEDED, settled
        assert isinstance(settled.published, LedgerClassifyJobApplyResult)
        assert _DESCRIPTION not in settled.published.model_dump_json(), "an apply published a movement's text"
        return settled.published

    def edit_notes(self, movement_id: str, notes: str) -> None:
        update_manual_transaction_fields(
            bucket_id=str(self.profile_id),
            transaction_id=movement_id,
            patch=ManualLedgerTransactionPatch(notes=notes),
            actor="classification-apply-test",
            source_command="synthetic edit",
            ports=compose_ledger_action_ports(bucket_id=str(self.profile_id), operation=self.operation),
        )


def _seed(runtime: OperationRuntime, operation: PinnedAuthorityOperation) -> tuple[str, ...]:
    ports = compose_ledger_action_ports(bucket_id=str(runtime.profile_id), operation=operation)
    year = now().year - 1
    return tuple(
        create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=str(runtime.profile_id),
                booked_date=booked,
                amount=Decimal("31.40") + index,
                direction=TransactionDirection.OUTGOING,
                description=f"{_DESCRIPTION} {index}",
                business_classification=BusinessClassification.NOT_YET_PROCESSED,
                actor="classification-apply-test",
            ),
            ports=ports,
            occurred_at=now(),
            operation=operation,
        ).ref.transaction_id
        for index, booked in enumerate((date(year, 3, 4), date(year, 6, 11), date(year, 9, 23)))
    )


@pytest.fixture
def answers() -> _Answers:
    return _Answers()


@pytest.fixture
def off_host(tmp_path: Path, operation: PinnedAuthorityOperation, answers: _Answers) -> Iterator[_Queue]:
    """A profile the agent reads for off this computer."""
    with operation_runtime(tmp_path, None, lane=DEFAULT_LANE, answer=answers) as runtime:
        yield _Queue(runtime=runtime, operation=operation, movements=_seed(runtime, operation), answers=answers)


@pytest.fixture
def on_host(tmp_path: Path, operation: PinnedAuthorityOperation, answers: _Answers) -> Iterator[_Queue]:
    with operation_runtime(tmp_path, None, lane=ON_HOST_LANE, answer=answers) as runtime:
        yield _Queue(runtime=runtime, operation=operation, movements=_seed(runtime, operation), answers=answers)


def _refusal(settled: SettledOperation, error_type: type[Exception]) -> OperationErrorDetailV1:
    assert settled.condition is OperationTerminalCondition.REFUSED, settled
    detail = settled.published
    assert isinstance(detail, OperationErrorDetailV1), settled
    assert detail.error_code == get_registered_error_code(error_type).code
    assert _DESCRIPTION not in detail.model_dump_json(), "a refusal published a movement's text"
    return detail


def _causes(job: ClassificationJob) -> list[ClassificationItemFailureCause | None]:
    return [item.failure_cause for item in job.items]


def _states(job: ClassificationJob) -> list[ClassificationItemState]:
    return [item.state for item in job.items]


def _accepted(job: ClassificationJob, index: int, business_pct: str | None = None) -> LedgerClassifyJobAcceptedProposal:
    item = job.items[index]
    assert item.proposal is not None
    return LedgerClassifyJobAcceptedProposal(
        movement_id=item.movement_id,
        movement_revision_id=item.proposal.movement_revision_id,
        business_pct=business_pct,
    )


# -- the lane --------------------------------------------------------------------------------------------------------------


def test_a_job_on_a_lane_that_reads_off_this_computer_runs_with_nothing_more(off_host: _Queue) -> None:
    job = off_host.enqueued()

    assert job.lane.reads_off_host is True
    assert _states(off_host.ran(job.job_id)) == [ClassificationItemState.PROPOSED] * 3
    assert len(off_host.runtime.service.runs) == 3


def test_a_lane_changed_after_the_enqueue_refuses_the_run_without_reading_on_the_new_lane(off_host: _Queue) -> None:
    job = off_host.enqueued()
    off_host.runtime.service.serve_lane(_OTHER_OFF_HOST_LANE)

    detail = _refusal(off_host.run(job.job_id), ClassificationJobLaneChangedError)

    assert ("model", _OTHER_OFF_HOST_LANE.model) in {(entry.key, entry.value) for entry in detail.context}
    assert _causes(off_host.jobs().get(job.job_id)) == [ClassificationItemFailureCause.LANE_CHANGED] * 3
    assert off_host.runtime.service.runs == []


# -- apply --------------------------------------------------------------------------------------------------------------------


def test_a_run_applies_nothing_and_an_apply_writes_only_the_accepted_proposals(on_host: _Queue) -> None:
    catalogue_before = on_host.catalogue(operation=pinned_operation_for_tests())
    job = on_host.ran(on_host.enqueued().job_id)
    assert on_host.catalogue(operation=pinned_operation_for_tests()) == catalogue_before, "a run applied a proposal"

    result = on_host.applied(job, (_accepted(job, 0), _accepted(job, 2)))

    assert [(item.movement_id, item.outcome) for item in result.items] == [
        (job.items[0].movement_id, "applied"),
        (job.items[2].movement_id, "applied"),
    ]
    stored = on_host.jobs().get(job.job_id)
    assert _states(stored) == [
        ClassificationItemState.APPLIED,
        ClassificationItemState.PROPOSED,
        ClassificationItemState.APPLIED,
    ]
    assert result.job.revision == stored.revision == job.revision + 1
    catalogue = on_host.catalogue(operation=pinned_operation_for_tests()).transactions
    assert [catalogue[movement].business_classification for movement in on_host.movements] == [
        BusinessClassification.BUSINESS,
        BusinessClassification.NOT_YET_PROCESSED,
        BusinessClassification.BUSINESS,
    ]
    proposal = job.items[0].proposal
    assert proposal is not None
    assert catalogue[on_host.movements[0]].classified_by == proposal.provenance


def test_an_accepted_proposal_whose_movement_changed_is_refused_as_stale_and_marked_stale(on_host: _Queue) -> None:
    job = on_host.ran(on_host.enqueued().job_id)
    on_host.edit_notes(on_host.movements[1], "synthetic note after the proposal")

    result = on_host.applied(job, (_accepted(job, 0), _accepted(job, 1)))

    assert [(item.outcome, item.refusal) for item in result.items] == [
        ("applied", None),
        ("refused", LedgerClassifyJobApplyRefusal.STALE),
    ]
    stored = on_host.jobs().get(job.job_id)
    assert _states(stored)[:2] == [ClassificationItemState.APPLIED, ClassificationItemState.STALE]
    movement = on_host.catalogue(operation=pinned_operation_for_tests()).transactions[on_host.movements[1]]
    assert movement.business_classification is BusinessClassification.NOT_YET_PROCESSED


def test_an_applied_proposal_is_not_applied_twice(on_host: _Queue) -> None:
    job = on_host.ran(on_host.enqueued().job_id)
    on_host.applied(job, (_accepted(job, 0),))
    stored = on_host.jobs().get(job.job_id)
    catalogue = on_host.catalogue(operation=pinned_operation_for_tests())

    result = on_host.applied(stored, (_accepted(job, 0),))

    assert [(item.outcome, item.refusal) for item in result.items] == [
        ("refused", LedgerClassifyJobApplyRefusal.NOT_PROPOSED)
    ]
    assert on_host.catalogue(operation=pinned_operation_for_tests()) == catalogue


def test_a_mixed_proposal_needs_the_persons_business_share(on_host: _Queue) -> None:
    on_host.answers.reply = _MIXED_REPLY
    job = on_host.ran(on_host.enqueued().job_id)

    result = on_host.applied(job, (_accepted(job, 0), _accepted(job, 1, business_pct="0.4")))

    assert [(item.outcome, item.refusal) for item in result.items] == [
        ("refused", LedgerClassifyJobApplyRefusal.BUSINESS_PCT_REQUIRED),
        ("applied", None),
    ]
    movement = on_host.catalogue(operation=pinned_operation_for_tests()).transactions[on_host.movements[1]]
    assert (movement.business_classification, movement.business_pct) == (BusinessClassification.MIXED, Decimal("0.4"))


def test_an_apply_at_a_stale_job_revision_is_refused_and_writes_nothing(on_host: _Queue) -> None:
    job = on_host.ran(on_host.enqueued().job_id)
    catalogue = on_host.catalogue(operation=pinned_operation_for_tests())

    _refusal(
        on_host.apply(job, (_accepted(job, 0),), expected_revision=job.revision - 1),
        ClassificationJobStaleRevisionError,
    )

    assert on_host.catalogue(operation=pinned_operation_for_tests()) == catalogue
    assert on_host.jobs().get(job.job_id) == job


def test_a_movement_the_write_boundary_refuses_is_refused_as_rejected_and_the_others_apply(
    on_host: _Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = on_host.ran(on_host.enqueued().job_id)
    refused = on_host.movements[0]
    before = on_host.catalogue(operation=pinned_operation_for_tests()).transactions[refused]
    monkeypatch.setattr(
        TransactionCatalogueRepository,
        "_serialise_transaction",
        rule_breaking_serialiser(TransactionCatalogueRepository._serialise_transaction, {refused}),
    )

    result = on_host.applied(job, (_accepted(job, 0), _accepted(job, 2)))

    assert [(item.outcome, item.refusal) for item in result.items] == [
        ("refused", LedgerClassifyJobApplyRefusal.REJECTED),
        ("applied", None),
    ]
    monkeypatch.undo()
    assert on_host.catalogue(operation=pinned_operation_for_tests()).transactions[refused] == before
    assert _states(on_host.jobs().get(job.job_id)) == [
        ClassificationItemState.PROPOSED,
        ClassificationItemState.PROPOSED,
        ClassificationItemState.APPLIED,
    ]


# -- profile isolation ---------------------------------------------------------------------------------------------------------


def test_enqueue_and_apply_naming_another_profile_are_refused_before_they_read_or_write(on_host: _Queue) -> None:
    job = on_host.enqueued()
    catalogue = on_host.catalogue(operation=pinned_operation_for_tests())

    _refusal(on_host.enqueue(profile_id=_OTHER_PROFILE), ProfileAccessRefusedError)
    foreign_accept = LedgerClassifyJobAcceptedProposal(
        movement_id=job.items[0].movement_id,
        movement_revision_id=movement_revision_id(catalogue.transactions[job.items[0].movement_id]),
    )
    _refusal(on_host.apply(job, (foreign_accept,), profile_id=_OTHER_PROFILE), ProfileAccessRefusedError)

    assert on_host.jobs().list_jobs() == (job,)
    assert on_host.catalogue(operation=pinned_operation_for_tests()) == catalogue
