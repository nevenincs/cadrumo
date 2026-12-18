"""An agent's key session prepares, edits, files locally and discards a declaration with nobody else present.

Each case takes one operation's seeded request on a synthetic profile. The real
resolver and the real access policy admit it, step by step, to an API-key
session on the external client frontend, and the real supervised executor then
runs it to success under that session.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import BaseModel

from cadrumo_client.contracts.access_refusals import AccessDenied
from cadrumo_client.contracts.access_vocabulary import AccessAction, AccessScope

from ...adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from ...adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from ...application.modelo.work_create_operation import ModeloWorkCreateRequest
from ...application.operations.access_resolution import resolve_operation_access
from ...application.operations.execution_actor import OperationExecutionCaller
from ...application.operations.models import OperationIdentity, OperationRequest
from ...application.operations.public_period import PublicPeriod
from ...application.operations.registry import OperationRegistry
from ...application.tests.access_authority_support import build_access_authority, new_access_binding
from ...application.user_profile.access_contracts import SessionKind
from ...application.workbench_generation_home_operation import WorkbenchHomeOperationRequest
from ...application.workbench_generation_identity import (
    WORKBENCH_GENERATION_OPERATION_DEFINITION_ID,
    WORKBENCH_HOME_OPERATION_DEFINITION_ID,
)
from ...application.workbench_generation_operation import WorkbenchGenerationOperationRequest
from ...core.external_constants import OutputLanguage
from ...core.operations import (
    OperationEffect,
    OperationFrontendProjection,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ...core.period import Period
from ...core.time.clock import now
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from .modelo_operation_test_support import seeded_modelo_calculation_revision
from .production_operation_registry import production_operation_registry
from .registered_executor_case_support import (
    OperationRuntimeCloseWitness,
    conformance_operation_runtime,
    family_environment_for_operation,
    seeded_conformance_operation_submission,
)
from .supervised_operation_rig import operation_access_context

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_AGENT_CLIENT = UUID("6cc00000-0000-4000-8000-000000000002")
_WRITES = (
    "modelo.work.create",
    "modelo.work.calculate",
    "modelo.edit.apply",
    "modelo.work.verify",
    "modelo.work.file",
    "modelo.work.discard",
)
_READS = (
    "modelo.work.form",
    "modelo.edit.renew",
    "modelo.edit.preflight",
    "modelo.edit.apply_prerequisite",
    "modelo.work.casilla_help",
    "modelo.work.filing_state",
)


def _agent_session(_identity: OperationIdentity) -> OperationExecutionCaller:
    return OperationExecutionCaller(
        frontend=OperationFrontendProjection.EXTERNAL_CLIENT,
        session_kind=SessionKind.API_KEY,
        client_id=_AGENT_CLIENT,
    )


def _next_quarter_creation(profile_id: UUID, *, operation: PinnedAuthorityOperation) -> ModeloWorkCreateRequest:
    """Ask for the second quarter of the declaration the profile already holds for another period."""
    revision_id = seeded_modelo_calculation_revision(profile_id, operation=operation)
    revision = CalculationRevisionCatalogueRepository().load(operation=operation).get(revision_id)
    assert revision is not None
    unit = WorkUnitCatalogueRepository().load().get(revision.work_unit_id)
    assert unit is not None
    return ModeloWorkCreateRequest(
        profile_id=profile_id,
        modelo=str(unit.modelo),
        period=PublicPeriod.from_period(Period.from_year_and_code(unit.period.filing_year, "2T")),
        actor="agent",
        allow_not_applicable=True,
    )


def _assert_agent_admitted(
    registry: OperationRegistry,
    request: OperationRequest[BaseModel],
    *,
    profile_id: UUID,
    operation: PinnedAuthorityOperation,
    commits: bool,
) -> None:
    """Put every step the run takes to the real policy as an agent's key session."""
    steps = [AccessAction.SUBMIT, AccessAction.START, AccessAction.OBSERVE, AccessAction.RESULT]
    for action in (*steps, AccessAction.COMMIT) if commits else steps:
        resolved = resolve_operation_access(
            registry=registry,
            request=request,
            context=operation_access_context(
                registry.lookup_public_contract(request.definition_id),
                profile_id=profile_id,
                action=action,
                frontend=OperationFrontendProjection.EXTERNAL_CLIENT,
                authority_operation=operation,
            ),
        )
        assert (AccessAction.COMMIT in resolved.policy.actions) is commits, request.definition_id
        authority = build_access_authority(
            binding=new_access_binding(profile_id),
            now=now(),
            grant_scope=AccessScope(
                operations=frozenset({request.definition_id}),
                actions=frozenset(AccessAction),
                disclosures=resolved.policy.disclosures,
                periods=None,
                allow_period_independent=True,
                allow_delegation=False,
            ),
            client_id=resolved.request.destination_id,
        )
        decision = authority.evaluate(registry=registry, request=resolved.request, policy=resolved.policy)
        assert not isinstance(decision, AccessDenied), (request.definition_id, action, decision)


@pytest.mark.parametrize("definition_id", [*_WRITES, *_READS])
def test_an_agent_session_is_admitted_to_the_operation_and_runs_it_to_success(
    tmp_path: Path, operation: PinnedAuthorityOperation, definition_id: str
) -> None:
    commits = definition_id in _WRITES
    with (
        family_environment_for_operation(definition_id),
        conformance_operation_runtime(
            tmp_path / "runtime", cleanup=OperationRuntimeCloseWitness(), execution_caller_reader=_agent_session
        ) as (driver, registry, profile_id),
    ):
        if definition_id == "modelo.work.create":
            subject_ref = profile_operation_subject(str(profile_id))
            payload = registered_payload = _next_quarter_creation(profile_id, operation=operation)
        else:
            submission = seeded_conformance_operation_submission(
                registry.lookup(definition_id), profile_id=profile_id, tmp_path=tmp_path, operation=operation
            )
            subject_ref = submission.subject_ref
            payload, registered_payload = submission.payload, submission.registered_payload
        request = OperationRequest[BaseModel](
            definition_id=definition_id, subject_ref=subject_ref, payload=registered_payload
        )
        _assert_agent_admitted(registry, request, profile_id=profile_id, operation=operation, commits=commits)

        _submitted, observed = asyncio.run(
            driver.run(definition_id=definition_id, subject_ref=subject_ref, payload=payload)
        )

    assert observed.projection.terminal_condition is OperationTerminalCondition.SUCCEEDED
    assert observed.projection.effect is (OperationEffect.UPDATED if commits else OperationEffect.NONE)


@pytest.mark.parametrize(
    ("definition_id", "request_type"),
    [
        (WORKBENCH_GENERATION_OPERATION_DEFINITION_ID, WorkbenchGenerationOperationRequest),
        (WORKBENCH_HOME_OPERATION_DEFINITION_ID, WorkbenchHomeOperationRequest),
    ],
)
def test_an_agent_session_is_admitted_to_the_workbench_captures_as_reads(
    operation: PinnedAuthorityOperation,
    definition_id: str,
    request_type: type[WorkbenchGenerationOperationRequest | WorkbenchHomeOperationRequest],
) -> None:
    profile_id = UUID("6cc00000-0000-4000-8000-000000000003")
    _assert_agent_admitted(
        production_operation_registry(),
        OperationRequest[BaseModel](
            definition_id=definition_id,
            subject_ref=profile_operation_subject(str(profile_id)),
            payload=request_type(profile_id=profile_id, output_language=OutputLanguage.ES),
        ),
        profile_id=profile_id,
        operation=operation,
        commits=False,
    )
