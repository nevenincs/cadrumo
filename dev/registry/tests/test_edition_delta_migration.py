"""Real-behaviour tests for the edition-delta migration.

Every proof runs the migration over a temporary copy of the bundled registry
holding one real modelo and its dependency closure, loads the result through
the validated authority, and judges it with the round-trip gate. Each rule the migration applies is shown
biting: a planted defect changes the plan, or dropping a row the rule kept makes
the gate fail, and the unplanted tree shows the normal path.

Expected editions, defaults and inherited rows are derived here from the loaded
pre-migration definition by an independent criterion, never read back from a
migration run.

Locale identity is asserted only for the official Spanish label. The pilot's
lineage-wide label entries in the other output languages repeat the Spanish
text while the first edition's own entries carry translations, so an inherited
row can resolve a better translation than its full copy did; that is a
catalogue coverage gap, reported by the gate, and not something the migration
may change.
"""

from __future__ import annotations

import json
import re
import shutil
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from functools import cache
from pathlib import Path

import pytest

import cadrumo.core.i18n.render as i18n_render
from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.i18n.render import locale_map, override_locales_root
from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.core.toml import parse_toml, render_toml
from cadrumo.domain.calculations.registry.errors import RegistryError
from cadrumo.domain.calculations.registry.modelo_localization import (
    ModeloLocalizationFieldKind,
    casilla_occurrence_locale_key,
)
from cadrumo.domain.calculations.registry.revision_order import ordered_revisions
from cadrumo.domain.calculations.registry.schema import ModeloDefinition, ModeloRevision
from cadrumo.domain.calculations.registry.tests.authored_editions import authored_revisions, filing_year_envelope
from dev.locales.manager import LocaleManager
from dev.paths import REPO_ROOT
from dev.test_runs.paths import test_log_root as development_log_root

from ..analysis.delta_minimality import restatement_differences
from ..compiler.casilla_identity import LINEAGE_CLAIM_FIELDS
from ..compiler.edition_materialisation import MaterialisedEdition, materialise_edition
from ..compiler.loader import load_modelo_directory
from ..compiler.loader_grammar import REVISION_SECTION_FIELDS
from ..conformance.loader_directory_mode_support import write_standard_manifest
from ..edition_delta_assessment import assess_migration_state
from ..edition_delta_migration import MigrationOutcome, main, migrate_modelo, persist_migration_report
from ..edition_delta_planning import plan_migration
from ..edition_delta_row_delta import choose_drops
from ..edition_delta_source import Defaults, EditionSource, Placed, read_edition
from ..edition_delta_source_publication import validate_staged_modelo
from ..edition_delta_types import BlockedCause, EditionPlan, MigrationPlan, PredecessorBasis
from ..edition_export_scenarios import edition_export_scenarios
from ..edition_round_trip import RoundTripFindingKind, copy_registry_tree, edition_round_trip_report

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_THIRD_YEAR = filing_year_envelope().horizon
_SECOND_YEAR = _THIRD_YEAR - 1
_FIRST_YEAR = _SECOND_YEAR - 1
_FIRST, _SECOND, _THIRD = str(_FIRST_YEAR), str(_SECOND_YEAR), str(_THIRD_YEAR)

_BUNDLED = bundled_path("registry", "aeat")
_PILOT = "303"
#: M136's two enrolled form-only editions have no export surface and can be
#: detached losslessly. M194 now publishes exports and its distinct lineage
#: attestation references must remain on their original predecessor edges.
_NO_EXPORT_SURFACE = "136"
_ROW_HEADER = re.compile(r'^\[\[revisions\.(?:"[^"\n]+"|[^".\]\n]+)\.casillas\]\]$', re.MULTILINE)
_ROW_SOURCE_LINE = re.compile(r"^source_refs = \[[^\]]*\]\n", re.MULTILINE)
#: Findings the pilot is expected to carry: bytes no scenario covers, and labels
#: in a non-Spanish language (see the module docstring).
_EXPECTED_KINDS = frozenset({RoundTripFindingKind.EXPORT_UNCHECKED, RoundTripFindingKind.LOCALIZATION})


def _build_registry(destination: Path, modelo_id: str) -> Path:
    root = copy_registry_tree(_BUNDLED, destination / "registry" / "aeat", modelo_id=modelo_id)
    modelo = root / "modelos" / modelo_id
    definition = load_modelo_directory(modelo)
    # The corpus can already be enrolled. Build the input before invoking the
    # migration under test, using the canonical materializer, not its output.
    # Keep reference defaults expanded on each row so lifting is exercised too.
    editions = [materialise_edition(modelo, path.name) for path in sorted((modelo / "revisions").iterdir())]
    for edition in editions:
        directory = (modelo / "revisions" / edition.revision_id).resolve()
        assert directory.is_relative_to(root.resolve())
        shutil.rmtree(directory)
        directory.mkdir()
        table = dict(edition.table)
        typed_rows = {str(row.id): row for row in definition.revisions[edition.revision_id].casillas}
        expanded_rows = []
        raw_casillas = table.get("casillas", ())
        assert isinstance(raw_casillas, list | tuple)
        for raw_row in raw_casillas:
            row = dict(raw_row)
            typed = typed_rows[str(row["id"])]
            row.pop("additional_source_refs", None)
            row["source_refs"] = tuple(typed.source_refs)
            row["legal_refs"] = tuple(typed.legal_refs)
            if "constraints" in row:
                assert typed.constraints is not None
                constraints = dict(row["constraints"])
                constraints.pop("additional_source_refs", None)
                constraints["source_refs"] = tuple(typed.constraints.source_refs)
                constraints["legal_refs"] = tuple(typed.constraints.legal_refs)
                row["constraints"] = constraints
            expanded_rows.append(row)
        table["casillas"] = tuple(expanded_rows)
        # ``materialise_edition`` returns effective content, but some current
        # enrolled editions still expose their on-disk storage operations in
        # that table.  This fixture writes every family out in full, so retain
        # no operation whose selectors describe the detached source tree.
        for key in (
            "predecessor",
            "restated_families",
            "casilla_source_refs",
            "casilla_storage_baseline",
            "casilla_overrides",
            "casilla_removals",
            "casilla_positions",
            "family_storage_baseline",
            "family_overrides",
            "family_removals",
            "family_positions",
            "cleared_families",
            "scoped_families",
        ):
            table.pop(key, None)
        # A deliberate authored ordering, independent of the migration's merge
        # order, preserves the order-detector's non-vacuity after enrollment.
        if modelo_id == _PILOT and edition.inherits_from is not None:
            table["casillas"] = tuple(reversed(table["casillas"]))
        manifest = {key: value for key, value in table.items() if key not in REVISION_SECTION_FIELDS}
        (directory / "revision.toml").write_text(
            render_toml({"revisions": {edition.revision_id: manifest}}), encoding="utf-8"
        )
        for section in REVISION_SECTION_FIELDS:
            if not table.get(section):
                continue
            section_directory = directory / section
            section_directory.mkdir()
            (section_directory / "0001-declarations.toml").write_text(
                render_toml({"revisions": {edition.revision_id: {section: table[section]}}}), encoding="utf-8"
            )
    return root


