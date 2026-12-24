"""Persisted evidence projects through the exact DP30302 annual-Orden authority."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.tests.published_authority import (
    PublishedGovernedFactSource,
    published_snapshot,
)

from ....core.filing_projection_ref import (
    M303RegimenSimplificadoActivityField,
    M303RegimenSimplificadoActivityProjectionRef,
    M303RegimenSimplificadoCohort,
    M303RegimenSimplificadoFact,
    M303RegimenSimplificadoFactProjectionRef,
    M303RegimenSimplificadoModuleProjectionRef,
    M303RegimenSimplificadoModuleValue,
)
from ....core.modelo import Modelo
from ....core.period import Period
from ....core.result_disposition import ResultDisposition
from ....domain.calculations.export_field_kind import CasillaFieldKind
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.errors import RegistryValidationError
from ....domain.calculations.registry.m303_orden_resolution import resolve_m303_regimen_simplificado_snapshot
from ....domain.calculations.registry.m303_regimen_simplificado_projection import (
    m303_iae_epigraph_wire_value,
    project_m303_regimen_simplificado_rows,
    validate_m303_regimen_simplificado_endpoint_epoch,
)
from ....domain.calculations.registry.m303_schema_vocabulary import (
    m303_regime_composition_simplified_scope,
)
from ....domain.calculations.registry.schema_base import CasillaDataType
from ....domain.calculations.registry.schema_exports import (
    ExportFieldDefinition,
    ExportLayoutDefinition,
    ExportRecordDefinition,
)
from ....domain.calculations.registry.tests.authored_editions import (
    filing_year_envelope,
    operated_revisions,
    split_exercise_revisions,
)
from ....domain.filing_evidence import FilingEvidenceReference
from ....domain.iva.regimen_simplificado_rows import (
    ActividadNoAgricolaSimplificado,
    EntradaModuloSimplificado,
    HechoActividadSimplificado,
    LorcaActivityEligibility,
    M303RegimenSimplificadoScopeDecision,
    RegimenSimplificadoFilingRows,
)
from ....domain.modelos.calculation_revision_m303_handoff import M303RegimenSimplificadoFilingEvidence
from ...calculations.m303_regimen_simplificado import calculate_m303_regimen_simplificado_result
from ..producer_snapshot import build_filing_producer_snapshot
from ..projection import build_m303_filing_projection_plan
from .producer_snapshot_support import (
    elections,
    m303_filing_facts,
    m303_profile,
    producer_snapshot_presenter,
    taxpayer_identity,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_EARLY_DESIGN, _LATE_DESIGN = split_exercise_revisions("303", early_period="1T", late_period="2T")
_EXERCISE = _EARLY_DESIGN.valid_from.year


@pytest.fixture(autouse=True)
def _pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    """Hold the authority the runtime holds, so code that reads a form fact has it."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


