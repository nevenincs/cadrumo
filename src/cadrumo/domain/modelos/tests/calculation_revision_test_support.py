"""Shared support for calculation-revision contract tests."""

from __future__ import annotations

from decimal import Decimal
from typing import TypedDict

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.ids import RelationId
from ...calculations.registry.m303_orden_resolution import resolve_m303_regimen_simplificado_snapshot
from ...calculations.registry.m303_schema_vocabulary import m303_regime_composition_simplified_scope
from ...calculations.registry.tests.published_authority import PublishedGovernedFactSource, published_snapshot
from ...filing_evidence import FilingEvidenceReference
from ...iva.regimen_simplificado_rows import (
    M303RegimenSimplificadoScopeDecision,
    RegimenSimplificadoFilingRows,
)
from ..calculation_revision_m303_evidence import (
    M303Exonerado390FilingEvidence,
    M303RegimenSimplificadoCalculationResult,
)
from ..calculation_revision_m303_handoff import (
    M303FilingInstanceEvidence,
    M303RegimenSimplificadoFilingEvidence,
)

INPUT_CASILLA_001: CasillaId = validated_casilla_id("001")
INPUT_CASILLA_002: CasillaId = validated_casilla_id("002")
PIN_INPUT_CASILLA_01: CasillaId = validated_casilla_id("01")
PIN_INPUT_CASILLA_02: CasillaId = validated_casilla_id("02")
PIN_INPUT_CASILLA_03: CasillaId = validated_casilla_id("03")
OUTPUT_CASILLA_002: CasillaId = validated_casilla_id("002")
PIN_OUTPUT_CASILLA_04: CasillaId = validated_casilla_id("04")
PIN_OUTPUT_CASILLA_07: CasillaId = validated_casilla_id("07")
PIN_OUTPUT_CASILLA_19: CasillaId = validated_casilla_id("19")
OBSERVATION_CASILLA_100: CasillaId = validated_casilla_id("100")
OBSERVATION_CASILLA_200: CasillaId = validated_casilla_id("200")
ORDERED_OUTPUT_CASILLA_010: CasillaId = validated_casilla_id("010")
ORDERED_OUTPUT_CASILLA_020: CasillaId = validated_casilla_id("020")
PAGOS_RELATION: RelationId = "renta-modelo-130-pagos-fraccionados"
NONCANONICAL_CASILLA_KEY = "bad key"
WHITESPACE_CASILLA_KEY = " 001 "
TEST_LEGAL_REFS = ("ley-58-2003:art-93",)
TEST_SOURCE_REFS = ("aeat-dr-303-2025",)


class CommonRevisionIdArgs(TypedDict):
    """Shared typed keyword payload for source-provenance hash cases."""

    work_unit_id: str
    input_values_by_casilla_id: dict[CasillaId, str]
    binding_overrides: dict[str, str]
    casilla_values: dict[CasillaId, Decimal]


def general_m303_filing_evidence(period: Period, *, authority: PinnedAuthorityOperation) -> M303FilingInstanceEvidence:
    scope = M303RegimenSimplificadoScopeDecision(
        scope=m303_regime_composition_simplified_scope("general", authority=PublishedGovernedFactSource()),
    )
    snapshot = resolve_m303_regimen_simplificado_snapshot(
        registry_snapshot=published_snapshot(
            "303",
            filing_year=period.filing_year,
            period="1T",
        ),
        scope_decision=scope,
        authority=authority,
    )
    record_design = snapshot.record_design
    record_design_epoch = record_design.record_design_epoch
    if record_design_epoch is None:
        raise AssertionError("the resolved M303 record design must carry its epoch")
    calculation_result = M303RegimenSimplificadoCalculationResult.calculated(
        ejercicio=period.filing_year,
        registry_revision_id=snapshot.registry_revision_id,
        period=period,
        orden_source_ref=snapshot.orden.source_ref,
        orden_source_content_digest=snapshot.orden.source_content_digest,
        record_design_source_ref=record_design.id,
        record_design_content_digest=record_design.sha256,
        record_design_epoch=record_design_epoch,
        activities=(),
    )
    return M303FilingInstanceEvidence(
        period=period,
        joint_return_elected=True,
        annual_volume_nonzero=False,
        insolvency=None,
        exonerado_390=M303Exonerado390FilingEvidence(
            applicable=False,
            applicability_reference=FilingEvidenceReference(reference="test:exonerado-390:not-applicable"),
            endpoints=(),
            activity_rows=(),
            operaciones_terceros_declarables=None,
            operaciones_terceros_reference=None,
        ),
        regimen_simplificado=M303RegimenSimplificadoFilingEvidence(
            scope_decision=scope,
            rows=RegimenSimplificadoFilingRows(ejercicio=period.filing_year, activities=()),
            regimen_snapshot=snapshot,
            dana_eligibility=None,
            calculation_result=calculation_result,
        ),
    )
