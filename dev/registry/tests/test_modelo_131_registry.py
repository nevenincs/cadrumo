"""Modelo 131 registry behaviour for objective-estimation instalment filings."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.core.text_fold import normalise_corpus_text
from cadrumo.domain.calculations.registry.ids import LegalRefId
from cadrumo.domain.calculations.registry.schema import ModeloDefinition
from cadrumo.domain.calculations.registry.schema_catalogues import RegistryCatalogues
from cadrumo.domain.calculations.registry.temporal import select_revision
from cadrumo.domain.calculations.registry.tests.authored_editions import revision_last_exercise
from cadrumo.domain.calculations.registry.tests.snapshot_support import build_snapshot
from dev.registry.compiler.authority import compiled_bundled_authority

from ..conformance.registry_schema_support import committed_modelo
from .authored_edition_support import authored_revisions, revision_covering, source_first_exercise, source_with_sha256
from .profile_schema_support import committed_registry_validator, committed_supported_filing_years

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("governed_fact_scope")]

_COMMON_SURFACES = {
    "approval",
    "calculation",
    "export",
    "extractor",
    "filing",
    "portal",
    "reconciliation",
    "review",
    "workflow",
}
_EXTRACTION_PROFILE_TARGET_LEGAL_REFS: frozenset[LegalRefId] = frozenset(
    [
        "rd-439-2007:art-110",
        "rd-439-2007:art-95",
    ]
)
_ORDEN_EHA_672_ART_1: LegalRefId = "orden-eha-672-2007:art-1"
_ORDEN_EHA_672_ART_3: LegalRefId = "orden-eha-672-2007:art-3"
# The three single-exercise editions that follow the 2019 base edition, oldest first, each
# approved by its own annual Orden; the late-quarters branch of the newest has no Orden of its own.
_M131_REVISIONS = authored_revisions("131")
_M131_ORDER_REFS: tuple[LegalRefId, ...] = (
    "orden-hfp-1359-2023:art-4",
    "orden-hac-1347-2024:art-4",
    "orden-hac-1425-2025:art-4",
)
_M131_SINGLE_EXERCISE_REVISIONS = _M131_REVISIONS[1 : 1 + len(_M131_ORDER_REFS)]
_M131_REVISION_ORDER_REFS: dict[str, LegalRefId] = {
    str(revision.id): order_ref
    for revision, order_ref in zip(_M131_SINGLE_EXERCISE_REVISIONS, _M131_ORDER_REFS, strict=True)
}
# The last exercise of the base edition, then each single-exercise edition's own.
_M131_SNAPSHOT_YEARS = (
    revision_last_exercise("131", str(_M131_REVISIONS[0].id)),
    *(revision.valid_from.year for revision in _M131_SINGLE_EXERCISE_REVISIONS),
)
_M100_NEWEST_REVISIONS = authored_revisions("100")[-2:]
_M131_LAYOUT_SOURCE = "boe-modelo-131-2007-form"
_M131_PROCEDURE_SOURCE = "aeat-modelo-131-procedure"
_M131_INSTRUCTIONS_SOURCE = "aeat-modelo-131-instructions"


def _collect_legal_refs(value: object) -> set[LegalRefId]:
    if isinstance(value, dict):
        collected = set()
        refs = value.get("legal_refs")
        if isinstance(refs, (list, tuple)):
            collected.update(ref for ref in refs if isinstance(ref, str))
        for child in value.values():
            collected.update(_collect_legal_refs(child))
        return collected
    if isinstance(value, (list, tuple)):
        collected = set()
        for child in value:
            collected.update(_collect_legal_refs(child))
        return collected
    return set()


def _source_window_covers(source: Any, revision: Any) -> bool:
    """Report whether ``source``'s applicability window overlaps ``revision``'s life."""
    if source.applies_to is not None and source.applies_to < revision.valid_from:
        return False
    return not (
        source.applies_from is not None and revision.valid_to is not None and source.applies_from > revision.valid_to
    )


def _refs_by_id(items: tuple[Any, ...]) -> dict[str, tuple[LegalRefId, ...]]:
    return {str(item.id): tuple(item.legal_refs) for item in items}


@pytest.fixture(scope="module")
def modelo_131_registry():
    return committed_modelo("131")


# The AEAT calendario del contribuyente that fixes the deadline days checked below,
# found by its pinned bytes; its applicability names the exercise. Its fourth
# quarter is filed under the following exercise's calendar.
_CALENDAR = source_with_sha256("8d84b3067cce798dd6bfb2c83de3cf68bcd6e199ad584802ab9ee09fb9e53a09")
_CALENDAR_EXERCISE = source_first_exercise(_CALENDAR)
_CALENDAR_REF = _CALENDAR.id
_NEXT_CALENDAR_REF = f"aeat-calendario-contribuyente-{_CALENDAR_EXERCISE + 1}"


def test_modelo_131_calendar_exercise_deadline_census_dates_sources_and_ownership(
    modelo_131_registry: tuple[ModeloDefinition, RegistryCatalogues],
) -> None:
    assert committed_supported_filing_years().clamp_coordinate(_CALENDAR_EXERCISE) == _CALENDAR_EXERCISE
    modelo, catalogues = modelo_131_registry
    revision = modelo.revisions[str(revision_covering("131", _CALENDAR_EXERCISE).id)]
    windows = {(window.filing_year, window.period.registry_token): window for window in revision.deadline_windows}
    year = _CALENDAR_EXERCISE
    expected = {
        "1T": (date(year, 4, 1), date(year, 4, 20), date(year, 4, 15), _CALENDAR_REF),
        "2T": (date(year, 7, 1), date(year, 7, 20), date(year, 7, 15), _CALENDAR_REF),
        "3T": (date(year, 10, 1), date(year, 10, 20), date(year, 10, 15), _CALENDAR_REF),
        "4T": (date(year + 1, 1, 1), date(year + 1, 1, 30), date(year + 1, 1, 25), _NEXT_CALENDAR_REF),
    }

    assert len(revision.deadline_windows) == len(windows) == 8
    assert set(revision.constructs[0].deadline_windows) == {window.id for window in revision.deadline_windows}
    assert {period for window_year, period in windows if window_year == year} == set(expected)
    committed_registry_validator(catalogues).validate_modelo(modelo)

    for source_ref in {_CALENDAR_REF, _NEXT_CALENDAR_REF}:
        source = catalogues.sources[source_ref]
        assert (source.authority, source.evidence_tier) == ("aeat", "official_source_guidance")
        assert source_ref in revision.source_refs
        assert source_ref in revision.constructs[0].source_refs
        assert (bundled_path() / source.corpus_path).is_file()

    projected = compiled_bundled_authority().deadline_windows(year, modelos=("131",))
    assert len(projected) == 4
    assert {window.period.registry_token for _, _, window in projected} == set(expected)

    for period, (opens_on, closes_on, payment_cutoff_on, calendar_ref) in expected.items():
        window = windows[(year, period)]
        assert select_revision(modelo, filing_year=year, period=period) is revision
        assert window.id == f"modelo-131-{year}-{period.lower()}"
        assert window.filing_year == window.period.filing_year == year
        assert (window.opens_on, window.closes_on, window.payment_cutoff_on) == (
            opens_on,
            closes_on,
            payment_cutoff_on,
        )
        assert set(window.source_refs) == {"aeat-modelo-131-instructions", calendar_ref}


def _assert_m131_source_roles(modelo, procedure, instructions, layout) -> None:
    assert _M131_PROCEDURE_SOURCE in modelo.source_refs
    assert _M131_INSTRUCTIONS_SOURCE in modelo.source_refs
    assert _M131_LAYOUT_SOURCE in modelo.source_refs
    assert procedure.evidence_tier == "official_source_guidance"
    assert procedure.authority == "aeat"
    assert procedure.kind == "instructions"
    assert (bundled_path() / procedure.corpus_path).is_file()
    assert instructions.evidence_tier == "official_source_guidance"
    assert instructions.authority == "aeat"
    assert instructions.kind == "instructions"
    assert (bundled_path() / instructions.corpus_path).is_file()
    assert layout.evidence_tier == "layout_authority"
    assert layout.authority == "boe"
    assert layout.kind == "form_spec"


def _assert_m131_revision_cites_only_the_sources_it_is_governed_by(
    revision, catalogues, procedure, instructions
) -> None:
    assert _M131_LAYOUT_SOURCE in revision.source_refs
    instruction_refs = {ref for ref in revision.source_refs if str(ref).startswith(_M131_INSTRUCTIONS_SOURCE)}
    if _source_window_covers(instructions, revision):
        assert instruction_refs
        assert all(catalogues.sources[ref].kind == "instructions" for ref in instruction_refs)
    else:
        assert _M131_INSTRUCTIONS_SOURCE not in revision.source_refs
    # The sede procedure ficha is required only of the revisions it actually
    # governs. The bundled page states "Ejercicio 2026" and nothing earlier,
    # so its applies_from is 2026-01-01, and a 2024 or 2025 revision citing
    # it would claim grounding from a page that documents a later campaign --
    # which `_check_revision_scoped_source_windows` refuses at snapshot build.
    # Requiring it unconditionally made this test demand the refusal.
    if _source_window_covers(procedure, revision):
        assert _M131_PROCEDURE_SOURCE in revision.source_refs
    else:
        assert _M131_PROCEDURE_SOURCE not in revision.source_refs


def _assert_m131_citations_are_guidance(revision, catalogues) -> None:
    for parameter in revision.parameters:
        for citation in parameter.source_citations:
            assert catalogues.sources[citation.source_ref].evidence_tier == "official_source_guidance"
    for formula in revision.formulas:
        for citation in formula.source_citations:
            assert catalogues.sources[citation.source_ref].evidence_tier == "official_source_guidance"
    for binding in revision.bindings:
        for citation in binding.source_citations:
            assert catalogues.sources[citation.source_ref].evidence_tier == "official_source_guidance"


def test_modelo_131_guidance_and_layout_sources_are_separated(
    modelo_131_registry: tuple[ModeloDefinition, RegistryCatalogues],
) -> None:
    modelo, catalogues = modelo_131_registry
    procedure = catalogues.sources[_M131_PROCEDURE_SOURCE]
    instructions = catalogues.sources[_M131_INSTRUCTIONS_SOURCE]
    layout = catalogues.sources[_M131_LAYOUT_SOURCE]

    _assert_m131_source_roles(modelo, procedure, instructions, layout)
    for revision in modelo.revisions.values():
        _assert_m131_revision_cites_only_the_sources_it_is_governed_by(revision, catalogues, procedure, instructions)
        _assert_m131_citations_are_guidance(revision, catalogues)


@pytest.mark.parametrize(
    ("filing_year", "required_surfaces"),
    [
        (year, _COMMON_SURFACES | ({"deadline"} if year == _M131_SNAPSHOT_YEARS[-1] else set()))
        for year in _M131_SNAPSHOT_YEARS
    ],
)
def test_modelo_131_validated_snapshot_owns_workflow_surfaces(
    modelo_131_registry: tuple[ModeloDefinition, RegistryCatalogues],
    filing_year: int,
    required_surfaces: set[str],
) -> None:
    modelo, catalogues = modelo_131_registry
    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=filing_year,
        period="1T",
    )

    construct = snapshot.revision.constructs[0]
    linked_by_surface = {
        link.surface: link for link in snapshot.revision.application_links if link.id in construct.application_links
    }
    assert set(linked_by_surface) >= required_surfaces
    assert all(link.requires_snapshot for link in linked_by_surface.values())


def test_modelo_131_extraction_profile_legal_refs_match_target_casillas(
    modelo_131_registry: tuple[ModeloDefinition, RegistryCatalogues],
) -> None:
    modelo, _ = modelo_131_registry
    for revision in modelo.revisions.values():
        casillas_by_id = {casilla.id: casilla for casilla in revision.casillas}
        assert revision.extraction_profiles, revision.id
        for profile in revision.extraction_profiles:
            target_refs = frozenset(
                legal_ref
                for target in profile.target_casillas
                for legal_ref in casillas_by_id[target.casilla_id].legal_refs
            )
            assert target_refs == _EXTRACTION_PROFILE_TARGET_LEGAL_REFS
            assert frozenset(profile.legal_refs) == _EXTRACTION_PROFILE_TARGET_LEGAL_REFS


def test_orden_eha_672_catalogue_splits_modelo_130_and_131_articles(
    modelo_131_registry: tuple[ModeloDefinition, RegistryCatalogues],
) -> None:
    _, catalogues = modelo_131_registry
    art_1 = catalogues.legal[_ORDEN_EHA_672_ART_1]
    art_3 = catalogues.legal[_ORDEN_EHA_672_ART_3]

    assert art_1.article == "1"
    assert art_1.corpus_ref.endswith("#a1")
    assert "Aprobación del modelo 130" in art_1.required_text
    assert "Actividades económicas en estimación directa" in art_1.required_text
    assert "código 130" in art_1.required_text
    assert "131" not in " ".join(art_1.required_text)

    assert art_3.article == "3"
    assert art_3.corpus_ref.endswith("#a3")
    assert "Aprobación del modelo 131" in art_3.required_text
    assert "Actividades económicas en estimación objetiva" in art_3.required_text
    assert "código 131" in art_3.required_text

    for reference in (art_1, art_3):
        corpus_path = bundled_path() / reference.corpus_ref.split("#", 1)[0]
        corpus_text = normalise_corpus_text(corpus_path.read_text(encoding="utf-8"))
        for required_text in reference.required_text:
            assert normalise_corpus_text(required_text) in corpus_text


def test_modelo_131_registry_uses_approval_article_3_not_modelo_130_article_1(
    modelo_131_registry: tuple[ModeloDefinition, RegistryCatalogues],
) -> None:
    modelo, _ = modelo_131_registry
    legal_refs = _collect_legal_refs(modelo.model_dump())

    assert _ORDEN_EHA_672_ART_3 in legal_refs
    assert _ORDEN_EHA_672_ART_1 not in legal_refs


def test_modelo_131_current_workbook_parity_refs_carry_revision_order(
    modelo_131_registry: tuple[ModeloDefinition, RegistryCatalogues],
) -> None:
    modelo, _ = modelo_131_registry

    for revision_id, order_ref in _M131_REVISION_ORDER_REFS.items():
        revision = modelo.revisions[revision_id]
        assert revision.workbook_parity_refs, revision_id
        for parity_ref in revision.workbook_parity_refs:
            assert order_ref in parity_ref.legal_refs, (
                f"{parity_ref.id} must cite {order_ref} so DR parity is grounded "
                f"in the Modelo 131 order for revision {revision_id}"
            )


def test_modelo_100_cross_modelo_131_refs_use_approval_article_3() -> None:
    modelo_100, _ = committed_modelo("100")

    previous_metadata, newest_metadata = _M100_NEWEST_REVISIONS
    previous_revision = modelo_100.revisions[str(previous_metadata.id)]
    binding_refs_previous = _refs_by_id(previous_revision.bindings)
    dependency_refs_previous = _refs_by_id(previous_revision.dependency_classifications)
    formula_refs_previous = _refs_by_id(previous_revision.formulas)
    construct_refs_previous = _refs_by_id(previous_revision.constructs)

    for refs in (
        binding_refs_previous["renta-modelo-131-pagos-fraccionados"],
        dependency_refs_previous["renta-dep-131"],
    ):
        assert _ORDEN_EHA_672_ART_3 in refs
        assert _ORDEN_EHA_672_ART_1 not in refs
    assert {_ORDEN_EHA_672_ART_1, _ORDEN_EHA_672_ART_3}.issubset(
        formula_refs_previous["renta-pagos-fraccionados-ingresados"]
    )
    assert {_ORDEN_EHA_672_ART_1, _ORDEN_EHA_672_ART_3}.issubset(construct_refs_previous["renta-dependent-modelos"])

    newest_revision = modelo_100.revisions[str(newest_metadata.id)]
    binding_refs_newest = _refs_by_id(newest_revision.bindings)
    dependency_refs_newest = _refs_by_id(newest_revision.dependency_classifications)
    construct_refs_newest = _refs_by_id(newest_revision.constructs)

    for refs in (
        binding_refs_newest["renta-modelo-131-pagos-fraccionados"],
        dependency_refs_newest["renta-dep-131"],
    ):
        assert _ORDEN_EHA_672_ART_3 in refs
        assert _ORDEN_EHA_672_ART_1 not in refs
    for construct_id in (
        "renta-dependent-modelos",
        "renta-payments-retentions",
        "renta-economic-activities",
    ):
        assert {_ORDEN_EHA_672_ART_1, _ORDEN_EHA_672_ART_3}.issubset(construct_refs_newest[construct_id])
