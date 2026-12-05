"""Exercise the exceptional Modelo 130 calculation through public operator input."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ...adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from ...adapters.persistence.profile.tests.m130_source_support import (
    seed_m130_expense_transaction,
    seed_m130_income_transaction,
)
from ...application.modelo.calculation_request_fields import ModeloCalculationInputFieldsV1, ModeloCalculationOverride
from ...application.modelo.operation_shared import MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID
from ...application.modelo.work_calculation_contracts import (
    ModeloWorkCalculateCallerContext,
    ModeloWorkCalculatePublicResultV3,
    ModeloWorkCalculateRequest,
)
from ...application.modelo.work_create_operation import (
    MODELO_WORK_CREATE_OPERATION_DEFINITION_ID,
    ModeloWorkCreateProjection,
    ModeloWorkCreateRequest,
    ModeloWorkCreateSuccess,
)
from ...application.operations.public_period import PublicPeriod
from ...application.operations.public_scalar import restore_scalar
from ...core.authority_grade import RegistryAuthorityGrade
from ...domain.calculations.registry.authority import bundled_indexed_authority
from ...domain.calculations.registry.formula_runtime_ops import RegistryUnresolvedOutcomeReason
from ...domain.modelos.calculation_revision_rendering import CalculationRenderingSnapshot
from ...tests.personas import read_persona
from .persona_materialisation import materialise_persona
from .persona_operations import run_operation
from .persona_world import PERSONA_ACTOR, PersonaWorld, ReplayScope, persona_world, year_envelope

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_PROVISION = "provisiones-gastos-dificil-justificacion"
_EVIDENCE_REASON = RegistryUnresolvedOutcomeReason.M130_TERRITORIAL_PROVISION_EVIDENCE_UNAVAILABLE
_ALLOCATION_REASON = RegistryUnresolvedOutcomeReason.M130_TERRITORIAL_PAYMENT_ALLOCATION_UNRESOLVED


def _calculate(
    world: PersonaWorld,
    unit: str,
    statement: str,
    figures: tuple[str, str, str, str],
    *,
    evidence_as_casillas: bool = False,
) -> ModeloWorkCalculatePublicResultV3:
    casilla_inputs = {
        "05": "0",
        "06": "0",
    }
    activity_fields = (
        "neto-positivo-ceuta",
        "neto-positivo-melilla-la-palma",
        "neto-positivo-ordinario",
        "neto-con-signo-territorial",
    )
    activity_inputs = {
        "rentas-territoriales-art-68-4": statement,
        **dict(zip(activity_fields, figures, strict=True)),
    }
    binding_inputs = {
        "irpf.previous_year_economic_activity_net_income": "100000",
        "modelo-130-resultados-negativos-anteriores": "0",
    }
    if evidence_as_casillas:
        casilla_inputs.update(activity_inputs)
    else:
        binding_inputs.update({f"modelo-130-{key}": value for key, value in activity_inputs.items()})
    return run_operation(
        world,
        MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
        ModeloWorkCalculateRequest(
            work_unit_id=unit,
            actor=PERSONA_ACTOR,
            caller_context=ModeloWorkCalculateCallerContext.EXPLICIT,
            inputs=ModeloCalculationInputFieldsV1(
                casilla_overrides=tuple(
                    ModeloCalculationOverride(key=key, value=val) for key, val in casilla_inputs.items()
                ),
                binding_overrides=tuple(
                    ModeloCalculationOverride(key=key, value=val) for key, val in binding_inputs.items()
                ),
            ),
        ),
        ModeloWorkCalculatePublicResultV3,
        subject=unit,
    )


def _create_unit(world: PersonaWorld, year: int, period: str) -> str:
    created = run_operation(
        world,
        MODELO_WORK_CREATE_OPERATION_DEFINITION_ID,
        ModeloWorkCreateRequest(
            profile_id=world.profile_id,
            modelo="130",
            period=PublicPeriod(filing_year=year, code=period),
            actor=PERSONA_ACTOR,
        ),
        ModeloWorkCreateProjection,
    )
    assert isinstance(created.outcome, ModeloWorkCreateSuccess)
    return created.outcome.unit.work_unit_id


def _assert_unresolved(
    world: PersonaWorld,
    result: ModeloWorkCalculatePublicResultV3,
    *,
    target: str,
    reason: RegistryUnresolvedOutcomeReason,
) -> None:
    values = {row.key: restore_scalar(row.value) for row in result.calculation.casilla_values}
    assert {"04", "19"}.isdisjoint(values)
    if target == _PROVISION:
        assert {_PROVISION, "02", "03"}.isdisjoint(values)
    else:
        assert values[_PROVISION] == Decimal(3000)
        assert values["02"] == Decimal(23000)
    public = next(row for row in result.unresolved_casillas if row.casilla_id == target)
    assert public.reason == reason.value
    repository = CalculationRevisionCatalogueRepository(bucket_id=str(world.profile_id))
    saved = repository.load(operation=world.operation).get(result.calculation_revision_id)
    assert saved is not None and isinstance(saved.rendering_snapshot, CalculationRenderingSnapshot)
    assert saved.rendering_snapshot.registry_snapshot.effective_authority_grade is RegistryAuthorityGrade.CALCULATION
    saved_outcome = next(row for row in saved.unresolved_outcomes if row.casilla_id == target)
    assert saved_outcome.reason is reason


def test_q4_public_calculation_keeps_contradictory_evidence_and_unallocated_payments_unresolved(tmp_path: Path) -> None:
    with bundled_indexed_authority().operation() as operation:
        effective = operation.legal_reference("ley-35-2006:da-67").effective_from
        envelope = year_envelope(operation)
    persona = read_persona("autonomo-fontanero", envelope=envelope)
    as_of = datetime(effective.year, effective.month, effective.day, 12, tzinfo=UTC)
    with persona_world(tmp_path, persona, as_of=as_of, envelope=envelope) as world:
        materialise_persona(persona, world, ReplayScope.PROFILE)
        bucket_id = str(world.profile_id)
        year = effective.year
        seed_m130_income_transaction(amount=Decimal(10000), filing_year=year, source_key="q1", bucket_id=bucket_id)
        first_quarter = _create_unit(world, effective.year, "1T")
        prior = run_operation(
            world,
            MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
            ModeloWorkCalculateRequest(
                work_unit_id=first_quarter,
                actor=PERSONA_ACTOR,
                caller_context=ModeloWorkCalculateCallerContext.EXPLICIT,
                inputs=ModeloCalculationInputFieldsV1(
                    casilla_overrides=(ModeloCalculationOverride(key="06", value="0"),),
                    binding_overrides=(
                        ModeloCalculationOverride(
                            key="irpf.previous_year_economic_activity_net_income", value="100000"
                        ),
                    ),
                ),
            ),
            ModeloWorkCalculatePublicResultV3,
            subject=first_quarter,
        )
        prior_values = {row.key: restore_scalar(row.value) for row in prior.calculation.casilla_values}
        assert prior_values["04"] == Decimal(1900)

        unit = _create_unit(world, year, "4T")
        for statement, figures in (
            ("no", ("0", "0", "30000", "0")),
            ("detalle", ("9000", "0", "9000", "9000")),
        ):
            result = _calculate(world, unit, statement, figures)
            _assert_unresolved(world, result, target=_PROVISION, reason=_EVIDENCE_REASON)

        seed_m130_income_transaction(
            amount=Decimal(20000), filing_year=year, source_key="q4", value_date=effective, bucket_id=bucket_id
        )
        seed_m130_expense_transaction(
            amount=Decimal(20000), filing_year=year, source_key="q4", value_date=effective, bucket_id=bucket_id
        )
        ordinary = _calculate(world, unit, "no", ("0", "0", "10000", "0"))
        values = {row.key: restore_scalar(row.value) for row in ordinary.calculation.casilla_values}
        assert [values[key] for key in (_PROVISION, "02", "04", "19")] == list(
            map(Decimal, ("1000", "21000", "1800", "1800"))
        )
        ordinary_casillas = _calculate(world, unit, "no", ("0", "0", "10000", "0"), evidence_as_casillas=True)
        assert {row.key: restore_scalar(row.value) for row in ordinary_casillas.calculation.casilla_values} == values

        for evidence_as_casillas in (False, True):
            contradictory = _calculate(
                world, unit, "no", ("10000", "0", "10000", "10000"), evidence_as_casillas=evidence_as_casillas
            )
            _assert_unresolved(world, contradictory, target=_PROVISION, reason=_EVIDENCE_REASON)

        seed_m130_income_transaction(
            amount=Decimal(20000), filing_year=year, source_key="q4-extra", value_date=effective, bucket_id=bucket_id
        )
        mixed = _calculate(world, unit, "detalle", ("20000", "0", "10000", "20000"))
        _assert_unresolved(world, mixed, target="04", reason=_ALLOCATION_REASON)
