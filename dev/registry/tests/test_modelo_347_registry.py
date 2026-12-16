"""Tests for committed Modelo 347 registry foundation."""

from __future__ import annotations

from datetime import date

import pytest

from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.domain.calculations.registry.schema_input_kind import InputKind
from cadrumo.domain.calculations.registry.schema_references import (
    TemporalProjectionDirection,
    reachable_authority_grade,
)
from cadrumo.domain.calculations.registry.temporal import revision_temporal_resolution, select_revision
from cadrumo.domain.calculations.registry.tests.authored_editions import authored_revisions, revision_last_exercise
from cadrumo.domain.calculations.registry.tests.snapshot_support import build_snapshot

from ..conformance.registry_schema_support import committed_modelo
from .authored_edition_support import oldest_authored_edition
from .modelo_registry_surface_support import (
    FORBIDDEN_REMOTE_ACTIONS,
    assert_authenticated_read_surface_is_read_only,
)
from .profile_schema_support import committed_registry_validator, committed_supported_filing_years

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("governed_fact_scope")]

_AUTHORED = authored_revisions("347")
_EARLIER_ID, _LATER_ID = (str(revision.id) for revision in _AUTHORED)
# The last exercise the earlier design governs and the first the later one does.
_EARLIER_LAST = revision_last_exercise("347", _EARLIER_ID)
_LATER_FIRST = _AUTHORED[1].valid_from.year


def _load_modelo_347():
    return committed_modelo("347")


def test_committed_modelo_347_validates_against_catalogues() -> None:
    modelo, catalogues = _load_modelo_347()
    committed_registry_validator(catalogues).validate_modelo(modelo)
    assert set(modelo.revisions) == {_EARLIER_ID, _LATER_ID}


_SUPPORT = committed_supported_filing_years()
# The envelope ends plus the legal edition split that falls inside it.
_RESOLVED_YEARS = sorted(
    year
    for year in {_SUPPORT.floor, _EARLIER_LAST, _LATER_FIRST, _SUPPORT.horizon}
    if _SUPPORT.floor <= year <= _SUPPORT.horizon
)


@pytest.mark.parametrize("filing_year", _RESOLVED_YEARS)
def test_committed_modelo_347_resolves_revision_by_filing_year(filing_year: int) -> None:
    modelo, catalogues = _load_modelo_347()
    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=filing_year,
        period="0A",
    )
    # The split at the 2024/2025 boundary means the year decides the half, and
    # that is the fact worth pinning: the two carry different byte layouts, so a
    # year resolving to the wrong one would build cleanly and file at the wrong
    # offsets.
    assert snapshot.revision.id == (_LATER_ID if filing_year >= _LATER_FIRST else _EARLIER_ID)
    # Orden HAC/1431/2025 takes effect in December 2025, so it applies to the
    # later half only. Asserting both on every year would credit the earlier
    # revision with an orden that post-dates every filing it governs.
    assert snapshot.revision.orden_aplicabilidad == (
        ("orden-eha-3012-2008:art-1", "orden-hac-1431-2025:art-1")
        if filing_year >= _LATER_FIRST
        else ("orden-eha-3012-2008:art-1",)
    )


# The first ejercicio of the oldest Modelo 347 revision the registry authors, whose
# official design (``aeat-dr-347-<ejercicio>``) it serves; the three ejercicios
# before it are deliberately unserved.
_FIRST_DESIGN_EJERCICIO = oldest_authored_edition("347")


@pytest.mark.parametrize("filing_year", range(_FIRST_DESIGN_EJERCICIO - 3, _FIRST_DESIGN_EJERCICIO))
def test_the_ejercicios_before_the_first_design_are_claimed_by_no_revision(filing_year: int) -> None:
    """No revision claims the ejercicios before the first design; a request for one is a backward projection.

    The revision covering them cited ``aeat-dr-347-2011`` -- a design AEAT
    published for ejercicio 2011 onward -- so those years were being written at
    2011 offsets. Narrowing it to 2011-2024 removed that, and the years are now
    uncovered until their own designs are authored.

    Both halves are asserted separately. The narrowing itself is read off the
    revisions' own period selectors. These years sit below the registry support
    floor, so selection keys them to the floor's edition and reports a backward
    projection, which reaches calculation grade at most and so cannot file.
    """
    modelo, catalogues = _load_modelo_347()

    claiming = sorted(
        str(revision.id)
        for revision in modelo.revisions.values()
        if revision.period_selector.includes_year(filing_year)
    )
    assert not claiming, f"{filing_year} is still claimed by {claiming!r}"

    support = catalogues.require_supported_filing_years()
    selected = select_revision(modelo, filing_year=filing_year, period="0A", support=support)
    resolution = revision_temporal_resolution(selected, filing_year=filing_year, period="0A", support=support)
    assert resolution.projection_direction is TemporalProjectionDirection.BACKWARD
    assert (
        reachable_authority_grade(RegistryAuthorityGrade.FILING, resolution.projection_direction)
        is RegistryAuthorityGrade.CALCULATION
    )


def test_committed_modelo_347_is_informative_only() -> None:
    modelo, _ = _load_modelo_347()
    assert modelo.calculation_class == "informative", (
        "Modelo 347 must be declared calculation_class='informative' in its manifest"
    )
    for revision in modelo.revisions.values():
        assert revision.formulas == (), revision.id
        assert not any(binding.source.value == "relation_prefill" for binding in revision.bindings), revision.id
        for casilla in revision.casillas:
            assert casilla.input_kind in {InputKind.INFORMATIONAL, InputKind.MANUAL}, casilla.id


