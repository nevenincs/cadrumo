"""An agent's session reads a declaration's form, commits nothing by it, and may edit from it.

The registry, its access resolvers, the access policy, the form executor and
the encrypted profile store are the production ones. The agent is an API-key
session whose scope holds every registered operation, every action and every
disclosure, so each answer here is the operation's own policy and never a
ceiling of the grant.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, cast
from uuid import UUID

import pytest
from pydantic import BaseModel
from sqlalchemy import event
from sqlalchemy.engine import Engine

from cadrumo_client.contracts.access_refusals import AccessDecision, AccessDenied
from cadrumo_client.contracts.access_vocabulary import AccessAction, AccessScope, Availability, DisclosureCategory

from ...adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from ...application.modelo.edit_operation_requests import (
    ModeloEditApplyOperationRequestV2,
    ModeloEditPreflightRequestV2,
)
from ...application.modelo.operation_shared import MODELO_EDIT_APPLY_OPERATION_DEFINITION_ID
from ...application.modelo.workbench_operations import (
    MODELO_EDIT_PREFLIGHT_OPERATION_DEFINITION_ID,
    MODELO_WORK_FORM_OPERATION_DEFINITION_ID,
    ModeloWorkbenchFormExecutor,
    ModeloWorkbenchFormRequest,
)
from ...application.modelo.workbench_projection import ModeloWorkbenchFormProjectionV1
from ...application.operations.access_facts import operation_access_facts
from ...application.operations.access_resolution import (
    OperationAccessContext,
    ResolvedOperationAccess,
    resolve_operation_access,
)
from ...application.operations.models import OperationIdentity, OperationRequest
from ...application.operations.owner import OperationExecutorContext
from ...application.tests.access_authority_support import build_access_authority, new_access_binding
from ...application.workbench_capture_memory import WorkbenchCaptureMemoryOwner
from ...core.external_constants import OutputLanguage
from ...core.hashing import content_hash_hex
from ...core.operations import OperationEffect, OperationFrontendProjection
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ..operation_composition_inputs import build_modelo_workbench_read_ports
from .executor_context_stand_ins import RecordedEvents, RecordedOperands, UninterruptedCancellation
from .modelo_operator_work_storage import SEEDED_AT, SeededOperatorWork, seeded_operator_work
from .production_operation_registry import production_operation_registry

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_AGENT_CLIENT = UUID("6cc00000-0000-4000-8000-000000000001")
_BASELINE_REF = "b" * 64
_READ_ACTIONS = (AccessAction.SUBMIT, AccessAction.START, AccessAction.OBSERVE, AccessAction.RESULT)


@pytest.fixture(scope="module")
def work(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SeededOperatorWork]:
    """One calculated declaration of a synthetic taxpayer."""
    with seeded_operator_work(tmp_path_factory.mktemp("agent-form")) as seeded:
        seeded.recalculate()
        yield seeded


def _profile_id(work: SeededOperatorWork) -> UUID:
    return UUID(work.work_unit.bucket_id)


def _form_request(work: SeededOperatorWork) -> OperationRequest[BaseModel]:
    return OperationRequest[BaseModel](
        definition_id=MODELO_WORK_FORM_OPERATION_DEFINITION_ID,
        subject_ref=work.work_unit_id,
        payload=ModeloWorkbenchFormRequest(
            profile_id=_profile_id(work), work_unit_id=work.work_unit_id, output_language=OutputLanguage.ES
        ),
    )


def _apply_request(work: SeededOperatorWork) -> OperationRequest[BaseModel]:
    return OperationRequest[BaseModel](
        definition_id=MODELO_EDIT_APPLY_OPERATION_DEFINITION_ID,
        subject_ref=work.work_unit_id,
        payload=ModeloEditApplyOperationRequestV2(
            profile_id=_profile_id(work), work_unit_id=work.work_unit_id, financial_baseline_ref=_BASELINE_REF
        ),
    )


def _preflight_request(work: SeededOperatorWork) -> OperationRequest[BaseModel]:
    return OperationRequest[BaseModel](
        definition_id=MODELO_EDIT_PREFLIGHT_OPERATION_DEFINITION_ID,
        subject_ref=work.work_unit_id,
        payload=ModeloEditPreflightRequestV2(
            profile_id=_profile_id(work),
            work_unit_id=work.work_unit_id,
            financial_baseline_ref=_BASELINE_REF,
            output_language=OutputLanguage.ES,
        ),
    )


def _resolved(
    work: SeededOperatorWork, request: OperationRequest[BaseModel], action: AccessAction
) -> ResolvedOperationAccess:
    registry = production_operation_registry()
    return resolve_operation_access(
        registry=registry,
        request=request,
        context=OperationAccessContext(
            profile_id=_profile_id(work),
            destination_id=_AGENT_CLIENT,
            action=action,
            frontend=OperationFrontendProjection.EXTERNAL_CLIENT,
            contract=registry.lookup_public_contract(request.definition_id),
            published_authority=Availability.AVAILABLE,
            authority_operation=work.operation,
        ),
    )


def _decide(
    work: SeededOperatorWork,
    request: OperationRequest[BaseModel],
    action: AccessAction,
    *,
    human: bool = False,
    read_only: bool = False,
) -> AccessDecision:
    """Put one access to the real policy, as the agent's session or as the person's."""
    registry = production_operation_registry()
    resolved = _resolved(work, request, action)
    scope = AccessScope(
        operations=frozenset(item.contract.definition_id for item in registry.public_registrations),
        actions=frozenset(AccessAction),
        disclosures=resolved.policy.disclosures,
        periods=None,
        allow_period_independent=True,
        allow_delegation=False,
        allow_changes_records=not read_only,
        allow_network=not read_only,
    )
    authority = build_access_authority(
        binding=new_access_binding(_profile_id(work)),
        now=SEEDED_AT,
        grant_scope=scope,
        human=human,
        client_id=_AGENT_CLIENT,
    )
    return authority.evaluate(registry=registry, request=resolved.request, policy=resolved.policy)


@pytest.mark.parametrize("action", _READ_ACTIONS)
@pytest.mark.parametrize("read_only", [False, True])
def test_an_agent_session_is_admitted_to_every_step_of_reading_the_form(
    work: SeededOperatorWork, action: AccessAction, read_only: bool
) -> None:
    decision = _decide(work, _form_request(work), action, read_only=read_only)

    assert not isinstance(decision, AccessDenied), decision


def test_the_form_holds_no_commit_door_and_is_recorded_as_a_local_read(work: SeededOperatorWork) -> None:
    resolved = _resolved(work, _form_request(work), AccessAction.RESULT)
    facts = operation_access_facts(MODELO_WORK_FORM_OPERATION_DEFINITION_ID)

    assert AccessAction.COMMIT not in resolved.policy.actions
    assert (facts.changes_records, facts.reaches_network) == (False, False)
    assert {item.category for item in resolved.policy.disclosures} == {
        DisclosureCategory.PROFILE_VALUES,
        DisclosureCategory.TAX_VALUES,
    }
    assert resolved.policy.periods == frozenset({work.work_unit.period})


@pytest.mark.parametrize("build", [_apply_request, _preflight_request], ids=["apply", "preflight"])
def test_an_agent_session_is_admitted_to_the_edit_like_a_persons(
    work: SeededOperatorWork, build: Callable[[SeededOperatorWork], OperationRequest[BaseModel]]
) -> None:
    request = build(work)

    for human in (False, True):
        decision = _decide(work, request, AccessAction.SUBMIT, human=human)
        assert not isinstance(decision, AccessDenied), decision


@dataclass(frozen=True, slots=True)
class _Context:
    identity: OperationIdentity
    authority_operation: PinnedAuthorityOperation
    events: RecordedEvents = field(default_factory=RecordedEvents)
    cancellation: UninterruptedCancellation = field(default_factory=UninterruptedCancellation)
    operands: RecordedOperands = field(default_factory=RecordedOperands)


@contextmanager
def _store_writes() -> Generator[list[str]]:
    """Every SQL statement sent meanwhile, by any engine, that is not a plain read."""
    written: list[str] = []

    def record(_connection: object, _cursor: object, statement: str, *_rest: object) -> None:
        if statement.split(None, 1)[0].upper() not in {"SELECT", "PRAGMA", "BEGIN"}:
            written.append(statement)

    event.listen(Engine, "before_cursor_execute", record)
    try:
        yield written
    finally:
        event.remove(Engine, "before_cursor_execute", record)


def test_reading_the_form_writes_no_record_event_or_index_row(work: SeededOperatorWork) -> None:
    """The production executor over the production ports reports no effect and sends the store no write."""
    contracts = production_operation_registry().public_contract_set
    memory = WorkbenchCaptureMemoryOwner()
    executor = ModeloWorkbenchFormExecutor(
        ports_factory=build_modelo_workbench_read_ports, contracts=lambda: contracts, capture_memory=memory
    )
    context = _Context(
        identity=OperationIdentity(
            operation_id=content_hash_hex({"read": "agent-form"}),
            definition_id=MODELO_WORK_FORM_OPERATION_DEFINITION_ID,
            subject_ref=work.work_unit_id,
        ),
        authority_operation=work.operation,
    )
    request = cast(Any, _form_request(work))
    epoch = secure_object_repository_for_bucket(work.work_unit.bucket_id).content_epoch
    before = epoch()

    with _store_writes() as written:
        asyncio.run(executor.execute(request, cast(OperationExecutorContext, context)))
    memory.close()

    (form,) = context.operands.results
    assert isinstance(form, ModeloWorkbenchFormProjectionV1)
    assert form.calculation_revision_id == work.require_head().calculation_revision_id
    assert form.admitted_baseline is not None
    assert context.events.effects == [OperationEffect.NONE]
    assert written == []
    assert epoch() == before


def test_the_write_witness_sees_a_write(work: SeededOperatorWork) -> None:
    """A created sibling is a write, so an empty witness means something."""
    before = secure_object_repository_for_bucket(work.work_unit.bucket_id).content_epoch()
    with _store_writes() as written:
        work.sibling("2T")

    assert written
    assert secure_object_repository_for_bucket(work.work_unit.bucket_id).content_epoch() != before
