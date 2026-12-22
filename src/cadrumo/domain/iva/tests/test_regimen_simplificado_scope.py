"""Contract tests for registry-projected Modelo 303 simplified scope tokens."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from ....core.filing_projection_ref import M303RegimenSimplificadoFact
from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.errors import RegistryValidationError
from ...calculations.registry.governed_fact_boundary import load_governed_model
from ...calculations.registry.governed_fact_scope import validating_governed_facts
from ...calculations.registry.m303_schema_vocabulary import m303_regime_composition_simplified_scope
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ...calculations.registry.tests.fact_scope import outside_governed_fact_validation
from ...calculations.registry.tests.published_authority import PublishedGovernedFactSource
from ...filing_evidence import FilingEvidenceReference
from ..errors import IvaValidationError
from ..regimen_simplificado_rows import (
    ActividadNoAgricolaSimplificado,
    EntradaModuloSimplificado,
    HechoActividadSimplificado,
    M303RegimenSimplificadoScope,
    M303RegimenSimplificadoScopeDecision,
    RegimenSimplificadoFilingRows,
    validate_regimen_simplificado_filing_rows,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_AUTHORITY = PublishedGovernedFactSource()


@pytest.mark.parametrize(
    ("composition", "expected_scope", "is_not_claimed"),
    (
        ("general", "not_claimed", True),
        ("simplified", "evidence_required", False),
        ("mixed", "evidence_required", False),
    ),
)
def test_scope_decision_accepts_only_registry_projected_current_states(
    composition: str,
    expected_scope: str,
    is_not_claimed: bool,
) -> None:
    scope = m303_regime_composition_simplified_scope(composition, authority=_AUTHORITY)
    decision = M303RegimenSimplificadoScopeDecision(scope=scope)

    assert scope.value == expected_scope
    assert decision.is_not_claimed is is_not_claimed
    assert decision.model_dump(mode="json") == {"scope": expected_scope}


def test_scope_decision_decodes_a_declared_serialized_token() -> None:
    with validating_governed_facts(_AUTHORITY):
        decision = M303RegimenSimplificadoScopeDecision.model_validate({"scope": "not_claimed"})

    assert type(decision.scope) is M303RegimenSimplificadoScope
    assert decision.is_not_claimed is True


def test_scope_decision_rejects_an_undeclared_serialized_token() -> None:
    with (
        validating_governed_facts(_AUTHORITY),
        pytest.raises(ValidationError, match="is not declared by the facts registry"),
    ):
        M303RegimenSimplificadoScopeDecision.model_validate({"scope": "Not_Claimed"})


def test_scope_decision_rejects_a_non_text_serialized_token() -> None:
    with validating_governed_facts(_AUTHORITY), pytest.raises(ValidationError, match="must be a string token"):
        M303RegimenSimplificadoScopeDecision.model_validate({"scope": 1})


def test_scope_token_refuses_direct_construction() -> None:
    with pytest.raises(TypeError, match="must be projected from the registry"):
        M303RegimenSimplificadoScope("not_claimed")


def test_scope_projection_refuses_an_unknown_composition() -> None:
    with pytest.raises(RegistryValidationError):
        m303_regime_composition_simplified_scope("unknown", authority=_AUTHORITY)


def test_regimen_simplificado_rows_governed_boundaries_run_outside_ambient_scope(
    operation: PinnedAuthorityOperation,
) -> None:
    """Structural assembly needs no scope; governed form bounds and page packing take explicit authority."""
    year = filing_year_envelope().horizon
    evidence = FilingEvidenceReference(reference="ev-regimen-1")
    fact = M303RegimenSimplificadoFact.CUOTA_DEVENGADA
    with outside_governed_fact_validation():
        row = load_governed_model(
            RegimenSimplificadoFilingRows,
            {
                "ejercicio": year,
                "activities": (
                    ActividadNoAgricolaSimplificado(
                        orden_id="act-1",
                        ejercicio=year,
                        activity_id="act-1",
                        iae_epigrafe="651.1",
                        auxiliary_activity_indicator="1",
                        modulos=(
                            EntradaModuloSimplificado(
                                module_identity="personal_asalariado",
                                declared_quantity=Decimal("1"),
                                evidence_reference=evidence,
                            ),
                        ),
                        facts=(
                            HechoActividadSimplificado(
                                fact=fact,
                                value=Decimal("100.00"),
                                evidence_reference=evidence,
                            ),
                        ),
                        evidence_reference=evidence,
                    ),
                ),
            },
            authority=operation,
        )
        assert validate_regimen_simplificado_filing_rows(row, authority=operation) is row
        paged = row.records(authority=operation)
        assert len(paged) == 1
        assert len(paged[0]) == 1

        too_many_activities = tuple(
            ActividadNoAgricolaSimplificado(
                orden_id=f"act-{idx}",
                ejercicio=year,
                activity_id=f"act-{idx}",
                iae_epigrafe="651.1",
                auxiliary_activity_indicator="1",
                modulos=(
                    EntradaModuloSimplificado(
                        module_identity="personal_asalariado",
                        declared_quantity=Decimal("1"),
                        evidence_reference=evidence,
                    ),
                ),
                evidence_reference=evidence,
            )
            for idx in range(50)
        )
        structural_overflow = RegimenSimplificadoFilingRows(ejercicio=year, activities=too_many_activities)
        with pytest.raises(IvaValidationError, match="fewer activities"):
            validate_regimen_simplificado_filing_rows(structural_overflow, authority=operation)
