"""Registry coverage and period-matrix verification tests."""

from __future__ import annotations

import hashlib
import inspect
import json
import shutil
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.domain.calculations.registry.authority import ValidatedRegistryAuthority
from cadrumo.domain.calculations.registry.errors import (
    NoRevisionForPeriodError,
    RegistryValidationError,
)
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo.domain.calculations.registry.schema import ModeloRevision
from cadrumo.domain.calculations.registry.schema_base import EvidenceTier, filing_period_from_scope
from cadrumo.domain.calculations.registry.schema_references import (
    SourceReference,
    TemporalProjectionDirection,
    reachable_authority_grade,
)
from cadrumo.domain.calculations.registry.snapshot import check_snapshot_filing_review_tier
from cadrumo.domain.calculations.registry.temporal import revision_temporal_resolution, select_revision
from cadrumo.domain.calculations.registry.tests.authored_editions import (
    authored_revisions,
    filing_year_envelope,
    open_ended_revision,
)
from cadrumo.domain.calculations.registry.tests.snapshot_support import build_snapshot
from cadrumo.tests.aeat_literal_fixtures import RECORD_DESIGN_ROUTE_BASE_FIXTURE
from cadrumo.tests.inventory import REPO_ROOT

from ...compiler.authority import compile_validated_authority, compiled_bundled_authority
from ...compiler.corpus_catalogue import verify_source_file
from ...compiler.legal_grounding import verify_legal_catalogue_grounding
from ...compiler.loader_fingerprints import clear_fingerprint_cache
from ...maintenance_support import (
    coverage_assessment_floor,
    coverage_assessment_horizon,
    declared_revision_selection_date,
    resolve_record_design_binary,
    revision_selection_coordinates,
)
from ...tests.authored_edition_support import newest_authored_edition
from ...tests.catalogue_verification_support import registry_tree
from ..coverage import (
    EvidenceTierCoverageGate,
    audit_registry_model_law_coverage,
    build_model_law_coverage_ledger,
    snapshot_filing_review_proof,
)
from ..loader_directory_mode_support import (
    write_extracted_corpus_sidecar,
    write_fragmented_revision,
)
from ..registry_schema_support import committed_registry_tree

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_LAST_YEAR = filing_year_envelope().horizon
_FIRST_YEAR = _LAST_YEAR - 1
_SYNTHETIC_REVISION = f"{_FIRST_YEAR}-{_LAST_YEAR}"
_SYNTHETIC_REVIEWED_AT = date(_LAST_YEAR, 8, 25).isoformat()
_SYNTHETIC_OBSERVED_AT = date(_LAST_YEAR, 9, 10).isoformat()
_PUBLICATION_BOUND_RECORD_DESIGN_EXCEPTIONS = {
    ("184", str(open_ended_revision("184").id), _LAST_YEAR): f"aeat-dr-184-{newest_authored_edition('184')}",
}
_M038_SOURCE_ERA_LEGAL_REFS = {
    "orden-hac-646-2024:art-1",
    "orden-hac-646-2024:df-unica",
}


