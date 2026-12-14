"""M123 silent-under-declaration verification advisory tests."""

from __future__ import annotations

from decimal import Decimal

import pytest

from cadrumo.application.modelo.tests.verification_substance_fixtures import CASILLA_06, CASILLA_09, workflow_profile
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.casilla_id import CasillaId
from ....domain.calculations.registry.schema_verification import VerificationPredicateDefinition
from ....domain.calculations.registry.tests.published_authority import published_revision
from ....domain.modelos.verification_report import ModeloVerificationFindingKind, ModeloVerificationFindingSeverity
from ..verification_predicates import evaluate_verification_predicates

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

# The shipped id carries the full revision stem. The `modelo-123-2024-...`
# spelling this replaced matched nothing, and the lookup below reported that
# as a bare StopIteration naming neither the id nor the revision.
_M123_ADVISORY_PREDICATE_ID = "modelo-123-2024-y-siguientes-base-total-implica-retenciones-total"


def _m123_advisory_predicate() -> VerificationPredicateDefinition:
    """Load the shipped M123 silent-under-declaration advisory from the authority."""
    revision = published_revision("123", "2024-y-siguientes")
    predicate = next(
        (p for p in revision.verification_predicates if p.predicate_id == _M123_ADVISORY_PREDICATE_ID),
        None,
    )
    assert predicate is not None, (
        f"revision {revision.id} ships no predicate {_M123_ADVISORY_PREDICATE_ID!r}; it declares "
        f"{sorted(p.predicate_id for p in revision.verification_predicates)}"
    )
    assert predicate.finding_kind == "ADVISORY"
    assert predicate.expression == 'implies_nonzero(["06", "09"])'
    return predicate


def test_m123_advisory_ships_with_legal_grounding() -> None:
    """The M123 2024-y-siguientes revision carries the C06->C09 silent-under-declaration advisory."""
    predicate = _m123_advisory_predicate()
    legal_refs = tuple(str(r) for r in predicate.legal_refs)
    assert "rd-439-2007:art-90" in legal_refs
    assert "rd-439-2007:art-75" in legal_refs
    assert "ley-35-2006:art-101" in legal_refs


def test_m123_advisory_fires_when_base_total_positive_but_retenciones_total_zero() -> None:
    """Positive C06 with zero C09 surfaces a warning advisory."""
    predicate = _m123_advisory_predicate()
    casilla_values: dict[CasillaId, Decimal] = {
        CASILLA_06: Decimal("42000.00"),
        CASILLA_09: Decimal("0"),
    }

    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (predicate,), casilla_values, workflow_profile(), operation=operation
        )

    assert len(findings) == 1
    assert findings[0].kind is ModeloVerificationFindingKind.ADVISORY
    assert findings[0].severity is ModeloVerificationFindingSeverity.WARNING
    assert "rd-439-2007:art-90" in findings[0].legal_refs
    assert "rd-439-2007:art-75" in findings[0].legal_refs


def test_m123_advisory_silent_when_retenciones_total_present() -> None:
    """Positive C06 and positive C09 satisfy the implication."""
    predicate = _m123_advisory_predicate()
    casilla_values: dict[CasillaId, Decimal] = {
        CASILLA_06: Decimal("42000.00"),
        CASILLA_09: Decimal("7980.00"),
    }

    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (predicate,), casilla_values, workflow_profile(), operation=operation
        )
    assert findings == []


def test_m123_advisory_silent_when_no_retenible_activity() -> None:
    """No base-total activity (zero or absent) holds trivially."""
    predicate = _m123_advisory_predicate()

    explicit_zero: dict[CasillaId, Decimal] = {CASILLA_06: Decimal("0"), CASILLA_09: Decimal("0")}
    absent: dict[CasillaId, Decimal] = {}

    with bundled_indexed_authority().operation() as operation:
        assert (
            evaluate_verification_predicates((predicate,), explicit_zero, workflow_profile(), operation=operation) == []
        )
    with bundled_indexed_authority().operation() as operation:
        assert evaluate_verification_predicates((predicate,), absent, workflow_profile(), operation=operation) == []