def _carried_labels(edition: MaterialisedEdition, catalogue: Mapping[str, str | None]) -> dict[str, str]:
    """Project inherited text to a full copy's own key, as the standalone schema requires."""
    rows = edition.table.get("casillas", ())
    origins = edition.label_origins
    if not isinstance(rows, tuple | list) or origins is None or len(rows) != len(origins):
        raise AssertionError(f"edition {edition.revision_id!r} has no complete label-origin projection")
    carried: dict[str, str] = {}
    for raw_row, origin in zip(rows, origins, strict=True):
        row = raw_row if isinstance(raw_row, Mapping) else None
        casilla_id = None if row is None else row.get("id")
        if origin is None or not isinstance(casilla_id, str):
            continue
        own_key = casilla_occurrence_locale_key(
            edition.modelo_id, edition.revision_id, casilla_id, ModeloLocalizationFieldKind.LABEL
        )
        origin_key = casilla_occurrence_locale_key(
            edition.modelo_id, origin, casilla_id, ModeloLocalizationFieldKind.LABEL
        )
        origin_text = _authored_locale_text(catalogue.get(origin_key), origin_key)
        own_text = _authored_locale_text(catalogue.get(own_key), own_key)
        if origin_text is not None and own_text is None:
            carried[own_key] = origin_text
    return carried


def _authored_locale_text(value: str | None, key: str) -> str | None:
    """Match locale resolution's rule that a missing key or key echo has no authored text."""
    return None if value is None or value == key else value


@pytest.fixture(scope="module", autouse=True)
def _flattened_edition_locale_catalogues(tmp_path_factory: pytest.TempPathFactory):
    """Keep each standalone full copy's labels equal to its materialised source text."""
    source_locales = bundled_path().parent / "locales"
    fixture_locales = tmp_path_factory.mktemp("edition-migration-locales") / "locales"
    shutil.copytree(source_locales / "es", fixture_locales / "es")
    editions = [
        materialise_edition(_BUNDLED / "modelos" / _PILOT, path.name)
        for path in sorted((_BUNDLED / "modelos" / _PILOT / "revisions").iterdir())
    ]
    manager = LocaleManager(src_dir=fixture_locales, locales_dir=fixture_locales)
    with override_locales_root(source_locales):
        catalogue = locale_map("es")
        carried: dict[str, str | None] = {}
        for edition in editions:
            if edition.label_origins is not None:
                carried.update(_carried_labels(edition, catalogue))
    if carried:
        manager.set_locale_values("es", carried)
    with override_locales_root(fixture_locales), pytest.MonkeyPatch.context() as monkeypatch:
        # The copied catalogue is immutable while this module runs. Reusing
        # its public lazy mapping avoids rescanning every shard for each key.
        monkeypatch.setattr(i18n_render, "locale_map", cache(i18n_render.locale_map))
        yield


def _load(root: Path, modelo_id: str) -> ModeloDefinition:
    return load_modelo_directory(root / "modelos" / modelo_id)


def _edition_dir(root: Path, modelo_id: str, revision_id: str) -> Path:
    return root / "modelos" / modelo_id / "revisions" / revision_id


def _stated_ids(edition_dir: Path) -> set[str]:
    ids: set[str] = set()
    for fragment in (edition_dir / "casillas").glob("*.toml"):
        for revision in parse_toml(fragment.read_text(encoding="utf-8"))["revisions"].values():
            ids.update(str(row["id"]) for row in revision["casillas"])
    return ids


def _blocks(text: str) -> tuple[str, list[str]]:
    starts = [match.start() for match in _ROW_HEADER.finditer(text)]
    bounds = [*starts, len(text)]
    return text[: starts[0]] if starts else text, [text[bounds[i] : bounds[i + 1]] for i in range(len(starts))]


def _row_block(edition_dir: Path, row_id: str) -> tuple[Path, str]:
    for fragment in sorted((edition_dir / "casillas").glob("*.toml")):
        for block in _blocks(fragment.read_text(encoding="utf-8"))[1]:
            if re.search(rf'^id = "{re.escape(row_id)}"$', block, re.MULTILINE):
                return fragment, block
    raise AssertionError(f"no casilla {row_id!r} under {edition_dir}")


def _drop_row(edition_dir: Path, row_id: str) -> None:
    fragment, block = _row_block(edition_dir, row_id)
    text = fragment.read_text(encoding="utf-8").replace(block, "")
    if _ROW_HEADER.search(text):
        fragment.write_text(text, encoding="utf-8", newline="\n")
    else:
        fragment.unlink()


def _kinds(outcome: MigrationOutcome) -> list[tuple[RoundTripFindingKind, str | None]]:
    assert outcome.report is not None
    return [(finding.kind, finding.revision_id) for finding in outcome.report.findings]


def _unexpected(outcome: MigrationOutcome) -> list[tuple[RoundTripFindingKind, str | None]]:
    """Every gate finding except those the module docstring accounts for; a Spanish label change is never one."""
    assert outcome.report is not None
    for finding in outcome.report.findings:
        if finding.kind is RoundTripFindingKind.LOCALIZATION:
            assert "in 'es'" not in finding.detail, finding.detail
            assert "key chain" not in finding.detail, finding.detail
    return [(kind, revision) for kind, revision in _kinds(outcome) if kind not in _EXPECTED_KINDS]


