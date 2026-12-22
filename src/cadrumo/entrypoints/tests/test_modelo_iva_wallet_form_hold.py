"""A 303 whose IVA wallet would refuse its calculation says so on its form, as the refusal says it.

The prior quarter's filed history carries a credit no AEAT wallet capture
confirms, so calculating the second quarter is refused until the filer decides
the carry. The form read before any attempt lists that hold in the refusal's
own words with the refusal's own step, and reading it records no wallet
decision. A carry the filer decided is no longer held.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ...adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from ...adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
from ...adapters.persistence.profile.tests.taxpayer_persona_support import seed_modelo_ready_profile
from ...application.calculations.iva_compensation_history import seed_iva_compensation_period
from ...application.modelo.work_form_wording import period_words
from ...application.modelo.work_lifecycle import create_work_unit
from ...application.modelo.workbench_projection import project_modelo_workbench_form
from ...application.modelo.workbench_read import ModeloWorkbenchFormReadV1, read_modelo_workbench_form
from ...application.operations.error_detail import OperationErrorDetailV1, operation_error_detail_schema
from ...application.operations.frontend_requests import (
    OperationResultProjectionRequestV1,
    OperationResultProjectionSuccessV1,
)
from ...core.external_constants import OutputLanguage
from ...core.operations import OperationTerminalCondition, profile_operation_subject
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.tests.cross_period_seeding import resolved_revision
from ...domain.modelos.work_unit import WorkUnit
from ..adapter_composition_work_ports import build_calculation_action_ports, build_work_lifecycle_ports
from ..operation_composition_inputs import build_modelo_workbench_read_ports
from .modelo_operation_test_support import MODELO_OPERATION_TEST_ACTOR
from .production_operation_registry import production_operation_registry
from .profile_persistence.iva_wallet_engine_support import TARGET_YEAR, TAXPAYER_NIF, store_prior_303_compensation
from .registered_executor_case_support import OperationRuntimeCloseWitness, conformance_operation_runtime

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_CALCULATE = "modelo.work.calculate"
_PROFILE_CLOCK = datetime(TARGET_YEAR, 4, 2, 9, 0, tzinfo=UTC)


def _quarter(profile_id: str, operation: PinnedAuthorityOperation, code: str = "2T") -> WorkUnit:
    return create_work_unit(
        bucket_id=profile_id,
        modelo="303",
        filing_year=TARGET_YEAR,
        period=Period.from_year_and_code(TARGET_YEAR, code),
        revision_id=resolved_revision(modelo="303", filing_year=TARGET_YEAR, period=code).id,
        actor=MODELO_OPERATION_TEST_ACTOR,
        ports=build_work_lifecycle_ports(bucket_id=profile_id),
        operation=operation,
    )


def _form(
    unit: WorkUnit, profile_id: str, operation: PinnedAuthorityOperation, language: OutputLanguage
) -> ModeloWorkbenchFormReadV1:
    return read_modelo_workbench_form(
        unit.work_unit_id,
        bucket_id=profile_id,
        ports=build_modelo_workbench_read_ports(profile_id, operation),
        operation=operation,
        operation_contracts=production_operation_registry().public_contract_set,
        language=language,
    )


def test_the_form_lists_the_wallet_hold_its_calculation_is_refused_for(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with conformance_operation_runtime(tmp_path / "runtime", cleanup=OperationRuntimeCloseWitness()) as (
        driver,
        registry,
        profile_uuid,
    ):
        profile_id = str(profile_uuid)
        seed_modelo_ready_profile(bucket_id=profile_id, at=_PROFILE_CLOCK)
        unit = _quarter(profile_id, operation)
        store_prior_303_compensation(CalculationObservationRepository(), amount=Decimal("450.00"), period="1T")
        decisions = build_calculation_action_ports(
            bucket_id=profile_id, operation=operation
        ).iva_compensation_decision_repository
        decisions_before = decisions.list_decisions()
        # Read before any attempt, in each language, and once more after the refusal.
        held_before = {language: _form(unit, profile_id, operation, language) for language in OutputLanguage}
        decisions_after_read = decisions.list_decisions()

        definition = registry.lookup(_CALCULATE)
        payload = definition.request_type.model_validate(
            {
                "work_unit_id": unit.work_unit_id,
                "actor": MODELO_OPERATION_TEST_ACTOR,
                "ordinary_m303_filing_evidence": {"joint_return_elected": False},
            },
            strict=True,
        )
        _submitted, observed = asyncio.run(
            driver.run(definition_id=_CALCULATE, subject_ref=unit.work_unit_id, payload=payload)
        )
        contract = registry.lookup_public_contract(_CALCULATE)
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

    assert decisions_after_read == decisions_before
    assert observed.projection.terminal_condition is OperationTerminalCondition.REFUSED
    assert observed.projection.refusal_ref == "REFUSED_MODELO_IVA_WALLET_RECONCILIATION_BLOCKED"
    assert isinstance(resolved, OperationResultProjectionSuccessV1), resolved
    detail = resolved.projection
    assert isinstance(detail, OperationErrorDetailV1)
    assert detail.refusal_words_language is not None

    # In the refusal's language the hold says exactly what the refusal says and offers its step.
    read = held_before[detail.refusal_words_language]
    hold = read.iva_wallet_hold
    assert hold is not None
    assert hold.words == detail.refusal_words
    assert hold.next_step == detail.next_step
    projected = project_modelo_workbench_form(profile_uuid, unit.work_unit_id, read)
    assert projected.iva_wallet_hold == hold
    # Every language is worded in its own catalogue, never as a key.
    for language, form in held_before.items():
        assert form.iva_wallet_hold is not None, language
        assert "application." not in form.iva_wallet_hold.words
        step = form.iva_wallet_hold.next_step
        assert step is not None and step.words.strip()


def test_a_carry_the_filer_decided_is_no_longer_held(tmp_path: Path, *, operation: PinnedAuthorityOperation) -> None:
    with conformance_operation_runtime(tmp_path / "runtime", cleanup=OperationRuntimeCloseWitness()) as (
        driver,
        registry,
        profile_uuid,
    ):
        profile_id = str(profile_uuid)
        seed_modelo_ready_profile(bucket_id=profile_id, at=_PROFILE_CLOCK)
        unit = _quarter(profile_id, operation)
        store_prior_303_compensation(CalculationObservationRepository(), amount=Decimal("450.00"), period="1T")
        held = _form(unit, profile_id, operation, OutputLanguage.ES)
        override = "modelo.iva-wallet.override"
        payload = registry.lookup(override).request_type.model_validate(
            {
                "profile_id": profile_uuid,
                "period": {"filing_year": TARGET_YEAR, "code": "2T"},
                "amount": "450.00",
                "reason": "Saldo a compensar de mi declaración del primer trimestre.",
                "evidence_locator": "operator-note:iva-wallet-2T",
            },
            strict=True,
        )
        _submitted, observed = asyncio.run(
            driver.run(definition_id=override, subject_ref=profile_operation_subject(profile_id), payload=payload)
        )
        decided = _form(unit, profile_id, operation, OutputLanguage.ES)

    assert held.iva_wallet_hold is not None
    assert observed.projection.terminal_condition is OperationTerminalCondition.SUCCEEDED
    assert decided.iva_wallet_hold is None


def test_a_balance_stopped_at_an_uncalculated_quarter_names_it_in_the_forms_language(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with conformance_operation_runtime(tmp_path / "runtime", cleanup=OperationRuntimeCloseWitness()) as (
        _driver,
        _registry,
        profile_uuid,
    ):
        profile_id = str(profile_uuid)
        seed_modelo_ready_profile(bucket_id=profile_id, at=_PROFILE_CLOCK)
        seed_iva_compensation_period(
            taxpayer_nif=TAXPAYER_NIF,
            period=Period.from_year_and_code(TARGET_YEAR, "1T"),
            amount=Decimal("180.00"),
            seeded_at=_PROFILE_CLOCK,
            repository=IvaCompensationHistoryRepository(),
            operation=operation,
        )
        unit = _quarter(profile_id, operation, "4T")
        holds = {language: _form(unit, profile_id, operation, language).iva_wallet_hold for language in OutputLanguage}

    for language, hold in holds.items():
        assert hold is not None, language
        for code in ("1T", "2T", "3T"):
            assert period_words(Period.from_year_and_code(TARGET_YEAR, code), language) in hold.words, language
        assert "%{" not in hold.words