def test_supported_period_matrix_has_applicable_record_design_sources() -> None:
    """Every selected period carries an official layout applicable at its end.

    Record-design applicability is evidence for a filing period, not a second
    revision selector.  In particular, Modelo 303's 2024 late design applies
    to 3T/09 onward while its revision intentionally shares the filing year
    with the early design.  The production selector must therefore resolve by
    period token alone; the canonical period end only verifies the selected
    design source, never chooses the revision.

    An edition that makes no layout claim (:func:`_makes_no_layout_claim`) is
    not required to cite a design, such as a year whose form is approved in
    BOE while AEAT's record design is still unpublished.
    """
    modelos, catalogues = registry_tree()
    supported_filing_years = catalogues.supported_filing_years
    assert supported_filing_years is not None, "the bundled registry must declare supported filing years"
    assert supported_filing_years.years, "the supported filing-year denominator must not be empty"
    missing: list[str] = []
    checked: set[tuple[str, str, int]] = set()
    required_modelos: set[str] = set()
    resolved_exceptions: set[tuple[str, str, int]] = set()

    for modelo in modelos:
        modelo_id = str(modelo.id)
        modelo_sources = [
            catalogues.sources[source_ref]
            for source_ref in modelo.source_refs
            if catalogues.sources[source_ref].kind == "record_design"
        ]
        if not modelo_sources:
            continue
        required_modelos.add(modelo_id)
        for revision in modelo.revisions.values():
            sources = [
                catalogues.sources[source_ref]
                for source_ref in revision.source_refs
                if catalogues.sources[source_ref].kind == "record_design"
            ]
            for year in supported_filing_years.years:
                if not revision.period_selector.includes_year(year):
                    continue
                revision_id = str(revision.id)
                exception_key = (modelo_id, revision_id, year)
                period_start = max(date(year, 1, 1), revision.valid_from)
                period_end = min(date(year, 12, 31), revision.valid_to or date.max)
                if period_start > period_end:
                    continue

                checked.add(exception_key)
                for period in revision.period_selector.periods_for_year(year):
                    selected = select_revision(
                        modelo,
                        filing_year=year,
                        period=period,
                        on=declared_revision_selection_date(revision, year),
                    )
                    assert selected.id == revision.id

                pending_source_ref = _PUBLICATION_BOUND_RECORD_DESIGN_EXCEPTIONS.get(exception_key)
                if pending_source_ref is not None:
                    assert modelo.cadence == "annual"
                    assert pending_source_ref in revision.source_refs
                    assert not any(
                        source.applies_from is not None and source.applies_from.year >= year for source in sources
                    ), f"remove stale record-design publication exception {exception_key}"
                    resolved_exceptions.add(exception_key)
                    continue

                missing.extend(_record_design_gaps(modelo_id, revision, sources, year))

    assert required_modelos == {modelo_id for modelo_id, _, _ in checked}
    assert resolved_exceptions == set(_PUBLICATION_BOUND_RECORD_DESIGN_EXCEPTIONS)
    assert not missing, "supported record-design matrix gaps:\n" + "\n".join(missing)


def _makes_no_layout_claim(revision: ModeloRevision) -> bool:
    """Return whether an edition claims no export layout, read off its own typed fields.

    An edition whose declared grade keeps it off the filing path and whose
    hydrated edition carries no export layout (cleared or never stated) cannot
    back a filing export, so it asserts nothing an official record design would
    have to govern. Either fact alone is not enough: a stated layout needs its
    design whatever the grade, and a filing-grade edition needs one whether or
    not its layout has been authored yet.
    """
    return revision.effective_authority_grade is not RegistryAuthorityGrade.FILING and not revision.export_layouts


def _record_design_gaps(
    modelo_id: str,
    revision: ModeloRevision,
    sources: Sequence[SourceReference],
    year: int,
) -> list[str]:
    """Return the record-design gaps of one revision in one selected filing year.

    Only the demand for a design is lifted from an edition that makes no layout
    claim. A design such an edition does cite is still evidence it asserts, so
    it must still apply to every period the edition selects.
    """
    if not sources:
        if _makes_no_layout_claim(revision):
            return []
        return [f"modelo {modelo_id}, revision {revision.id}, no record-design source"]

    period_end = min(date(year, 12, 31), revision.valid_to or date.max)
    gaps: list[str] = []
    for period in revision.period_selector.periods_for_year(year):
        filing_period = filing_period_from_scope(year, period)
        evidence_date = (
            filing_period.end_date if filing_period is not None and filing_period.has_date_span() else period_end
        )
        if not _record_design_sources_cover(sources, evidence_date):
            gaps.append(
                f"modelo {modelo_id}, revision {revision.id}, period {period}, uncovered {evidence_date.isoformat()}",
            )
    return gaps