def test_simplified_regime_evidence_projects_real_nonnumbered_dp30302_fields(
    authority_operation: PinnedAuthorityOperation,
    operation: PinnedAuthorityOperation,
) -> None:
    period = Period.from_year_and_code(_EXERCISE, "1T")
    registry_snapshot = published_snapshot("303", filing_year=_EXERCISE, period="1T")
    scope = M303RegimenSimplificadoScopeDecision(
        scope=m303_regime_composition_simplified_scope("simplified", authority=PublishedGovernedFactSource()),
    )
    regimen_snapshot = resolve_m303_regimen_simplificado_snapshot(
        registry_snapshot=registry_snapshot,
        scope_decision=scope,
        authority=operation,
    )
    annual_activity = regimen_snapshot.orden.activities[0]
    assert annual_activity.kind == "no_agricola"
    assert annual_activity.iae_epigrafe is not None
    assert annual_activity.orden_id == f"m303:{_EXERCISE}:iva:82e3988053fc055b601e"
    assert annual_activity.cuota_minima_pct == Decimal("20")
    reference = FilingEvidenceReference(reference=regimen_snapshot.orden.source_ref)
    rows = RegimenSimplificadoFilingRows(
        ejercicio=_EXERCISE,
        activities=(
            ActividadNoAgricolaSimplificado(
                orden_id=annual_activity.orden_id,
                ejercicio=_EXERCISE,
                activity_id=annual_activity.orden_id,
                iae_epigrafe=annual_activity.iae_epigrafe,
                auxiliary_activity_indicator=annual_activity.auxiliary_activity_indicator,
                modulos=tuple(
                    EntradaModuloSimplificado(
                        module_identity=module.identity,
                        declared_quantity=Decimal("1"),
                        evidence_reference=reference,
                    )
                    for module in annual_activity.modulos
                ),
                facts=tuple(
                    HechoActividadSimplificado(
                        fact=M303RegimenSimplificadoFact.CUOTA_DEVENGADA_OPERACIONES_CORRIENTES,
                        value=Decimal("1"),
                        evidence_reference=reference,
                    )
                    for identity in annual_activity.applicable_fact_identities
                ),
                evidence_reference=reference,
            ),
        ),
    )
    evidence = M303RegimenSimplificadoFilingEvidence(
        scope_decision=scope,
        rows=rows,
        regimen_snapshot=regimen_snapshot,
        dana_eligibility=None,
        calculation_result=calculate_m303_regimen_simplificado_result(
            period=period,
            scope_decision=scope,
            rows=rows,
            regimen_snapshot=regimen_snapshot,
            dana_eligibility=None,
            operation=authority_operation,
        ),
    )

    assert evidence.rows.ejercicio == period.filing_year
    cuota_ref = M303RegimenSimplificadoModuleProjectionRef(
        projection_kind="m303_regimen_simplificado_module",
        cohort=M303RegimenSimplificadoCohort.NO_AGRICOLA,
        slot=1,
        module_order=1,
        value=M303RegimenSimplificadoModuleValue.CUOTA_DEVENGADA,
    )
    projected = project_m303_regimen_simplificado_rows(
        projection_refs=(
            M303RegimenSimplificadoActivityProjectionRef(
                projection_kind="m303_regimen_simplificado_activity",
                cohort=M303RegimenSimplificadoCohort.NO_AGRICOLA,
                slot=1,
                field=M303RegimenSimplificadoActivityField.IAE_EPIGRAFE,
            ),
            M303RegimenSimplificadoModuleProjectionRef(
                projection_kind="m303_regimen_simplificado_module",
                cohort=M303RegimenSimplificadoCohort.NO_AGRICOLA,
                slot=1,
                module_order=1,
                value=M303RegimenSimplificadoModuleValue.DECLARED_QUANTITY,
            ),
            M303RegimenSimplificadoModuleProjectionRef(
                projection_kind="m303_regimen_simplificado_module",
                cohort=M303RegimenSimplificadoCohort.NO_AGRICOLA,
                slot=1,
                module_order=7,
                value=M303RegimenSimplificadoModuleValue.DECLARED_QUANTITY,
            ),
            cuota_ref,
            M303RegimenSimplificadoFactProjectionRef(
                projection_kind="m303_regimen_simplificado_fact",
                cohort=M303RegimenSimplificadoCohort.NO_AGRICOLA,
                slot=1,
                fact=M303RegimenSimplificadoFact.CUOTA_DEVENGADA_OPERACIONES_CORRIENTES,
            ),
        ),
        rows=evidence.rows,
        orden=evidence.regimen_snapshot.orden.activities,
        agricultural_authority=evidence.regimen_snapshot.orden.agricultural_authority,
        applicable=not evidence.scope_decision.is_not_claimed,
        calculation_result=evidence.calculation_result,
        censo_iae_epigraphs=frozenset(
            activity.iae_epigrafe
            for activity in evidence.rows.activities
            if isinstance(activity, ActividadNoAgricolaSimplificado)
        ),
        authority=operation,
    )

    assert len(projected) == 1
    assert tuple(field.value for field in projected[0].fields) == (
        m303_iae_epigraph_wire_value(annual_activity.iae_epigrafe, authority=operation),
        Decimal("1"),
        None,
        evidence.calculation_result.activities[0].module_results[0].cuota_devengada,
        evidence.calculation_result.activities[0].cuota_devengada_operaciones_corrientes,
    )
    with pytest.raises(RegistryValidationError, match="requires the immutable calculation result"):
        project_m303_regimen_simplificado_rows(
            projection_refs=(cuota_ref,),
            rows=evidence.rows,
            orden=evidence.regimen_snapshot.orden.activities,
            agricultural_authority=evidence.regimen_snapshot.orden.agricultural_authority,
            applicable=True,
            calculation_result=None,
            censo_iae_epigraphs=frozenset(
                activity.iae_epigrafe
                for activity in evidence.rows.activities
                if isinstance(activity, ActividadNoAgricolaSimplificado)
            ),
            authority=operation,
        )


def _epoch_coordinates() -> tuple[tuple[int, str], ...]:
    """One supported (exercise, first quarterly period) per authored design, so every epoch is exercised."""
    floor = filing_year_envelope().floor
    coordinates: list[tuple[int, str]] = []
    for design in operated_revisions("303"):
        if design.valid_to is not None and design.valid_to.year < floor:
            continue
        year = max(design.valid_from.year, floor)
        quarter = next(code for code in design.period_selector.periods_for_year(year) if code.endswith("T"))
        coordinates.append((year, quarter))
    return tuple(coordinates)