@pytest.fixture(scope="module")
def registry_copy(tmp_path_factory: pytest.TempPathFactory) -> Callable[[Path, str], Path]:
    """Hand out an independent copy of one canonical input tree per modelo.

    ``_build_registry`` re-materialises every edition of a modelo out of the
    bundled corpus, and its output is a pure function of the modelo id, so the
    module would otherwise pay for the same materialized tree repeatedly.

    Every consumer still receives its own directory, because these tests plant
    defects in the tree they are given.
    """
    canonical: dict[str, Path] = {}

    def copy(destination: Path, modelo_id: str) -> Path:
        source = canonical.get(modelo_id)
        if source is None:
            source = _build_registry(tmp_path_factory.mktemp(f"canonical-{modelo_id}"), modelo_id)
            canonical[modelo_id] = source
        root = destination / "registry" / "aeat"
        root.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, root)
        return root

    return copy


@pytest.fixture(scope="module")
def pilot_input(registry_copy: Callable[[Path, str], Path], tmp_path_factory: pytest.TempPathFactory) -> Path:
    return registry_copy(tmp_path_factory.mktemp("pilot-input"), _PILOT)


@pytest.fixture(scope="module")
def pilot(
    pilot_input: Path,
    registry_copy: Callable[[Path, str], Path],
    tmp_path_factory: pytest.TempPathFactory,
) -> MigrationOutcome:
    isolated = registry_copy(tmp_path_factory.mktemp("pilot-live"), _PILOT)
    return migrate_modelo(
        registry_root=isolated,
        modelo_id=_PILOT,
        work_dir=tmp_path_factory.mktemp("pilot-work") / "run",
        apply=True,
    )


@pytest.fixture(scope="module")
def pilot_before(pilot_input: Path) -> ModeloDefinition:
    return _load(pilot_input, _PILOT)


def _delta_editions(outcome: MigrationOutcome) -> list[EditionPlan]:
    return [edition for edition in outcome.plan.editions if edition.is_delta]


def _last_edition(outcome: MigrationOutcome) -> EditionPlan:
    """The latest edition, which no other edition inherits from, so a plant in it touches nothing downstream."""
    edition = outcome.plan.editions[-1]
    assert edition.is_delta, edition
    return edition


def test_the_pilot_migrates_every_successor_edition_in_merge_order(
    pilot: MigrationOutcome, pilot_before: ModeloDefinition, pilot_input: Path
) -> None:
    successors = {str(revision.id) for revision in ordered_revisions(pilot_before)[1:]}
    assert successors
    assert {edition.revision_id for edition in _delta_editions(pilot)} == successors
    assert not [edition for edition in pilot.plan.editions if edition.basis is PredecessorBasis.BLOCKED]

    # Typed content, merge order and export bytes round-trip for every edition.
    # A storage baseline is not a temporal or legal predecessor, so it does not
    # disable the existing export scenarios.
    assert _unexpected(pilot) == []
    unchecked = [
        revision
        for kind, revision in _kinds(pilot)
        if kind is RoundTripFindingKind.EXPORT_UNCHECKED and revision is not None
    ]
    assert unchecked == []
    assert pilot.applied
    assert pilot.source_status == "applied"
    assert pilot.publication_readiness_findings == ()
    assert pilot.publication_readiness_status == "not_checked"
    assert pilot.publication_execution_status == "not_performed"
    assert pilot.staged_registry is not None
    assert {str(r.id) for r in _load(pilot_input, _PILOT).revisions.values() if r.predecessor is not None} == set()

    staged = _load(pilot.staged_registry, _PILOT)
    for edition in _delta_editions(pilot):
        assert edition.inherited_ids, edition.revision_id
        edition_dir = _edition_dir(pilot.staged_registry, _PILOT, edition.revision_id)
        assert not set(edition.inherited_ids) & _stated_ids(edition_dir)
        revision = staged.revisions[edition.revision_id]
        assert revision.predecessor is None
        assert str(revision.casilla_storage_baseline) == str(edition.predecessor)
        assert revision.reviewed_against == edition.reviewed_against
        # The loader marks exactly the rows the plan inherits, so the screen and
        # every other consumer see the same split the migration wrote.
        assert {casilla.id for casilla in revision.casillas if casilla.inherited_from is not None} == set(
            edition.inherited_ids
        )
        before = [casilla.id for casilla in pilot_before.revisions[edition.revision_id].casillas]
        after = [casilla.id for casilla in revision.casillas]
        assert before == after


def test_the_migrated_pilot_is_minimal_where_the_unmigrated_one_is_not(pilot: MigrationOutcome) -> None:
    """The independent assessor sees duplication before conversion and none after it."""
    assert pilot.staged_registry is not None
    assert pilot.before_assessment is not None
    assert pilot.after_assessment is not None
    assert pilot.before_assessment.unresolved_duplication
    assert not pilot.before_assessment.minimal
    assert pilot.after_assessment.unresolved_duplication == ()
    assert pilot.after_assessment.minimal


def test_references_beyond_the_default_are_stated_as_additions(
    pilot: MigrationOutcome, pilot_before: ModeloDefinition
) -> None:
    """A row citing the edition default and more states only the rest, and still loads as it did."""
    assert pilot.staged_registry is not None
    staged = _load(pilot.staged_registry, _PILOT)
    checked = 0
    for edition in pilot.plan.editions:
        edition_dir = _edition_dir(pilot.staged_registry, _PILOT, edition.revision_id)
        before = {casilla.id: casilla for casilla in pilot_before.revisions[edition.revision_id].casillas}
        after = {casilla.id: casilla for casilla in staged.revisions[edition.revision_id].casillas}
        for fragment in sorted((edition_dir / "casillas").glob("*.toml")):
            for revision in parse_toml(fragment.read_text(encoding="utf-8"))["revisions"].values():
                for row in revision["casillas"]:
                    if "additional_source_refs" not in row:
                        continue
                    assert "source_refs" not in row
                    assert edition.source_default is not None
                    expected = tuple(dict.fromkeys((*edition.source_default, *row["additional_source_refs"])))
                    assert tuple(after[row["id"]].source_refs) == expected == tuple(before[row["id"]].source_refs)
                    checked += 1
    assert checked, "no row was lifted to additions, so the additions path was never exercised"