def test_record_design_demand_is_lifted_only_from_an_edition_that_makes_no_layout_claim() -> None:
    """The exemption follows the edition's grade and layout, and bites again once either changes.

    The subject is a real filing-grade edition whose cited design covers a
    supported year, re-graded and stripped as explicit inputs, so the proof does
    not depend on which editions currently lack a published design.
    """
    modelos, catalogues = registry_tree()
    supported_years = catalogues.supported_filing_years
    assert supported_years is not None
    subjects = [
        (str(modelo.id), revision, sources, year)
        for modelo in sorted(modelos, key=lambda candidate: str(candidate.id))
        for _revision_id, revision in sorted(modelo.revisions.items())
        if revision.effective_authority_grade is RegistryAuthorityGrade.FILING and revision.export_layouts
        for sources in [
            [
                catalogues.sources[source_ref]
                for source_ref in revision.source_refs
                if catalogues.sources[source_ref].kind == "record_design"
            ],
        ]
        if sources
        for year in supported_years.years
        if revision.period_selector.includes_year(year) and revision.period_selector.periods_for_year(year)
    ]
    assert subjects, "no filing-grade edition with a layout and a cited design selects a supported year"
    modelo_id, revision, sources, year = next(
        subject for subject in subjects if not _record_design_gaps(subject[0], subject[1], subject[2], subject[3])
    )
    no_source = f"modelo {modelo_id}, revision {revision.id}, no record-design source"

    off_filing_without_layout = revision.model_copy(
        update={"authority_grade": RegistryAuthorityGrade.APPLICABILITY, "export_layouts": ()},
    )
    off_filing_with_layout = revision.model_copy(update={"authority_grade": RegistryAuthorityGrade.APPLICABILITY})
    filing_without_layout = revision.model_copy(update={"export_layouts": ()})

    assert _makes_no_layout_claim(off_filing_without_layout)
    assert _record_design_gaps(modelo_id, off_filing_without_layout, (), year) == []
    assert not _makes_no_layout_claim(off_filing_with_layout)
    assert _record_design_gaps(modelo_id, off_filing_with_layout, (), year) == [no_source]
    assert not _makes_no_layout_claim(filing_without_layout)
    assert _record_design_gaps(modelo_id, filing_without_layout, (), year) == [no_source]

    lapsed = [
        source.model_copy(update={"applies_from": None, "applies_to": date(year - 1, 12, 31)}) for source in sources
    ]
    assert _record_design_gaps(modelo_id, off_filing_without_layout, lapsed, year), (
        "an edition exempt from citing a design must still cite one that applies"
    )


def _record_design_sources_cover(sources: Sequence[SourceReference], evidence_date: date) -> bool:
    """Return whether a cited record-design source covers one period endpoint."""
    return any(
        (source.applies_from is None or source.applies_from <= evidence_date)
        and (source.applies_to is None or source.applies_to >= evidence_date)
        for source in sources
    )


# The newest Modelo 220 revision the registry authors, whose record design
# (``aeat-dr-220-<exercise>``) is the last one catalogued; the successor is the
# exercise no design evidences.
_M220_EVIDENCED_EXERCISE = newest_authored_edition("220")
_M220_UNEVIDENCED_SUCCESSOR = _M220_EVIDENCED_EXERCISE + 1


def test_modelo_220_scope_refuses_an_unevidenced_successor_exercise() -> None:
    """The shared source-matrix predicate must bite if M220 is widened again."""
    modelos, catalogues = registry_tree()
    modelo = next(candidate for candidate in modelos if candidate.id == "220")
    revision_id = str(_M220_EVIDENCED_EXERCISE)
    revision = modelo.revisions[revision_id]

    assert (revision.valid_from, revision.valid_to) == (
        date(_M220_EVIDENCED_EXERCISE, 1, 1),
        date(_M220_EVIDENCED_EXERCISE, 12, 31),
    )
    assert (revision.period_selector.year_from, revision.period_selector.year_to) == (
        _M220_EVIDENCED_EXERCISE,
        _M220_EVIDENCED_EXERCISE,
    )
    assert select_revision(modelo, filing_year=_M220_EVIDENCED_EXERCISE, period="0A").id == revision_id
    with pytest.raises(NoRevisionForPeriodError):
        select_revision(modelo, filing_year=_M220_UNEVIDENCED_SUCCESSOR, period="0A")

    widened_revision = revision.model_copy(
        update={
            "period_selector": revision.period_selector.model_copy(update={"year_to": _M220_UNEVIDENCED_SUCCESSOR})
        },
    )
    widened_modelo = modelo.model_copy(update={"revisions": {**modelo.revisions, revision_id: widened_revision}})
    sources = [
        catalogues.sources[source_ref]
        for source_ref in widened_revision.source_refs
        if catalogues.sources[source_ref].kind == "record_design"
    ]

    assert tuple(source.id for source in sources) == (f"aeat-dr-220-{_M220_EVIDENCED_EXERCISE}",)
    assert sources[0].applies_to == date(_M220_EVIDENCED_EXERCISE, 12, 31)
    assert select_revision(widened_modelo, filing_year=_M220_UNEVIDENCED_SUCCESSOR, period="0A").id == revision_id
    assert not _record_design_sources_cover(sources, date(_M220_UNEVIDENCED_SUCCESSOR, 12, 31))


