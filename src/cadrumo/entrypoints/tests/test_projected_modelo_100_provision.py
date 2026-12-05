"""Exercise the projected provision through registered operations and saved revisions."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ...adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from ...adapters.persistence.profile.tests.m130_source_support import seed_m130_income_transaction
from ...adapters.persistence.storage.tests.profile_capsule_runtime import upsert_test_profile_facts
from ...application.modelo.calculation_request_fields import ModeloCalculationInputFieldsV1, ModeloCalculationOverride
from ...application.modelo.operation_shared import MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID
from ...application.modelo.projection_operation import (
    MODELO_PROJECT_OPERATION_DEFINITION_ID,
    ModeloProjectOperationProjection,
    ModeloProjectOperationRequest,
    ProjectionOverride,
)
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
from ...application.modelo.work_form_field_vocabulary import ModeloFormCasillaAddressV1
from ...application.modelo.workbench_operations import (
    MODELO_WORK_FORM_OPERATION_DEFINITION_ID,
    ModeloWorkbenchFormRequest,
)
from ...application.modelo.workbench_projection import ModeloWorkbenchFormProjectionV1
from ...application.operations.public_period import PublicPeriod
from ...application.operations.public_scalar import restore_scalar
from ...core.authority_grade import RegistryAuthorityGrade
from ...core.casilla_id import validated_casilla_id
from ...core.external_constants import OutputLanguage
from ...domain.calculations.registry.authority import bundled_indexed_authority
from ...domain.calculations.registry.formula_runtime_ops import RegistryUnresolvedOutcomeReason
from ...domain.calculations.registry.schema_form_layouts import FormPlacementKind
from ...domain.calculations.registry.schema_formula import ProjectedCalculationDelta
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.calculation_revision_rendering import CalculationRenderingSnapshot
from ...domain.user_profile.values import UserProfileFact
from ...tests.persona_types import YearToken
from ...tests.personas import read_persona
from .persona_materialisation import materialise_persona
from .persona_operations import run_operation
from .persona_world import (
    PERSONA_ACTOR,
    PersonaMaterialisationError,
    PersonaWorld,
    ReplayScope,
    persona_world,
    year_envelope,
)

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_PROVISION = validated_casilla_id("0222")
_GROSS_NET = validated_casilla_id("0180")
_EXPENSES = validated_casilla_id("0218")
_REASON = RegistryUnresolvedOutcomeReason.M100_PROVISION_ACTIVITY_EVIDENCE_UNRESOLVED


def _create_work(world: PersonaWorld, modelo: str, period: PublicPeriod) -> str:
    created = run_operation(
        world,
        MODELO_WORK_CREATE_OPERATION_DEFINITION_ID,
        ModeloWorkCreateRequest(profile_id=world.profile_id, modelo=modelo, period=period, actor=PERSONA_ACTOR),
        ModeloWorkCreateProjection,
    )
    assert isinstance(created.outcome, ModeloWorkCreateSuccess)
    return created.outcome.unit.work_unit_id


def _assert_work_form_evidence(
    world: PersonaWorld, saved: CalculationRevision, delta: ProjectedCalculationDelta, statement: str | None
) -> None:
    result = run_operation(
        world,
        MODELO_WORK_FORM_OPERATION_DEFINITION_ID,
        ModeloWorkbenchFormRequest(
            profile_id=world.profile_id, work_unit_id=saved.work_unit_id, output_language=OutputLanguage.EN
        ),
        ModeloWorkbenchFormProjectionV1,
        subject=saved.work_unit_id,
    )
    assert result.calculation_revision_id == saved.calculation_revision_id
    field = next(
        item
        for item in result.form.form.working_figures
        if isinstance(item.address, ModeloFormCasillaAddressV1) and item.address.casilla_id == delta.evidence_casilla_id
    )
    assert field.box is None
    observed = next((item.value for item in saved.observations if item.casilla_id == delta.evidence_casilla_id), None)
    assert observed == statement
    assert field.value_text == statement
    assert field.takes_typed_value


def _assert_public_projection(world: PersonaWorld, delta: ProjectedCalculationDelta) -> None:
    upsert_test_profile_facts(
        world.profile_id,
        (
            UserProfileFact(path="irpf.art109_activity_income_withholding_ge_70pct", value=False),
            UserProfileFact(path="renta_family.descendientes_count", value=Decimal(0)),
        ),
        root=world.storage_root,
    )
    quarter = _create_work(world, "130", PublicPeriod(filing_year=delta.first_tax_year, code="1T"))
    calculated = run_operation(
        world,
        MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
        ModeloWorkCalculateRequest(
            work_unit_id=quarter, actor=PERSONA_ACTOR, caller_context=ModeloWorkCalculateCallerContext.EXPLICIT
        ),
        ModeloWorkCalculatePublicResultV3,
        subject=quarter,
    )
    repository = CalculationRevisionCatalogueRepository(bucket_id=str(world.profile_id))
    saved = repository.load(operation=world.operation).get(calculated.calculation_revision_id)
    assert saved is not None and saved.work_unit_id == quarter
    request = ModeloProjectOperationRequest(profile_id=world.profile_id, year=delta.first_tax_year)
    result = run_operation(
        world,
        MODELO_PROJECT_OPERATION_DEFINITION_ID,
        ModeloProjectOperationRequest(
            profile_id=world.profile_id,
            year=delta.first_tax_year,
            binding_overrides=(ProjectionOverride(key=delta.evidence_binding_id, value="single-activity-general"),),
        ),
        ModeloProjectOperationProjection,
    )
    values = {row.casilla_id: Decimal(row.value) for row in result.casilla_observations}
    assert result.is_extrapolated and result.quarters_available == ("1T",)
    expected = min(
        ((values[_GROSS_NET] - values[_EXPENSES]) * Decimal("0.10")).quantize(Decimal("0.01")), Decimal(3000)
    )
    assert expected > 0
    assert values[_PROVISION] == expected

    with pytest.raises(
        PersonaMaterialisationError,
        match=r"modelo\.project settled refused .*REFUSED_MODELO_PROJECT_RESULT_UNRESOLVED.*Ceuta",
    ):
        run_operation(world, MODELO_PROJECT_OPERATION_DEFINITION_ID, request, ModeloProjectOperationProjection)


def _calculate_and_reload(
    world: PersonaWorld, work_unit_id: str, delta: ProjectedCalculationDelta, statement: str | None
) -> tuple[ModeloWorkCalculatePublicResultV3, CalculationRevision]:
    binding_overrides = (
        (ModeloCalculationOverride(key=delta.evidence_binding_id, value=statement),) if statement is not None else ()
    )
    result = run_operation(
        world,
        MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
        ModeloWorkCalculateRequest(
            work_unit_id=work_unit_id,
            actor=PERSONA_ACTOR,
            caller_context=ModeloWorkCalculateCallerContext.EXPLICIT,
            inputs=ModeloCalculationInputFieldsV1(binding_overrides=binding_overrides),
        ),
        ModeloWorkCalculatePublicResultV3,
        subject=work_unit_id,
    )
    repository = CalculationRevisionCatalogueRepository(bucket_id=str(world.profile_id))
    saved = repository.load(operation=world.operation).get(result.calculation_revision_id)
    assert saved is not None and isinstance(saved.rendering_snapshot, CalculationRenderingSnapshot)
    projected = saved.rendering_snapshot.registry_snapshot
    assert projected.effective_authority_grade is RegistryAuthorityGrade.CALCULATION
    assert projected.calculation_projection_digest is not None
    assert {item.source.id for item in delta.evidence} <= set(projected.sources)
    assert saved.binding_overrides.get(delta.evidence_binding_id) == statement
    return result, saved


def test_annual_projection_reloads_eligible_unstated_and_contradictory_operator_inputs(tmp_path: Path) -> None:
    with bundled_indexed_authority().operation() as operation:
        (delta,) = (item for item in operation.snapshot_globals().calculation_deltas if item.modelo_id == "100")
        envelope = year_envelope(operation)
        authored = operation.reading_snapshot(
            delta.modelo_id, filing_year=delta.first_tax_year - 1, period=delta.period
        )
        projected = operation.reading_snapshot(delta.modelo_id, filing_year=delta.first_tax_year, period=delta.period)
        base_layout = operation.form_layout(authored.modelo.id, authored.revision.id)
        assert base_layout is not None and operation.snapshot_form_layout(authored) == base_layout
        layout = operation.snapshot_form_layout(projected)
        assert layout is not None and layout.placements[:-1] == base_layout.placements
        assert layout.placements[-1].casilla_id == delta.evidence_casilla_id
        assert layout.placements[-1].kind is FormPlacementKind.WORKING_FIGURE
    persona = read_persona("traductora-profesional", envelope=envelope)
    offset = delta.first_tax_year - envelope.horizon
    persona = replace(
        persona,
        inventory=tuple(replace(book, year=YearToken("horizon", offset)) for book in persona.inventory),
        local_observations=tuple(
            replace(
                record,
                year=YearToken("horizon", offset - 1),
                casillas=tuple(sorted((*record.casillas, ("0224", "8000.00")))),
            )
            for record in persona.local_observations
        ),
    )
    enacted = max(item.legal.effective_from for item in delta.evidence)
    as_of = datetime(enacted.year, enacted.month, enacted.day, 12, tzinfo=UTC)
    with persona_world(tmp_path, persona, as_of=as_of, envelope=envelope) as world:
        materialise_persona(persona, world, ReplayScope.RECORDS)
        seed_m130_income_transaction(
            amount=Decimal(10_000),
            filing_year=delta.first_tax_year,
            source_key="projected-annual-provision",
            bucket_id=str(world.profile_id),
        )
        unit = _create_work(world, delta.modelo_id, PublicPeriod(filing_year=delta.first_tax_year, code=delta.period))

        eligible, saved_eligible = _calculate_and_reload(world, unit, delta, "single-activity-general")
        _assert_work_form_evidence(world, saved_eligible, delta, "single-activity-general")
        base = saved_eligible.casilla_values[_GROSS_NET] - saved_eligible.casilla_values[_EXPENSES]
        assert base > 0
        amount = (base * Decimal("0.10")).quantize(Decimal("0.01"))
        expected = min(amount, Decimal(3000))
        assert saved_eligible.casilla_values[_PROVISION] == expected
        assert (
            restore_scalar(next(row.value for row in eligible.calculation.casilla_values if row.key == _PROVISION))
            == expected
        )

        unstated, saved_unstated = _calculate_and_reload(world, unit, delta, None)
        _assert_work_form_evidence(world, saved_unstated, delta, None)
        assert _PROVISION not in saved_unstated.casilla_values
        outcome = next(row for row in saved_unstated.unresolved_outcomes if row.casilla_id == _PROVISION)
        assert outcome.reason is _REASON
        assert outcome.context["operator_box"] == delta.evidence_casilla_id
        public_outcome = next(row for row in unstated.unresolved_casillas if row.casilla_id == _PROVISION)
        assert public_outcome.reason == _REASON.value
        assert "Ceuta" in public_outcome.reason_words
        _assert_public_projection(world, delta)

        for regime, category in (
            ("directa_normal", "actividad_economica"),
            ("objetiva", "actividad_economica"),
            ("directa_simplificada", "trabajo"),
        ):
            upsert_test_profile_facts(
                world.profile_id,
                (
                    UserProfileFact(path="irpf.estimation_regime", value=regime),
                    UserProfileFact(path="taxpayer_type.irpf_income_categories", value=category),
                ),
                root=world.storage_root,
            )
            _, saved = _calculate_and_reload(world, unit, delta, "single-activity-general")
            assert saved.casilla_values[_PROVISION] == 0
            assert not any(outcome.casilla_id == _PROVISION for outcome in saved.unresolved_outcomes)