def test_a_row_stating_only_a_lineage_claim_moves_to_the_canonical_carrier(
    pilot: MigrationOutcome, pilot_before: ModeloDefinition
) -> None:
    """Continuity-only differences survive without pinning the complete casilla payload."""
    assert pilot.staged_registry is not None
    found: tuple[EditionPlan, str] | None = None
    for edition in reversed(_delta_editions(pilot)):
        successor = pilot_before.revisions[edition.revision_id]
        predecessor = pilot_before.revisions[str(edition.predecessor)]
        by_lineage = {
            casilla.continuidad_id: casilla
            for casilla in predecessor.casillas
            if (casilla.continuidad_id is not None and casilla.continuidad_id)
        }
        for casilla in successor.casillas:
            inherited = by_lineage.get(casilla.continuidad_id)
            if inherited is None:
                continue
            differences = restatement_differences(casilla, successor, inherited, predecessor)
            if differences and set(differences) <= LINEAGE_CLAIM_FIELDS:
                found = (edition, str(casilla.id))
                break
        if found is not None:
            break
    assert found is not None, "no row differs from its inherited row by a lineage claim alone"
    edition, row_id = found
    assert row_id not in edition.stated_ids
    successor = pilot_before.revisions[edition.revision_id]
    original_row = next(casilla for casilla in successor.casillas if str(casilla.id) == row_id)

    def _override_selector_id(override: object) -> str:
        if not isinstance(override, Mapping):
            raise TypeError("casilla override must be a mapping")
        selector = override.get("selector")
        if not isinstance(selector, Mapping):
            raise TypeError("casilla override selector must be a mapping")
        selector_id = selector.get("id")
        if not isinstance(selector_id, str):
            raise TypeError("casilla override selector id must be text")
        return selector_id

    def _override_field_names(override: object) -> set[str]:
        if not isinstance(override, Mapping):
            raise TypeError("casilla override must be a mapping")
        fields = override.get("fields")
        if not isinstance(fields, Mapping):
            raise TypeError("casilla override fields must be a mapping")
        names: set[str] = set()
        for field_name in fields:
            if not isinstance(field_name, str):
                raise TypeError("casilla override field names must be text")
            names.add(field_name)
        return names

    matching_overrides = tuple(
        override for override in edition.casilla_overrides if _override_selector_id(override) == row_id
    )
    assert edition.lineage_attestations == ()
    assert len(matching_overrides) == 1
    (override,) = matching_overrides
    assert override["restate_provenance"] is True
    assert _override_field_names(override) >= set(LINEAGE_CLAIM_FIELDS) & set(original_row.model_fields_set)

    edition_dir = _edition_dir(pilot.staged_registry, _PILOT, edition.revision_id)
    authored_payload_fields = sum(
        len(row)
        for fragment in (edition_dir / "casillas").glob("*.toml")
        for revision in parse_toml(fragment.read_text(encoding="utf-8"))["revisions"].values()
        for row in revision["casillas"]
        if row["id"] == row_id
    )
    assert authored_payload_fields == 0
    hydrated = _load(pilot.staged_registry, _PILOT).revisions[edition.revision_id]
    hydrated_row = next(casilla for casilla in hydrated.casillas if str(casilla.id) == row_id)
    assert hydrated_row.continuidad_origin == original_row.continuidad_origin
    assert hydrated_row.continuidad_evidence == original_row.continuidad_evidence


def test_a_rerun_is_a_no_op_and_a_restated_default_is_lifted_without_changing_the_chain(
    pilot: MigrationOutcome, pilot_before: ModeloDefinition, tmp_path: Path
) -> None:
    assert pilot.staged_registry is not None
    again = migrate_modelo(registry_root=pilot.staged_registry, modelo_id=_PILOT, work_dir=tmp_path / "again")
    assert not again.changed
    assert again.staged_registry is None
    assert not (tmp_path / "again").exists()

    planted = shutil.copytree(pilot.staged_registry, tmp_path / "planted" / "registry" / "aeat")
    candidate: tuple[EditionPlan, str] | None = None
    for candidate_edition in reversed(pilot.plan.editions):
        source_default = candidate_edition.source_default
        if source_default is None or len(source_default) != 1:
            continue
        edition_dir = _edition_dir(planted, _PILOT, candidate_edition.revision_id)
        before_rows = {str(row.id): row for row in pilot_before.revisions[candidate_edition.revision_id].casillas}
        for row_id in candidate_edition.stated_ids:
            block = _row_block(edition_dir, row_id)[1]
            if (
                "\nsource_refs = " not in block
                and "additional_source_refs" not in block
                and tuple(before_rows[row_id].source_refs) == source_default
            ):
                candidate = candidate_edition, row_id
                break
        if candidate is not None:
            break
    assert candidate is not None, "no stated row resolves exactly to its edition's source default"
    edition, lifted_row = candidate
    assert edition.source_default is not None and len(edition.source_default) == 1
    edition_dir = _edition_dir(planted, _PILOT, edition.revision_id)
    fragment, block = _row_block(edition_dir, lifted_row)
    restated = block.replace(
        f'id = "{lifted_row}"\n',
        f'id = "{lifted_row}"\nsource_refs = ["{edition.source_default[0]}"]\n',
        1,
    )
    assert restated != block
    fragment.write_text(fragment.read_text(encoding="utf-8").replace(block, restated), encoding="utf-8", newline="\n")
    lifted = migrate_modelo(registry_root=planted, modelo_id=_PILOT, work_dir=tmp_path / "lifted")
    assert lifted.changed
    assert lifted.staged_registry is not None
    assert _unexpected(lifted) == []
    lifted_edition = next(item for item in lifted.plan.editions if item.revision_id == edition.revision_id)
    assert lifted_edition.basis is PredecessorBasis.LIFT_ONLY
    assert lifted_edition.lifted.row_source_refs == 1
    assert _row_block(edition_dir, lifted_row)[1] == restated
    assert (
        "\nsource_refs = "
        not in _row_block(_edition_dir(lifted.staged_registry, _PILOT, edition.revision_id), lifted_row)[1]
    )