def _assert_m038_historical_design_manifest_entry(historical_source) -> None:
    manifest_path = bundled_path("corpus", "aeat_official", "disenos_registro", "modelo_038", "manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    (historical_artefact,) = [
        artefact for artefact in manifest["artefacts"] if artefact["sha256"] == historical_source.sha256
    ]
    assert {
        key: historical_artefact[key] for key in ("modelo", "title", "original_filename", "sha256", "bytes", "url")
    } == {
        "bytes": 79486,
        "modelo": "038",
        "original_filename": "dr038_2005.pdf",
        "sha256": "e9008d9c0c407c76143d6997f3a5fb52a2a482c40571f395da7dcf8a8fee3d9d",
        "title": "038 - Orden HAC/66/2002, de 15 de enero (actualizado a 18/01/2012)",
        "url": f"{RECORD_DESIGN_ROUTE_BASE_FIXTURE}/DR_01_99/archivos/dr038_2005.pdf",
    }


def _assert_m038_amendment_grounding(modelo, catalogues) -> None:
    amendment_refs = {ref_id: catalogues.legal[ref_id] for ref_id in _M038_SOURCE_ERA_LEGAL_REFS}
    verify_legal_catalogue_grounding(amendment_refs, source_root=bundled_path())
    assert amendment_refs["orden-hac-646-2024:art-1"].required_text == (
        "Se introduce un nuevo campo, «Identificador registral único de la sociedad (IRUS)»",
        "ocupará las posiciones 153-165 del registro de tipo 2",
        "166-250",
    )
    assert amendment_refs["orden-hac-646-2024:df-unica"].required_text == (
        "será aplicable, por primera vez, a la declaración informativa correspondiente al mes de junio de 2024",
        "se presentará durante el mes de julio de 2024",
    )
    for revision in modelo.revisions.values():
        assert set(revision.legal_refs) >= _M038_SOURCE_ERA_LEGAL_REFS
        assert len(revision.constructs) == 1
        assert set(revision.constructs[0].legal_refs) >= _M038_SOURCE_ERA_LEGAL_REFS


def _assert_m038_design_eras_split_at_the_amendment(
    modelo, pre_june, june_2024, current_source, historical_source
) -> None:
    # The 2012 design closes the day before the amendment's first declaration,
    # and only the edition it governs cites it.
    assert historical_source.record_design_epoch == historical_source.id.rsplit("-", 1)[-1]
    assert historical_source.applies_to == pre_june.valid_to
    assert current_source.applies_from == june_2024.valid_from
    assert current_source.applies_to is None
    verify_source_file(REPO_ROOT, historical_source)
    assert {revision.id for revision in modelo.revisions.values() if historical_source.id in revision.source_refs} == {
        pre_june.id
    }
    assert pre_june.valid_to is not None
    assert _record_design_sources_cover([historical_source], pre_june.valid_to)
    assert not _record_design_sources_cover([historical_source], june_2024.valid_from)
    assert not _record_design_sources_cover([current_source], pre_june.valid_to)


def _assert_m038_historical_design_resolves_only_its_years(catalogues, historical_source, june_2024) -> None:
    support = catalogues.supported_filing_years
    assert support is not None
    assert historical_source.applies_to is not None
    historical_years = tuple(year for year in support.years if date(year, 12, 31) <= historical_source.applies_to)
    assert historical_years, "the historical design must govern supported full filing years"
    for filing_year in historical_years:
        resolved = resolve_record_design_binary(
            bundled_path(),
            catalogues.sources,
            source_ref=historical_source.id,
            filing_year=filing_year,
            design_epoch=historical_source.record_design_epoch,
        )
        assert resolved.source.id == historical_source.id
    first_year_after = june_2024.valid_from.year + 1
    with pytest.raises(RegistryValidationError, match=f"does not apply to filing year {first_year_after}"):
        resolve_record_design_binary(
            bundled_path(),
            catalogues.sources,
            source_ref=historical_source.id,
            filing_year=first_year_after,
            design_epoch=historical_source.record_design_epoch,
        )


