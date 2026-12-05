"""Development compiler for mutable registry authoring trees.

This is deliberately outside ``src/``.  It is the only place that turns TOML
sources into registry schema models; shipped runtime reads a published, digest-checked artifact.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date
from functools import lru_cache
from pathlib import Path

from cadrumo.core.directory_scan import scan_directory
from cadrumo.core.hashing import content_hash_hex
from cadrumo.core.identity.documents import SpanishTaxIdFormat
from cadrumo.domain.calculations.registry.errors import RegistryLoadError
from cadrumo.domain.calculations.registry.governed_fact_scope import (
    CandidateFactAuthority,
    governed_facts_in_scope,
    validating_governed_facts,
)
from cadrumo.domain.calculations.registry.modelo_localization import (
    ModeloLocalizationFieldKind,
    binding_locale_key,
    casilla_alias_locale_key,
    casilla_continuity_locale_key,
    casilla_occurrence_locale_key,
    construct_lineage_locale_key,
    construct_locale_key,
    modelo_locale_key,
    revision_locale_key,
)
from cadrumo.domain.calculations.registry.schema import ModeloDefinition
from cadrumo.domain.calculations.registry.schema_catalogues import (
    RegistryCatalogues,
    SociedadesAnnualManualCoverageCatalogue,
    SociedadesAnnualManualCoverageStatus,
)
from cadrumo.domain.calculations.registry.schema_references import LegalReference, SourceReference
from cadrumo.domain.calculations.registry.snapshot_globals import SupportedFilingYearsCatalogue

from .compiled_cache import (
    load_compiled_registry_cache,
    store_compiled_registry_cache,
)
from .fact_providers import compile_authored_fact_catalogue, compile_registered_fact_providers
from .identity import (
    RegistryIdentity,
    resolve_registry_identity,
    stamped_cache_key_tuples,
)
from .loader_cache import (
    ModeloSource,
    discover_modelo_sources,
    is_bundled_registry_root,
    registry_disk_cache_enabled,
    validate_modelo_directory_source,
)
from .loader_fingerprints import (
    collect_modelo_directory_fingerprints,
    collect_registry_tree_fingerprints,
    refresh_toml_fingerprint_after_load_error,
)
from .loader_materialisation import (
    RegistryPathFingerprints,
    load_catalogue_file_cached,
    load_modelo_directory_cached,
    load_modelo_manifest,
    load_modelo_revisions,
    refresh_modelo_directory_fingerprints_after_load_error,
    refresh_registry_tree_fingerprints_after_load_error,
    toml_fingerprint,
    validate_legal_directory,
)
from .revision_materialisation import materialise_revisions


def _authored_facts_fingerprint(facts_directory: Path) -> tuple[tuple[str, int, int], ...]:
    """Identify the authored facts on disk so a stale compile is never reused."""
    entries = []
    for path in sorted(facts_directory.glob("*.toml")):
        status = path.stat()
        entries.append((path.name, status.st_mtime_ns, status.st_size))
    return tuple(entries)


@lru_cache(maxsize=8)
def _authored_fact_authority(
    registry_root: str,
    fingerprint: tuple[tuple[str, int, int], ...],
) -> CandidateFactAuthority:
    del fingerprint
    root = Path(registry_root)
    return CandidateFactAuthority(
        compile_authored_fact_catalogue(root),
        load_shared_catalogues(root).require_supported_filing_years(),
    )


@contextmanager
def _modelo_facts_in_scope(modelo_directory: Path) -> Generator[None]:
    """Scope a modelo's validation to the governed facts authored beside it.

    A binding declares registry vocabulary -- an IVA rate tier, a cash-accounting
    treatment -- and validating it means checking that declaration against the
    governed facts. Those facts are the ones being compiled, not the ones the
    published artifact carries: reaching for the artifact here would make the
    compiler depend on the file it is about to replace, and would deadlock
    outright when the compile runs inside that artifact's own decode.

    A caller already inside a wider compilation keeps its scope. A tree with no
    authored facts leaves the scope unset, and a binding that declares governed
    vocabulary then refuses rather than falling back.
    """
    facts_directory = modelo_directory.parent.parent / "facts"
    if governed_facts_in_scope() is not None or not facts_directory.is_dir():
        yield
        return
    authority = _authored_fact_authority(
        str(modelo_directory.parent.parent),
        _authored_facts_fingerprint(facts_directory)
        + _authored_facts_fingerprint(modelo_directory.parent.parent / "legal"),
    )
    with validating_governed_facts(authority):
        yield


@contextmanager
def modelo_fact_scope(modelo_directory: Path) -> Generator[None]:
    """Expose the compiler's candidate-fact scope to authoring proofs.

    A migration that reconstructs typed members outside a complete modelo load
    must validate them against the mutable tree's governed facts, never the
    published authority it is preparing to replace.  This supported boundary
    keeps that policy in the compiler instead of duplicating fact discovery in
    each authoring tool.
    """
    with _modelo_facts_in_scope(modelo_directory.resolve()):
        yield


def load_modelo_declarations(directory: Path) -> dict[str, object]:
    """Read the canonical authored declaration tree, before inheritance.

    Representation-only migrations compare this tree on both sides so malformed
    semantic declarations remain visible without blocking lossless file packing.
    This is an authoring view, never a validated filing authority.
    """
    resolved = directory.resolve()
    validate_modelo_directory_source(resolved)
    manifest = load_modelo_manifest(resolved)
    revisions = load_modelo_revisions(resolved)
    if not revisions:
        raise RegistryLoadError(f"{resolved}: no revisions found in revisions/")
    return {**manifest, "revisions": revisions}


def load_modelo_directory(directory: Path, *, tax_id_format: SpanishTaxIdFormat | None = None) -> ModeloDefinition:
    """Compile one directory-mode modelo from its mutable TOML sources."""
    resolved = directory.resolve()
    if not resolved.is_dir():
        raise RegistryLoadError(f"{resolved}: modelo directory does not exist")
    if not (resolved / "manifest.toml").is_file():
        raise RegistryLoadError(f"{resolved}: missing manifest.toml")
    validate_modelo_directory_source(resolved)
    fingerprints = collect_modelo_directory_fingerprints(resolved)
    with _modelo_facts_in_scope(resolved):
        try:
            return load_modelo_directory_cached(str(resolved), fingerprints, tax_id_format)
        except RegistryLoadError as exc:
            refreshed = refresh_modelo_directory_fingerprints_after_load_error(resolved, exc)
            if refreshed == fingerprints:
                raise
            return load_modelo_directory_cached(str(resolved), refreshed, tax_id_format)


def load_modelo_source(source: ModeloSource, *, tax_id_format: SpanishTaxIdFormat | None = None) -> ModeloDefinition:
    """Compile one discovered mutable modelo source."""
    return load_modelo_directory(source.path, tax_id_format=tax_id_format)


def load_modelo_locale_key_projection(root: Path) -> frozenset[str]:
    """Read the committed Modelo structure and derive its locale-key universe.

    Locale inventory must remain available while the binding provider schema is
    being migrated (or when an unrelated binding row is malformed).  This
    projection therefore stops at the structural compiler boundary: it reads
    manifests and revision fragments, materialises only the casilla predecessor
    chain, and validates the identity-bearing arrays needed for localization.
    It never constructs a typed ``BindingDefinition`` or reads the shared
    catalogue, so binding validation cannot erase the Modelo key universe.

    The projection is deliberately strict about localization structure.  A
    malformed or ambiguous modelo, revision, construct, casilla, or alias row
    raises ``RegistryLoadError`` rather than returning a partial key set.
    """
    resolved = root.resolve()
    sources = discover_modelo_sources(resolved / "modelos")
    if not sources:
        raise RegistryLoadError(f"{resolved / 'modelos'}: no modelo sources found")

    keys: set[str] = set()
    for source in sources:
        manifest = load_modelo_manifest(source.path)
        modelo_table = _raw_table(manifest.get("modelo"))
        if modelo_table is None:
            raise RegistryLoadError(f"{source.manifest_path}: missing [modelo] table")
        modelo_id = _required_identity(modelo_table.get("id"), f"{source.manifest_path}: [modelo].id")
        revisions = load_modelo_revisions(source.path)
        if not revisions:
            raise RegistryLoadError(f"{source.path}: no revisions found in revisions/")
        _validate_predecessor_references(source.path, revisions)
        materialisation = materialise_revisions(source.path, modelo_id, revisions)
        materialised = materialisation.revisions

        keys.add(modelo_locale_key(modelo_id, "title"))
        keys.add(modelo_locale_key(modelo_id, "official_name"))
        keys.update(_project_calculation_delta_locale_keys(manifest, source.manifest_path))
        for revision_id, raw_revision in materialised.items():
            revision_token = _required_identity(revision_id, f"{source.path}: revision id")
            revision_table = _raw_table(raw_revision)
            if revision_table is None:
                raise RegistryLoadError(f"{source.path}: revision {revision_token!r} must be a table")
            authored_revision_id = revision_table.get("id")
            if authored_revision_id is not None and authored_revision_id != revision_token:
                raise RegistryLoadError(
                    f"{source.path}: revision {revision_token!r} authored id {authored_revision_id!r} differs",
                )
            keys.add(revision_locale_key(modelo_id, revision_token))
            _project_revision_locale_keys(
                keys,
                modelo_id,
                revision_token,
                revision_table,
                source.path,
                label_origins=materialisation.text_origins.get(revision_id),
            )
    return frozenset(keys)


def _project_calculation_delta_locale_keys(manifest: Mapping[str, object], manifest_path: Path) -> Generator[str]:
    for delta in _raw_array(manifest, "simplified_provision_projection_deltas", str(manifest_path)):
        declaration = _raw_table(delta)
        if declaration is None:
            raise RegistryLoadError(f"{manifest_path}: calculation delta must be a table")
        yield _required_identity(declaration.get("evidence_label_key"), f"{manifest_path}: evidence_label_key")


def _raw_table(value: object) -> Mapping[str, object] | None:
    """Return a TOML table without coercing malformed values."""
    if not isinstance(value, Mapping):
        return None
    table: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            return None
        table[key] = item
    return table


def _required_identity(value: object, subject: str) -> str:
    """Require one non-blank string identity used in a locale key."""
    if not isinstance(value, str) or not value.strip():
        raise RegistryLoadError(f"{subject} must be a non-blank string")
    return value


def _raw_array(table: Mapping[str, object], field: str, subject: str) -> tuple[object, ...]:
    """Read one optional TOML array, treating absence as the schema default."""
    value = table.get(field, ())
    if not isinstance(value, tuple):
        raise RegistryLoadError(f"{subject}: {field!r} must be an array")
    return value


def _validate_predecessor_references(source_path: Path, revisions: Mapping[str, object]) -> None:
    """Reject predecessor shapes that would make inherited locale rows unknowable."""
    revision_ids = set(revisions)
    for revision_id, raw_revision in revisions.items():
        table = _raw_table(raw_revision)
        if table is None:
            raise RegistryLoadError(f"{source_path}: revision {revision_id!r} must be a table")
        predecessor = table.get("predecessor")
        if predecessor is None:
            continue
        if isinstance(predecessor, str):
            if predecessor not in revision_ids:
                raise RegistryLoadError(
                    f"{source_path}: revision {revision_id!r} declares unknown predecessor {predecessor!r}",
                )
            continue
        if isinstance(predecessor, Mapping) and set(predecessor) == {"none"}:
            continue
        raise RegistryLoadError(
            f"{source_path}: revision {revision_id!r} predecessor must name a sibling or declare none",
        )


def _project_revision_locale_keys(
    keys: set[str],
    modelo_id: str,
    revision_id: str,
    revision: Mapping[str, object],
    source_path: Path,
    *,
    label_origins: Sequence[str | None] | None = None,
) -> None:
    """Project construct, casilla, and alias identities from one raw revision.

    An inherited casilla has no occurrence key of its own: its text lives
    under the edition that stated it (label_origins) or its lineage key,
    so emitting one would invite a restatement of inherited text.
    """
    _project_binding_locale_keys(keys, modelo_id, revision_id, revision, source_path)
    _project_construct_locale_keys(keys, modelo_id, revision_id, revision, source_path)
    _project_casilla_locale_keys(
        keys,
        modelo_id,
        revision_id,
        revision,
        source_path,
        label_origins=label_origins,
    )


def _project_binding_locale_keys(
    keys: set[str],
    modelo_id: str,
    revision_id: str,
    revision: Mapping[str, object],
    source_path: Path,
) -> None:
    bindings = _raw_array(revision, "bindings", f"{source_path}: revision {revision_id!r}")
    for index, raw_binding in enumerate(bindings):
        subject = f"{source_path}: revision {revision_id!r} binding[{index}]"
        binding = _raw_table(raw_binding)
        if binding is None:
            raise RegistryLoadError(f"{subject} must be a table")
        binding_id = _required_identity(binding.get("id"), f"{subject}.id")
        keys.update(binding_locale_key(modelo_id, binding_id, field) for field in ("label", "help", "box_number"))


def _project_construct_locale_keys(
    keys: set[str],
    modelo_id: str,
    revision_id: str,
    revision: Mapping[str, object],
    source_path: Path,
) -> None:
    constructs = _raw_array(revision, "constructs", f"{source_path}: revision {revision_id!r}")
    seen_construct_ids: set[str] = set()
    for index, raw_construct in enumerate(constructs):
        subject = f"{source_path}: revision {revision_id!r} construct[{index}]"
        construct = _raw_table(raw_construct)
        if construct is None:
            raise RegistryLoadError(f"{subject} must be a table")
        construct_id = _required_identity(construct.get("id"), f"{subject}.id")
        if construct_id in seen_construct_ids:
            raise RegistryLoadError(f"{subject}: duplicate construct id {construct_id!r}")
        seen_construct_ids.add(construct_id)
        keys.add(construct_locale_key(modelo_id, revision_id, construct_id))
        keys.add(construct_lineage_locale_key(modelo_id, construct_id))


def _project_casilla_locale_keys(
    keys: set[str],
    modelo_id: str,
    revision_id: str,
    revision: Mapping[str, object],
    source_path: Path,
    *,
    label_origins: Sequence[str | None] | None = None,
) -> None:
    casillas = _raw_array(revision, "casillas", f"{source_path}: revision {revision_id!r}")
    seen_casilla_ids: set[str] = set()
    for index, raw_casilla in enumerate(casillas):
        subject = f"{source_path}: revision {revision_id!r} casilla[{index}]"
        casilla = _raw_table(raw_casilla)
        if casilla is None:
            raise RegistryLoadError(f"{subject} must be a table")
        casilla_id = _required_identity(casilla.get("id"), f"{subject}.id")
        if casilla_id in seen_casilla_ids:
            raise RegistryLoadError(f"{subject}: duplicate casilla id {casilla_id!r}")
        seen_casilla_ids.add(casilla_id)
        _project_one_casilla_locale_keys(
            keys,
            modelo_id,
            revision_id,
            casilla,
            casilla_id,
            subject,
            inherited=label_origins is not None and label_origins[index] is not None,
        )


def _project_one_casilla_locale_keys(
    keys: set[str],
    modelo_id: str,
    revision_id: str,
    casilla: Mapping[str, object],
    casilla_id: str,
    subject: str,
    *,
    inherited: bool,
) -> None:
    localization_keys = (
        []
        if inherited
        else [casilla_occurrence_locale_key(modelo_id, revision_id, casilla_id, ModeloLocalizationFieldKind.LABEL)]
    )
    if "continuidad_id" in casilla:
        continuidad_id = _required_identity(casilla["continuidad_id"], f"{subject}.continuidad_id")
        localization_keys.append(
            casilla_continuity_locale_key(modelo_id, continuidad_id, ModeloLocalizationFieldKind.LABEL),
        )
    for localization_key in localization_keys:
        keys.add(localization_key)
        keys.add(f"{localization_key.removesuffix('.label')}.help")

    aliases = _raw_array(casilla, "aliases", subject)
    for alias_index, raw_alias in enumerate(aliases):
        if _raw_table(raw_alias) is None:
            raise RegistryLoadError(f"{subject} alias[{alias_index}] must be a table")
        keys.add(casilla_alias_locale_key(modelo_id, revision_id, casilla_id, str(alias_index)))


def load_catalogue_file(path: Path) -> RegistryCatalogues:
    """Compile one mutable shared catalogue TOML file."""
    resolved = path.resolve()
    fingerprint = toml_fingerprint(resolved)
    try:
        return load_catalogue_file_cached(str(resolved), fingerprint[1], fingerprint[2], fingerprint[3])
    except RegistryLoadError as exc:
        refreshed = refresh_toml_fingerprint_after_load_error(resolved, exc)
        if refreshed == fingerprint:
            raise
        return load_catalogue_file_cached(str(resolved), refreshed[1], refreshed[2], refreshed[3])


def load_shared_catalogues(root: Path) -> RegistryCatalogues:
    """Compile shared catalogues without compiling modelos."""
    legal_dir = root.resolve() / "legal"
    validate_legal_directory(legal_dir)
    legal: dict[str, LegalReference] = {}
    sources: dict[str, SourceReference] = {}
    supported_filing_years: SupportedFilingYearsCatalogue | None = None
    sociedades_annual_manual_coverage: SociedadesAnnualManualCoverageCatalogue | None = None
    for path in scan_directory(legal_dir, pattern="*.toml"):
        catalogue = load_catalogue_file(path)
        overlap = (
            set(legal).intersection(catalogue.legal),
            set(sources).intersection(catalogue.sources),
        )
        if any(overlap):
            detail = f"legal={sorted(overlap[0])!r} sources={sorted(overlap[1])!r}"
            raise RegistryLoadError(f"{path}: duplicate catalogue ids {detail}")
        if catalogue.supported_filing_years is not None:
            if supported_filing_years is not None:
                raise RegistryLoadError(
                    f"{path}: supported_filing_years is already declared by another shared catalogue file"
                )
            supported_filing_years = catalogue.supported_filing_years
        if catalogue.sociedades_annual_manual_coverage is not None:
            if sociedades_annual_manual_coverage is not None:
                raise RegistryLoadError(
                    f"{path}: sociedades_annual_manual_coverage is already declared by another shared catalogue file"
                )
            sociedades_annual_manual_coverage = catalogue.sociedades_annual_manual_coverage
        legal.update(catalogue.legal)
        sources.update(catalogue.sources)
    if supported_filing_years is None:
        raise RegistryLoadError(f"{legal_dir}: missing supported_filing_years shared catalogue declaration")
    if sociedades_annual_manual_coverage is None:
        raise RegistryLoadError(f"{legal_dir}: missing sociedades_annual_manual_coverage shared catalogue declaration")
    _validate_sociedades_annual_manual_coverage(sociedades_annual_manual_coverage, supported_filing_years, sources)
    return RegistryCatalogues(
        legal=legal,
        sources=sources,
        supported_filing_years=supported_filing_years,
        sociedades_annual_manual_coverage=sociedades_annual_manual_coverage,
    )


def _validate_sociedades_annual_manual_coverage(
    catalogue: SociedadesAnnualManualCoverageCatalogue,
    supported_filing_years: SupportedFilingYearsCatalogue,
    sources: Mapping[str, SourceReference],
) -> None:
    if tuple(item.year for item in catalogue.dispositions) != supported_filing_years.years:
        raise RegistryLoadError("Sociedades annual manual coverage must declare exactly the supported filing years")
    for disposition in catalogue.dispositions:
        if disposition.status is not SociedadesAnnualManualCoverageStatus.AVAILABLE:
            continue
        _validate_available_sociedades_source(disposition.year, disposition.source_ref, sources)


def _validate_available_sociedades_source(
    year: int,
    source_ref: str | None,
    sources: Mapping[str, SourceReference],
) -> None:
    subject = f"Sociedades annual manual coverage year {year}"
    source = sources.get(source_ref or "")
    if source is None:
        raise RegistryLoadError(f"{subject} references unknown source {source_ref!r}")
    if source.kind != "manual_pdf":
        raise RegistryLoadError(f"{subject} source must be kind='manual_pdf', not {source.kind!r}")
    if source.authority != "aeat":
        raise RegistryLoadError(f"{subject} source must be published by AEAT, not {source.authority!r}")
    expected_path = f"corpus/manuals/sociedades/{year}/source.pdf"
    if source.corpus_path != expected_path:
        raise RegistryLoadError(f"{subject} source must use corpus path {expected_path!r}")
    if source.applies_from != date(year, 1, 1) or source.applies_to != date(year, 12, 31):
        raise RegistryLoadError(f"{subject} source must have the exact annual applicability interval")


def load_registry_tree(
    root: Path,
    *,
    identity: RegistryIdentity | None = None,
    tax_id_format: SpanishTaxIdFormat | None = None,
) -> tuple[tuple[ModeloDefinition, ...], RegistryCatalogues]:
    """Compile the complete mutable registry tree for development publication."""
    resolved = root.resolve()
    if identity is None:
        identity = resolve_registry_identity(resolved, collect_fingerprints=collect_registry_tree_fingerprints)
    if identity.is_stamped:
        return load_registry_tree_cached(str(resolved), stamped_cache_key_tuples(identity), tax_id_format)
    validate_legal_directory(resolved / "legal")
    discover_modelo_sources(resolved / "modelos")
    fingerprints = collect_registry_tree_fingerprints(resolved)
    try:
        return load_registry_tree_cached(str(resolved), fingerprints, tax_id_format)
    except RegistryLoadError as exc:
        refreshed = refresh_registry_tree_fingerprints_after_load_error(resolved, exc)
        if refreshed == fingerprints:
            raise
        return load_registry_tree_cached(str(resolved), refreshed, tax_id_format)


@lru_cache(maxsize=32)
def load_registry_tree_cached(
    root: str, fingerprints: RegistryPathFingerprints, tax_id_format: SpanishTaxIdFormat | None = None
) -> tuple[tuple[ModeloDefinition, ...], RegistryCatalogues]:
    """Load one fingerprinted tree, optionally under an explicit tax-ID format."""
    resolved = Path(root)
    use_disk_cache = registry_disk_cache_enabled(is_bundled=is_bundled_registry_root(resolved))
    # The format shapes what the loader accepts, so a payload compiled under one
    # format is keyed apart from a payload compiled under another.
    cache_fingerprints = (
        fingerprints if tax_id_format is None else (*fingerprints, _tax_id_format_fingerprint(tax_id_format))
    )
    if use_disk_cache and (cached := load_compiled_registry_cache(resolved, cache_fingerprints)) is not None:
        return cached
    modelos = tuple(
        load_modelo_source(source, tax_id_format=tax_id_format)
        for source in discover_modelo_sources(resolved / "modelos")
    )
    catalogues = load_shared_catalogues(resolved)
    if (resolved / "facts").is_dir():
        catalogues = catalogues.model_copy(
            update={"facts": compile_registered_fact_providers(resolved, modelos=modelos)},
        )
    result = (modelos, catalogues)
    if use_disk_cache:
        store_compiled_registry_cache(resolved, cache_fingerprints, result)
    return result


def _tax_id_format_fingerprint(tax_id_format: SpanishTaxIdFormat) -> tuple[str, int, int, str]:
    """Fingerprint an explicit loader format as one more compiled-cache key row."""
    return ("<spanish-tax-id-format>", 0, 0, content_hash_hex(asdict(tax_id_format)))


def clear_registry_tree_cache() -> None:
    """Clear the in-process compiled-tree memo without touching disk caches."""
    load_registry_tree_cached.cache_clear()