def test_two_runs_over_one_tree_write_the_same_bytes(
    pilot: MigrationOutcome, pilot_input: Path, tmp_path: Path
) -> None:
    second = migrate_modelo(registry_root=pilot_input, modelo_id=_PILOT, work_dir=tmp_path / "second")
    assert pilot.staged_registry is not None and second.staged_registry is not None
    first_root, second_root = (root / "modelos" / _PILOT for root in (pilot.staged_registry, second.staged_registry))

    def tree(root: Path) -> dict[str, bytes]:
        return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}

    assert tree(first_root) == tree(second_root)
    assert second.plan == pilot.plan


def _lower_the_grade(edition_dir: Path) -> None:
    manifest = edition_dir / "revision.toml"
    text = manifest.read_text(encoding="utf-8")
    assert text.count('authority_grade = "filing"') == 1
    manifest.write_text(
        text.replace('authority_grade = "filing"', 'authority_grade = "applicability"'), encoding="utf-8", newline="\n"
    )


def test_a_lower_grade_successor_reuses_the_adjacent_storage_baseline(
    pilot: MigrationOutcome, pilot_input: Path, tmp_path: Path
) -> None:
    """Capability downgrade does not turn an otherwise exact storage delta into a root."""
    assert plan_migration(pilot_input / "modelos" / _PILOT, _load(pilot_input, _PILOT)).blocked_roots() == ()

    edition = _last_edition(pilot)
    planted = shutil.copytree(pilot_input, tmp_path / "registry" / "aeat")
    _lower_the_grade(_edition_dir(planted, _PILOT, edition.revision_id))

    plan = plan_migration(planted / "modelos" / _PILOT, _load(planted, _PILOT))
    changed = next(item for item in plan.editions if item.revision_id == edition.revision_id)
    assert changed.basis is PredecessorBasis.STORAGE
    assert changed.predecessor is not None
    assert changed.blocked == ()

    outcome = migrate_modelo(registry_root=planted, modelo_id=_PILOT, work_dir=tmp_path / "work")
    assert outcome.staged_registry is not None
    hydrated = _load(outcome.staged_registry, _PILOT).revisions[edition.revision_id]
    assert str(hydrated.authority_grade) == "applicability"


def test_unannotated_rows_do_not_block_and_a_changed_same_id_uses_a_storage_override(tmp_path: Path) -> None:
    modelo_dir = tmp_path / "modelos" / "999"
    modelo_dir.mkdir(parents=True)
    write_standard_manifest(modelo_dir, "Storage fixture")
    legal_ref = "ley-58-2003:art-29"

    def write_revision(revision_id: str, year: int, *, changed_number: str, insert_local: bool = False) -> None:
        revision_dir = modelo_dir / "revisions" / revision_id
        (revision_dir / "casillas").mkdir(parents=True)
        (revision_dir / "revision.toml").write_text(
            f'[revisions."{revision_id}"]\nid = "{revision_id}"\nvalid_from = {year}-01-01\n'
            f'valid_to = {year}-12-31\nperiod_selector = {{ years = [{year}], periods = ["0A"] }}\n'
            f'orden_aplicabilidad = ["{legal_ref}"]\nlegal_refs = ["{legal_ref}"]\nsource_refs = ["aeat-manual"]\n',
            encoding="utf-8",
            newline="\n",
        )
        local = (
            f'[[revisions."{revision_id}".casillas]]\nid = "0003"\nnumber = "3"\n'
            f'section = ["liquidacion"]\nlegal_refs = ["{legal_ref}"]\nsource_refs = ["aeat-manual"]\n\n'
            if insert_local
            else ""
        )
        rows = (
            f'[[revisions."{revision_id}".casillas]]\nid = "0001"\nnumber = "{changed_number}"\n'
            f'section = ["liquidacion"]\nlegal_refs = ["{legal_ref}"]\nsource_refs = ["aeat-manual"]\n'
            + (
                f'constraints = {{ min_value = "1", max_value = "9", legal_refs = ["{legal_ref}"], '
                'source_refs = ["aeat-manual"] }\n\n'
                if revision_id == _SECOND
                else f'constraints = {{ max_value = "9", legal_refs = ["{legal_ref}"], '
                'source_refs = ["aeat-manual"] }\n\n'
            )
            + f"{local}"
            f'[[revisions."{revision_id}".casillas]]\nid = "0002"\nnumber = "2"\n'
            f'section = ["liquidacion"]\nlegal_refs = ["{legal_ref}"]\nsource_refs = ["aeat-manual"]\n'
        )
        (revision_dir / "casillas" / "c0001__c0002.toml").write_text(rows, encoding="utf-8", newline="\n")

    write_revision(_SECOND, _SECOND_YEAR, changed_number="1")
    write_revision(_THIRD, _THIRD_YEAR, changed_number="11", insert_local=True)
    plan = plan_migration(modelo_dir, load_modelo_directory(modelo_dir))

    successor = next(item for item in plan.editions if item.revision_id == _THIRD)
    assert successor.blocked == ()
    assert successor.stated_ids == ("0003",)
    assert successor.inherited_ids == ("0002",)
    assert successor.casilla_overrides == (
        {
            "selector": {"revision": _SECOND, "id": "0001"},
            "fields": {"number": "11"},
            "removed_fields": ["constraints.min_value"],
        },
    )
    assert successor.casilla_positions == ({"id": "0003", "position": 1},)


