"""Tests for committed Modelo 840 registry foundation."""

from __future__ import annotations

import pytest

from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.domain.calculations.registry.schema_input_kind import InputKind
from cadrumo.domain.calculations.registry.schema_references import TemporalProjectionDirection
from cadrumo.domain.calculations.registry.temporal import revision_temporal_resolution, select_revision
from cadrumo.domain.calculations.registry.tests.authored_editions import open_ended_revision
from cadrumo.domain.calculations.registry.tests.snapshot_support import build_snapshot

from ..conformance.registry_schema_support import committed_modelo
from .modelo_registry_surface_support import (
    FORBIDDEN_REMOTE_ACTIONS,
    assert_authenticated_read_surface_is_read_only,
    assert_declaration_pdf_profile_legal_refs,
)
from .profile_schema_support import committed_registry_validator

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("governed_fact_scope")]


def _load_modelo_840():
    return committed_modelo("840")


_REVISION_ID = str(open_ended_revision("840").id)

_DECLARATION_PROFILE_TARGET_LEGAL_REFS = frozenset(
    [
        "orden-hac-2572-2003:apartado-1",
        "orden-hac-2572-2003:apartado-6",
    ]
)


def test_committed_modelo_840_validates_against_catalogues() -> None:
    modelo, catalogues = _load_modelo_840()
    committed_registry_validator(catalogues).validate_modelo(modelo)
    assert set(modelo.revisions) == {_REVISION_ID}


def test_committed_modelo_840_resolves_revision_by_filing_year() -> None:
    modelo, catalogues = _load_modelo_840()
    # The one open-ended edition serves every year the registry supports, and a
    # year below the registry-wide floor as a backward projection.
    support = catalogues.require_supported_filing_years()
    below = support.floor - 1
    selected = select_revision(modelo, filing_year=below, period="0A", support=support)
    assert selected.id == _REVISION_ID
    resolution = revision_temporal_resolution(selected, filing_year=below, period="0A", support=support)
    assert resolution.projection_direction is TemporalProjectionDirection.BACKWARD
    for filing_year in catalogues.supported_filing_years.years:
        # Modelo 840 is the IAE censal declaration: informative, filed on AEAT's
        # own surface, declaring no export layout, and graded `applicability`
        # accordingly. Building at the FILING default refuses on the missing
        # layout before this test's subject -- which revision a filing year
        # resolves to -- is ever reached. Ask for the rung the law-selected
        # revision declares, so a later promotion of 840 carries without an edit.
        revision = select_revision(modelo, filing_year=filing_year, period="0A")
        snapshot = build_snapshot(
            modelo,
            catalogues,
            source_root=bundled_path(),
            filing_year=filing_year,
            period="0A",
            grade=revision.effective_authority_grade,
        )
        assert snapshot.revision.id == _REVISION_ID, filing_year
        assert snapshot.revision.orden_aplicabilidad == ("orden-hac-2572-2003:apartado-1",)


def test_committed_modelo_840_is_informative_only() -> None:
    modelo, _ = _load_modelo_840()
    assert modelo.calculation_class == "informative", (
        "Modelo 840 must be declared calculation_class='informative' in its manifest"
    )
    for revision in modelo.revisions.values():
        assert revision.formulas == (), revision.id
        assert not any(binding.source.value == "relation_prefill" for binding in revision.bindings), revision.id
        for casilla in revision.casillas:
            assert casilla.input_kind in {InputKind.INFORMATIONAL, InputKind.MANUAL}, casilla.id


def test_committed_modelo_840_workbook_parity_resolves_to_corpus_artefact() -> None:
    modelo, catalogues = _load_modelo_840()
    for revision in modelo.revisions.values():
        ref = next(
            (r for r in revision.workbook_parity_refs if r.workbook_source == "aeat-dr-840"),
            None,
        )
        assert ref is not None, revision.id
        assert ref.formula_coverage == "record_design_layout"
        assert ref.runner_required is False
        source = catalogues.sources["aeat-dr-840"]
        assert source.evidence_tier == "layout_authority"
        artefact_path = bundled_path() / source.corpus_path
        assert artefact_path.is_file(), artefact_path


def test_committed_modelo_840_guidance_and_layout_sources_are_separated() -> None:
    modelo, catalogues = _load_modelo_840()

    assert "aeat-modelo-840-procedure" in modelo.source_refs
    procedure = catalogues.sources["aeat-modelo-840-procedure"]
    assert procedure.evidence_tier == "official_source_guidance"
    assert (bundled_path() / procedure.corpus_path).is_file()
    assert catalogues.sources["boe-modelo-840-2003-form"].evidence_tier == "layout_authority"


def test_committed_modelo_840_static_cross_reference_forbids_remote_writes() -> None:
    modelo, _ = _load_modelo_840()
    for revision in modelo.revisions.values():
        decision = next(ref for ref in revision.live_cross_references if ref.surface == "static_official_documentation")
        assert decision.requires_authentication is False
        assert decision.synthetic_data_allowed is False
        assert FORBIDDEN_REMOTE_ACTIONS.issubset(decision.forbidden_actions), revision.id


def test_committed_modelo_840_authenticated_read_surface_is_read_only_and_guarded() -> None:
    modelo, _ = _load_modelo_840()
    assert_authenticated_read_surface_is_read_only(modelo)


def test_committed_modelo_840_filing_schedule_is_event_triggered() -> None:
    modelo, _ = _load_modelo_840()
    assert modelo.cadence == "event"
    for revision in modelo.revisions.values():
        assert revision.filing_schedules, revision.id
        for schedule in revision.filing_schedules:
            # IAE is event-driven (alta/variación/baja within 1 month per RD 243/1995)
            # rather than a fixed annual plazo; the declaration names its 0A ejercicio.
            assert schedule.period_kind == "event"
            assert schedule.periods == ("0A",)


def test_committed_modelo_840_construct_includes_revision_members() -> None:
    modelo, _ = _load_modelo_840()
    for revision in modelo.revisions.values():
        assert len(revision.constructs) == 1, revision.id
        construct = revision.constructs[0]
        # Membership, not sequence. The construct must carry every casilla the
        # revision declares and no other, with no duplicates; the ORDER it
        # lists them in is incidental and broke this assertion the moment the
        # sujeto set was authored, without any member being lost.
        revision_casilla_ids = tuple(c.id for c in revision.casillas)
        assert set(construct.casilla_ids) == set(revision_casilla_ids), revision.id
        assert len(construct.casilla_ids) == len(revision_casilla_ids), revision.id
        assert construct.extraction_profiles == tuple(p.id for p in revision.extraction_profiles)
        assert construct.verification_expectations == tuple(e.id for e in revision.verification_expectations)
        assert construct.workbook_parity_refs == tuple(w.id for w in revision.workbook_parity_refs)
        assert construct.filing_schedules == tuple(s.id for s in revision.filing_schedules)
        link_surfaces = {link.surface for link in revision.application_links}
        assert {"portal", "filing", "extractor"} <= link_surfaces, revision.id


def test_committed_modelo_840_declaration_pdf_profile_legal_refs_match_target_casillas() -> None:
    modelo, _ = _load_modelo_840()
    assert_declaration_pdf_profile_legal_refs(modelo, _DECLARATION_PROFILE_TARGET_LEGAL_REFS)