def _assert_m038_every_revision_selects_itself(modelo, catalogues) -> None:
    support = catalogues.supported_filing_years
    assert support is not None
    for revision in modelo.revisions.values():
        coordinates = revision_selection_coordinates(
            revision,
            assessment_floor=coverage_assessment_floor(catalogues),
            assessment_horizon=coverage_assessment_horizon(catalogues),
        )
        assert coordinates, revision.id
        for filing_year, period in coordinates:
            assert select_revision(modelo, filing_year=filing_year, period=period, support=support).id == revision.id
    below = support.floor - 1
    selected = select_revision(modelo, filing_year=below, period="12", support=support)
    resolution = revision_temporal_resolution(selected, filing_year=below, period="12", support=support)
    assert resolution.projection_direction is TemporalProjectionDirection.BACKWARD
    assert (
        reachable_authority_grade(RegistryAuthorityGrade.FILING, resolution.projection_direction)
        is RegistryAuthorityGrade.CALCULATION
    )


def test_modelo_038_selects_the_2012_design_until_the_irus_amendment() -> None:
    """M038 is filed on AEAT's 2012 design until Orden HAC/646/2024 adds IRUS in June 2024."""
    # The authored catalogue, because a published generation's closure carries
    # only the sources its revisions cite.
    modelos, catalogues = committed_registry_tree()
    modelo = next(candidate for candidate in modelos if candidate.id == "038")
    pre_june_id, june_2024_id, *_ = (str(revision.id) for revision in authored_revisions("038"))
    pre_june = modelo.revisions[pre_june_id]
    june_2024 = modelo.revisions[june_2024_id]
    current_source = catalogues.sources["aeat-dr-038-2024"]
    historical_source = catalogues.sources["aeat-dr-038-2012"]

    _assert_m038_historical_design_manifest_entry(historical_source)
    _assert_m038_amendment_grounding(modelo, catalogues)
    _assert_m038_design_eras_split_at_the_amendment(modelo, pre_june, june_2024, current_source, historical_source)
    _assert_m038_historical_design_resolves_only_its_years(catalogues, historical_source, june_2024)
    _assert_m038_every_revision_selects_itself(modelo, catalogues)


def test_committed_registry_tree_has_required_model_law_coverage() -> None:
    authority = compiled_bundled_authority()
    audit = audit_registry_model_law_coverage(authority)

    june_2024 = authored_revisions("038")[1]
    june_2024_period = f"{june_2024.valid_from.month:02d}"
    modelo_038 = next(
        ledger
        for ledger in audit.ledgers
        if (ledger.modelo, ledger.revision, ledger.filing_year, ledger.period)
        == ("038", str(june_2024.id), june_2024.valid_from.year, june_2024_period)
    )
    assert modelo_038.revision == str(june_2024.id)
    assert modelo_038.authority_scope == "inspection_only"
    assert not modelo_038.filing_eligible
    gates = {gate.tier: gate for gate in modelo_038.gates}
    assert gates[EvidenceTier.LEGAL_AUTHORITY].legal_refs == (
        "ley-58-2003:art-93",
        "orden-hac-646-2024:art-1",
        "orden-hac-646-2024:df-unica",
        "orden-hac-66-2002:art-1",
        "orden-hac-66-2002:art-6",
    )
    assert gates[EvidenceTier.OFFICIAL_SOURCE_GUIDANCE].source_refs == ("enrolled-modelo-038-procedure",)
    assert gates[EvidenceTier.LAYOUT_AUTHORITY].source_refs == ("aeat-dr-038-2024",)
    assert gates[EvidenceTier.LAYOUT_AUTHORITY].workbook_refs == ("modelo-038-static-layout",)

    # Keep the full selector-derived denominator and every mandatory tier
    # visible. M038's inspection projection is deliberately non-filing, but
    # its evidence still belongs in every claimed month through the current
    # registered horizon.
    assert audit.ok
    assert audit.required_gate_failures == ()
    assessment_horizon = coverage_assessment_horizon(authority.catalogues)
    assessment_floor = coverage_assessment_floor(authority.catalogues)
    expected_coordinates = {
        (modelo.id, revision.id, filing_year, period)
        for modelo in authority.modelos
        for revision in modelo.revisions.values()
        for filing_year, period in revision_selection_coordinates(
            revision,
            assessment_horizon=assessment_horizon,
            assessment_floor=assessment_floor,
        )
    }
    actual_coordinates = {
        (ledger.modelo, ledger.revision, ledger.filing_year, ledger.period) for ledger in audit.ledgers
    }
    assert actual_coordinates == expected_coordinates
    for ledger in audit.ledgers:
        gates = {gate.tier: gate for gate in ledger.gates}
        assert gates[EvidenceTier.LEGAL_AUTHORITY].status == "satisfied", ledger
        assert gates[EvidenceTier.OFFICIAL_SOURCE_GUIDANCE].status == "satisfied", ledger
        assert gates[EvidenceTier.LAYOUT_AUTHORITY].status == "satisfied", ledger


