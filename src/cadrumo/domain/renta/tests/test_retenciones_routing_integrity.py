"""Tests for the M130 retenciones output-casilla cross-domain snapshot check.

Mirrors ``test_first_slice_routing.py``'s coverage of the sibling
``CrossDomainSnapshotCheck`` registration: the registration side effect
lands, the check function itself fires correctly in isolation, and every
committed M130 revision's real snapshot build passes it.
"""

from __future__ import annotations

from datetime import date

import pytest

from ....core.modelo import Modelo
from ...calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...calculations.registry.binding_grade_cap_reach import capped_binding_reach, snapshot_reach_date
from ...calculations.registry.facts.resolution import GovernedFactQuery, MappingFactQuery, ResolvedGovernedFact
from ...calculations.registry.governed_fact_scope import GovernedFactSource
from ...calculations.registry.schema_references import TemporalSupportEnvelope
from ...calculations.registry.tests.authored_editions import filing_year_envelope, revision_serving_period
from ...calculations.registry.tests.grade_cap_support import recapped_revision
from ...calculations.registry.tests.registry_tree import full_published_modelo
from ..retenciones_routing_integrity import (
    M130_RETENCIONES_ROUTING_FACT_ID,
    check_m130_retenciones_output_casilla,
    resolve_m130_retenciones_route,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]

# One routing variant is in force from 2019, so any supported filing year selects it.
_FILING_YEAR = 2025
_PERIOD_END = date(_FILING_YEAR, 3, 31)


def test_output_casilla_is_the_registry_validated_casilla_id(operation: PinnedAuthorityOperation) -> None:
    """The constant is a real, validated casilla id -- "06", not a bare string literal."""
    assert resolve_m130_retenciones_route(effective_date=_PERIOD_END, authority=operation).output_casilla == "06"


def test_retenciones_check_is_registered_with_the_registry_validator() -> None:
    """Importing ``renta`` registers the retenciones cross-domain check.

    The registry validator depends only on the abstract
    ``CrossDomainSnapshotCheck`` Protocol. The concrete renta check is
    injected at ``renta`` package import time. This test confirms the
    registration side effect landed (importing this test module imports
    ``renta``).
    """
    from ...calculations.registry.validate_cross_domain_snapshot import registered_cross_domain_check_identities

    assert check_m130_retenciones_output_casilla.__module__ in registered_cross_domain_check_identities()


def test_check_fires_only_when_the_declared_binding_has_nowhere_to_report(operation: PinnedAuthorityOperation) -> None:
    """The check's own logic, exercised directly without a real snapshot.

    Three conditions must hold together for a failure, and each is tested
    alone so a change that drops one cannot pass: the modelo is 130, the
    revision DECLARES the retenciones binding, and its output casilla is
    absent.

    The binding condition is the load-bearing one. The requirement exists
    only because a binding redirects its resolved value onto casilla 06, so
    a revision declaring no such binding has nothing to protect. Asserting
    it for every modelo-130 revision fired on synthetic revisions built to
    exercise unrelated referential-integrity properties, which legitimately
    carry a minimal casilla set.

    The third Protocol parameter (the first-slice check's own concern) is
    passed through unused, so an empty and a populated value must produce
    the same result.
    """
    route = resolve_m130_retenciones_route(effective_date=_PERIOD_END, authority=operation)
    unrelated_targets = frozenset({"0183"})
    declared = frozenset({route.binding_id})

    # All three conditions hold -- exactly one failure, naming both halves.
    failures = check_m130_retenciones_output_casilla(
        "130", frozenset(), unrelated_targets, declared, filing_year=_FILING_YEAR, authority=operation
    )
    assert len(failures) == 1
    assert route.output_casilla in failures[0]
    assert route.binding_id in failures[0]

    # The first-slice parameter is genuinely unused: same verdict either way.
    assert (
        check_m130_retenciones_output_casilla(
            "130", frozenset(), frozenset(), declared, filing_year=_FILING_YEAR, authority=operation
        )
        == failures
    )

    # Casilla present -- the binding has somewhere to report.
    assert (
        check_m130_retenciones_output_casilla(
            "130", frozenset({"06"}), unrelated_targets, declared, filing_year=_FILING_YEAR, authority=operation
        )
        == []
    )

    # Binding absent -- no redirect runs, so casilla 06 is not required.
    assert (
        check_m130_retenciones_output_casilla(
            "130", frozenset(), unrelated_targets, frozenset(), filing_year=_FILING_YEAR, authority=operation
        )
        == []
    )
    assert (
        check_m130_retenciones_output_casilla(
            "130",
            frozenset(),
            unrelated_targets,
            frozenset({"some-other-binding"}),
            filing_year=_FILING_YEAR,
            authority=operation,
        )
        == []
    )

    # A non-130 modelo is outside this check's scope even when both hold.
    assert (
        check_m130_retenciones_output_casilla(
            "100", frozenset(), unrelated_targets, declared, filing_year=_FILING_YEAR, authority=operation
        )
        == []
    )
    assert (
        check_m130_retenciones_output_casilla(
            "303", frozenset(), unrelated_targets, declared, filing_year=_FILING_YEAR, authority=operation
        )
        == []
    )


