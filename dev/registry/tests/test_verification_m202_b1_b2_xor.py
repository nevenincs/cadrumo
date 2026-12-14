"""Modelo 202 B1/B2 resultado-previo lane verification tests."""

from __future__ import annotations

from decimal import Decimal

import pytest

from cadrumo.application.modelo.tests.verification_substance_fixtures import workflow_profile
from cadrumo.application.modelo.verification_predicates import evaluate_verification_predicates
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.schema_verification import VerificationPredicateDefinition
from cadrumo.domain.calculations.registry.tests.authored_editions import open_ended_revision
from cadrumo.domain.modelos.verification_report import ModeloVerificationFindingKind

from ..maintenance_support import load_modelo_path
from .authored_edition_support import authored_revisions

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("governed_fact_scope")]

_M202_B1_B2_RESULTADO_PREVIO_XOR_PREDICATE_ID = "modelo-202-b1-b2-resultado-previo-at-most-one-positive"
_CASILLA_18: CasillaId = validated_casilla_id("18", surface="test M202 B1 resultado previo")
_CASILLA_26: CasillaId = validated_casilla_id("26", surface="test M202 B2 resultado previo")
_M202_XOR_REVISION_IDS = tuple(str(revision.id) for revision in authored_revisions("202"))
_M202_SINGLE_LANE_CASES: tuple[tuple[str, dict[CasillaId, Decimal]], ...] = (
    ("b1-only", {_CASILLA_18: Decimal("1200"), _CASILLA_26: Decimal("0")}),
    ("b2-only", {_CASILLA_18: Decimal("0"), _CASILLA_26: Decimal("800")}),
    ("neither-lane-positive", {_CASILLA_18: Decimal("0"), _CASILLA_26: Decimal("0")}),
)


def _m202_xor_predicate(revision_id: str) -> VerificationPredicateDefinition:
    modelo = load_modelo_path(bundled_path("registry", "aeat", "modelos", "202"))
    revision = modelo.revisions[revision_id]
    predicate = next(
        p for p in revision.verification_predicates if p.predicate_id == _M202_B1_B2_RESULTADO_PREVIO_XOR_PREDICATE_ID
    )
    assert predicate.expression == 'at_most_one_positive(["18", "26"])'
    assert predicate.finding_kind == "BLOCKING_RULE"
    return predicate


def test_modelo_202_b1_b2_resultado_previo_both_positive_is_blocking() -> None:
    """The committed M202 predicate refuses the overstatement state: claves 18 and 26 both positive."""

    for revision_id in _M202_XOR_REVISION_IDS:
        predicate = _m202_xor_predicate(revision_id)
        with bundled_indexed_authority().operation() as operation:
            findings = evaluate_verification_predicates(
                (predicate,),
                {_CASILLA_18: Decimal("1200"), _CASILLA_26: Decimal("800")},
                workflow_profile(),
                operation=operation,
            )

        assert len(findings) == 1, revision_id
        assert findings[0].kind is ModeloVerificationFindingKind.BLOCKING_RULE, revision_id
        assert findings[0].message_locale_key == "application.modelo.findings.cross_casilla_invariant_violated", (
            revision_id
        )
        assert dict(findings[0].message_facts) == {"predicate_id": _M202_B1_B2_RESULTADO_PREVIO_XOR_PREDICATE_ID}, (
            revision_id
        )
        assert "ley-27-2014:art-40-3" in findings[0].legal_refs, revision_id


def test_modelo_202_b1_b2_resultado_previo_single_lane_passes() -> None:
    """B1-only and B2-only filings remain valid; the gate only targets both-positive overstatement."""

    predicate = _m202_xor_predicate(str(open_ended_revision("202").id))

    for case_label, casilla_values in _M202_SINGLE_LANE_CASES:
        with bundled_indexed_authority().operation() as operation:
            assert (
                evaluate_verification_predicates((predicate,), casilla_values, workflow_profile(), operation=operation)
                == []
            ), case_label
