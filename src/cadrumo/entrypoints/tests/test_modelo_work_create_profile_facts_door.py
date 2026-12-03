"""A Modelo work refusal for absent profile facts names them in words and opens the profile questions.

The refusal settles REFUSED with no effect. Its recorded error detail carries the
facts as the schema's own labels with their legal citations in readable form,
never a digest-stamped identifier, and a door to each missing profile question,
with the setup's own door last while the setup is unfinished.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ...adapters.persistence.storage.tests.profile_capsule_runtime import seed_test_profile_record
from ...application.modelo.work_create_operation import ModeloWorkCreateRequest
from ...application.operations.error_detail import OperationErrorDetailV1, operation_error_detail_schema
from ...application.operations.frontend_requests import (
    OperationResultProjectionRequestV1,
    OperationResultProjectionSuccessV1,
)
from ...application.operations.next_step import OperationCompleteProfileSetupStepV1, OperationOpenProfileFieldStepV1
from ...application.operations.public_period import PublicPeriod
from ...application.operator_actions.preconditions import PROFILE_SETUP_DECLARED_COMPLETE_CONDITION
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from .modelo_operation_test_support import MODELO_OPERATION_TEST_ACTOR
from .registered_executor_case_support import OperationRuntimeCloseWitness, conformance_operation_runtime

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_CREATE = "modelo.work.create"
_CLOCK = datetime(2026, 4, 2, 9, 0, tzinfo=UTC)
_PERIOD = Period.from_year_and_code(2025, "1T")
_RAW_TOKEN = re.compile(r"sha256:|[a-z]+-\d+-\d{4}:|:art-|\b[a-z_]+\.[a-z_]+\b")
_DECLARED_FACTS = {
    "preferences.output_language": "en",
    "taxpayer_type.entity_type": "natural_person",
    "taxpayer_type.irpf_income_categories": "actividad_economica",
    "identity.tax_id": "12345678Z",
    "identity.name": "Marta",
    "identity.surnames": "Navarro",
    "censo.large_company": "false",
}


def test_a_missing_profile_facts_refusal_speaks_in_words_and_names_the_profile_questions(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with conformance_operation_runtime(tmp_path / "runtime", cleanup=OperationRuntimeCloseWitness()) as (
        driver,
        registry,
        profile_id,
    ):
        seed_test_profile_record(
            create_user_profile_record(
                context=operation.profile_create_context(),
                setup_state=ProfileSetupState.INCOMPLETE,
                profile_id=str(profile_id),
                facts=tuple(UserProfileFact(path=path, value=value) for path, value in _DECLARED_FACTS.items()),
                created_at=_CLOCK,
                updated_at=_CLOCK,
            )
        )
        payload = ModeloWorkCreateRequest(
            profile_id=profile_id,
            modelo="303",
            period=PublicPeriod.from_period(_PERIOD),
            actor=MODELO_OPERATION_TEST_ACTOR,
        )
        _submitted, observed = asyncio.run(
            driver.run(definition_id=_CREATE, subject_ref=profile_operation_subject(str(profile_id)), payload=payload)
        )
        contract = registry.lookup_public_contract(_CREATE)
        resolved = asyncio.run(
            driver.services.result.resolve(
                OperationResultProjectionRequestV1(
                    operation_id=observed.projection.operation_id,
                    terminal_revision=observed.projection.revision,
                    definition_contract_digest=contract.definition_contract_digest,
                    result_schema=operation_error_detail_schema(),
                ),
                OperationErrorDetailV1,
            )
        )

    projection = observed.projection
    assert projection.terminal_condition is OperationTerminalCondition.REFUSED
    assert projection.refusal_ref == "REFUSED_MODELO_PROFILE_READINESS", projection.refusal_ref
    assert projection.effect is OperationEffect.NONE
    assert isinstance(resolved, OperationResultProjectionSuccessV1), resolved
    detail = resolved.projection
    assert isinstance(detail, OperationErrorDetailV1)

    words = detail.refusal_words or ""
    assert words, detail
    assert _RAW_TOKEN.search(words) is None, words
    # The sentence names the fields; the provisions grounding them are a detail line of their own.
    assert "Ley 37/1992, art.\u00a0122" not in words, words
    assert "Ley 37/1992, art.\u00a0122" in detail.context_mapping().get("legal_refs", ""), detail.context

    # The setup is still incomplete, so the one refusal opens each missing profile
    # question and ends with the setup's own door: declaring it complete refuses
    # while a fact is blank, so the questions come first.
    verdict = detail.precondition_verdict()
    assert verdict is not None
    assert verdict.failed_condition_id == PROFILE_SETUP_DECLARED_COMPLETE_CONDITION
    *fields, last = (detail.next_step, *detail.further_steps)
    assert fields
    assert all(isinstance(door, OperationOpenProfileFieldStepV1) for door in fields), fields
    assert "activities.description" in {
        door.path for door in fields if isinstance(door, OperationOpenProfileFieldStepV1)
    }
    assert isinstance(last, OperationCompleteProfileSetupStepV1)