def test_a_constraints_override_never_leaves_both_source_reference_forms(tmp_path: Path) -> None:
    """A stored constraints ``source_refs`` is removed when the override states additions.

    The predecessor has no edition default, so its constraints store their
    references whole; the successor declares a default and states its
    constraints as additions to it. The override is computed against the
    baseline lifted to the successor's default, which already reads as
    additions, while the loader patches the stored table: without removing the
    stored ``source_refs`` the patched table states both forms and the loader
    refuses it, which blocked the edition as a failed transformation.
    """
    registry = tmp_path / "registry"
    modelo_dir = registry / "modelos" / "999"
    modelo_dir.mkdir(parents=True)
    write_standard_manifest(modelo_dir, "Constraints source fixture")
    legal_ref = "ley-58-2003:art-29"

    def write_revision(revision_id: str, year: int, *, number: str, default: str, constraint_sources: str) -> None:
        revision_dir = modelo_dir / "revisions" / revision_id
        (revision_dir / "casillas").mkdir(parents=True)
        (revision_dir / "revision.toml").write_text(
            f'[revisions."{revision_id}"]\nid = "{revision_id}"\nvalid_from = {year}-01-01\n'
            f'valid_to = {year}-12-31\nperiod_selector = {{ years = [{year}], periods = ["0A"] }}\n'
            f'orden_aplicabilidad = ["{legal_ref}"]\nlegal_refs = ["{legal_ref}"]\nsource_refs = ["aeat-manual"]\n'
            f"{default}",
            encoding="utf-8",
            newline="\n",
        )
        # The row cites a reference no other table opens with, so the predecessor
        # derives no default and stores its constraints references whole.
        (revision_dir / "casillas" / "c0001.toml").write_text(
            f'[[revisions."{revision_id}".casillas]]\nid = "0001"\nnumber = "{number}"\n'
            f'section = ["liquidacion"]\nsource_refs = ["aeat-procedure"]\n'
            f'constraints = {{ max_value = "9", {constraint_sources} }}\n',
            encoding="utf-8",
            newline="\n",
        )

    write_revision(
        _SECOND, _SECOND_YEAR, number="1", default="", constraint_sources='source_refs = ["aeat-manual", "aeat-form"]'
    )
    write_revision(
        _THIRD,
        _THIRD_YEAR,
        number="11",
        default='casilla_source_refs = ["aeat-manual"]\n',
        constraint_sources='additional_source_refs = ["aeat-design"]',
    )
    definition = load_modelo_directory(modelo_dir)

    plan = plan_migration(modelo_dir, definition)

    successor = next(item for item in plan.editions if item.revision_id == _THIRD)
    assert successor.blocked == (), successor.blocked_detail
    (override,) = successor.casilla_overrides
    assert override["fields"] == {"number": "11", "constraints": {"additional_source_refs": ["aeat-design"]}}
    assert override["removed_fields"] == ["constraints.source_refs"]

    outcome = migrate_modelo(registry_root=registry, modelo_id="999", work_dir=tmp_path / "work")

    assert outcome.source_findings == ()
    assert outcome.staged_registry is not None
    staged = _load(outcome.staged_registry, "999").revisions[_THIRD].casillas[0]
    loaded = definition.revisions[_THIRD].casillas[0]
    assert staged.constraints == loaded.constraints
    assert loaded.constraints is not None
    assert tuple(loaded.constraints.source_refs) == ("aeat-manual", "aeat-design")


def test_storage_baseline_removes_lineage_members_without_asserting_legal_predecessor(
    tmp_path: Path, registry_copy: Callable[[Path, str], Path]
) -> None:
    registry = registry_copy(tmp_path / "target", "345")
    before = _load(registry, "345")

    outcome = migrate_modelo(registry_root=registry, modelo_id="345", work_dir=tmp_path / "work")

    assert outcome.staged_registry is not None
    after = _load(outcome.staged_registry, "345")
    assert assess_migration_state(outcome.staged_registry / "modelos" / "345").minimal
    for revision_id, revision in before.revisions.items():
        assert [str(row.id) for row in after.revisions[revision_id].casillas] == [
            str(row.id) for row in revision.casillas
        ]
    *_, previous, newest = authored_revisions("345")
    successor = after.revisions[str(newest.id)]
    assert successor.predecessor is None
    assert str(successor.casilla_storage_baseline) == str(previous.id)


def _semantic_withdrawal_fixture(root: Path) -> Path:
    modelo_dir = root / "modelos" / "999"
    modelo_dir.mkdir(parents=True)
    write_standard_manifest(modelo_dir, "Semantic withdrawal fixture")
    legal_ref = "ley-58-2003:art-29"

    def write_revision(
        revision_id: str,
        year: int,
        *,
        include_second: bool = True,
    ) -> None:
        revision_dir = modelo_dir / "revisions" / revision_id
        (revision_dir / "casillas").mkdir(parents=True)
        (revision_dir / "revision.toml").write_text(
            f'[revisions."{revision_id}"]\nid = "{revision_id}"\nvalid_from = {year}-01-01\n'
            f'valid_to = {year}-12-31\nperiod_selector = {{ years = [{year}], periods = ["0A"] }}\n'
            f'orden_aplicabilidad = ["{legal_ref}"]\nlegal_refs = ["{legal_ref}"]\n'
            'source_refs = ["aeat-manual"]\n',
            encoding="utf-8",
            newline="\n",
        )
        rows = (
            f'[[revisions."{revision_id}".casillas]]\nid = "0001"\nnumber = "1"\n'
            f'continuidad_id = "fixture-kept"\nsection = ["liquidacion"]\nlegal_refs = ["{legal_ref}"]\n'
            'source_refs = ["aeat-manual"]\n'
        )
        if include_second:
            rows += (
                f'\n[[revisions."{revision_id}".casillas]]\nid = "0002"\nnumber = "2"\n'
                f'continuidad_id = "fixture-withdrawn"\nsection = ["liquidacion"]\nlegal_refs = ["{legal_ref}"]\n'
                'source_refs = ["aeat-manual"]\n'
            )
        (revision_dir / "casillas" / "c0001__c0002.toml").write_text(rows, encoding="utf-8", newline="\n")

    write_revision(_FIRST, _FIRST_YEAR)
    write_revision(_SECOND, _SECOND_YEAR, include_second=False)
    write_revision(_THIRD, _THIRD_YEAR, include_second=False)
    return root


def test_semantic_predecessor_withdrawal_without_retirement_is_refused(tmp_path: Path) -> None:
    registry = _semantic_withdrawal_fixture(tmp_path / "registry")
    definition = _load(registry, "999")
    source = read_edition(registry / "modelos" / "999", _SECOND)
    predecessor: dict[str, object] = {
        "id": "0002",
        "number": "2",
        "continuidad_id": "fixture-withdrawn",
        "legal_refs": ["ley-58-2003:art-29"],
        "source_refs": ["aeat-manual"],
    }

    causes, *_ = choose_drops(
        definition=definition,
        revision_id=_SECOND,
        predecessor=_FIRST,
        inherited=[Placed(predecessor, _FIRST)],
        full_rows=[],
        lifts={},
        source=source,
        defaults=Defaults(source_refs=None, orden=()),
        storage_only=False,
    )

    assert causes == [BlockedCause.UNRETIRED_WITHDRAWAL]