def _synthetic_reviewed_coverage_authority(tmp_path: Path) -> ValidatedRegistryAuthority:
    """Build the smallest validator-backed reviewed corpus with no layout evidence."""
    registry_root = tmp_path / "registry" / "aeat"
    bundled_registry_root = bundled_path("registry", "aeat")
    shutil.copytree(bundled_registry_root.parents[1] / "corpus", tmp_path / "corpus")
    profile_schema = tmp_path / "registry" / "cadrumo" / "user_profile" / "schema.toml"
    profile_schema.parent.mkdir(parents=True)
    shutil.copy2(
        bundled_path("registry", "cadrumo", "user_profile", "schema.toml"),
        profile_schema,
    )
    legal_dir = registry_root / "legal"
    shutil.copytree(bundled_registry_root / "legal", legal_dir)
    revision_dir = registry_root / "modelos" / "999" / "revisions" / _SYNTHETIC_REVISION
    legal_dir.joinpath("supported-filing-years.toml").unlink()
    legal_dir.joinpath("sociedades-annual-manual-coverage.toml").unlink()
    revision_dir.mkdir(parents=True)
    for directory in ("apoderamientos", "facts", "categories", "iva", "holidays"):
        source_directory = bundled_registry_root / directory
        if source_directory.exists():
            shutil.copytree(source_directory, registry_root / directory)

    corpus_dir = tmp_path / "corpus" / "test"
    corpus_dir.mkdir(parents=True)
    legal_corpus = corpus_dir / "synthetic-orden.html"
    legal_corpus.write_text("<html>synthetic provision text</html>", encoding="utf-8")
    write_extracted_corpus_sidecar(legal_corpus, anchor="a1", text="synthetic provision text")
    guidance_bytes = b"synthetic official guidance"
    parity_bytes = b"synthetic executable parity"
    (corpus_dir / "synthetic-guidance.pdf").write_bytes(guidance_bytes)
    (corpus_dir / "synthetic-parity.pdf").write_bytes(parity_bytes)

    legal_dir.joinpath("catalogue.toml").write_text(
        "\n".join(
            (
                "[supported_filing_years]",
                f"floor = {_FIRST_YEAR}",
                f"horizon = {_LAST_YEAR}",
                "",
                "[sociedades_annual_manual_coverage]",
                f'dispositions = [{{ year = {_FIRST_YEAR}, status = "unpublished", '
                f'official_locator = "https://example.com/manuals", observed_at = {_SYNTHETIC_OBSERVED_AT}, '
                'acquisition_condition_key = "application.registry.manuals.coverage.recheck_aeat_publication" }, '
                f'{{ year = {_LAST_YEAR}, status = "unpublished", official_locator = "https://example.com/manuals", '
                f"observed_at = {_SYNTHETIC_OBSERVED_AT}, "
                'acquisition_condition_key = "application.registry.manuals.coverage.recheck_aeat_publication" }]',
                "",
                '[legal."orden-test-0001:art-1"]',
                'evidence_tier = "legal_authority"',
                'authority = "boe"',
                'kind = "orden"',
                'corpus_ref = "corpus/test/synthetic-orden.html#a1"',
                'document_id = "BOE-A-2025-00001"',
                'article = "1"',
                'permalink = "https://example.com/synthetic-orden"',
                f"effective_from = {date(_FIRST_YEAR, 1, 1).isoformat()}",
                'review_status = "operator_reviewed"',
                f"reviewed_at = {_SYNTHETIC_REVIEWED_AT}",
                'reviewed_by = "synthetic corpus reviewer"',
                'required_text = ["synthetic provision text"]',
                "",
                '[sources."test-source-guidance"]',
                'evidence_tier = "official_source_guidance"',
                'authority = "aeat"',
                'kind = "instructions"',
                'corpus_path = "corpus/test/synthetic-guidance.pdf"',
                f'sha256 = "{hashlib.sha256(guidance_bytes).hexdigest()}"',
                f"bytes = {len(guidance_bytes)}",
                f"retrieved_at = {_SYNTHETIC_REVIEWED_AT}",
                'source_url = "https://example.com/synthetic-guidance"',
                'review_status = "pending_review"',
                "",
                '[sources."test-source-parity"]',
                'evidence_tier = "executable_parity_evidence"',
                'authority = "aeat"',
                'kind = "instructions"',
                'corpus_path = "corpus/test/synthetic-parity.pdf"',
                f'sha256 = "{hashlib.sha256(parity_bytes).hexdigest()}"',
                f"bytes = {len(parity_bytes)}",
                f"retrieved_at = {_SYNTHETIC_REVIEWED_AT}",
                'source_url = "https://example.com/synthetic-parity"',
                'review_status = "pending_review"',
                "",
            ),
        ),
        encoding="utf-8",
    )
    registry_root.joinpath("modelos", "999", "manifest.toml").write_text(
        "\n".join(
            (
                "[modelo]",
                'id = "999"',
                'tax_domain = "iva"',
                'cadence = "annual"',
                'jurisdiction = "ES-AEAT"',
                'legal_refs = ["orden-test-0001:art-1"]',
                'source_refs = ["test-source-guidance"]',
                "",
            ),
        ),
        encoding="utf-8",
    )
    write_fragmented_revision(
        revision_dir,
        """\
[revisions."@REVISION@"]
valid_from = @FIRST_START@
period_selector = { years = [@FIRST@, @LAST@], periods = ["0A"] }
authority_grade = "applicability"
review_status = "agent_reviewed"
reviewed_by = "synthetic corpus reviewer"
reviewed_at = @REVIEWED@
legal_refs = ["orden-test-0001:art-1"]
source_refs = ["test-source-guidance"]
orden_aplicabilidad = ["orden-test-0001:art-1"]

[[revisions."@REVISION@".application_links]]
id = "synthetic-coverage-filing"
surface = "filing"
consumer = "synthetic.coverage"
requires_snapshot = true
legal_refs = ["orden-test-0001:art-1"]
source_refs = ["test-source-guidance"]

[[revisions."@REVISION@".casillas]]
id = "01"
number = "01"
section = ["synthetic"]
data_type = "integer"
legal_refs = ["orden-test-0001:art-1"]
source_refs = ["test-source-guidance"]

[[revisions."@REVISION@".workbook_parity_refs]]
id = "synthetic-coverage-parity"
workbook_source = "test-source-parity"
fixture_id = "synthetic-coverage-fixture"
formula_coverage = "formula_form"
runner_required = true
output_cells = { result = "Synthetic!A1" }
tolerance = "0.00"
legal_refs = ["orden-test-0001:art-1"]
source_refs = ["test-source-parity"]
""".replace("@REVISION@", _SYNTHETIC_REVISION)
        .replace("@FIRST_START@", date(_FIRST_YEAR, 1, 1).isoformat())
        .replace("@FIRST@", str(_FIRST_YEAR))
        .replace("@LAST@", str(_LAST_YEAR))
        .replace("@REVIEWED@", _SYNTHETIC_REVIEWED_AT),
    )
    clear_fingerprint_cache()
    return compile_validated_authority(registry_root, tmp_path)