def test_modelo_130_revisions_declare_the_output_casilla(operation: PinnedAuthorityOperation) -> None:
    """Every committed Modelo 130 revision declares the retenciones output casilla.

    Domain-layer mirror of the snapshot-time gate: every revision's own
    casilla set must contain the output selected by the registry route. A
    regression that drops or renumbers casilla 06 without updating this
    constant reproduces the exact defect the registered check guards
    against.
    """
    output_casilla = resolve_m130_retenciones_route(effective_date=_PERIOD_END, authority=operation).output_casilla
    with bundled_indexed_authority().operation() as operation:
        modelo_130 = full_published_modelo(operation, "130")

    for revision_id, revision in modelo_130.revisions.items():
        casilla_ids = {casilla.id for casilla in revision.casillas}
        assert output_casilla in casilla_ids, f"revision {revision_id!r} is missing casilla {output_casilla!r}"


def test_modelo_130_snapshot_builds_cleanly_for_every_quarter() -> None:
    """The real end-to-end proof: building a Modelo 130 snapshot must not raise.

    Building a snapshot exercises the full registered cross-domain check
    set via ``_check_all_id_references``; a regression that silently broke
    the retenciones referential-integrity wiring would surface here as a
    ``RegistryValidationError`` at snapshot build, not as a runtime redirect
    to a non-existent casilla.
    """
    exercise = filing_year_envelope().horizon
    with bundled_indexed_authority().operation() as operation:
        for period in ("1T", "2T", "3T", "4T"):
            # A quarter an exceptional edition governs builds at the grade that edition reaches.
            grade = operation.reachable_authority_grade(Modelo("130"), filing_year=exercise, period=period)
            snapshot = operation.snapshot(Modelo("130"), filing_year=exercise, period=period, grade=grade)
            assert snapshot.revision.id == revision_serving_period("130", exercise, period).id


class _RecordingFacts:
    """The published authority, recording the date each governed-fact query selects."""

    def __init__(self, authority: GovernedFactSource) -> None:
        self._authority = authority
        self.dates: list[date] = []

    def resolve_governed_fact(self, query: GovernedFactQuery) -> ResolvedGovernedFact:
        if isinstance(query, MappingFactQuery) and query.fact_id == M130_RETENCIONES_ROUTING_FACT_ID:
            self.dates.append(query.effective_date)
        return self._authority.resolve_governed_fact(query)

    def supported_filing_years(self) -> TemporalSupportEnvelope:
        return self._authority.supported_filing_years()


@pytest.mark.parametrize(
    ("year", "period", "closes"), [(2025, "1T", date(2025, 3, 31)), (2026, "3T", date(2026, 9, 30))]
)
def test_the_capped_reach_reads_the_route_at_the_period_it_screens(year: int, period: str, closes: date) -> None:
    """The redirect a cap on casilla 06's binding reads is the route in force for the quarter, never today's.

    The published binding is uncapped since its promotion, so the cap is declared in memory on a copy.
    """
    with bundled_indexed_authority().operation() as operation:
        snapshot = operation.snapshot(Modelo("130"), filing_year=year, period=period)
        route = resolve_m130_retenciones_route(effective_date=closes, authority=operation)
        capped = recapped_revision(snapshot.revision, str(route.binding_id))
        facts = _RecordingFacts(operation)
        reach = capped_binding_reach(capped, authority=facts, effective_date=snapshot_reach_date(snapshot))

    assert snapshot_reach_date(snapshot) == closes
    assert facts.dates == [closes]
    assert reach[route.binding_id].casilla_ids == (route.output_casilla,)
