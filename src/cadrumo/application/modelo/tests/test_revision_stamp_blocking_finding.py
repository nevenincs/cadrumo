"""Proof: unreconfirmable revision stamps are operator-visible blockers.

Current-schema cross-period carries must re-confirm the source observation's
``stamped_revision_id`` against the law-determined registry revision. A stale or
unresolvable stamp is not carried through a non-blocking advisory path; it
produces the same blocking clean-state finding used for revision divergence.
"""

from __future__ import annotations

import pytest

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.modelos.verification_report import ModeloVerificationFindingKind, ModeloVerificationFindingSeverity
from ...calculations.cross_period_models import (
    CrossPeriodCleanStateBlocker,
    CrossPeriodCleanStateVerdict,
    CrossPeriodDependencyEvidence,
    CrossPeriodDependencyOrigin,
    CrossPeriodDependencyRequirement,
)
from ..verification_cross_period import cross_period_clean_state_findings
from ..verification_report_facts import classify_verification_outcome

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_BUCKET_ID = "33bf8a22-b0de-4f9c-8c83-f92cfb84c669"  # was 'revision-stamp-blocking'
_M303_SOURCE_CASILLA_01: CasillaId = validated_casilla_id("01", surface="_M303_SOURCE_CASILLA_01")
_M303_REQUIREMENT_LEGAL_REFS = ("ley-58-2003:art-119",)
_M303_REQUIREMENT_SOURCE_REFS = ("aeat-modelo-303-procedure",)


def _requirement() -> CrossPeriodDependencyRequirement:
    return CrossPeriodDependencyRequirement(
        source_modelo="303",
        filing_year=_YEAR,
        period=Period.from_year_and_code(_YEAR, "1T"),
        source_casilla_ids=(_M303_SOURCE_CASILLA_01,),
        origin=CrossPeriodDependencyOrigin.PREVIOUS_FILING_BINDING,
        origin_ids=("binding-303-casilla-01",),
        legal_refs=_M303_REQUIREMENT_LEGAL_REFS,
        source_refs=_M303_REQUIREMENT_SOURCE_REFS,
    )


def _verdict(evidence: CrossPeriodDependencyEvidence) -> CrossPeriodCleanStateVerdict:
    return CrossPeriodCleanStateVerdict(
        bucket_id=_BUCKET_ID,
        target_modelo="390",
        target_filing_year=_YEAR,
        target_period=Period.from_year_and_code(_YEAR, "0A"),
        dependencies=(evidence,),
    )


def test_registry_revision_divergence_produces_blocking_finding_with_grounding(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    evidence = CrossPeriodDependencyEvidence(
        requirement=_requirement(),
        blockers=(CrossPeriodCleanStateBlocker.REGISTRY_REVISION_DIVERGENCE,),
    )

    (finding,) = cross_period_clean_state_findings(_verdict(evidence), authority=authority_operation)

    assert finding.kind is ModeloVerificationFindingKind.CROSS_PERIOD_DEPENDENCY_UNCLEAN
    assert finding.severity is ModeloVerificationFindingSeverity.BLOCKING
    assert "registry_revision_divergence" in str(finding.message_facts["blocker_codes"]).split("|")
    assert "next_action" not in finding.model_dump(mode="json")
    assert "ley-58-2003:art-119" in finding.legal_refs
    assert finding.source_refs == _M303_REQUIREMENT_SOURCE_REFS


def test_registry_revision_divergence_blocks_verified_complete_grant(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    evidence = CrossPeriodDependencyEvidence(
        requirement=_requirement(),
        blockers=(CrossPeriodCleanStateBlocker.REGISTRY_REVISION_DIVERGENCE,),
    )
    findings = list(cross_period_clean_state_findings(_verdict(evidence), authority=authority_operation))

    _completeness, granted = classify_verification_outcome(findings=findings, missing_required=[])

    assert granted is False


def test_clean_current_dependency_produces_no_findings(authority_operation: PinnedAuthorityOperation) -> None:
    evidence = CrossPeriodDependencyEvidence(
        requirement=_requirement(),
        blockers=(),
    )

    assert cross_period_clean_state_findings(_verdict(evidence), authority=authority_operation) == ()