def test_blocked_semantic_edition_remains_readable_for_independent_later_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = _semantic_withdrawal_fixture(tmp_path / "registry")
    definition = _load(registry, "999")

    from .. import edition_delta_planning_predecessor as predecessor_policy

    original = predecessor_policy.choose_predecessor

    def semantic_middle(
        position: int,
        revisions: Sequence[ModeloRevision],
        source: EditionSource,
        *,
        reconsider_technical_roots: bool = False,
    ) -> tuple[str | None, PredecessorBasis, list[BlockedCause]]:
        if position == 1:
            return _FIRST, PredecessorBasis.DECLARED, []
        return original(position, revisions, source, reconsider_technical_roots=reconsider_technical_roots)

    monkeypatch.setattr(predecessor_policy, "choose_predecessor", semantic_middle)

    plan = plan_migration(registry / "modelos" / "999", definition)

    middle = next(edition for edition in plan.editions if edition.revision_id == _SECOND)
    later = next(edition for edition in plan.editions if edition.revision_id == _THIRD)
    assert middle.blocked == (BlockedCause.UNRETIRED_WITHDRAWAL,)
    assert middle.basis is PredecessorBasis.BLOCKED
    assert later.blocked == ()
    assert later.is_delta
    assert later.dependencies == (_SECOND,)


def _rewrite_row_sources(edition_dir: Path, sources: list[list[str]]) -> None:
    """Give the edition's rows, in fragment order, the given row-level ``source_refs``; constraints are untouched."""
    remaining = iter(sources)
    for fragment in sorted((edition_dir / "casillas").glob("*.toml")):
        preamble, blocks = _blocks(fragment.read_text(encoding="utf-8"))
        rewritten = []
        for block in blocks:
            header_end = block.index("\n") + 1
            row_end = block.find("\n[", header_end)
            row_part = block[: row_end + 1] if row_end >= 0 else block
            refs = ", ".join(f'"{ref}"' for ref in next(remaining))
            replaced, count = _ROW_SOURCE_LINE.subn(f"source_refs = [{refs}]\n", row_part, count=1)
            assert count == 1, block
            rewritten.append(replaced + block[len(row_part) :])
        fragment.write_text(preamble + "".join(rewritten), encoding="utf-8", newline="\n")
    assert next(remaining, None) is None


def test_the_default_is_the_leading_run_most_rows_open_with_and_a_tie_withholds_it(
    pilot: MigrationOutcome, pilot_before: ModeloDefinition, pilot_input: Path, tmp_path: Path
) -> None:
    first = pilot.plan.editions[0]
    rows = [tuple(casilla.source_refs) for casilla in pilot_before.revisions[first.revision_id].casillas]
    openers = Counter(refs[0] for refs in rows)
    ((top, top_count), (runner_up, runner_count)) = openers.most_common(2)
    assert top_count > runner_count
    longer = Counter(refs[:2] for refs in rows if len(refs) > 1 and refs[0] == top)
    assert not longer or longer.most_common(1)[0][1] < top_count
    assert first.source_default == (top,)
    assert first.lifted.row_source_refs > 0

    # Half the rows opening with one reference and half with another is a tie:
    # no run opens more rows than the other, so no default is declared at all.
    # An odd row count leaves one row over; a third opener on it keeps the tie.
    paired = len(rows) - len(rows) % 2
    tie = [[top] if index % 2 == 0 else [runner_up] for index in range(paired)]
    if paired < len(rows):
        cited = {ref for refs in rows for ref in refs} | set(pilot_before.revisions[first.revision_id].source_refs)
        tie.append([sorted(cited - {top, runner_up})[0]])
    planted = shutil.copytree(pilot_input, tmp_path / "registry" / "aeat")
    _rewrite_row_sources(_edition_dir(planted, _PILOT, first.revision_id), tie)

    plan = plan_migration(planted / "modelos" / _PILOT, _load(planted, _PILOT))

    tied = plan.editions[0]
    assert tied.source_default is None
    assert tied.source_default_withheld is not None and "tie" in tied.source_default_withheld
    assert tied.lifted.row_source_refs == 0


def test_apply_publishes_a_modelo_whose_proof_is_clean(
    tmp_path: Path, registry_copy: Callable[[Path, str], Path]
) -> None:
    registry = registry_copy(tmp_path / "target", _NO_EXPORT_SURFACE)
    before = _load(registry, _NO_EXPORT_SURFACE)
    assert not any(revision.export_layouts for revision in before.revisions.values())
    assert len(before.revisions) > 1, "the clean publication fixture must exercise inheritance"
    modelo_dir = registry / "modelos" / _NO_EXPORT_SURFACE
    before_files = {
        path.relative_to(modelo_dir).as_posix(): path.read_bytes() for path in modelo_dir.rglob("*") if path.is_file()
    }
    pristine = shutil.copytree(registry, tmp_path / "pristine" / "registry" / "aeat")

    outcome = migrate_modelo(
        registry_root=registry, modelo_id=_NO_EXPORT_SURFACE, work_dir=tmp_path / "work", apply=True
    )

    assert outcome.report is not None and outcome.report.findings == ()
    assert outcome.applied
    assert outcome.changed
    assert before_files != {
        path.relative_to(modelo_dir).as_posix(): path.read_bytes() for path in modelo_dir.rglob("*") if path.is_file()
    }, "the clean proof must publish an actual source transformation"
    published = _load(registry, _NO_EXPORT_SURFACE)
    assert {str(r.id): r.predecessor for r in published.revisions.values()} == {
        str(edition.revision_id): None for edition in outcome.plan.editions
    }
    storage_baselines = {
        str(revision.id): str(revision.casilla_storage_baseline)
        if (revision.casilla_storage_baseline is not None and revision.casilla_storage_baseline)
        else None
        for revision in published.revisions.values()
    }
    assert storage_baselines == {str(edition.revision_id): edition.predecessor for edition in outcome.plan.editions}
    report = edition_round_trip_report(
        live_registry_root=registry, reference_registry_root=pristine, modelo_id=_NO_EXPORT_SURFACE, export_scenarios={}
    )
    assert report.findings == ()


