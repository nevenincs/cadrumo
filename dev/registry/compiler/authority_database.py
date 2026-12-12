"""Compile a complete validated authority into an indexed SQLite generation."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from cadrumo.core.config import override_settings
from cadrumo.core.hashing import hash_file, sha256_hex
from cadrumo.domain.calculations.registry.applicability_rule_contract import (
    APPLICABILITY_RULE_DDL,
    PublishedApplicabilityRules,
)
from cadrumo.domain.calculations.registry.applicability_rule_publication import derive_applicability_rules
from cadrumo.domain.calculations.registry.authority import IndexedRegistryAuthority
from cadrumo.domain.calculations.registry.authority_artifact import (
    AuthorityArtifact,
    AuthorityComponentKind,
    AuthorityComponentQuery,
    EvidenceComponentQuery,
    ExportLayoutComponentQuery,
    FormLayoutComponentQuery,
    GovernedFactComponentQuery,
    ModeloDirectoryComponentQuery,
    ModeloRevisionComponentQuery,
    ProfileSchemaComponentQuery,
    ReferenceComponentQuery,
    RuntimeCatalogueComponentQuery,
    SnapshotGlobalsComponentQuery,
    authority_component_identity,
)
from cadrumo.domain.calculations.registry.authority_cache import retained_object_size
from cadrumo.domain.calculations.registry.authority_component_codec import (
    decode_authority_component,
    encode_authority_component,
)
from cadrumo.domain.calculations.registry.authority_store import AUTHORITY_DATABASE_FORMAT, AuthorityDescriptor
from cadrumo.domain.calculations.registry.capture_scope import derive_capture_scope
from cadrumo.domain.calculations.registry.capture_scope_contract import CAPTURE_SCOPE_DDL, CaptureScopeSet
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.profile_grounding import derive_profile_grounding
from cadrumo.domain.calculations.registry.profile_grounding_contract import (
    LEGAL_REF_MEMBER,
    MODELO_MEMBER,
    PROFILE_GROUNDING_DDL,
    SOURCE_REF_MEMBER,
    PublishedProfileGrounding,
)
from cadrumo.domain.calculations.registry.schema import ModeloDefinition, ModeloRevision
from cadrumo.domain.calculations.registry.snapshot_globals import SnapshotGlobalCatalogues
from cadrumo.domain.calculations.registry.snapshot_proof import (
    SNAPSHOT_PROOF_DDL,
    SnapshotProofSet,
    prove_snapshot_selectors,
)
from cadrumo.domain.calculations.registry.snapshot_references import collect_snapshot_ref_ids
from cadrumo.domain.calculations.registry.temporal import ModeloRevisionDirectory


@dataclass(frozen=True, slots=True)
class CompiledAuthorityDatabase:
    """Closed candidate database and its distinct logical/physical identities."""

    path: Path
    logical_generation: str
    physical_sha256: str
    byte_count: int
    component_count: int


def build_authority_database(path: Path, artifact: AuthorityArtifact) -> CompiledAuthorityDatabase:
    """Write one new complete SQLite candidate from an already validated authority.

    Once the components are written and their closure is checked, the
    candidate's declared snapshot selectors are proven through the runtime
    reader, and the proofs join the same database before its physical digest
    is taken. Every build proves: a declared cell that fails at or below its
    revision's declared grade raises ``SnapshotProofPublicationError`` and
    leaves nothing to publish. The capture scope is derived through the same
    reader after the proofs and joins the database with them, and so are the
    profile grounding index and each modelo's declared applicability rule.
    """
    if path.exists():
        raise RegistryValidationError(f"authority database staging path already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    components = _authority_components(artifact)
    try:
        connection = sqlite3.connect(path)
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA journal_mode = DELETE")
            connection.execute("PRAGMA synchronous = FULL")
            create_schema(connection)
            _insert_components(connection, components)
            insert_dependencies(connection, components)
            connection.execute(
                "INSERT INTO authority_manifest(singleton, format, logical_generation, component_count) "
                "VALUES (1, ?, ?, ?)",
                (AUTHORITY_DATABASE_FORMAT, artifact.identity_digest, len(components)),
            )
            connection.commit()
            _require_integrity(connection)
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise RegistryValidationError("compiled authority database foreign-key closure failed")
            require_acyclic_authority_dependencies(
                connection.execute(
                    "SELECT component_kind, component_key, dependency_kind, dependency_key FROM dependencies"
                ).fetchall()
            )
        finally:
            connection.close()
        proofs, capture_scope, profile_grounding, applicability_rules = _sweep_staged_database(
            path, artifact.identity_digest
        )
        connection = sqlite3.connect(path)
        try:
            connection.execute("PRAGMA journal_mode = DELETE")
            connection.execute("PRAGMA synchronous = FULL")
            _insert_snapshot_proofs(connection, proofs)
            _insert_capture_scope(connection, capture_scope)
            _insert_profile_grounding(connection, profile_grounding)
            _insert_applicability_rules(connection, applicability_rules)
            connection.commit()
            _require_integrity(connection)
            connection.execute("VACUUM")
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise RegistryValidationError(f"authority database compilation failed at {path}") from exc
    payload = path.read_bytes()
    return CompiledAuthorityDatabase(
        path=path,
        logical_generation=artifact.identity_digest,
        physical_sha256=sha256_hex(payload),
        byte_count=len(payload),
        component_count=len(components),
    )


def _require_integrity(connection: sqlite3.Connection) -> None:
    integrity = connection.execute("PRAGMA integrity_check").fetchone()
    if integrity != ("ok",):
        raise RegistryValidationError(f"compiled authority database integrity_check failed: {integrity!r}")


def _sweep_staged_database(
    path: Path, logical_generation: str
) -> tuple[SnapshotProofSet, CaptureScopeSet, PublishedProfileGrounding, PublishedApplicabilityRules]:
    """Sweep the staged, still proofless database through the runtime reader for what publication derives from it.

    That is its snapshot proofs, its capture scope, its profile grounding and
    its declared applicability rules.

    The reader admits only a content-addressed file that a descriptor names,
    so for the sweep alone the staged file moves into a private directory
    beside it, under its current digest, and moves back afterwards. Admission
    would leave a per-user receipt for that digest, which names bytes that are
    never published; the sweep therefore resolves storage under a private
    root that is never provisioned, where admission writes no receipt.
    """
    digest, size = hash_file(path)
    with TemporaryDirectory(prefix="authority-proof-", dir=path.parent) as private:
        private_root = Path(private)
        database_name = f"authority-{digest}.sqlite3"
        admitted = private_root / database_name
        descriptor_path = private_root / "authority.current.json"
        descriptor_path.write_bytes(
            AuthorityDescriptor(
                database=database_name,
                database_size=size,
                database_sha256=digest,
                logical_generation=logical_generation,
            ).to_bytes()
        )
        path.replace(admitted)
        try:
            with override_settings(cadrumo_storage_root=private_root / "unprovisioned-storage"):
                authority = IndexedRegistryAuthority(descriptor_path)
                try:
                    with authority.operation() as operation:
                        return (
                            prove_snapshot_selectors(operation),
                            derive_capture_scope(operation),
                            derive_profile_grounding(operation),
                            derive_applicability_rules(operation),
                        )
                finally:
                    authority.close()
        finally:
            admitted.replace(path)


def _insert_snapshot_proofs(connection: sqlite3.Connection, proofs: SnapshotProofSet) -> None:
    contract = proofs.contract
    connection.execute(
        "INSERT INTO snapshot_proof_contract(singleton, validator_digest) VALUES (1, ?)",
        (contract.validator_digest,),
    )
    connection.executemany(
        "INSERT INTO snapshot_proof_validator_sources(module, sha256) VALUES (?, ?)",
        ((source.module, source.sha256) for source in contract.validator_sources),
    )
    connection.executemany(
        "INSERT INTO snapshot_proofs(modelo_id, filing_year, period, grade, revision_id) VALUES (?, ?, ?, ?, ?)",
        (
            (proof.key.modelo_id, proof.key.filing_year, proof.key.period, proof.key.grade.value, proof.revision_id)
            for proof in proofs.proofs
        ),
    )


def _insert_capture_scope(connection: sqlite3.Connection, published: CaptureScopeSet) -> None:
    connection.execute(
        "INSERT INTO capture_scope_contract(singleton, derivation_digest) VALUES (1, ?)",
        (published.contract.digest,),
    )
    connection.executemany(
        "INSERT INTO capture_scope_sources(module, sha256) VALUES (?, ?)",
        ((source.module, source.sha256) for source in published.contract.sources),
    )
    scope = published.scope
    connection.executemany(
        "INSERT INTO capture_scope_years(filing_year, borrador_import) VALUES (?, ?)",
        ((year, int(year in scope.borrador_import_years)) for year in sorted(scope.filed_register_modelos)),
    )
    connection.executemany(
        "INSERT INTO capture_scope_filed_register(filing_year, modelo_id) VALUES (?, ?)",
        (
            (year, modelo)
            for year, modelos in sorted(scope.filed_register_modelos.items())
            for modelo in sorted(modelos)
        ),
    )
    connection.executemany(
        "INSERT INTO capture_scope_previous_filing_reads(modelo_id, filing_year, period, declares) VALUES (?, ?, ?, ?)",
        (
            (modelo, year, period, int(declares))
            for (modelo, year, period), declares in sorted(scope.previous_filing_reads.items())
        ),
    )


def _insert_profile_grounding(connection: sqlite3.Connection, published: PublishedProfileGrounding) -> None:
    connection.execute(
        "INSERT INTO profile_grounding_contract(singleton, derivation_digest) VALUES (1, ?)",
        (published.contract.digest,),
    )
    connection.executemany(
        "INSERT INTO profile_grounding_sources(module, sha256) VALUES (?, ?)",
        ((source.module, source.sha256) for source in published.contract.sources),
    )
    connection.executemany(
        "INSERT INTO profile_grounding_keys(profile_key) VALUES (?)", ((key,) for key in sorted(published.members))
    )
    connection.executemany(
        "INSERT INTO profile_grounding_members(profile_key, member_kind, member) VALUES (?, ?, ?)",
        (
            (key, kind, member)
            for key, grounding in sorted(published.members.items())
            for kind, members in (
                (MODELO_MEMBER, grounding.modelos),
                (LEGAL_REF_MEMBER, grounding.legal_refs),
                (SOURCE_REF_MEMBER, grounding.source_refs),
            )
            for member in members
        ),
    )


def _insert_applicability_rules(connection: sqlite3.Connection, published: PublishedApplicabilityRules) -> None:
    connection.execute(
        "INSERT INTO applicability_rule_contract(singleton, derivation_digest) VALUES (1, ?)",
        (published.contract.digest,),
    )
    connection.executemany(
        "INSERT INTO applicability_rule_sources(module, sha256) VALUES (?, ?)",
        ((source.module, source.sha256) for source in published.contract.sources),
    )
    connection.executemany(
        "INSERT INTO applicability_rules(modelo_id, revision_id, fragment) VALUES (?, ?, ?)",
        (
            (modelo, None, None) if declared is None else (modelo, declared.revision_id, declared.fragment_json)
            for modelo, declared in sorted(published.fragments.items())
        ),
    )


def require_acyclic_authority_dependencies(rows: list[tuple[str, str, str, str]]) -> None:
    """Refuse a component dependency graph containing any cycle.

    The runtime reader resolves a component's dependencies recursively and does
    not re-prove this graph, so a cycle must never reach a published database.
    """
    graph: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for component_kind, component_key, dependency_kind, dependency_key in rows:
        graph.setdefault((component_kind, component_key), []).append((dependency_kind, dependency_key))
    visiting: set[tuple[str, str]] = set()
    visited: set[tuple[str, str]] = set()

    def visit(node: tuple[str, str]) -> None:
        if node in visiting:
            raise RegistryValidationError(f"compiled authority database dependency cycle includes {node!r}")
        if node in visited:
            return
        visiting.add(node)
        for dependency in graph.get(node, ()):
            visit(dependency)
        visiting.remove(node)
        visited.add(node)

    for node in graph:
        visit(node)


@dataclass(frozen=True, slots=True)
class _CompiledComponent:
    query: AuthorityComponentQuery
    payload: bytes
    retained_weight: int
    dependencies: tuple[AuthorityComponentQuery, ...] = ()


def _compiled_component(
    query: AuthorityComponentQuery,
    value: object,
    *,
    payload: bytes | None = None,
    dependencies: tuple[AuthorityComponentQuery, ...] = (),
) -> _CompiledComponent:
    """Encode one component and publish the weight its decoded graph retains.

    The reader charges exactly this weight against its budget instead of
    re-measuring the graph on every load, so it is measured once here.
    """
    encoded = encode_authority_component(query, value) if payload is None else payload
    return _CompiledComponent(query, encoded, max(len(encoded), retained_object_size(value)), dependencies)


def _authority_components(artifact: AuthorityArtifact) -> tuple[_CompiledComponent, ...]:
    components, fact_queries, fact_values = _fact_components(artifact)
    components.extend(_profile_snapshot_components(artifact, fact_queries, fact_values))
    components.extend(_runtime_catalogue_components(artifact))
    components.extend(_reference_components(artifact))
    components.extend(_modelo_components(artifact, fact_queries, fact_values))
    components.extend(_evidence_components(artifact))
    return tuple(
        sorted(
            components,
            key=lambda item: (
                authority_component_identity(item.query)[0].value,
                authority_component_identity(item.query)[1],
            ),
        )
    )


def _fact_components(
    artifact: AuthorityArtifact,
) -> tuple[list[_CompiledComponent], tuple[GovernedFactComponentQuery, ...], tuple[object, ...]]:
    facts = artifact.catalogues.facts.facts
    fact_queries = tuple(GovernedFactComponentQuery(fact_id) for fact_id in sorted(facts))
    fact_values = tuple(facts[query.fact_id] for query in fact_queries)
    components = [_compiled_component(query, artifact.catalogues.facts.facts[query.fact_id]) for query in fact_queries]
    return components, fact_queries, fact_values


def _profile_snapshot_components(
    artifact: AuthorityArtifact,
    fact_queries: tuple[GovernedFactComponentQuery, ...],
    fact_values: tuple[object, ...],
) -> list[_CompiledComponent]:
    profile_schema = artifact.profile_schema
    profile_query = ProfileSchemaComponentQuery(profile_schema.id)
    snapshot_globals_query = SnapshotGlobalsComponentQuery()
    snapshot_globals = SnapshotGlobalCatalogues.from_catalogues(artifact.catalogues)
    snapshot_globals_payload = encode_authority_component(snapshot_globals_query, snapshot_globals)
    return [
        _compiled_component(profile_query, profile_schema),
        _compiled_component(
            snapshot_globals_query,
            snapshot_globals,
            payload=snapshot_globals_payload,
            dependencies=decoded_fact_dependencies(
                snapshot_globals_query,
                snapshot_globals_payload,
                fact_queries,
                fact_values,
            ),
        ),
    ]


def _runtime_catalogue_components(artifact: AuthorityArtifact) -> list[_CompiledComponent]:
    components: list[_CompiledComponent] = []
    for family in type(artifact.catalogues.runtime).model_fields:
        query = RuntimeCatalogueComponentQuery(family)
        components.append(_compiled_component(query, getattr(artifact.catalogues.runtime, family)))
    return components


def _reference_components(artifact: AuthorityArtifact) -> list[_CompiledComponent]:
    components: list[_CompiledComponent] = []
    for reference_id, reference in sorted(artifact.catalogues.legal.items()):
        query = ReferenceComponentQuery(str(reference_id), AuthorityComponentKind.LEGAL_REFERENCE)
        components.append(_compiled_component(query, reference))
    for reference_id, reference in sorted(artifact.catalogues.sources.items()):
        query = ReferenceComponentQuery(str(reference_id), AuthorityComponentKind.SOURCE_REFERENCE)
        components.append(_compiled_component(query, reference))
    return components


def _modelo_components(
    artifact: AuthorityArtifact,
    fact_queries: tuple[GovernedFactComponentQuery, ...],
    fact_values: tuple[object, ...],
) -> list[_CompiledComponent]:
    components: list[_CompiledComponent] = []
    for modelo in sorted(artifact.modelos, key=lambda item: str(item.id)):
        directory_query = ModeloDirectoryComponentQuery(str(modelo.id))
        directory = ModeloRevisionDirectory.from_modelo(
            modelo,
            support=artifact.catalogues.supported_filing_years,
        )
        components.append(_compiled_component(directory_query, directory))
        for revision_id, revision in sorted(modelo.revisions.items(), key=lambda item: str(item[0])):
            components.extend(
                _revision_components(
                    modelo, revision_id, revision, directory_query, directory, fact_queries, fact_values
                )
            )
    return components


def _revision_components(
    modelo: ModeloDefinition,
    revision_id: str,
    revision: ModeloRevision,
    directory_query: ModeloDirectoryComponentQuery,
    directory: ModeloRevisionDirectory,
    fact_queries: tuple[GovernedFactComponentQuery, ...],
    fact_values: tuple[object, ...],
) -> list[_CompiledComponent]:
    base = _base_revision_component(
        modelo, revision_id, revision, directory_query, directory, fact_queries, fact_values
    )
    return [
        base,
        *_export_layout_components(modelo, revision_id, revision),
        *_form_layout_components(modelo, revision_id, revision),
    ]


def _base_revision_component(
    modelo: ModeloDefinition,
    revision_id: str,
    revision: ModeloRevision,
    directory_query: ModeloDirectoryComponentQuery,
    directory: ModeloRevisionDirectory,
    fact_queries: tuple[GovernedFactComponentQuery, ...],
    fact_values: tuple[object, ...],
) -> _CompiledComponent:
    query = ModeloRevisionComponentQuery(str(modelo.id), str(revision_id))
    base_revision = revision.model_copy(update={"export_layouts": (), "form_layouts": ()})
    payload = encode_authority_component(query, base_revision)
    legal_ids, source_ids = collect_snapshot_ref_ids(modelo, base_revision)
    reference_queries = tuple(
        ReferenceComponentQuery(str(reference_id), AuthorityComponentKind.LEGAL_REFERENCE)
        for reference_id in sorted(legal_ids)
    ) + tuple(
        ReferenceComponentQuery(str(reference_id), AuthorityComponentKind.SOURCE_REFERENCE)
        for reference_id in sorted(source_ids)
    )
    revision_fact_queries = decoded_fact_dependencies(
        query,
        payload,
        fact_queries,
        fact_values,
        support_dependency=directory,
    )
    return _compiled_component(
        query,
        base_revision,
        payload=payload,
        dependencies=(*revision_fact_queries, directory_query, *reference_queries),
    )


def _export_layout_components(
    modelo: ModeloDefinition,
    revision_id: str,
    revision: ModeloRevision,
) -> list[_CompiledComponent]:
    components: list[_CompiledComponent] = []
    for layout in revision.export_layouts:
        layout_query = ExportLayoutComponentQuery(str(modelo.id), str(revision_id), str(layout.id))
        layout_dependencies = tuple(
            ReferenceComponentQuery(str(reference_id), AuthorityComponentKind.LEGAL_REFERENCE)
            for reference_id in sorted(set(layout.legal_refs))
        ) + tuple(
            ReferenceComponentQuery(str(reference_id), AuthorityComponentKind.SOURCE_REFERENCE)
            for reference_id in sorted(set(layout.source_refs))
        )
        components.append(_compiled_component(layout_query, layout, dependencies=layout_dependencies))
    return components


def _form_layout_components(
    modelo: ModeloDefinition,
    revision_id: str,
    revision: ModeloRevision,
) -> list[_CompiledComponent]:
    components: list[_CompiledComponent] = []
    for form_layout in revision.form_layouts:
        form_query = FormLayoutComponentQuery(str(modelo.id), str(revision_id))
        form_dependencies = tuple(
            ReferenceComponentQuery(str(reference_id), AuthorityComponentKind.SOURCE_REFERENCE)
            for reference_id in sorted({item.source_ref for item in form_layout.design_sources})
        )
        components.append(_compiled_component(form_query, form_layout, dependencies=form_dependencies))
    return components


def _evidence_components(artifact: AuthorityArtifact) -> list[_CompiledComponent]:
    components: list[_CompiledComponent] = []
    for item in artifact.evidence.legal:
        query = EvidenceComponentQuery(item.legal_reference_id, AuthorityComponentKind.LEGAL_EVIDENCE)
        components.append(_compiled_component(query, item))
    for item in artifact.evidence.sources:
        query = EvidenceComponentQuery(item.source_reference_id, AuthorityComponentKind.SOURCE_EVIDENCE)
        components.append(_compiled_component(query, item))
    return components


def decoded_fact_dependencies(
    query: AuthorityComponentQuery,
    payload: bytes,
    fact_queries: tuple[GovernedFactComponentQuery, ...],
    fact_values: tuple[object, ...],
    *,
    support_dependency: ModeloRevisionDirectory | None = None,
) -> tuple[GovernedFactComponentQuery, ...]:
    """Return only facts exercised while strictly decoding one typed component.

    ``support_dependency`` is the directory whose supported filing years a
    modelo revision resolves its facts against; it is always a declared
    dependency of that revision, not an observed one.
    """
    observed: set[str] = set()
    decode_authority_component(
        query,
        payload,
        dependencies=fact_values if support_dependency is None else (*fact_values, support_dependency),
        fact_query_observer=lambda fact_query: observed.add(str(fact_query.fact_id)),
    )
    # Tax-ID format is the bootstrap decode context and is read directly from
    # the supplied catalogue before Pydantic validators enter the observed scope.
    if isinstance(query, ModeloRevisionComponentQuery):
        observed.add("spanish-tax-identifier-format")
    return tuple(fact_query for fact_query in fact_queries if fact_query.fact_id in observed)


def create_schema(connection: sqlite3.Connection) -> None:
    """Create the authority database tables and constraints."""
    connection.executescript(
        """
        CREATE TABLE authority_manifest (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
            format TEXT NOT NULL,
            logical_generation TEXT NOT NULL CHECK (length(logical_generation) = 64),
            component_count INTEGER NOT NULL CHECK (component_count > 0)
        ) STRICT;
        CREATE TABLE components (
            kind TEXT NOT NULL,
            key TEXT NOT NULL,
            codec TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL CHECK (length(payload_sha256) = 64),
            retained_weight INTEGER NOT NULL CHECK (retained_weight >= 0),
            payload BLOB NOT NULL,
            PRIMARY KEY (kind, key)
        ) STRICT;
        CREATE TABLE dependencies (
            component_kind TEXT NOT NULL,
            component_key TEXT NOT NULL,
            ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
            dependency_kind TEXT NOT NULL,
            dependency_key TEXT NOT NULL,
            PRIMARY KEY (component_kind, component_key, ordinal),
            UNIQUE (component_kind, component_key, dependency_kind, dependency_key),
            FOREIGN KEY (component_kind, component_key) REFERENCES components(kind, key),
            FOREIGN KEY (dependency_kind, dependency_key) REFERENCES components(kind, key)
        ) STRICT, WITHOUT ROWID;
        CREATE INDEX dependencies_target ON dependencies(dependency_kind, dependency_key);
        """
    )
    for statement in (*SNAPSHOT_PROOF_DDL, *CAPTURE_SCOPE_DDL, *PROFILE_GROUNDING_DDL, *APPLICABILITY_RULE_DDL):
        connection.execute(statement)


def _insert_components(connection: sqlite3.Connection, components: tuple[_CompiledComponent, ...]) -> None:
    for component in components:
        kind, key = authority_component_identity(component.query)
        connection.execute(
            "INSERT INTO components(kind, key, codec, payload_sha256, retained_weight, payload) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                kind.value,
                key,
                "cadrumo-authority-component-v1",
                sha256_hex(component.payload),
                component.retained_weight,
                component.payload,
            ),
        )


def insert_dependencies(connection: sqlite3.Connection, components: tuple[_CompiledComponent, ...]) -> None:
    """Insert each compiled component's dependency rows into the authority database."""
    for component in components:
        kind, key = authority_component_identity(component.query)
        for ordinal, dependency in enumerate(component.dependencies):
            dependency_kind, dependency_key = authority_component_identity(dependency)
            connection.execute(
                "INSERT INTO dependencies(component_kind, component_key, ordinal, dependency_kind, dependency_key) "
                "VALUES (?, ?, ?, ?, ?)",
                (kind.value, key, ordinal, dependency_kind.value, dependency_key),
            )
