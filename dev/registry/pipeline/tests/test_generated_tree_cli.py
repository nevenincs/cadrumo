"""Focused command-surface tests for generated export-tree publication."""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from typer.testing import CliRunner

from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.core.toml import parse_toml
from cadrumo.domain.calculations.registry.authority import ValidatedRegistryAuthority
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.tests.authored_editions import (
    filing_year_envelope,
    newest_authored_editions,
    open_ended_revision,
    revision_covering,
)

from ...compiler import fact_providers
from ...compiler.authority import compile_validated_authority, compiled_bundled_authority
from ...compiler.export_fragment_grammar import EXPORT_FRAGMENT_PROVENANCE_FILENAME
from ...tests.authored_edition_support import source_first_exercise, source_with_sha256
from .. import cli as cli_module
from ..bootstrap_construct_retarget import retarget_bootstrap_construct_export_layout
from ..bootstrap_targets import bootstrap_target_from_row
from ..cli import (
    GeneratedTreeInvocation,
    PreparedGeneratedTreeInvocation,
    app,
    check_prepared_invocation,
    prepare_generated_tree_invocation,
    publish_prepared_invocation,
    require_republication_eligibility,
    reviewed_bootstrap_target,
)
from ..edition_candidate_staging import stage_continuity_metadata
from ..export_fragment_provenance import ExportFragmentTarget
from ..export_tree import render_complete_export_tree
from ..generated_tree_dispositions import GeneratedTreeRecordDriftDisposition, record_drift_dispositions
from ..published_edition_staging import stage_published_modelo
from ..render_check import (
    GeneratedExportBootstrapTransport,
    RenderComparison,
    RevisionRenderInputs,
    revision_render_inputs,
)
from ..tree_publication_contracts import GeneratedExportTreePublicationContext, GeneratedExportTreeTargetStateReceipt
from ..tree_publication_paths import require_expected_target_state
from ..tree_validation import GeneratedExportTreeValidationContext
from .generated_tree_test_support import (
    ISOLATED_TREE,
    isolated_authorities,
    write_isolated_generated_authority_tree,
)
from .unpublished_modelo_registry import (
    DECLARED_RECORD_DESIGN_SOURCE,
    UNPUBLISHED_MODELO,
    UNPUBLISHED_REVISION,
    UnpublishedModeloRegistry,
    write_unpublished_modelo_registry,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]

# Modelo 190's edition before its open-ended one carries no record-drift disposition.
_M190_EXERCISE = open_ended_revision("190").valid_from.year - 1
_M190_REVISION = str(revision_covering("190", _M190_EXERCISE).id)
_M190_SOURCE = f"aeat-dr-190-{_M190_EXERCISE}"
_M190_LAYOUT = f"generated-modelo-190-{_M190_REVISION}-fichero"
# Modelo 200's open-ended edition has a published export tree of its own.
_M200_OPEN_ENDED = open_ended_revision("200")
_M200_REVISION = str(_M200_OPEN_ENDED.id)
_M200_EXERCISE = _M200_OPEN_ENDED.valid_from.year
_M200_SOURCE = f"aeat-dr-200-{_M200_EXERCISE}"
# Modelo 390 keeps one single-year edition per exercise; its floor edition is a supported, enrolled target.
_M390_REVISION = str(revision_covering("390", filing_year_envelope().floor).id)
_M390_DRIFT_EXERCISE = newest_authored_editions("390", 3)[0]
_M390_DRIFT_REVISION = str(revision_covering("390", _M390_DRIFT_EXERCISE).id)
# Synthetic on-disk revisions need an id that no registry fact depends on.
_SYNTHETIC_REVISION = str(filing_year_envelope().floor)


def test_pipeline_cli_registers_the_separate_check_and_publish_verbs() -> None:
    """The developer-only lifecycle surface exposes both authority modes."""
    result = CliRunner().invoke(app, ["--help"])

    assert result.exit_code == 0, result.output
    assert "check" in result.output
    assert "publish" in result.output
    assert "republish" in result.output


def _republish_invocation(expected_manifest_sha256: str) -> GeneratedTreeInvocation:
    return GeneratedTreeInvocation("190", _M190_REVISION, _M190_SOURCE, _M190_EXERCISE, "0A", expected_manifest_sha256)


