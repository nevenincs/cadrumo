"""The authored-history escape hatch reaches the whole authored corpus.

The support envelope gates what the product will FILE. Work whose subject is
the authored source of an older ejercicio resolves against a widened envelope
instead, and a refusal to reach that source is silent: the case simply fails to
find data that is right there on disk.

So the widened floor is derived from the corpus rather than written down. These
tests hold that property, because a pinned year fails in exactly the way nobody
notices -- it stays plausible while quietly stopping short.
"""

from __future__ import annotations

import pytest

from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.domain.calculations.registry.schema_references import (
    TemporalProjectionDirection,
    reachable_authority_grade,
)
from cadrumo.domain.calculations.registry.temporal import revision_temporal_resolution, select_revision
from cadrumo.domain.calculations.registry.tests.authored_editions import authored_revisions

from ..compiler.authority import compiled_bundled_authority
from .profile_schema_support import (
    authored_history_authority,
    authored_history_floor,
    authored_history_supported_filing_years,
    committed_supported_filing_years,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def test_the_authored_history_floor_is_the_corpus_earliest_authored_coordinate() -> None:
    """Derived, so it cannot describe the corpus wrongly.

    Recomputed here from the same two authored axes, independently of the
    helper's own caching, and compared against the helper. A pinned constant
    passes this only by coincidence, and stops passing the moment the corpus
    grows an older edition -- which is the failure this replaces.
    """
    authority = compiled_bundled_authority()
    fact_years = [
        variant.valid_from.year
        for fact in authority.catalogues.facts.facts.values()
        for variant in fact.variants
        if variant.valid_from is not None
    ]
    revision_years = [
        year
        for modelo in authority.modelos
        for revision in modelo.revisions.values()
        for year in (
            revision.period_selector.years
            or ((revision.period_selector.year_from,) if revision.period_selector.year_from is not None else ())
        )
    ]
    assert fact_years and revision_years

    assert authored_history_floor() == min(*fact_years, *revision_years)


def test_the_widened_envelope_reaches_below_the_filing_floor_and_keeps_its_ceiling() -> None:
    committed = committed_supported_filing_years()
    widened = authored_history_supported_filing_years()

    assert widened.floor <= committed.floor
    assert widened.floor == authored_history_floor()
    # Only the floor moves: widening the ceiling would let a case assert a year
    # the product has no authority for at all.
    assert widened.horizon == committed.horizon
    assert widened.hard_ceiling == committed.hard_ceiling


def test_the_authored_history_authority_resolves_a_pre_floor_ejercicio_the_filing_envelope_projects() -> None:
    """The two scopes disagree about the oldest authored ejercicio, and that disagreement is the point.

    Modelo 100 authors an ejercicio below the filing floor. The filing envelope
    keys it to the floor and answers it as a backward projection; the
    authored-history authority resolves the edition itself. A case whose subject
    is that source picks the second.
    """
    filing = compiled_bundled_authority()
    committed = filing.catalogues.require_supported_filing_years()
    oldest = authored_revisions("100")[0]
    ejercicio = oldest.valid_from.year
    assert committed.floor > ejercicio

    projected = select_revision(filing.modelo("100"), filing_year=ejercicio, period="0A", support=committed)
    assert projected.id != oldest.id
    resolution = revision_temporal_resolution(projected, filing_year=ejercicio, period="0A", support=committed)
    assert resolution.projection_direction is TemporalProjectionDirection.BACKWARD
    assert (
        reachable_authority_grade(RegistryAuthorityGrade.FILING, resolution.projection_direction)
        is RegistryAuthorityGrade.CALCULATION
    )

    history = authored_history_authority()
    revision = select_revision(
        history.modelo("100"),
        filing_year=ejercicio,
        period="0A",
        support=history.catalogues.require_supported_filing_years(),
    )

    assert revision.id == oldest.id


def test_no_pending_orden_declaration_sits_outside_the_declared_bounds() -> None:
    """A pending-Orden year must sit inside the declared bounds, or its message is lost.

    `EjercicioOrdenNotYetPublishedError` exists to say that AEAT has not issued
    the year's Orden yet. A year outside the bounds is keyed to the nearest
    bound before the corpus is searched, so a pending declaration for it would
    be inert. This asserts the corpus stays out of that state, derived from the
    live declarations and the live envelope so neither can drift into it
    unnoticed.
    """
    authority = compiled_bundled_authority()
    support = authority.catalogues.require_supported_filing_years()
    inert = tuple(
        (str(modelo.id), pending.filing_year)
        for modelo in authority.modelos
        for pending in modelo.pending_ejercicio_ordenes
        if support.clamp_coordinate(pending.filing_year) != pending.filing_year
    )

    assert not inert, (
        f"pending-Orden declarations sit outside the support envelope "
        f"[floor={support.floor}, hard_ceiling={support.hard_ceiling}], so they are keyed to a "
        f"bound and their message is never reached: {inert!r}"
    )
