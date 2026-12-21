"""A Modelo 349 opens for either cadence before the filer can know which one the period's operations select.

RIVA art. 81.2 files the recapitulative statement monthly and lets a quarter stand only while its own
operations stay within the amount, so whether they pass it is known as the quarter goes on. Opening the
declaration therefore names the open question and proceeds, and filing it still asks for the answer.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ...adapters.persistence.storage.tests.profile_capsule_runtime import seed_test_profile_record
from ...application.modelo.action_errors import ModeloProfileReadinessError
from ...application.modelo.declaration_targets import declaration_targets
from ...application.modelo.profile_readiness_gate import require_profile_ready_for_modelo_work
from ...application.modelo.work_create_operation import (
    ModeloWorkCreateProjection,
    ModeloWorkCreateRequest,
    ModeloWorkCreateSuccess,
)
from ...application.modelo.work_profile import ModeloWorkProfile
from ...application.operations.error_detail import build_operation_error_detail
from ...application.operations.frontend_requests import (
    OperationResultProjectionRequestV1,
    OperationResultProjectionSuccessV1,
)
from ...application.operations.next_step import OperationOpenProfileFieldStepV1
from ...application.operations.public_period import PublicPeriod
from ...application.user_profile.tests.persona_profile_facts import persona_facts_beneath
from ...core.operations import OperationTerminalCondition, profile_operation_subject
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...domain.user_profile.values import (
    ProfileSetupState,
    UserProfileFact,
    UserProfileRecord,
    create_user_profile_record,
)
from .modelo_operation_test_support import MODELO_OPERATION_TEST_ACTOR
from .registered_executor_case_support import OperationRuntimeCloseWitness, conformance_operation_runtime

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_CREATE = "modelo.work.create"
_MODELO = "349"
_PERSONA = "intracomunitario-desarrollador"
_PROFILE_ID = "34900000-0000-4000-8000-000000000001"
_CLOCK = datetime(_HORIZON, 4, 2, 9, 0, tzinfo=UTC)
_THRESHOLD = "iva.intracommunity_operations_exceed_50000_eur"
_ADVISORY = "cli.overview.warning.intracomunitario_umbral_unset"


def _record(
    operation: PinnedAuthorityOperation, *, exceeds: bool | None, profile_id: str = _PROFILE_ID
) -> UserProfileRecord:
    stated = () if exceeds is None else (UserProfileFact(path=_THRESHOLD, value=exceeds),)
    return create_user_profile_record(
        context=operation.profile_create_context(),
        setup_state=ProfileSetupState.COMPLETE,
        profile_id=profile_id,
        facts=persona_facts_beneath(stated, without=(_THRESHOLD,), persona_id=_PERSONA),
        created_at=_CLOCK,
        updated_at=_CLOCK,
    )


def _require_ready(operation: PinnedAuthorityOperation, *, code: str, exceeds: bool | None, for_filing: bool) -> None:
    period = Period.from_year_and_code(operation.supported_filing_years().horizon, code)
    revision = operation.revision_for_context(_MODELO, filing_year=period.filing_year, period=period.registry_token)
    require_profile_ready_for_modelo_work(
        bucket_id=_PROFILE_ID,
        modelo=_MODELO,
        revision_id=revision.id,
        filing_year=period.filing_year,
        period=period,
        profile_decode_context=operation.profile_decode_context(),
        operation=operation,
        profile=ModeloWorkProfile(
            record=_record(operation, exceeds=exceeds), profile_decode_context=operation.profile_decode_context()
        ),
        for_filing=for_filing,
    )


@pytest.mark.parametrize(
    ("code", "exceeds", "advisories"),
    [("1T", None, (_ADVISORY,)), ("01", None, (_ADVISORY,)), ("1T", False, ())],
    ids=["quarter-open", "month-open", "quarter-answered"],
)
def test_a_349_is_created_and_names_the_cadence_question_while_it_is_open(
    tmp_path: Path,
    *,
    operation: PinnedAuthorityOperation,
    code: str,
    exceeds: bool | None,
    advisories: tuple[str, ...],
) -> None:
    period = Period.from_year_and_code(operation.supported_filing_years().horizon, code)
    with conformance_operation_runtime(tmp_path / "runtime", cleanup=OperationRuntimeCloseWitness()) as (
        driver,
        registry,
        profile_id,
    ):
        seed_test_profile_record(_record(operation, exceeds=exceeds, profile_id=str(profile_id)))
        payload = ModeloWorkCreateRequest(
            profile_id=profile_id,
            modelo=_MODELO,
            period=PublicPeriod.from_period(period),
            actor=MODELO_OPERATION_TEST_ACTOR,
        )
        _submitted, observed = asyncio.run(
            driver.run(definition_id=_CREATE, subject_ref=profile_operation_subject(str(profile_id)), payload=payload)
        )
        assert observed.projection.terminal_condition is OperationTerminalCondition.SUCCEEDED, observed.projection
        contract = registry.lookup_public_contract(_CREATE)
        assert contract.result_schema is not None
        resolved = asyncio.run(
            driver.services.result.resolve(
                OperationResultProjectionRequestV1(
                    operation_id=observed.projection.operation_id,
                    terminal_revision=observed.projection.revision,
                    definition_contract_digest=contract.definition_contract_digest,
                    result_schema=contract.result_schema,
                ),
                ModeloWorkCreateProjection,
            )
        )

    assert isinstance(resolved, OperationResultProjectionSuccessV1), resolved
    assert isinstance(resolved.projection, ModeloWorkCreateProjection)
    outcome = resolved.projection.outcome
    assert isinstance(outcome, ModeloWorkCreateSuccess)
    assert str(outcome.unit.modelo) == _MODELO
    assert outcome.advisory_keys == advisories


@pytest.mark.parametrize("code", ["1T", "01"])
def test_filing_a_349_still_asks_the_open_cadence_question(operation: PinnedAuthorityOperation, code: str) -> None:
    _require_ready(operation, code=code, exceeds=None, for_filing=False)
    with pytest.raises(ModeloProfileReadinessError) as refused:
        _require_ready(operation, code=code, exceeds=None, for_filing=True)

    detail = build_operation_error_detail(refused.value)
    assert detail is not None
    assert isinstance(detail.next_step, OperationOpenProfileFieldStepV1)
    assert detail.next_step.path == _THRESHOLD


def test_an_answered_question_admits_the_filing(operation: PinnedAuthorityOperation) -> None:
    _require_ready(operation, code="1T", exceeds=False, for_filing=True)


def test_both_cadences_are_offered_without_holding_either_back(operation: PinnedAuthorityOperation) -> None:
    year = operation.supported_filing_years().horizon

    def offered(exceeds: bool | None) -> dict[str, tuple[str, ...]]:
        return {
            target.period.registry_token: target.profile_requirements
            for target in declaration_targets(operation, profile=_record(operation, exceeds=exceeds))
            if target.modelo == _MODELO and target.period.filing_year == year
        }

    unanswered = offered(None)
    assert {"1T", "01"} <= set(unanswered)
    assert all(not requirements for requirements in unanswered.values())
    assert "01" not in offered(False)
    assert "1T" not in offered(True)