@pytest.mark.parametrize(("filing_year", "period_code"), _epoch_coordinates())
def test_every_declared_module_cuota_endpoint_selects_the_complete_typed_result(
    filing_year: int,
    period_code: str,
    authority_operation: PinnedAuthorityOperation,
    operation: PinnedAuthorityOperation,
) -> None:
    """Every authored design, including both branches of a split exercise, preserves calculated module endpoint values."""
    period = Period.from_year_and_code(filing_year, period_code)
    registry_snapshot = published_snapshot(
        "303",
        filing_year=filing_year,
        period=period_code,
    )
    scope = M303RegimenSimplificadoScopeDecision(
        scope=m303_regime_composition_simplified_scope("simplified", authority=PublishedGovernedFactSource()),
    )
    regimen_snapshot = resolve_m303_regimen_simplificado_snapshot(
        registry_snapshot=registry_snapshot,
        scope_decision=scope,
        authority=operation,
    )
    annual_activities = tuple(
        activity
        for activity in regimen_snapshot.orden.activities
        if activity.kind == "no_agricola" and len(activity.modulos) == 7
    )[:2]
    assert len(annual_activities) == 2
    reference = FilingEvidenceReference(reference=regimen_snapshot.orden.source_ref)
    filing_activities: list[ActividadNoAgricolaSimplificado] = []
    for activity in annual_activities:
        iae_epigrafe = activity.iae_epigrafe
        assert iae_epigrafe is not None
        filing_activities.append(
            ActividadNoAgricolaSimplificado(
                orden_id=activity.orden_id,
                ejercicio=filing_year,
                activity_id=activity.orden_id,
                iae_epigrafe=iae_epigrafe,
                auxiliary_activity_indicator=activity.auxiliary_activity_indicator,
                modulos=tuple(
                    EntradaModuloSimplificado(
                        module_identity=module.identity,
                        declared_quantity=Decimal("1"),
                        evidence_reference=reference,
                    )
                    for module in activity.modulos
                ),
                facts=tuple(
                    HechoActividadSimplificado(
                        fact=M303RegimenSimplificadoFact.CUOTA_DEVENGADA_OPERACIONES_CORRIENTES,
                        value=Decimal("1"),
                        evidence_reference=reference,
                    )
                    for identity in activity.applicable_fact_identities
                ),
                lorca_eligibility=LorcaActivityEligibility(eligible=False, evidence_reference=reference),
                evidence_reference=reference,
            )
        )
    rows = RegimenSimplificadoFilingRows(
        ejercicio=filing_year,
        activities=tuple(filing_activities),
    )
    evidence = M303RegimenSimplificadoFilingEvidence(
        scope_decision=scope,
        rows=rows,
        regimen_snapshot=regimen_snapshot,
        dana_eligibility=None,
        calculation_result=calculate_m303_regimen_simplificado_result(
            period=period,
            scope_decision=scope,
            rows=rows,
            regimen_snapshot=regimen_snapshot,
            dana_eligibility=None,
            operation=authority_operation,
        ),
    )
    module_refs = tuple(
        declaration.projection_ref
        for declaration in registry_snapshot.revision.projection_endpoints
        if isinstance(declaration.projection_ref, M303RegimenSimplificadoModuleProjectionRef)
    )
    cuota_refs = tuple(
        reference for reference in module_refs if reference.value is M303RegimenSimplificadoModuleValue.CUOTA_DEVENGADA
    )
    assert len(module_refs) == 28
    assert len(cuota_refs) == 14

    projected = project_m303_regimen_simplificado_rows(
        projection_refs=module_refs,
        rows=evidence.rows,
        orden=evidence.regimen_snapshot.orden.activities,
        agricultural_authority=evidence.regimen_snapshot.orden.agricultural_authority,
        applicable=True,
        calculation_result=evidence.calculation_result,
        censo_iae_epigraphs=frozenset(
            row.iae_epigrafe for row in rows.activities if isinstance(row, ActividadNoAgricolaSimplificado)
        ),
        authority=operation,
    )
    actual_by_ref = {field.projection_ref: field.value for record in projected for field in record.fields}

    assert all(actual_by_ref[reference] is not None for reference in cuota_refs)
    assert tuple(actual_by_ref[reference] for reference in cuota_refs) == tuple(
        evidence.calculation_result.activities[reference.slot - 1]
        .module_results[reference.module_order - 1]
        .cuota_devengada
        for reference in cuota_refs
    )

    legal_ref = annual_activities[0].legal_refs[0]
    layout = ExportLayoutDefinition(
        id=f"m303-regimen-simplificado-result-{filing_year}",
        format="fixed_width",
        records=(
            ExportRecordDefinition(
                id="m303-regimen-simplificado-result",
                record_type="REGIMEN_SIMPLIFICADO",
                order=1,
                encoding="iso-8859-1",
                line_ending="none",
                repeat="projection_rows",
                fields=tuple(
                    ExportFieldDefinition(
                        id=f"cuota-devengada-{index}",
                        offset=1 + (14 * index),
                        length=14,
                        kind=CasillaFieldKind.PROJECTION,
                        projection_ref=reference,
                        data_type=CasillaDataType.DECIMAL,
                        required=True,
                        padding="left_zero",
                        justification="right",
                        decimals=2,
                        signed=False,
                        legal_refs=(legal_ref,),
                        source_refs=(regimen_snapshot.orden.source_ref,),
                    )
                    for index, reference in enumerate(cuota_refs)
                ),
            ),
        ),
        legal_refs=(legal_ref,),
        source_refs=(regimen_snapshot.orden.source_ref,),
    )
    projection_snapshot = registry_snapshot.model_copy(
        update={"revision": registry_snapshot.revision.model_copy(update={"export_layouts": (layout,)})},
    )
    facts = m303_filing_facts(filing_year=filing_year, period_code=period_code).model_copy(
        update={
            "regimen_simplificado": evidence,
            "regimen_simplificado_result": evidence.calculation_result,
        },
    )
    producer = build_filing_producer_snapshot(
        modelo=Modelo("303"),
        taxpayer_tax_id="12345678Z",
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=m303_profile(),
        elections=elections(ResultDisposition.NEGATIVA),
        amendment_evidence=None,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=facts,
        authority=operation,
    )
    plan = build_m303_filing_projection_plan(
        registry_snapshot=projection_snapshot,
        layout=layout,
        producer_snapshot=producer,
        authority=operation,
    )
    planned_by_ref = {value.projection_ref: value.value for value in plan.values}

    assert len(plan.contexts) == (len(annual_activities) + 1) // 2
    assert set(planned_by_ref) == set(cuota_refs)
    assert all(planned_by_ref[reference] is not None for reference in cuota_refs)
    assert tuple(planned_by_ref[reference] for reference in cuota_refs) == tuple(
        evidence.calculation_result.activities[reference.slot - 1]
        .module_results[reference.module_order - 1]
        .cuota_devengada
        for reference in cuota_refs
    )