@pytest.fixture(scope="module")
def synthetic_reviewed_coverage(tmp_path_factory: pytest.TempPathFactory) -> ValidatedRegistryAuthority:
    """Build the synthetic reviewed corpus once and share the compiled authority.

    Building it copies the bundled legal, corpus and catalogue families and then
    compiles the result; a synthetic root is deliberately outside both the
    compiled-tree disk cache and the verdict cache, so every consumer that built
    its own paid that compile in full. Each consumer only reads the authority,
    and the authority is immutable, so one build serves them both.
    """
    return _synthetic_reviewed_coverage_authority(tmp_path_factory.mktemp("synthetic-reviewed-coverage"))


def test_model_law_matrix_reports_a_non_vacuous_gap_from_a_synthetic_reviewed_corpus(
    synthetic_reviewed_coverage: ValidatedRegistryAuthority,
) -> None:
    """A validator-backed reviewed corpus produces each derived missing-layout cell."""
    authority = synthetic_reviewed_coverage
    modelo = authority.modelo("999")
    revision = modelo.revisions[_SYNTHETIC_REVISION]
    inspection = authority.inspect_revision("999", filing_year=_FIRST_YEAR, period="0A")
    assert {source.evidence_tier for source in inspection.sources.values()} == {
        "official_source_guidance",
        "executable_parity_evidence",
    }
    assert not any(source.evidence_tier == "layout_authority" for source in inspection.sources.values())

    audit = audit_registry_model_law_coverage(authority)
    expected_coordinates = set(
        revision_selection_coordinates(
            revision,
            assessment_horizon=coverage_assessment_horizon(authority.catalogues),
            assessment_floor=coverage_assessment_floor(authority.catalogues),
        ),
    )
    layout_gaps = [
        ledger
        for ledger in audit.ledgers
        if next(gate for gate in ledger.gates if gate.tier == "layout_authority").status == "gap"
    ]

    assert len(expected_coordinates) > 1
    ledgers = [ledger for ledger in audit.ledgers if ledger.revision == revision.id]
    assert {(ledger.filing_year, ledger.period) for ledger in ledgers} == expected_coordinates
    assert all(ledger.authority_scope == "inspection_only" for ledger in ledgers)
    assert {(ledger.filing_year, ledger.period) for ledger in layout_gaps} == expected_coordinates
    assert audit.required_gate_failures


