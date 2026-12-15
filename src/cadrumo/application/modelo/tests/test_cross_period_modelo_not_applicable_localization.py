"""Locale regression coverage for cross-period not-applicable verify findings."""

from __future__ import annotations

import pytest

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.ids import LegalRefId, SourceRefId
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.legal_inventory import legal_reference_ids
from ...calculations.cross_period_models import (
    CrossPeriodCleanStateVerdict,
    CrossPeriodDependencyEvidence,
    CrossPeriodDependencyOrigin,
    CrossPeriodDependencyRequirement,
)
from ..verification_cross_period import cross_period_clean_state_findings

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon

_SOURCE_CASILLA_01: CasillaId = validated_casilla_id("01", surface="not-applicable localization")
_SOURCE_REF: SourceRefId = "aeat-modelo-303-procedure"


def _cross_period_dependency_legal_refs() -> tuple[LegalRefId, ...]:
    """Return the published LGT anchors for declarations and self-assessments."""
    with bundled_indexed_authority().operation() as operation:
        references = {
            reference_id: operation.legal_reference(reference_id) for reference_id in legal_reference_ids(operation)
        }
    refs = tuple(
        dict.fromkeys(
            reference_id
            for reference_id, reference in references.items()
            if any(
                marker in " ".join((reference.notes or "", *reference.required_text)).casefold()
                for marker in (
                    "todo documento presentado ante",
                    "operaciones de calificación y cuantificación necesarias",
                )
            )
        ),
    )
    assert refs, "published authority must carry cross-period declaration grounding"
    return refs


def test_not_applicable_verify_finding_is_locale_neutral(authority_operation: PinnedAuthorityOperation) -> None:
    """The application emits a locale identity and exact source-modelo facts."""

    evidence = CrossPeriodDependencyEvidence(
        requirement=CrossPeriodDependencyRequirement(
            source_modelo="303",
            filing_year=_YEAR - 1,
            period=Period.from_year_and_code(_YEAR - 1, "4T"),
            source_casilla_ids=(_SOURCE_CASILLA_01,),
            origin=CrossPeriodDependencyOrigin.PREVIOUS_FILING_BINDING,
            origin_ids=("modelo-303-compensacion-pendiente-anteriores",),
            legal_refs=_cross_period_dependency_legal_refs(),
            source_refs=(_SOURCE_REF,),
        ),
        modelo_not_applicable_advisory=True,
    )
    verdict = CrossPeriodCleanStateVerdict(
        bucket_id="not-applicable-localization",
        target_modelo="303",
        target_filing_year=_YEAR,
        target_period=Period.from_year_and_code(_YEAR, "1T"),
        dependencies=(evidence,),
    )

    findings = cross_period_clean_state_findings(verdict, activity_start_date=None, authority=authority_operation)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.message_locale_key == "application.modelo.findings.cross_period_modelo_not_applicable.message"
    assert dict(finding.message_facts) == {"source_modelo_count": 1, "source_modelos": "303"}
    assert "next_action" not in finding.model_dump(mode="json")
    assert set(_cross_period_dependency_legal_refs()) <= set(finding.legal_refs)
    assert tuple(finding.source_refs) == (_SOURCE_REF,)