def test_committed_modelo_347_workbook_parity_refs_resolve_to_corpus() -> None:
    modelo, catalogues = _load_modelo_347()

    assert catalogues.sources["aeat-modelo-347-procedure"].evidence_tier == "official_source_guidance"
    assert catalogues.sources["boe-modelo-347-2008-form"].evidence_tier == "layout_authority"
    assert catalogues.sources["boe-modelo-347-2011-amendment"].evidence_tier == "layout_authority"
    for revision_id, revision in modelo.revisions.items():
        sources_seen = {ref.workbook_source for ref in revision.workbook_parity_refs}
        # Each revision is checked against the design IT emits, so the parity
        # refs must be exactly the record designs that revision cites. Pinning a
        # fixed pair here was right while one revision carried both designs and
        # became wrong the moment the split gave each half its own -- the
        # relationship survives the next split, the literal set does not.
        declared = {ref for ref in revision.source_refs if ref.startswith("aeat-dr-347-")}
        assert sources_seen == declared, (revision_id, sources_seen, declared)
        for ref in revision.workbook_parity_refs:
            assert ref.formula_coverage == "record_design_layout"
            assert ref.runner_required is False
            source = catalogues.sources[ref.workbook_source]
            assert source.evidence_tier == "layout_authority"
            assert (bundled_path() / source.corpus_path).is_file()


def test_committed_modelo_347_static_cross_reference_forbids_remote_writes() -> None:
    modelo, _ = _load_modelo_347()
    for revision in modelo.revisions.values():
        decision = next(ref for ref in revision.live_cross_references if ref.surface == "static_official_documentation")
        assert decision.requires_authentication is False
        assert decision.synthetic_data_allowed is False
        assert FORBIDDEN_REMOTE_ACTIONS.issubset(decision.forbidden_actions), revision.id


def test_committed_modelo_347_authenticated_read_surface_is_read_only_and_guarded() -> None:
    modelo, _ = _load_modelo_347()
    assert_authenticated_read_surface_is_read_only(modelo)


def test_committed_modelo_347_filing_schedule_is_annual() -> None:
    modelo, _ = _load_modelo_347()
    for revision in modelo.revisions.values():
        assert revision.filing_schedules, revision.id
        for schedule in revision.filing_schedules:
            assert schedule.period_kind == "annual"
            assert schedule.periods == ("0A",)


@pytest.mark.parametrize(
    ("sample", "close_month", "close_day"),
    [
        # Plazo per Orden EHA/3012/2008 art. 10: durante el mes de febrero,
        # shifted by the AEAT annual calendar when February ends on a non-working day.
        ("first", 2, 28),
        ("second", 2, 29),
        ("earlier_last", 2, 28),
        ("later_first", 3, 2),
    ],
)
def test_committed_modelo_347_deadline_window_matches_official_calendar(
    sample: str,
    close_month: int,
    close_day: int,
) -> None:
    modelo, _ = _load_modelo_347()
    authored_exercises = sorted(
        {window.filing_year for revision in modelo.revisions.values() for window in revision.deadline_windows}
    )
    filing_year = {
        "first": authored_exercises[0],
        "second": authored_exercises[1],
        "earlier_last": _EARLIER_LAST,
        "later_first": _LATER_FIRST,
    }[sample]
    expected_open = date(filing_year + 1, 2, 1)
    expected_close = date(filing_year + 1, close_month, close_day)
    windows = [
        window
        for revision in modelo.revisions.values()
        for window in revision.deadline_windows
        if window.filing_year == filing_year
    ]
    assert len(windows) == 1, filing_year
    window = windows[0]
    assert window.period_kind == "annual"
    assert window.opens_on == expected_open
    assert window.closes_on == expected_close
    assert "aeat-modelo-347-procedure" in window.source_refs
    if sample == "later_first":
        assert f"aeat-calendario-contribuyente-{filing_year + 1}-hasta-2-marzo" in window.source_refs


def test_committed_modelo_347_construct_includes_revision_members() -> None:
    modelo, _ = _load_modelo_347()
    for revision in modelo.revisions.values():
        assert len(revision.constructs) == 1, revision.id
        construct = revision.constructs[0]
        # Coverage, not ordering. `ConstructDefinition` validates that members
        # are unique and that each names a declared entity; it does not fix their
        # order, and the construct's 44 ids diverged from the revision's fragment
        # merge order while covering exactly the same set. Requiring identical
        # tuples asserted the merge order rather than the membership, so adding
        # or renaming a casilla fragment reddened it with nothing wrong.
        declared_casillas = tuple(c.id for c in revision.casillas)
        assert set(construct.casilla_ids) == set(declared_casillas), revision.id
        assert len(construct.casilla_ids) == len(declared_casillas), revision.id
        assert construct.extraction_profiles == tuple(p.id for p in revision.extraction_profiles)
        assert construct.verification_expectations == tuple(e.id for e in revision.verification_expectations)
        assert construct.workbook_parity_refs == tuple(w.id for w in revision.workbook_parity_refs)
        assert construct.deadline_windows == tuple(w.id for w in revision.deadline_windows)
        assert construct.filing_schedules == tuple(s.id for s in revision.filing_schedules)
        link_surfaces = {link.surface for link in revision.application_links}
        assert {"portal", "filing", "extractor", "deadline"} <= link_surfaces, revision.id