def test_coverage_filing_review_proof_delegates_to_snapshot_owned_check(
    synthetic_reviewed_coverage: ValidatedRegistryAuthority,
) -> None:
    """Coverage classification obtains review status from the snapshot boundary."""
    authority = synthetic_reviewed_coverage
    modelo = authority.modelo("999")
    revision = modelo.revisions[_SYNTHETIC_REVISION]
    inspection = authority.inspect_revision(modelo.id, filing_year=_FIRST_YEAR, period="0A")

    with validating_governed_facts(authority):
        snapshot_tier = check_snapshot_filing_review_tier(
            modelo,
            revision,
            authority.catalogues,
            set(inspection.legal_ref_ids),
            filing_date=date(_FIRST_YEAR, 12, 31),
            authority=authority,
        )
    proof = snapshot_filing_review_proof(
        modelo,
        revision,
        authority,
        inspection,
        filing_date=date(_FIRST_YEAR, 12, 31),
    )

    assert "check_snapshot_filing_review_tier(" in inspect.getsource(snapshot_filing_review_proof)
    assert proof is not None
    assert proof.review_tier is snapshot_tier


def test_coverage_gate_rejects_satisfied_without_evidence_refs() -> None:
    with pytest.raises(ValidationError, match="cannot be satisfied without evidence refs"):
        EvidenceTierCoverageGate(
            tier="legal_authority",
            status="satisfied",
            detail="missing evidence",
        )


def test_public_model_law_ledger_keeps_unproven_snapshot_inspection_only() -> None:
    """A snapshot-shaped value cannot self-attest filing authority."""
    modelos, catalogues = registry_tree()
    modelo = next(modelo for modelo in modelos if modelo.id == "182")
    # Build at the rung modelo 182 declares, not the FILING default. Demanding a
    # filing-grade build in order to prove the ledger reports NOT filing-eligible
    # is self-contradictory: the build refuses first, and the assertion below --
    # the actual subject -- never runs.
    revision = select_revision(modelo, filing_year=_LAST_YEAR, period="0A")
    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=_LAST_YEAR,
        period="0A",
        grade=revision.effective_authority_grade,
    )

    ledger = build_model_law_coverage_ledger(snapshot)

    assert ledger.authority_scope == "inspection_only"
    assert not ledger.filing_eligible


def test_coverage_gate_rejects_gap_with_evidence_refs() -> None:
    with pytest.raises(ValidationError, match="coverage gap cannot carry evidence refs"):
        EvidenceTierCoverageGate(
            tier="legal_authority",
            status="gap",
            legal_refs=("ley-58-2003:art-119",),
            detail="inconsistent gap",
        )


def test_coverage_gate_rejects_blank_evidence_ref_ids() -> None:
    for field_update in (
        {"legal_refs": ("",)},
        {"source_refs": ("",)},
        {"workbook_refs": ("",)},
        {"cross_reference_refs": ("",)},
    ):
        with pytest.raises(ValidationError, match=next(iter(field_update))):
            EvidenceTierCoverageGate(
                tier="legal_authority",
                status="satisfied",
                detail="blank evidence id",
                **field_update,
            )