def test_invalid_staged_candidate_leaves_the_live_modelo_byte_identical(
    tmp_path: Path,
    registry_copy: Callable[[Path, str], Path],
) -> None:
    registry = registry_copy(tmp_path / "target", _PILOT)
    modelo_dir = registry / "modelos" / _PILOT
    before = {
        path.relative_to(modelo_dir).as_posix(): path.read_bytes() for path in modelo_dir.rglob("*") if path.is_file()
    }

    staged = shutil.copytree(registry, tmp_path / "staged" / "registry" / "aeat")
    revision = sorted((staged / "modelos" / _PILOT / "revisions").iterdir())[1]
    manifest = revision / "revision.toml"
    original_manifest = manifest.read_text(encoding="utf-8")
    invalid_manifest, count = re.subn(
        r'(?m)^(\[revisions\.(?:"[^"\n]+"|[^\]\n]+)\]\s*)$',
        r'\1\npredecessor = "missing-revision"',
        original_manifest,
        count=1,
    )
    assert count == 1
    manifest.write_text(
        invalid_manifest,
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(RegistryError, match="missing-revision"):
        validate_staged_modelo(staged_root=staged, modelo_id=_PILOT)

    assert before == {
        path.relative_to(modelo_dir).as_posix(): path.read_bytes() for path in modelo_dir.rglob("*") if path.is_file()
    }


def test_the_command_line_renders_every_successors_export_bytes_from_the_canonical_scenarios(
    pilot_before: ModeloDefinition,
    tmp_path: Path,
    registry_copy: Callable[[Path, str], Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A dry run reads the declared scenarios, so every successor's bytes are compared and the proof is clean.

    The editions are read from the unmigrated definition, not from the run.
    Every one of them has an export surface, so each needs a scenario, except
    those declared only to read filed returns by, from which nothing is
    rendered.
    """
    editions = ordered_revisions(pilot_before)
    assert all(revision.export_layouts for revision in editions)
    read_only = {str(r.id) for r in editions if r.authority_grade is RegistryAuthorityGrade.APPLICABILITY}
    assert read_only
    assert set(edition_export_scenarios(_PILOT)) == {str(r.id) for r in editions} - read_only
    registry = registry_copy(tmp_path / "input", _PILOT)

    exit_code = main(["--registry-root", str(registry), "--modelo", _PILOT, "--work-dir", str(tmp_path / "work")])

    output = capsys.readouterr().out
    (summary,) = [line for line in output.splitlines() if line.startswith("summary ")]
    (persisted_line,) = [line for line in output.splitlines() if line.startswith("report persisted to ")]
    persisted = Path(persisted_line.removeprefix("report persisted to "))
    assert exit_code == 0, output
    assert " equivalence_status=passed " in summary, output
    assert " minimality_status=passed " in summary, output
    assert " source_status=accepted " in summary, output
    # This source-only proof found no publication-readiness failure; it does not
    # claim to have performed the separate authority publication assessment.
    assert " publication_readiness_status=not_checked " in summary, output
    assert " publication_execution_status=not_performed " in summary, output
    assert " applied=False " in summary, output
    assert persisted.is_relative_to((development_log_root() / "logs" / "audit-runs").resolve())
    assert persisted.is_file()
    assert "summary changed=True" in persisted.read_text(encoding="utf-8")
    assert not persisted.is_relative_to((tmp_path / "work").resolve())
    assert {str(r.id) for r in _load(registry, _PILOT).revisions.values() if r.predecessor is not None} == set()


def test_work_directory_must_not_be_inside_the_registry_root(
    tmp_path: Path, registry_copy: Callable[[Path, str], Path]
) -> None:
    registry = registry_copy(tmp_path / "target", _NO_EXPORT_SURFACE)
    work_dir = registry / "migration-work"

    with pytest.raises(RegistryError, match="inside registry root"):
        migrate_modelo(registry_root=registry, modelo_id=_NO_EXPORT_SURFACE, work_dir=work_dir)

    assert not work_dir.exists()


def test_work_directory_must_not_be_inside_the_production_source_tree(
    tmp_path: Path, registry_copy: Callable[[Path, str], Path]
) -> None:
    registry = registry_copy(tmp_path / "target", _NO_EXPORT_SURFACE)
    work_dir = REPO_ROOT / "src" / f".edition-delta-migration-test-work-{tmp_path.name}"

    assert not work_dir.exists()
    with pytest.raises(RegistryError, match="inside production source tree"):
        migrate_modelo(registry_root=registry, modelo_id=_NO_EXPORT_SURFACE, work_dir=work_dir)

    assert not work_dir.exists()


def test_work_directory_must_not_exist_before_migration(
    tmp_path: Path, registry_copy: Callable[[Path, str], Path]
) -> None:
    registry = registry_copy(tmp_path / "target", _NO_EXPORT_SURFACE)
    work_dir = tmp_path / "existing-work"
    work_dir.mkdir()

    with pytest.raises(RegistryError, match="already exists"):
        migrate_modelo(registry_root=registry, modelo_id=_NO_EXPORT_SURFACE, work_dir=work_dir)


def test_migration_reports_use_unique_logs_runs_and_not_the_scratch_directory(tmp_path: Path) -> None:
    outcome = MigrationOutcome(
        plan=MigrationPlan(
            modelo_id="303",
            editions=(),
            already_delta_authored=False,
        ),
        staged_registry=None,
        report=None,
        applied=False,
        changed=False,
    )

    first = persist_migration_report(tmp_path, outcome, ("migration", "first"))
    second = persist_migration_report(tmp_path, outcome, ("migration", "second"))

    logs_root = (tmp_path / "logs" / "audit-runs").resolve()
    assert first.is_relative_to(logs_root)
    assert second.is_relative_to(logs_root)
    assert first != second
    assert first.name == "report.md"
    assert second.name == "report.md"
    assert first.read_text(encoding="utf-8").startswith("command: migration first")
    assert second.read_text(encoding="utf-8").startswith("command: migration second")
    machine = json.loads((first.parent / "report.json").read_text(encoding="utf-8"))
    assert machine["outcomes"]["completed"] == []
    assert machine["outcomes"]["unchanged"] == []
    assert machine["outcomes"]["blocked"] == {}
    assert not machine["outcomes"]["complete"]
    assert machine["outcomes"]["equivalence"] == "passed"
    assert machine["outcomes"]["minimality"] == "incomplete"
    assert machine["outcomes"]["application"] == "not_applied"
    assert machine["measurements"] == {"before": None, "after": None}
    assert first.parent != second.parent