@pytest.mark.parametrize(
    ("period_code", "revision_id"),
    (
        ("01", str(_EARLY_DESIGN.id)),
        ("1T", str(_EARLY_DESIGN.id)),
        ("02", str(_LATE_DESIGN.id)),
        ("2T", str(_LATE_DESIGN.id)),
    ),
)
def test_both_designs_of_the_split_exercise_admit_the_published_dp30302_fields_and_preserve_multiplicity_refusal(
    period_code: str, revision_id: str, operation: PinnedAuthorityOperation
) -> None:
    snapshot = published_snapshot("303", filing_year=_EXERCISE, period=period_code)
    assert snapshot.revision.id == revision_id
    refs = tuple(
        field.projection_ref
        for layout in snapshot.revision.export_layouts
        for record in layout.records
        for field in record.fields
        if isinstance(field.projection_ref, M303RegimenSimplificadoFactProjectionRef)
    )
    assert refs
    validate_m303_regimen_simplificado_endpoint_epoch(refs, revision_id=revision_id, authority=operation)
    for fact in (
        M303RegimenSimplificadoFact.SUPERFICIE_HORNO_DIAS_CUARTO_TRIMESTRE,
        M303RegimenSimplificadoFact.SUPERFICIE_HORNO_CUARTO_TRIMESTRE,
    ):
        horno = tuple(ref for ref in refs if ref.fact is fact)
        assert {ref.sub_index for ref in horno} == {1, 2, 3, 4}
        with pytest.raises(RegistryValidationError, match=r"horno-(days|surface) fact is not admitted"):
            validate_m303_regimen_simplificado_endpoint_epoch(
                (horno[0].model_copy(update={"sub_index": None}),), revision_id=revision_id, authority=operation
            )
    with pytest.raises(RegistryValidationError, match="unknown DP30302 simplified-regime revision"):
        validate_m303_regimen_simplificado_endpoint_epoch(
            refs, revision_id=f"{_EXERCISE}-unrecognized", authority=operation
        )