@pytest.mark.parametrize("mode", ["row-bindings", "scalar-sources"])
def test_field_republication_routes_to_the_explicit_mode(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    calls = []

    def capture(invocation, **kwargs):
        calls.append((invocation, kwargs))

    monkeypatch.setattr(cli_module, "run", capture)
    result = CliRunner().invoke(
        app,
        [
            "republish-target",
            "156",
            str(open_ended_revision("156").id),
            "enrolled-modelo-156-layout",
            str(filing_year_envelope().horizon),
            "0A",
            "a" * 64,
            f"--reconcile-{mode}",
        ],
    )
    assert result.exit_code == 0, result.output
    assert len(calls) == 1
    invocation, options = calls[0]
    assert invocation.expected_manifest_sha256 == "a" * 64
    assert options == {
        "action": "republish",
        "reconcile_authored_form": False,
        "reconcile_casilla_splits": False,
        "reconcile_row_bindings": mode == "row-bindings",
        "reconcile_scalar_sources": mode == "scalar-sources",
    }


def _republish_comparison(*, differing: tuple[str, ...]) -> RenderComparison:
    return RenderComparison(
        modelo="190",
        revision=_M190_REVISION,
        layout_id=_M190_LAYOUT,
        files_compared=3,
        differing=differing,
        only_committed=(),
        only_rendered=(),
    )


def test_republish_requires_the_exact_reviewed_target_manifest_digest() -> None:
    """A stale observation cannot authorize replacement of a different target."""
    actual = "a" * 64
    state = GeneratedExportTreeTargetStateReceipt(manifest_sha256=actual, output_files=())

    with pytest.raises(ValueError, match="exact lowercase 64-character"):
        require_republication_eligibility(
            _republish_invocation("not-a-digest"),
            state,
            _republish_comparison(differing=(EXPORT_FRAGMENT_PROVENANCE_FILENAME,)),
        )
    with pytest.raises(ValueError, match="differs from the explicitly reviewed digest"):
        require_republication_eligibility(
            _republish_invocation("b" * 64),
            state,
            _republish_comparison(differing=(EXPORT_FRAGMENT_PROVENANCE_FILENAME,)),
        )


def test_republish_admits_only_provenance_only_drift() -> None:
    """An explicit digest never turns UNEXPLAINED record drift into a publishable target.

    The digest proves someone looked at the artefact. It does not say why the
    records differ, so on its own it still admits nothing beyond attestation
    drift; a record change additionally needs a disposition row stating the
    reason. The subject is asserted to carry no such row, so both record-drift
    cases below are refused.
    """
    assert f"190/{_M190_REVISION}" not in {row.subject for row in record_drift_dispositions()}
    digest = "a" * 64
    state = GeneratedExportTreeTargetStateReceipt(manifest_sha256=digest, output_files=())

    require_republication_eligibility(
        _republish_invocation(digest),
        state,
        _republish_comparison(differing=(EXPORT_FRAGMENT_PROVENANCE_FILENAME,)),
    )
    require_republication_eligibility(
        _republish_invocation(digest),
        state,
        RenderComparison(
            modelo="190",
            revision=_M190_REVISION,
            layout_id=_M190_LAYOUT,
            files_compared=3,
            differing=(EXPORT_FRAGMENT_PROVENANCE_FILENAME, "0002-record-m190-perceptor.toml"),
            only_committed=(),
            only_rendered=(),
            serialization_only=("0002-record-m190-perceptor.toml",),
        ),
    )
    with pytest.raises(ValueError, match="refuses an unexplained record change"):
        require_republication_eligibility(
            _republish_invocation(digest),
            state,
            _republish_comparison(
                differing=(EXPORT_FRAGMENT_PROVENANCE_FILENAME, "0002-record-m190-perceptor.toml"),
            ),
        )
    with pytest.raises(ValueError, match="refuses an unexplained record change"):
        require_republication_eligibility(
            _republish_invocation(digest),
            state,
            RenderComparison(
                modelo="190",
                revision=_M190_REVISION,
                layout_id=_M190_LAYOUT,
                files_compared=3,
                differing=(EXPORT_FRAGMENT_PROVENANCE_FILENAME,),
                only_committed=(),
                only_rendered=("0003-unexpected-record.toml",),
            ),
        )


@pytest.fixture
def unpublished_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> UnpublishedModeloRegistry:
    """Point the CLI's registry roots and authority at an isolated, really compiled Modelo 999 tree.

    Only where the CLI resolves its live registry root and its compiled
    authority is redirected; every guard under test runs unchanged.
    """
    monkeypatch.setattr(fact_providers, "FACT_PROVIDER_REGISTRATIONS", ())
    registry = write_unpublished_modelo_registry(tmp_path / "isolated")
    original_bundled_path = bundled_path

    def selected_path(*parts: str) -> Path:
        return registry.registry_root if parts == ("registry", "aeat") else original_bundled_path(*parts)

    def isolated_authority() -> ValidatedRegistryAuthority:
        return compile_validated_authority(registry.registry_root, registry.source_root)

    monkeypatch.setattr(cli_module, "bundled_path", selected_path)
    monkeypatch.setattr(cli_module, "compiled_bundled_authority", isolated_authority)
    return registry


def _registry_bytes(registry: UnpublishedModeloRegistry) -> dict[str, bytes]:
    """Every file beside and beneath the isolated ``aeat`` root, keyed by relative path."""
    container = registry.registry_root.parent
    return {
        path.relative_to(container).as_posix(): path.read_bytes()
        for path in sorted(container.rglob("*"))
        if path.is_file()
    }


def _check_refusal(registry: UnpublishedModeloRegistry, modelo: str, source_ref: str) -> tuple[str, str]:
    """Run ``check`` against the isolated registry and prove it refused without mutating it.

    The pre-compile supersession recovery probes the current and the legacy
    in-root transaction locks, and ``exclusive_file_lock`` deliberately never
    deletes a sidecar, so those two empty lock files are the only files a
    refusal may leave. Nothing else, export tree, journal, stage or backup, may
    appear, and no existing byte may change.
    """
    before = _registry_bytes(registry)
    result = CliRunner().invoke(
        app,
        ["check", modelo, UNPUBLISHED_REVISION, source_ref, str(registry.filing_year), "0A"],
    )
    after = _registry_bytes(registry)

    assert result.exit_code == 1, result.output
    transaction = f"generated-export-transaction-{modelo}-{UNPUBLISHED_REVISION}"
    lock_sidecars = {f".aeat-{transaction}.lock", f"aeat/.{transaction}.lock"}
    assert set(after) - set(before) <= lock_sidecars
    assert all(after[path] == b"" for path in set(after) - set(before))
    assert {path: after[path] for path in before} == before
    assert not (registry.registry_root / "modelos" / modelo / "revisions" / UNPUBLISHED_REVISION / "export").exists()
    return result.stdout, result.stderr


def test_planted_revision_is_an_unpublished_bootstrap_target_without_inheritance(
    unpublished_registry: UnpublishedModeloRegistry,
) -> None:
    """The fixture is the case the bootstrap guard owns: compiled, unpublished and uninherited."""
    revision = unpublished_registry.authority.modelo(UNPUBLISHED_MODELO).revisions[UNPUBLISHED_REVISION]

    assert revision.family_storage_baseline is None
    assert not revision.export_layouts
    assert DECLARED_RECORD_DESIGN_SOURCE in {str(ref) for ref in revision.source_refs}
    assert DECLARED_RECORD_DESIGN_SOURCE in {str(ref) for ref in unpublished_registry.authority.catalogues.sources}
    assert "not-a-declared-source" not in {str(ref) for ref in unpublished_registry.authority.catalogues.sources}
    revision_root = unpublished_registry.registry_root / "modelos" / UNPUBLISHED_MODELO / "revisions"
    assert (revision_root / UNPUBLISHED_REVISION).is_dir()
    assert not (revision_root / UNPUBLISHED_REVISION / "export").exists()


def test_pipeline_cli_refuses_a_bootstrap_source_absent_from_the_catalogue(
    unpublished_registry: UnpublishedModeloRegistry,
) -> None:
    """An unpublished, uninherited revision refuses an uncatalogued source at the bootstrap guard."""
    stdout, stderr = _check_refusal(unpublished_registry, UNPUBLISHED_MODELO, "not-a-declared-source")

    assert stdout == ""
    assert stderr == "refused: no source 'not-a-declared-source' exists for bootstrap target selection\n"


def test_pipeline_cli_refuses_a_modelo_absent_from_the_registry_before_bootstrap_selection(
    unpublished_registry: UnpublishedModeloRegistry,
) -> None:
    """A modelo the compiled registry lacks is refused before any source or bootstrap handling."""
    stdout, stderr = _check_refusal(unpublished_registry, "998", "not-a-declared-source")

    assert stdout == ""
    assert stderr == "refused: modelo '998' is not present in the calculation registry\n"


def test_pipeline_cli_refuses_a_catalogued_source_without_a_reviewed_bootstrap_enrolment(
    unpublished_registry: UnpublishedModeloRegistry,
) -> None:
    """A declared, catalogued source passes the source guard and is refused by the enrolment guard."""
    stdout, stderr = _check_refusal(unpublished_registry, UNPUBLISHED_MODELO, DECLARED_RECORD_DESIGN_SOURCE)

    assert stdout == ""
    assert stderr == (
        "refused: no reviewed generated-export bootstrap target matches "
        f"{UNPUBLISHED_MODELO}/{UNPUBLISHED_REVISION}/{DECLARED_RECORD_DESIGN_SOURCE}; publication is refused\n"
    )


def test_pipeline_cli_refuses_a_catalogued_source_undeclared_as_this_revisions_record_design() -> None:
    """A source that exists but is not a record-design source is refused by name.

    Modelo 200's 2025-y-siguientes revision already has a published export
    tree, so ``prepare_generated_tree_invocation`` skips the bootstrap branch entirely and calls
    ``revision_render_inputs`` directly. ``aeat-modelo-200-manual-2025`` is a
    real catalogued source (``kind = "manual_pdf"``) and is one of this
    revision's declared ``source_refs``, but it is not a record-design source,
    so it can never satisfy this revision's record-design selector. This
    reaches the ``render_check.py`` guard the bootstrap case above cannot.
    """
    result = CliRunner().invoke(
        app,
        ["check", "200", _M200_REVISION, "aeat-modelo-200-manual-2025", str(_M200_EXERCISE), "0A"],
    )

    assert result.exit_code == 1
    assert result.stdout == ""
    assert f"200/{_M200_REVISION} does not declare record-design source 'aeat-modelo-200-manual-2025'" in result.stderr


def test_bootstrap_target_refuses_unenrolled_source_digest() -> None:
    """A generic revision/source convention cannot become a bootstrap permission."""
    with pytest.raises(ValueError, match="no reviewed generated-export bootstrap target"):
        reviewed_bootstrap_target(
            GeneratedTreeInvocation("200", _M200_REVISION, _M200_SOURCE, _M200_EXERCISE, "0A"),
            source_sha256="0" * 64,
        )


def test_bootstrap_supersession_accepts_an_explicit_zero_construct_reference_pin() -> None:
    """A reviewed manual layout may be replaced when no construct points to it."""
    target = bootstrap_target_from_row(
        {
            "modelo": "360",
            "revision": str(open_ended_revision("360").id),
            "source_ref": "aeat-dr-360",
            "source_sha256": "a" * 64,
            "layout_id": "generated-modelo-360",
            "line_ending": "crlf",
            "supersedes_layout_id": "modelo-360-fichero-boe",
            "superseded_construct_references": 0,
        },
    )

    assert target.supersedes_layout_id == "modelo-360-fichero-boe"
    assert target.superseded_construct_references == 0


#: The reviewed Modelo 200 design whose export publication retires its bootstrap authorization.
_M200_BOOTSTRAP_DESIGN_SHA256 = "ed4df89a451abc2184bc60a1d13ff53a3d38e9a6201698fb635cf0b8ee455218"
_M200_BOOTSTRAP_DESIGN = source_with_sha256(_M200_BOOTSTRAP_DESIGN_SHA256)
_M200_BOOTSTRAP_DESIGN_EXERCISE = source_first_exercise(_M200_BOOTSTRAP_DESIGN)


def test_a_published_modelo_200_design_has_no_bootstrap_authorization() -> None:
    """The published tree retains its own layout and cannot be bootstrapped again."""
    source_ref = _M200_BOOTSTRAP_DESIGN.id
    revision = (
        compiled_bundled_authority()
        .snapshot(
            "200", filing_year=_M200_BOOTSTRAP_DESIGN_EXERCISE, period="0A", grade=RegistryAuthorityGrade.CALCULATION
        )
        .revision
    )
    assert {str(layout.id) for layout in revision.export_layouts} == {
        f"generated-modelo-200-{_M200_BOOTSTRAP_DESIGN_EXERCISE}-fichero"
    }
    with pytest.raises(ValueError, match="no reviewed generated-export bootstrap target"):
        reviewed_bootstrap_target(
            GeneratedTreeInvocation("200", str(revision.id), source_ref, _M200_BOOTSTRAP_DESIGN_EXERCISE, "0A"),
            source_sha256=_M200_BOOTSTRAP_DESIGN_SHA256,
        )


@pytest.mark.parametrize(
    ("layout_ids", "expected_references", "found_references"),
    (
        ([], 1, 0),
        (["manual-layout"], 2, 1),
        (["manual-layout", "manual-layout"], 1, 2),
    ),
    ids=("missing", "stale-pin", "widened"),
)
def test_bootstrap_construct_retarget_refuses_reference_count_drift_without_mutation(
    tmp_path: Path,
    layout_ids: list[str],
    expected_references: int,
    found_references: int,
) -> None:
    """Missing, stale, or widened superseded membership invalidates its explicit pin."""
    path = tmp_path / "revisions" / _SYNTHETIC_REVISION / "constructs" / "0001-constructs.toml"
    path.parent.mkdir(parents=True)
    original = (
        (f'[[revisions."{_SYNTHETIC_REVISION}".constructs]]\nid = "annual"\nexport_layouts = {layout_ids!r}\n')
        .replace("'", '"')
        .encode()
    )
    path.write_bytes(original)

    with pytest.raises(
        ValueError,
        match=rf"expected {expected_references} construct reference\(s\), found {found_references}",
    ):
        retarget_bootstrap_construct_export_layout(
            tmp_path,
            revision=_SYNTHETIC_REVISION,
            superseded_layout_id="manual-layout",
            generated_layout_id="generated-layout",
            expected_references=expected_references,
        )

    assert path.read_bytes() == original


def test_bootstrap_construct_retarget_changes_only_the_pinned_reference(tmp_path: Path) -> None:
    """A positive reviewed reference count retargets its member and preserves unrelated layout ids."""
    path = tmp_path / "revisions" / _SYNTHETIC_REVISION / "constructs" / "0001-constructs.toml"
    path.parent.mkdir(parents=True)
    path.write_text(
        f'[[revisions."{_SYNTHETIC_REVISION}".constructs]]\nid = "annual"\n'
        'export_layouts = ["manual-layout", "unrelated-layout"]\n',
        encoding="utf-8",
    )

    retarget_bootstrap_construct_export_layout(
        tmp_path,
        revision=_SYNTHETIC_REVISION,
        superseded_layout_id="manual-layout",
        generated_layout_id="generated-layout",
        expected_references=1,
    )

    payload = parse_toml(path.read_text("utf-8"))
    construct = payload["revisions"][_SYNTHETIC_REVISION]["constructs"][0]
    assert construct["export_layouts"] == ["generated-layout", "unrelated-layout"]


def test_every_bootstrap_target_still_names_a_tree_awaiting_publication() -> None:
    """A reviewed bootstrap authorization must not outlive the bootstrap it authorized.

    ``prepare_generated_tree_invocation`` in ``cli.py`` only ever consults this file while
    ``target_export_root`` is absent; once a revision's tree is published,
    ``reviewed_bootstrap_target`` can never match that row again. A row surviving its
    own bootstrap is dead weight nothing else refuses, mirroring the sibling
    disposition ledger's own stated policy in this package
    (``generated_tree_dispositions.toml``: "a row whose tree has been repaired
    fails too, so an explanation cannot outlive its cause"). This asserts the
    same discipline for the bootstrap-target roster: prune a row once its tree
    is committed, rather than leaving it to silently accumulate.
    """
    path = Path(__file__).resolve().parents[2] / "pipeline" / "generated_export_bootstrap_targets.toml"
    payload = parse_toml(path.read_text("utf-8"))
    targets = payload["targets"]
    assert isinstance(targets, list), "the bootstrap-target roster must declare its targets explicitly"

    registry_root = bundled_path("registry", "aeat")
    already_bootstrapped = [
        (row["modelo"], row["revision"])
        for row in targets
        if (registry_root / "modelos" / row["modelo"] / "revisions" / row["revision"] / "export").is_dir()
    ]
    assert not already_bootstrapped, (
        f"bootstrap target(s) name a tree already published, so the row can never fire again: "
        f"{already_bootstrapped}; prune it once its tree is committed"
    )


def test_m390_continuity_witness_carries_every_sibling_revision(tmp_path: Path) -> None:
    """A target's witness holds every other revision, predecessor chain included.

    The strict-continuity chain back from the target is the three editions before
    it. The witness carries those and every older one besides, because checks that reason across a
    modelo's revisions -- the semantic-role singleton check among them -- need
    every sibling, not only the ones continuity names. The target itself stays
    out, so the witness cannot validate a stale copy of the candidate.
    """
    modelo_root = bundled_path("registry", "aeat", "modelos", "390")
    *chain_exercises, target_exercise = newest_authored_editions("390", 5)[1:]
    target = str(revision_covering("390", target_exercise).id)
    chain = {str(revision_covering("390", exercise).id) for exercise in chain_exercises}
    metadata_root = stage_continuity_metadata(modelo_root, tmp_path, revision=target)

    assert metadata_root is not None
    staged = {path.name for path in (metadata_root / "revisions").iterdir()}
    siblings = {path.name for path in (modelo_root / "revisions").iterdir() if path.name != target}
    assert chain <= staged
    assert staged == siblings
    assert target not in staged


def test_a_single_revision_modelo_stages_no_witness(tmp_path: Path) -> None:
    """With no sibling to supply, there is nothing to stage, and a singleton is real."""
    registry_root = bundled_path("registry", "aeat", "modelos")
    single = next(
        root
        for root in sorted(registry_root.iterdir())
        if (root / "revisions").is_dir() and len([child for child in (root / "revisions").iterdir()]) == 1
    )
    (only_revision,) = [child.name for child in (single / "revisions").iterdir()]

    assert stage_continuity_metadata(single, tmp_path, revision=only_revision) is None


def test_a_target_without_a_committed_tree_stages_no_published_witness(tmp_path: Path) -> None:
    """A first publication has no published tree to witness, so nothing is staged for it."""
    modelos_root = bundled_path("registry", "aeat", "modelos")
    modelo, revision = next(
        (root.name, child.name)
        for root in sorted(modelos_root.iterdir())
        if (root / "revisions").is_dir() and len(list((root / "revisions").iterdir())) > 1
        for child in sorted((root / "revisions").iterdir())
        if not (child / "export").is_dir()
    )

    assert stage_published_modelo(tmp_path, modelo=modelo, revision=revision) is None
    assert not any(tmp_path.iterdir())


def _publication_context_for_target(
    target: Path,
    receipt: GeneratedExportTreeTargetStateReceipt,
) -> GeneratedExportTreePublicationContext:
    """Build a context only for the lock-state detector's private guard."""
    return GeneratedExportTreePublicationContext(
        # The lock-state guard under test never reads `.validation`; a real,
        # minimally-populated context stands in rather than a suppressed None.
        validation=GeneratedExportTreeValidationContext(
            registry_root=target.parent / "unused-registry-root",
            source_root=target.parent / "unused-source-root",
            target=ExportFragmentTarget(modelo="200", revision_id=_M200_REVISION, design_epoch=str(_M200_EXERCISE)),
            filing_year=_M200_EXERCISE,
            period="anual",
        ),
        temporary_root=target.parent / "temporary",
        target_root=target.parent,
        target_export_root=target,
        expected_target_state=receipt,
    )


def test_target_appearing_after_an_absent_receipt_is_refused_without_mutation(tmp_path: Path) -> None:
    """A check-time ABSENT observation cannot race a new target into publication."""
    target = tmp_path / "export"
    receipt = GeneratedExportTreeTargetStateReceipt.observe(target)
    target.mkdir()

    with pytest.raises(RegistryValidationError, match="appeared after check"):
        require_expected_target_state(
            _publication_context_for_target(target, receipt),
            target,
        )

    assert target.is_dir()


def test_non_manifest_member_mutation_after_existing_receipt_is_refused_without_mutation(tmp_path: Path) -> None:
    """Manifest stability alone cannot hide an output-member change before cutover."""
    target = tmp_path / "export"
    target.mkdir()
    (target / EXPORT_FRAGMENT_PROVENANCE_FILENAME).write_text("{}", encoding="utf-8")
    member = target / "0001-records.toml"
    member.write_text("id = 'first'\n", encoding="utf-8")
    receipt = GeneratedExportTreeTargetStateReceipt.observe(target)
    member.write_text("id = 'mutated'\n", encoding="utf-8")

    with pytest.raises(RegistryValidationError, match="changed after check"):
        require_expected_target_state(
            _publication_context_for_target(target, receipt),
            target,
        )

    assert member.read_text(encoding="utf-8") == "id = 'mutated'\n"


def _prepared_absent_target(candidate_base: Path, target_root: Path) -> PreparedGeneratedTreeInvocation:
    """Build a real isolated candidate for the bootstrap-path detector test."""
    validation, joined, semantic_map, rendered, candidate_export_root = write_isolated_generated_authority_tree(
        candidate_base,
    )
    shutil.rmtree(candidate_export_root)
    _joined, _semantic_map, transport, render_profile, evidence = isolated_authorities(ISOLATED_TREE)
    inputs = RevisionRenderInputs(
        revision_id=validation.target.revision_id,
        layout_id=str(rendered.layout.id),
        joined=joined,
        semantic_map=semantic_map,
        render_profile=render_profile,
        render_profile_source_evidence=evidence,
        transport_profile=transport,
    )
    return PreparedGeneratedTreeInvocation(
        invocation=GeneratedTreeInvocation(
            ISOLATED_TREE.modelo,
            ISOLATED_TREE.revision,
            ISOLATED_TREE.source_ref,
            ISOLATED_TREE.filing_year,
            ISOLATED_TREE.period,
        ),
        inputs=inputs,
        validation=validation,
        candidate_root=validation.registry_root,
        target_root=target_root,
        target_export_root=target_root
        / "modelos"
        / ISOLATED_TREE.modelo
        / "revisions"
        / ISOLATED_TREE.revision
        / "export",
        published_modelo_root=None,
    )


def test_absent_tree_is_validated_then_published_through_the_canonical_authorities(tmp_path: Path) -> None:
    """An owed tree is bootstrap-publishable only after its fresh candidate validates."""
    first = _prepared_absent_target(tmp_path / "check", tmp_path / "target" / "registry" / "aeat")
    # Final publication validates the complete authority, including the
    # predecessor editions that own this child's seeded continuity.
    shutil.copytree(bundled_path("registry", "aeat"), first.target_root)
    assert first.target_export_root.resolve().is_relative_to(tmp_path.resolve())
    shutil.rmtree(first.target_export_root)

    result, _rendered, _target_state = check_prepared_invocation(first)
    assert result == "publishable_absence"
    assert first.candidate_root.joinpath(
        "modelos",
        ISOLATED_TREE.modelo,
        "revisions",
        ISOLATED_TREE.revision,
        "export",
    ).is_dir()
    assert not first.target_export_root.exists()

    publication = _prepared_absent_target(tmp_path / "publish", first.target_root)
    _publication_result, publication_rendered, publication_target_state = check_prepared_invocation(publication)
    publish_prepared_invocation(publication, publication_rendered, publication_target_state)

    assert first.target_export_root.is_dir()


def test_final_live_validator_compiles_the_live_root_without_restaging_the_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The final callback validates the live registry once and never re-renders the installed target."""
    invocation = GeneratedTreeInvocation(
        ISOLATED_TREE.modelo,
        ISOLATED_TREE.revision,
        ISOLATED_TREE.source_ref,
        ISOLATED_TREE.filing_year,
        ISOLATED_TREE.period,
    )
    target_root = tmp_path / "live-registry" / "aeat"
    target_root.mkdir(parents=True)
    compiles: list[tuple[Path, dict[str, object]]] = []

    def record_compile(registry_root: Path, _source_root: Path, **kwargs: object) -> object:
        compiles.append((registry_root, kwargs))
        return object()

    def refuse(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("final live validation repeated the candidate's own render")

    monkeypatch.setattr(cli_module, "compile_validated_authority", record_compile)
    for repeated in (
        "target_currentness",
        "prepare_generated_tree_invocation",
        "recover_interrupted_supersession_bundle",
    ):
        monkeypatch.setattr(cli_module, repeated, refuse)
    prepared = cast(
        PreparedGeneratedTreeInvocation,
        cast(
            Any,
            SimpleNamespace(
                invocation=invocation,
                target_root=target_root,
                validation=SimpleNamespace(source_chain_non_export_sha256=None),
            ),
        ),
    )

    cli_module.validate_final_live_target(prepared)

    assert compiles == [(target_root, {"verify_evidence_bytes": True})]


def test_a_calculation_grade_revision_does_not_widen_its_runtime_filing_authority() -> None:
    """A revision authored at calculation grade serves a calculation snapshot and refuses a filing one."""
    authority = compiled_bundled_authority()
    envelope = filing_year_envelope()

    candidates = [
        (str(modelo.id), revision, year, periods[0])
        for modelo in sorted(authority.modelos, key=lambda item: str(item.id))
        for revision in modelo.revisions.values()
        if revision.authority_grade is RegistryAuthorityGrade.CALCULATION
        for year in sorted(envelope.years)
        if revision.valid_from.year <= year and (revision.valid_to is None or year <= revision.valid_to.year)
        if (periods := revision.period_selector.periods_for_year(year))
    ]
    assert candidates, "the compiled registry authors no calculation-grade revision inside the support envelope"
    modelo_id, revision, exercise, period = candidates[0]
    revision_id = str(revision.id)

    calculation = authority.snapshot(
        modelo_id,
        filing_year=exercise,
        period=period,
        revision_id=revision.id,
        grade=RegistryAuthorityGrade.CALCULATION,
    )
    with pytest.raises(RegistryValidationError, match="cannot satisfy the requested 'filing' snapshot authority"):
        authority.snapshot(
            modelo_id,
            filing_year=exercise,
            period=period,
            revision_id=revision.id,
            grade=RegistryAuthorityGrade.FILING,
        )

    assert str(calculation.revision.id) == revision_id


def test_modelo_200_bootstrap_assembly_reaches_the_real_join_and_renderer(tmp_path: Path) -> None:
    """An unpublished revision is assembled from its selected official design, not a missing layout."""
    authority = compiled_bundled_authority()
    source = next(item for ref, item in authority.catalogues.sources.items() if str(ref) == _M200_SOURCE)
    inputs = revision_render_inputs(
        authority,
        modelo="200",
        revision=_M200_REVISION,
        source_ref=_M200_SOURCE,
        bootstrap_transport=GeneratedExportBootstrapTransport(
            layout_id=f"generated-modelo-200-{_M200_REVISION}-fichero",
            line_ending="crlf",
            source_ref=_M200_SOURCE,
            source_sha256=source.sha256,
        ),
    )

    rendered = render_complete_export_tree(
        tmp_path / "export",
        revision_id=inputs.revision_id,
        joined=inputs.joined,
        semantic_map=inputs.semantic_map,
        transport_profile=inputs.transport_profile,
        render_profile=inputs.render_profile,
        render_profile_source_evidence=inputs.render_profile_source_evidence,
    )

    assert inputs.layout_id == f"generated-modelo-200-{_M200_REVISION}-fichero"
    assert rendered.output_files


# A full candidate compile of modelo 390 and its supporting modelos runs about
# 245s serially, so the lane's 300s ceiling leaves no margin under parallel load.
def test_modelo_390_cli_assembly_uses_the_pipeline_source_defect_catalogue(tmp_path: Path) -> None:
    """The operator path validates M390 without consulting either prior export tree."""
    prepared = prepare_generated_tree_invocation(
        GeneratedTreeInvocation(
            "390", _M390_REVISION, f"aeat-dr-390-{filing_year_envelope().floor}", filing_year_envelope().floor, "0A"
        ),
        tmp_path,
    )

    staged_revision = prepared.candidate_root / "modelos" / "390" / "revisions" / _M390_REVISION
    assert not (staged_revision / "export").exists()
    assert not (staged_revision / "export_layouts").exists()

    result, rendered, _target_state = check_prepared_invocation(prepared)
    close = next(
        field
        for record in rendered.layout.records
        for field in record.fields
        if str(field.id) == "modelo-390-page-07-close"
    )

    assert result == "matched"
    assert close.literal == "</T39007000>"


def test_republish_admits_record_drift_a_disposition_explains() -> None:
    """A corrected tree is publishable where a source-pinned row says why.

    Without this the generator could be made right and the corpus could never be
    made to match it: the check compares the shipped manifest against a fresh
    render and refuses the difference, which IS the correction being landed.

    The bar is higher here than for attestation drift, not lower. That path needs
    one proof, the reviewed digest. This needs two - the digest AND a row
    carrying a reason, a source pin and a retirement condition, which the
    ledger's own gate fails once its cause is gone.
    """
    digest = "a" * 64
    # The row is STATED, not looked up. A disposition retires the moment its
    # cause is repaired, so a proof that asked the live ledger for "some row
    # whose remedy is republish" held only while a correction was outstanding
    # and broke the day the last one landed - which is the ledger working.
    # What must not change is the admission rule, and that is what this states.
    explained = GeneratedTreeRecordDriftDisposition(
        kind="record_drift",
        modelo="390",
        revision=_M390_DRIFT_REVISION,
        source_ref=f"aeat-dr-390-{_M390_DRIFT_EXERCISE}",
        source_sha256="b" * 64,
        remedy="republish",
        differing_records=1,
        reason="The generator reads the official type column and the shipped tree predates it.",
        reconsideration_condition="Retire once the shipped tree is regenerated from the current inputs.",
    )
    state = GeneratedExportTreeTargetStateReceipt(manifest_sha256=digest, output_files=())

    invocation = GeneratedTreeInvocation(
        explained.modelo, explained.revision, explained.source_ref, _M390_DRIFT_EXERCISE, "0A", digest
    )
    comparison = RenderComparison(
        modelo=explained.modelo,
        revision=explained.revision,
        layout_id=f"generated-modelo-{explained.modelo}-{explained.revision}-fichero",
        files_compared=3,
        differing=(EXPORT_FRAGMENT_PROVENANCE_FILENAME, "0001-record.toml"),
        only_committed=(),
        only_rendered=(),
        serialization_only=(),
    )
    require_republication_eligibility(invocation, state, comparison, source_sha256="b" * 64, dispositions=(explained,))
    with pytest.raises(ValueError, match="source ref/SHA"):
        require_republication_eligibility(
            invocation, state, comparison, source_sha256="c" * 64, dispositions=(explained,)
        )
    with pytest.raises(ValueError, match="source ref/SHA"):
        require_republication_eligibility(
            invocation,
            state,
            comparison,
            source_sha256="b" * 64,
            dispositions=(explained.model_copy(update={"source_ref": "aeat-dr-other"}),),
        )
    with pytest.raises(ValueError, match="explains 2 differing record"):
        require_republication_eligibility(
            invocation,
            state,
            comparison,
            source_sha256="b" * 64,
            dispositions=(explained.model_copy(update={"differing_records": 2}),),
        )
    with pytest.raises(ValueError, match="added or removed"):
        require_republication_eligibility(
            invocation,
            state,
            replace(comparison, only_rendered=("0002-unreviewed.toml",)),
            source_sha256="b" * 64,
            dispositions=(explained,),
        )
