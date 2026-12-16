"""Whole-profile access, strict transport, and terminal receipts for ledger rules."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Iterable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import cast, override
from uuid import UUID

import pytest
from pydantic import BaseModel, ValidationError
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import AccessAction

from ....application.ledger.action_ports import LedgerActionPorts
from ....application.ledger.actions_common import save_transaction_catalogue_and_events
from ....application.ledger.commit_fence import (
    LedgerCommitAttemptTracker,
    TrackedLedgerTransactionRepository,
    is_guaranteed_prewrite_failure,
    run_with_ledger_commit_fence,
)
from ....application.ledger.persistence_ports import LedgerPersistenceConflictError
from ....application.ledger.protocols import (
    BucketEventHistoryCoCommitWriterProtocol,
    TransactionRowCoCommitWriterProtocol,
)
from ....application.ledger.rule_repository import LedgerClassificationRuleRepositoryProtocol
from ....application.operations import profile_guard
from ....application.operations.access_resolution import OperationAccessContext, resolve_operation_access
from ....application.operations.models import OperationIdentity, OperationRequest, OperationTerminalReceipt
from ....application.operations.owner import OperationExecutorContext
from ....application.operations.registry import OperationPublicDefinitionRegistrationV1, OperationRegistry
from ....application.operations.registry_schema_validation import strict_model_json_schema
from ....application.operations.request_schema_wording import text_free_json_schema
from ....application.user_profile.access_errors import ProfileAccessRefusedError
from ....core.operations import (
    OperationEffect,
    OperationFrontendProjection,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ....core.secure_object_write import SecureObjectWrite
from ....domain.buckets.event import BucketEventHistoryCatalogue
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.transactions.classification_rule import LedgerClassificationRule
from ....domain.transactions.date_partition import LedgerDatePartition
from ....domain.transactions.enums import BusinessClassification
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.tests.in_memory_ledger_reads import InMemoryLedgerReads
from ..manual_read import LedgerSelectionNeedsPeriodError
from ..rule_contracts import (
    LedgerRuleAddProjection,
    LedgerRuleAddRequest,
    LedgerRuleApplyExecutionResult,
    LedgerRuleApplyProjection,
    LedgerRuleApplyRequest,
    LedgerRuleListProjection,
    LedgerRuleListRequest,
    LedgerRuleRowProjection,
)
from ..rule_operation import (
    LEDGER_RULE_ADD_OPERATION_DEFINITION_ID,
    LEDGER_RULE_APPLY_OPERATION_DEFINITION_ID,
    LEDGER_RULE_LIST_OPERATION_DEFINITION_ID,
    LedgerRuleApplyExecutor,
    TrackedRuleRepository,
    build_ledger_rule_add_definition,
    build_ledger_rule_add_registration,
    build_ledger_rule_apply_definition,
    build_ledger_rule_apply_registration,
    build_ledger_rule_list_definition,
    build_ledger_rule_list_registration,
)
from ..rule_results import LEDGER_RULE_VALIDATION_REFUSAL_CODE
from .in_memory_plain_counts import InMemoryPlainCounts
from .registration_access_context_support import registration_access_context

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")
_OTHER_PROFILE = UUID("6bb00000-0000-4000-8000-0000000000bb")
_NOW = datetime(2026, 5, 8, 10, 15, tzinfo=UTC)


def _executor_context(
    *,
    definition_id: str = LEDGER_RULE_APPLY_OPERATION_DEFINITION_ID,
) -> tuple[OperationExecutorContext, PinnedAuthorityOperation, list[str], list[OperationEffect], list[BaseModel]]:
    operation = cast(PinnedAuthorityOperation, object())
    phases: list[str] = []
    effects: list[OperationEffect] = []
    operands: list[BaseModel] = []

    async def phase(value: str) -> None:
        phases.append(value)

    async def effect(value: OperationEffect) -> None:
        effects.append(value)

    async def put(operand: BaseModel, *, written_at: datetime) -> str:
        assert written_at.tzinfo is not None
        operands.append(operand)
        return "rule-apply-result"

    context = cast(
        OperationExecutorContext,
        SimpleNamespace(
            identity=OperationIdentity(
                operation_id="c" * 64,
                definition_id=definition_id,
                subject_ref=profile_operation_subject(str(_PROFILE)),
            ),
            authority_operation=operation,
            events=SimpleNamespace(phase=phase, effect=effect),
            operands=SimpleNamespace(put=put),
        ),
    )
    return context, operation, phases, effects, operands


class _EmptyTransactionRepository(InMemoryPlainCounts):
    def __init__(self, *, bucket_id: str) -> None:
        self.bucket_id = bucket_id
        self.load_calls = 0

    @override
    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        self.load_calls += 1
        return TransactionCatalogue()


class _EmptyRuleRepository:
    def __init__(self) -> None:
        self.list_calls = 0

    def save(self, payload: LedgerClassificationRule) -> None:
        raise AssertionError(f"dry-run must not save a rule: {payload.rule_id}")

    def list_rules(self) -> tuple[LedgerClassificationRule, ...]:
        self.list_calls += 1
        return ()

    def delete(self, identifier: str) -> bool:
        raise AssertionError(f"dry-run must not delete a rule: {identifier}")


def _executor_ports(
    *,
    bucket_id: str,
    operation: object,
    transaction_repository: _EmptyTransactionRepository,
) -> LedgerActionPorts:
    return cast(
        LedgerActionPorts,
        SimpleNamespace(
            operation=operation,
            transaction_repository=transaction_repository,
            state_tally_reader=transaction_repository,
            invoice_repository=SimpleNamespace(bucket_id=bucket_id),
            work_unit_repository=SimpleNamespace(bucket_id=bucket_id),
            calculation_repository=SimpleNamespace(bucket_id=bucket_id),
        ),
    )


def _apply_request(
    *,
    definition_id: str = LEDGER_RULE_APPLY_OPERATION_DEFINITION_ID,
    payload: LedgerRuleApplyRequest | None = None,
) -> OperationRequest[LedgerRuleApplyRequest]:
    return OperationRequest[LedgerRuleApplyRequest](
        definition_id=definition_id,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=payload if payload is not None else LedgerRuleApplyRequest(profile_id=_PROFILE, dry_run=True),
    )


def _rule(*, pattern: str = "^office", priority: int = 12, created_at: datetime = _NOW) -> LedgerClassificationRule:
    return LedgerClassificationRule.create(
        description_pattern=pattern,
        classification=BusinessClassification.BUSINESS,
        category_id="material_oficina",
        priority=priority,
        actor="rule-test-operator",
        created_at=created_at,
    )


def _registry() -> tuple[OperationRegistry, dict[str, OperationPublicDefinitionRegistrationV1]]:
    def unused_repository(*, bucket_id: str) -> LedgerClassificationRuleRepositoryProtocol:
        raise AssertionError(f"unexpected repository composition for {bucket_id}")

    def unused_ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerActionPorts:
        raise AssertionError(f"unexpected ports composition for {bucket_id}: {operation!r}")

    add = build_ledger_rule_add_definition(unused_repository)
    listing = build_ledger_rule_list_definition(unused_repository)
    apply = build_ledger_rule_apply_definition(unused_ports, unused_repository)
    registrations = {
        LEDGER_RULE_ADD_OPERATION_DEFINITION_ID: build_ledger_rule_add_registration(add),
        LEDGER_RULE_LIST_OPERATION_DEFINITION_ID: build_ledger_rule_list_registration(listing),
        LEDGER_RULE_APPLY_OPERATION_DEFINITION_ID: build_ledger_rule_apply_registration(apply),
    }
    return (
        OperationRegistry(
            definitions=(add, listing, apply),
            public_registrations=tuple(registrations[key] for key in sorted(registrations)),
        ),
        registrations,
    )


def _request(definition_id: str, *, profile_id: UUID = _PROFILE, dry_run: bool = False) -> OperationRequest[BaseModel]:
    if definition_id == LEDGER_RULE_ADD_OPERATION_DEFINITION_ID:
        payload: BaseModel = LedgerRuleAddRequest(
            profile_id=profile_id,
            description_pattern="^office",
            classification=BusinessClassification.BUSINESS,
            category_id="material_oficina",
        )
    elif definition_id == LEDGER_RULE_LIST_OPERATION_DEFINITION_ID:
        payload = LedgerRuleListRequest(profile_id=profile_id)
    else:
        payload = LedgerRuleApplyRequest(profile_id=profile_id, dry_run=dry_run)
    return OperationRequest[BaseModel](
        definition_id=definition_id,
        subject_ref=profile_operation_subject(str(profile_id)),
        payload=payload,
    )


def _access_context(
    registration: OperationPublicDefinitionRegistrationV1,
    *,
    profile_id: UUID = _PROFILE,
    frontend: OperationFrontendProjection = OperationFrontendProjection.CLI,
) -> OperationAccessContext:
    return registration_access_context(
        registration, profile_id=profile_id, action=AccessAction.SUBMIT, frontend=frontend
    )


@pytest.mark.parametrize(
    ("definition_id", "dry_run", "commit_required"),
    (
        (LEDGER_RULE_ADD_OPERATION_DEFINITION_ID, False, True),
        (LEDGER_RULE_LIST_OPERATION_DEFINITION_ID, False, False),
        (LEDGER_RULE_APPLY_OPERATION_DEFINITION_ID, False, True),
        (LEDGER_RULE_APPLY_OPERATION_DEFINITION_ID, True, False),
    ),
)
def test_access_is_exact_profile_and_all_period_with_commit_only_for_writes(
    definition_id: str,
    dry_run: bool,
    commit_required: bool,
) -> None:
    registry, registrations = _registry()
    context = _access_context(registrations[definition_id])

    resolved = resolve_operation_access(
        registry=registry,
        request=_request(definition_id, dry_run=dry_run),
        context=context,
    )

    assert resolved.request.profile_id == _PROFILE
    assert resolved.request.period_independent is True
    assert resolved.request.periods == frozenset()
    assert resolved.policy.requires_all_periods is True
    assert (AccessAction.COMMIT in resolved.policy.actions) is commit_required


def test_access_refuses_a_different_context_profile() -> None:
    registry, registrations = _registry()
    with pytest.raises(ProfileAccessRefusedError):
        resolve_operation_access(
            registry=registry,
            request=_request(LEDGER_RULE_LIST_OPERATION_DEFINITION_ID),
            context=_access_context(registrations[LEDGER_RULE_LIST_OPERATION_DEFINITION_ID], profile_id=_OTHER_PROFILE),
        )


@pytest.mark.parametrize("frontend", sorted(OperationFrontendProjection))
def test_rule_list_is_admitted_on_every_frontend_without_a_commit_door(frontend: OperationFrontendProjection) -> None:
    registry, registrations = _registry()
    registration = registrations[LEDGER_RULE_LIST_OPERATION_DEFINITION_ID]

    resolved = resolve_operation_access(
        registry=registry,
        request=_request(LEDGER_RULE_LIST_OPERATION_DEFINITION_ID),
        context=_access_context(registration, frontend=frontend),
    )

    assert resolved.request.frontend is frontend
    assert resolved.request.profile_id == _PROFILE
    assert resolved.request.period_independent is True
    assert AccessAction.COMMIT not in resolved.policy.actions


@pytest.mark.parametrize(
    "definition_id",
    (LEDGER_RULE_ADD_OPERATION_DEFINITION_ID, LEDGER_RULE_APPLY_OPERATION_DEFINITION_ID),
)
@pytest.mark.parametrize("frontend", sorted(OperationFrontendProjection))
def test_rule_writes_are_admitted_on_every_frontend_with_a_commit_door(
    definition_id: str, frontend: OperationFrontendProjection
) -> None:
    registry, registrations = _registry()
    registration = registrations[definition_id]

    resolved = resolve_operation_access(
        registry=registry,
        request=_request(definition_id),
        context=_access_context(registration, frontend=frontend),
    )

    assert resolved.request.frontend is frontend
    assert resolved.request.period_independent is True
    assert AccessAction.COMMIT in resolved.policy.actions


def _apply_access_request(*, reaffirm: bool, dry_run: bool) -> OperationRequest[BaseModel]:
    return OperationRequest[BaseModel](
        definition_id=LEDGER_RULE_APPLY_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=LedgerRuleApplyRequest(profile_id=_PROFILE, reaffirm=reaffirm, dry_run=dry_run),
    )


@pytest.mark.parametrize(
    ("reaffirm", "dry_run", "commit_required"),
    ((False, False, True), (True, False, True), (False, True, False), (True, True, False)),
    ids=("classifies-unprocessed-rows", "reaffirms", "previews", "previews-a-reaffirming-run"),
)
def test_a_rule_run_is_granted_the_same_policy_on_every_frontend(
    reaffirm: bool, dry_run: bool, commit_required: bool
) -> None:
    registry, registrations = _registry()
    request = _apply_access_request(reaffirm=reaffirm, dry_run=dry_run)

    policies = {
        frontend: resolve_operation_access(
            registry=registry,
            request=request,
            context=_access_context(registrations[LEDGER_RULE_APPLY_OPERATION_DEFINITION_ID], frontend=frontend),
        ).policy
        for frontend in OperationFrontendProjection
    }

    assert len(set(policies.values())) == 1
    assert all((AccessAction.COMMIT in policy.actions) is commit_required for policy in policies.values())


def test_registrations_wire_graphs_are_closed() -> None:
    registry, registrations = _registry()
    assert {definition.definition_id for definition in registry.definitions} >= set(registrations)
    for definition_id in (LEDGER_RULE_ADD_OPERATION_DEFINITION_ID, LEDGER_RULE_APPLY_OPERATION_DEFINITION_ID):
        definition = registry.lookup(definition_id)
        registration = registrations[definition_id]
        assert definition.refusal_detail_codes == frozenset({LEDGER_RULE_VALIDATION_REFUSAL_CODE})
        assert registration.result_projector is not None
        result_schema = registration.contract.result_schema
        assert result_schema is not None
        assert registry.lookup_public_schema_binding(result_schema).model_type is not definition.result_type
    listing = registry.lookup(LEDGER_RULE_LIST_OPERATION_DEFINITION_ID)
    assert listing.result_type is LedgerRuleListProjection
    assert listing.refusal_detail_codes == frozenset()
    assert registrations[LEDGER_RULE_LIST_OPERATION_DEFINITION_ID].result_projector is None
    assert LedgerRuleAddRequest.model_json_schema()["additionalProperties"] is False
    assert LedgerRuleListProjection.model_json_schema()["additionalProperties"] is False
    assert LedgerRuleApplyProjection.model_json_schema()["additionalProperties"] is False

    add_request = cast(LedgerRuleAddRequest, _request(LEDGER_RULE_ADD_OPERATION_DEFINITION_ID).payload)
    assert LedgerRuleAddRequest.model_validate_json(add_request.model_dump_json()) == add_request
    with pytest.raises(ValidationError):
        LedgerRuleListRequest.model_validate({"profile_id": str(_PROFILE), "all_profiles": True})


def test_rule_rows_preserve_every_stored_field_across_operation_dtos() -> None:
    source = _rule(created_at=_NOW.replace(microsecond=123456))
    row = LedgerRuleRowProjection.from_rule(source)
    add = LedgerRuleAddProjection(profile_id=_PROFILE, outcome="added", rule=row)
    listing = LedgerRuleListProjection(profile_id=_PROFILE, rules=(row,))
    sealed_add = LedgerRuleAddProjection.model_validate_json(add.model_dump_json())
    sealed_list = LedgerRuleListProjection.model_validate_json(listing.model_dump_json())

    assert sealed_add.rule == row
    assert sealed_list.rules == (row,)
    assert row.rule_id == source.rule_id
    assert row.description_pattern == source.description_pattern
    assert row.classification is source.classification
    assert row.category_id == source.category_id
    assert row.priority == source.priority
    assert row.actor == source.actor
    assert row.created_at == source.created_at
    assert sealed_add.rule is not None
    assert sealed_add.rule.created_at.microsecond == 123456
    assert sealed_list.rules[0].created_at.microsecond == 123456


@pytest.mark.parametrize("model", [LedgerRuleAddProjection, LedgerRuleListProjection, LedgerRuleApplyProjection])
def test_rule_public_projections_compile_under_the_canonical_schema_contract(model: type[BaseModel]) -> None:
    schema = strict_model_json_schema(model)
    assert schema["additionalProperties"] is False
    assert schema == text_free_json_schema(model.model_json_schema(mode="validation"))
    assert schema == text_free_json_schema(model.model_json_schema(mode="serialization"))


@pytest.mark.parametrize("created_at", [_NOW.replace(tzinfo=None), _NOW.astimezone(timezone(timedelta(hours=1)))])
def test_rule_public_rows_refuse_unknown_or_non_utc_creation_instants(created_at: datetime) -> None:
    raw = LedgerRuleRowProjection.from_rule(_rule()).model_dump(mode="python") | {"created_at": created_at}
    with pytest.raises(ValidationError):
        LedgerRuleRowProjection.model_validate(raw)


def test_apply_projector_keeps_partial_receipt_typed_and_rejects_wrong_effect() -> None:
    registration_id = LEDGER_RULE_APPLY_OPERATION_DEFINITION_ID
    refusal = LedgerRuleApplyProjection(
        profile_id=_PROFILE,
        outcome="validation_error",
        validation_code="invalid_command",
        validation_messages=("transaction update was refused before its write boundary",),
    )
    receipt = OperationTerminalReceipt(
        identity=OperationIdentity(
            operation_id="a" * 64,
            definition_id=registration_id,
            subject_ref=profile_operation_subject(str(_PROFILE)),
        ),
        revision=1,
        condition=OperationTerminalCondition.REFUSED,
        effect=OperationEffect.PARTIAL,
        settled_at=_NOW,
        refusal_ref=LEDGER_RULE_VALIDATION_REFUSAL_CODE,
        refusal_detail_ref="c" * 64,
    )

    def unused_ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerActionPorts:
        raise AssertionError(f"unexpected ports composition for {bucket_id}: {operation!r}")

    def unused_repository(*, bucket_id: str) -> LedgerClassificationRuleRepositoryProtocol:
        raise AssertionError(f"unexpected repository composition for {bucket_id}")

    registration = build_ledger_rule_apply_registration(
        build_ledger_rule_apply_definition(unused_ports, unused_repository)
    )
    projected = registration.result_projector
    assert projected is not None
    stored = LedgerRuleApplyExecutionResult(projection=refusal)
    assert projected(stored, receipt) == refusal
    with pytest.raises(ValueError, match="invalid ledger rule apply result"):
        projected(refusal, receipt)

    wrong_effect = receipt.model_copy(update={"effect": OperationEffect.UPDATED})
    with pytest.raises(ValueError, match="incompatible terminal receipt"):
        projected(stored, wrong_effect)


class _FenceProbe:
    def __init__(self) -> None:
        self.active = False
        self.entries = 0

    @asynccontextmanager
    async def irreversible_section(self) -> AsyncGenerator[None]:
        assert not self.active
        self.active = True
        self.entries += 1
        try:
            yield
        finally:
            self.active = False


class _EventHistoryProbe:
    def __init__(self, fence: _FenceProbe) -> None:
        self._fence = fence
        self.reads = 0

    def exists(self) -> bool:
        return False

    def load(self) -> BucketEventHistoryCatalogue:
        return BucketEventHistoryCatalogue()

    def save(self, catalogue: BucketEventHistoryCatalogue) -> None:
        raise AssertionError(f"unexpected standalone event save: {catalogue!r}")

    def to_secure_object_write(
        self,
        catalogue: BucketEventHistoryCatalogue,
        *,
        expected_revision_id: str | None = None,
    ) -> SecureObjectWrite:
        assert not self._fence.active
        _ = catalogue, expected_revision_id
        return cast(SecureObjectWrite, object())

    def load_revisioned(self) -> tuple[BucketEventHistoryCatalogue, str]:
        assert not self._fence.active, "retry reads must happen outside the co-commit fence"
        self.reads += 1
        return BucketEventHistoryCatalogue(), f"event-revision-{self.reads}"


class _ConflictThenWriteProbe(InMemoryLedgerReads):
    def __init__(self, fence: _FenceProbe, *, fail_after_mutation: bool) -> None:
        self._fence = fence
        self._fail_after_mutation = fail_after_mutation
        self.calls = 0
        self.mutated = False
        self.bucket_id = str(_PROFILE)

    def exists(self, *, operation: PinnedAuthorityOperation) -> bool:
        return False

    @override
    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        return TransactionCatalogue()

    @override
    def load_for_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        _ = start, end
        return TransactionCatalogue()

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        _ = tuple(transaction_ids)
        return TransactionCatalogue()

    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        _ = start, end
        return LedgerDatePartition(in_window=TransactionCatalogue(), index_complete=True)

    def save(self, catalogue: TransactionCatalogue, *, operation: PinnedAuthorityOperation) -> None:
        raise AssertionError(f"unexpected standalone transaction save: {catalogue!r}")

    def save_with_secure_object_writes(
        self,
        catalogue: TransactionCatalogue,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        assert self._fence.active, "the co-commit must run inside the operation fence"
        _ = catalogue, extra_writes
        self.calls += 1
        if self.calls == 1:
            raise LedgerPersistenceConflictError("test revision changed before the co-commit")
        self.mutated = True
        if self._fail_after_mutation:
            raise ValueError("test repository raised after a possible partial mutation")

    def replace_if_current_with_secure_object_writes(
        self,
        current: Transaction,
        replacement: Transaction,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        _ = current, replacement, extra_writes
        raise AssertionError("unexpected baseline-guarded transaction write")


class _EffectProbe:
    def __init__(self) -> None:
        self.effects: list[OperationEffect] = []

    async def effect(self, effect: OperationEffect) -> None:
        self.effects.append(effect)


@pytest.mark.parametrize("fail_after_mutation", [False, True])
def test_canonical_co_commit_retries_outside_fence_and_preserves_uncertain_write(
    fail_after_mutation: bool,
) -> None:
    fence = _FenceProbe()
    events = _EffectProbe()
    event_repository = _EventHistoryProbe(fence)
    backing_repository = _ConflictThenWriteProbe(fence, fail_after_mutation=fail_after_mutation)
    tracker = LedgerCommitAttemptTracker()
    tracked_repository = TrackedLedgerTransactionRepository(backing_repository, tracker)
    assert not isinstance(tracked_repository, TransactionRowCoCommitWriterProtocol)
    context = cast(
        OperationExecutorContext,
        SimpleNamespace(cancellation=fence, events=events),
    )

    def canonical_co_commit() -> None:
        save_transaction_catalogue_and_events(
            transaction_repository=tracked_repository,
            event_repository=cast(BucketEventHistoryCoCommitWriterProtocol, event_repository),
            catalogue=TransactionCatalogue(),
            events=(),
            operation=pinned_operation_for_tests(),
        )

    if fail_after_mutation:
        with pytest.raises(ValueError, match="after a possible partial mutation"):
            asyncio.run(
                run_with_ledger_commit_fence(
                    canonical_co_commit,
                    tracker=tracker,
                    context=context,
                    task_name="ledger.rule.apply-test",
                )
            )
    else:
        asyncio.run(
            run_with_ledger_commit_fence(
                canonical_co_commit,
                tracker=tracker,
                context=context,
                task_name="ledger.rule.apply-test",
            )
        )

    assert backing_repository.calls == 2
    assert backing_repository.mutated is True
    assert event_repository.reads == 2
    assert fence.entries == 2
    assert fence.active is False
    assert tracker.attempt_count == 2
    assert tracker.confirmed_write is (not fail_after_mutation)
    assert tracker.has_uncertain_write is fail_after_mutation
    assert is_guaranteed_prewrite_failure(tracker) is False
    assert events.effects == (
        [OperationEffect.UNKNOWN, OperationEffect.NONE, OperationEffect.UNKNOWN]
        if fail_after_mutation
        else [OperationEffect.UNKNOWN, OperationEffect.NONE, OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    )


class _RuleRepositoryProbe:
    def __init__(self, fence: _FenceProbe) -> None:
        self._fence = fence
        self.saved: list[LedgerClassificationRule] = []

    def save(self, payload: LedgerClassificationRule) -> None:
        assert self._fence.active, "the encrypted rule save must run inside the operation fence"
        self.saved.append(payload)

    def list_rules(self) -> tuple[LedgerClassificationRule, ...]:
        return tuple(self.saved)

    def delete(self, identifier: str) -> bool:
        raise AssertionError(f"adding a rule must not delete one: {identifier}")


def test_rule_add_save_uses_the_same_precise_writer_fence() -> None:
    fence = _FenceProbe()
    events = _EffectProbe()
    repository = _RuleRepositoryProbe(fence)
    tracker = LedgerCommitAttemptTracker()
    tracked_repository = TrackedRuleRepository(repository, tracker)
    context = cast(
        OperationExecutorContext,
        SimpleNamespace(cancellation=fence, events=events),
    )

    asyncio.run(
        run_with_ledger_commit_fence(
            lambda: tracked_repository.save(_rule()),
            tracker=tracker,
            context=context,
            task_name="ledger.rule.add-test",
        )
    )

    assert len(repository.saved) == 1
    assert fence.entries == 1
    assert fence.active is False
    assert tracker.confirmed_write is True
    assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]


def test_rule_apply_dry_run_uses_the_real_empty_plan_and_matching_pinned_ports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context, operation, phases, effects, operands = _executor_context()
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    transaction_repository = _EmptyTransactionRepository(bucket_id=str(_PROFILE))
    rule_repository = _EmptyRuleRepository()
    ports_calls: list[tuple[str, PinnedAuthorityOperation]] = []
    repository_calls: list[str] = []

    def ports_factory(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerActionPorts:
        ports_calls.append((bucket_id, operation))
        return _executor_ports(
            bucket_id=bucket_id,
            operation=operation,
            transaction_repository=transaction_repository,
        )

    def repository_factory(*, bucket_id: str) -> LedgerClassificationRuleRepositoryProtocol:
        repository_calls.append(bucket_id)
        return rule_repository

    result = asyncio.run(LedgerRuleApplyExecutor(ports_factory, repository_factory).execute(_apply_request(), context))

    assert result == "rule-apply-result"
    assert phases == [LEDGER_RULE_APPLY_OPERATION_DEFINITION_ID]
    assert effects == [OperationEffect.NONE]
    assert ports_calls == [(str(_PROFILE), operation)]
    assert repository_calls == [str(_PROFILE)]
    # The plain tally and one page of the classification index each derive from the double's rows.
    assert transaction_repository.load_calls == 2
    assert rule_repository.list_calls == 1
    assert len(operands) == 1
    assert isinstance(operands[0], LedgerRuleApplyExecutionResult)
    assert operands[0].projection.outcome == "dry_run"
    assert operands[0].projection.dry_run is True
    assert operands[0].projection.would_match == ()
    assert operands[0].projection.count == 0


def test_rule_apply_refuses_matching_wrong_definition_before_phase_or_composition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wrong_definition = LEDGER_RULE_LIST_OPERATION_DEFINITION_ID
    context, _operation, phases, effects, operands = _executor_context(definition_id=wrong_definition)
    request = _apply_request(definition_id=wrong_definition)
    factory_calls: list[str] = []

    def active_bucket_must_not_be_read() -> str:
        raise AssertionError("expected-definition refusal must precede the shared profile guard")

    def unexpected_ports_factory(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerActionPorts:
        _ = operation
        factory_calls.append(bucket_id)
        raise AssertionError("expected-definition refusal must precede port composition")

    def unexpected_repository_factory(*, bucket_id: str) -> LedgerClassificationRuleRepositoryProtocol:
        factory_calls.append(bucket_id)
        raise AssertionError("expected-definition refusal must precede repository composition")

    monkeypatch.setattr(profile_guard, "require_active_bucket_id", active_bucket_must_not_be_read)

    with pytest.raises(ProfileAccessRefusedError) as refused:
        asyncio.run(
            LedgerRuleApplyExecutor(unexpected_ports_factory, unexpected_repository_factory).execute(request, context)
        )

    assert refused.value.reason is AccessDenialCode.PROFILE_MISMATCH
    assert phases == []
    assert factory_calls == []
    assert effects == []
    assert operands == []


def test_rule_apply_refuses_mismatched_port_pin_before_planning_or_effects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context, operation, phases, effects, operands = _executor_context()
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    transaction_repository = _EmptyTransactionRepository(bucket_id=str(_PROFILE))
    rule_repository = _EmptyRuleRepository()
    other_operation = cast(PinnedAuthorityOperation, object())
    ports_calls: list[tuple[str, PinnedAuthorityOperation]] = []
    repository_calls: list[str] = []

    def ports_factory(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerActionPorts:
        ports_calls.append((bucket_id, operation))
        return _executor_ports(
            bucket_id=bucket_id,
            operation=other_operation,
            transaction_repository=transaction_repository,
        )

    def repository_factory(*, bucket_id: str) -> LedgerClassificationRuleRepositoryProtocol:
        repository_calls.append(bucket_id)
        return rule_repository

    with pytest.raises(ProfileAccessRefusedError) as refused:
        asyncio.run(LedgerRuleApplyExecutor(ports_factory, repository_factory).execute(_apply_request(), context))

    assert refused.value.reason is AccessDenialCode.PROFILE_MISMATCH
    assert phases == [LEDGER_RULE_APPLY_OPERATION_DEFINITION_ID]
    assert effects == []
    assert operands == []
    assert ports_calls == [(str(_PROFILE), operation)]
    assert repository_calls == [str(_PROFILE)]
    assert transaction_repository.load_calls == 0
    assert rule_repository.list_calls == 0


def test_rule_apply_with_reaffirm_and_no_period_is_refused_having_written_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context, _operation, _phases, effects, operands = _executor_context()
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    transaction_repository = _EmptyTransactionRepository(bucket_id=str(_PROFILE))

    def ports_factory(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerActionPorts:
        return _executor_ports(bucket_id=bucket_id, operation=operation, transaction_repository=transaction_repository)

    request = _apply_request(payload=LedgerRuleApplyRequest(profile_id=_PROFILE, reaffirm=True))
    with pytest.raises(LedgerSelectionNeedsPeriodError):
        asyncio.run(
            LedgerRuleApplyExecutor(ports_factory, lambda *, bucket_id: _EmptyRuleRepository()).execute(
                request, context
            )
        )

    assert effects == [OperationEffect.NONE]
    assert operands == []
    assert transaction_repository.load_calls == 0
