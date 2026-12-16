"""Development compilation of mutable registry inputs into validated artifacts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.frozen_mapping import FrozenMapping
from cadrumo.core.hashing import content_hash_hex, sha256_hex
from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.domain.calculations.registry.authority import ValidatedRegistryAuthority
from cadrumo.domain.calculations.registry.convenio import ConvenioAuthority
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.governed_fact_scope import (
    CandidateFactAuthority,
    validating_governed_facts,
)
from cadrumo.domain.calculations.registry.ids import RevisionId
from cadrumo.domain.calculations.registry.schema import ModeloDefinition
from cadrumo.domain.calculations.registry.schema_catalogues import RegistryCatalogues
from cadrumo.domain.calculations.registry.tax_id_format import tax_id_format_from_catalogue
from cadrumo.domain.user_profile.schema import ProfileSchemaDefinition
from dev.registry.compiler.compilation_catalogues import compiling_catalogues

from . import fact_providers
from .authority_state import (
    AuthoringRootPair,
    authoring_root_pair,
    cached_compilation,
    canonical_authoring_root_pair,
    register_authoring_authority,
    source_evidence_receipt,
)
from .compiler_source_tree import compiler_source_tree_digest
from .convenio import convenio_authority_from_facts
from .corpus_catalogue import (
    compile_record_design_manifest_catalogue,
    verify_catalogue_identity_bindings,
    verify_manual_annotation_catalogue,
    verify_source_catalogue,
)
from .fact_providers import (
    compile_authored_fact_catalogue,
    compile_registered_fact_providers,
    validate_fact_provider_directory_ownership,
)
from .identity import RegistryIdentity, resolve_registry_identity
from .loader import load_registry_tree, load_shared_catalogues
from .loader_fingerprints import collect_registry_tree_fingerprints
from .profile_schema import (
    CapturedProfileSchema,
    capture_profile_schema,
    capture_profile_schema_source,
    validate_captured_profile_schema,
)
from .runtime_catalogues import compile_runtime_catalogues
from .source_evidence_fingerprint import SourceEvidenceFingerprint, collect_source_evidence_fingerprints
from .supplementary_orden import compile_supplementary_ordenes
from .validated_authority_copy import (
    ValidatedAuthorityCopy,
    publish_validated_authority_copy,
    read_validated_authority_copy,
    validated_authority_copy_key,
)
from .validation_verdict_cache import (
    ValidationVerdictScope,
    is_validated,
    record_validated,
    validation_verdict_scope,
    verdict_validation_lock,
)


@dataclass(frozen=True, slots=True)
class AuthoritySourceSet:
    """Complete explicit filesystem inputs captured by one authority compilation."""

    registry_root: Path
    source_evidence_root: Path
    profile_schema_path: Path

    @classmethod
    def bundled(cls) -> AuthoritySourceSet:
        """Resolve the three bundled defaults once at the development entrypoint."""
        return cls(
            registry_root=bundled_path("registry", "aeat"),
            source_evidence_root=bundled_path(),
            profile_schema_path=bundled_path("registry", "cadrumo", "user_profile", "schema.toml"),
        )


@dataclass(frozen=True, slots=True)
class StructuralRegistryComponents:
    """Typed compiler output that has not passed registry-wide conformance."""

    modelos: tuple[ModeloDefinition, ...]
    catalogues: RegistryCatalogues
    identity_digest: str
    profile_schema: ProfileSchemaDefinition


@dataclass(frozen=True, slots=True)
class AuthoringCandidateInspection:
    """Typed pre-publication inspection; deliberately not runtime authority."""

    components: StructuralRegistryComponents
    registry_fingerprint: str
    source_evidence_fingerprint: SourceEvidenceFingerprint
    findings: tuple[str, ...]

    @property
    def publication_valid(self) -> bool:
        """Report whether full validation found no blockers."""
        return not self.findings


def inspect_authoring_candidate(
    registry_root: Path,
    source_root: Path,
    *,
    identity: RegistryIdentity | None = None,
    profile_schema_path: Path | None = None,
) -> AuthoringCandidateInspection:
    """Inspect mutable sources before first publication without creating authority."""
    root, sources_root = canonical_authoring_root_pair(registry_root, source_root)
    captured_identity = identity or resolve_registry_identity(
        root, collect_fingerprints=collect_registry_tree_fingerprints
    )
    components = compile_structural_authority(
        root,
        sources_root,
        identity=captured_identity,
        profile_schema_path=profile_schema_path,
    )
    evidence_fingerprint = collect_source_evidence_fingerprints(sources_root, use_cache=False)
    candidate = CandidateFactAuthority(
        components.catalogues.facts,
        components.catalogues.require_supported_filing_years(),
    )
    with validating_governed_facts(candidate):
        from .validator import RegistryValidator

        findings = RegistryValidator(
            components.catalogues,
            source_root=sources_root,
            source_evidence_fingerprint=evidence_fingerprint,
            user_profile_schema=components.profile_schema,
        ).registry_failures(components.modelos, authority=candidate)
    return AuthoringCandidateInspection(
        components=components,
        registry_fingerprint=captured_identity.digest,
        source_evidence_fingerprint=evidence_fingerprint,
        findings=findings,
    )


def compile_structural_authority(
    registry_root: Path,
    source_root: Path,
    *,
    identity: RegistryIdentity | None = None,
    profile_schema_path: Path | None = None,
    captured_profile_schema: CapturedProfileSchema | None = None,
) -> StructuralRegistryComponents:
    """Compile typed authority components without registry-wide conformance."""
    root, sources_root = canonical_authoring_root_pair(registry_root, source_root)
    if identity is None:
        identity = resolve_registry_identity(root, collect_fingerprints=collect_registry_tree_fingerprints)
    modelos, catalogues = compile_registry_tree(root, sources_root, identity=identity)
    captured = captured_profile_schema or capture_profile_schema_source(
        profile_schema_path or sources_root / "registry" / "cadrumo" / "user_profile" / "schema.toml"
    )
    profile_schema = validate_captured_profile_schema(
        captured,
        legal_reference_ids=frozenset(catalogues.legal),
    )
    verify_source_catalogue(sources_root, catalogues.sources)
    verify_manual_annotation_catalogue(sources_root, catalogues.sources)
    record_design_catalogue = compile_record_design_manifest_catalogue(sources_root, catalogues.sources)
    if record_design_catalogue is not None:
        catalogue, sources = record_design_catalogue
        verify_catalogue_identity_bindings(catalogue, sources)
    return StructuralRegistryComponents(
        modelos=modelos,
        catalogues=catalogues,
        identity_digest=identity.digest,
        profile_schema=profile_schema,
    )


def compile_validated_authority_uncached(
    registry_root: Path,
    source_root: Path,
    *,
    identity: RegistryIdentity | None = None,
    profile_schema_path: Path | None = None,
    captured_profile_schema: CapturedProfileSchema | None = None,
    verdicts: ValidationVerdictScope | None = None,
) -> ValidatedRegistryAuthority:
    """Compile and validate a source candidate; never used by product runtime.

    ``identity`` defaults to the identity resolved for ``registry_root`` the
    same way :func:`load_registry_tree` resolves it. A caller that must pin the
    identity it captured earlier, such as publication, passes it explicitly.
    ``verdicts`` names the recorded clean validations this compile may reuse;
    a registry-wide verdict skips validation, a per-modelo verdict skips that
    modelo, and a clean run records both for later processes.
    """
    return _compile_and_validate(
        registry_root,
        source_root,
        identity=identity,
        profile_schema_path=profile_schema_path,
        captured_profile_schema=captured_profile_schema,
        verdicts=verdicts,
    )[1]


def _compile_and_validate(
    registry_root: Path,
    source_root: Path,
    *,
    identity: RegistryIdentity | None,
    profile_schema_path: Path | None,
    captured_profile_schema: CapturedProfileSchema | None,
    verdicts: ValidationVerdictScope | None,
) -> tuple[StructuralRegistryComponents, ValidatedRegistryAuthority]:
    """Compile and validate, returning the structural components beside the authority."""
    root, sources_root = canonical_authoring_root_pair(registry_root, source_root)
    if identity is None:
        identity = resolve_registry_identity(root, collect_fingerprints=collect_registry_tree_fingerprints)
    components = compile_structural_authority(
        root,
        sources_root,
        identity=identity,
        profile_schema_path=profile_schema_path,
        captured_profile_schema=captured_profile_schema,
    )
    if verdicts is None:
        return components, _validated_structural_authority(components, sources_root, verdicts=None)
    # Workers that start together on the same inputs wait here for the first
    # one's verdict instead of each validating the whole registry.
    with verdict_validation_lock(verdicts.registry_key):
        return components, _validated_structural_authority(components, sources_root, verdicts=verdicts)


def _validated_structural_authority(
    authority: StructuralRegistryComponents,
    sources_root: Path,
    *,
    verdicts: ValidationVerdictScope | None,
) -> ValidatedRegistryAuthority:
    """Validate structural components unless a recorded clean verdict covers them."""
    modelos, catalogues = authority.modelos, authority.catalogues
    if verdicts is not None and is_validated(verdicts.registry_key):
        return ValidatedRegistryAuthority.from_validated_components(
            modelos=modelos,
            catalogues=catalogues,
            identity_digest=authority.identity_digest,
            profile_schema=authority.profile_schema,
        )
    source_evidence_fingerprint = collect_source_evidence_fingerprints(sources_root, use_cache=False)
    # Scope validation re-validates typed members whose field validators read
    # governed vocabulary, exactly as the tree load does, so it needs the same
    # candidate facts in scope. Without them every ledger-IVA binding refuses
    # rather than resolving a rate kind through the artifact this compile
    # replaces.
    candidate = CandidateFactAuthority(catalogues.facts, catalogues.require_supported_filing_years())
    with validating_governed_facts(candidate):
        # Import only after candidate facts are scoped. The validator imports
        # applicability projections whose typed module constants resolve
        # governed vocabulary; importing it at module load would bootstrap a
        # publication through the stale artifact it is meant to replace.
        from .validator import RegistryValidator

        RegistryValidator(
            catalogues,
            source_root=sources_root,
            source_evidence_fingerprint=source_evidence_fingerprint,
            user_profile_schema=authority.profile_schema,
            verdicts=verdicts,
        ).validate_registry(modelos, authority=candidate)
    if verdicts is not None:
        record_validated(verdicts.registry_key, subject="registry")
    return ValidatedRegistryAuthority.from_validated_components(
        modelos=modelos,
        catalogues=catalogues,
        identity_digest=authority.identity_digest,
        profile_schema=authority.profile_schema,
    )


def compile_validated_authority(
    registry_root: Path,
    source_root: Path,
    *,
    identity: RegistryIdentity | None = None,
    profile_schema_path: Path | None = None,
    captured_profile_schema: CapturedProfileSchema | None = None,
    verify_evidence_bytes: bool = False,
    complete_validation: bool = False,
) -> ValidatedRegistryAuthority:
    """Compile one mutable source candidate through the development cache.

    Both registry identity and a source-evidence receipt are observed before
    reuse. This cache is intentionally unavailable to product runtime, which
    only reads a published authority artifact.

    ``verify_evidence_bytes`` re-stats every evidence file before consulting the
    cache. Publication sets it, because a published generation asserts the bytes
    it was built from. Left unset, a bundled source root is served from the
    fingerprint cache under the same short time-to-live the bundled registry
    window already rests on, and any other root is re-stated regardless: the
    receipt was otherwise recomputed by a full stat walk of a read-only package
    tree on every call, which is what made a cache HIT cost as much as a miss
    for the corpus-wide gates that call this in a loop.

    ``complete_validation`` compiles and validates afresh, reusing neither this
    process's compilation nor any recorded verdict. Publication sets it: the
    compiler closure it records is observed from the modules this process has
    loaded, and a skipped validation would leave the validator's modules out.
    """
    receipt = compilation_receipt(
        registry_root,
        source_root,
        identity=identity,
        profile_schema_path=profile_schema_path,
        captured_profile_schema=captured_profile_schema,
        verify_evidence_bytes=verify_evidence_bytes,
    )
    pair = receipt.pair
    if complete_validation:
        authority = compile_validated_authority_uncached(
            pair.registry_root,
            pair.source_root,
            identity=receipt.identity,
            profile_schema_path=receipt.profile_schema_path,
            captured_profile_schema=receipt.captured_profile_schema,
            verdicts=None,
        )
        # A complete clean validation is the strongest evidence for its receipt,
        # so a later ordinary compile of the identical inputs reuses it instead
        # of validating the whole registry again.
        if receipt.verdicts is not None:
            record_validated(receipt.verdicts.registry_key, subject="registry")
    else:
        authority = cached_compilation(
            pair,
            registry_identity_digest=receipt.identity.digest,
            source_receipt=receipt.source_receipt,
            compiler_source_tree_digest=receipt.compiler_source_tree_digest,
            build=lambda: _compile_through_validated_copy(receipt),
        )
    register_authoring_authority(authority, source_root=pair.source_root)
    return authority


def _compile_through_validated_copy(receipt: CompilationReceipt) -> ValidatedRegistryAuthority:
    """Read the bundled registry's validated copy for this receipt, or compile and publish it.

    The copy is consulted only while the clean validation it was published
    under is still on record; any other root, or a missing record, compiles.
    """
    validation_key = receipt.verdicts.registry_key if receipt.verdicts is not None else None
    copy_key = validated_authority_copy_key(
        registry_root=receipt.pair.registry_root,
        source_root=receipt.pair.source_root,
        registry_identity_digest=receipt.identity.digest,
        source_receipt=receipt.source_receipt,
        compiler_source_tree_digest=receipt.compiler_source_tree_digest,
        validation_key=validation_key,
    )
    if copy_key is not None and validation_key is not None and is_validated(validation_key):
        copy = read_validated_authority_copy(copy_key)
        if copy is not None and copy.identity_digest == receipt.identity.digest:
            return ValidatedRegistryAuthority.from_validated_components(
                modelos=copy.modelos,
                catalogues=copy.catalogues,
                identity_digest=copy.identity_digest,
                profile_schema=copy.profile_schema,
            )
    components, authority = _compile_and_validate(
        receipt.pair.registry_root,
        receipt.pair.source_root,
        identity=receipt.identity,
        profile_schema_path=receipt.profile_schema_path,
        captured_profile_schema=receipt.captured_profile_schema,
        verdicts=receipt.verdicts,
    )
    if copy_key is not None and validation_key is not None and is_validated(validation_key):
        publish_validated_authority_copy(
            copy_key,
            ValidatedAuthorityCopy(
                modelos=components.modelos,
                catalogues=components.catalogues,
                identity_digest=components.identity_digest,
                profile_schema=components.profile_schema,
            ),
        )
    return authority


@dataclass(frozen=True, slots=True)
class CompilationReceipt:
    """Everything that decides one compile's outcome, derived once from its roots.

    Held as a value so a gate that re-enters the validator over an already
    compiled corpus can consult the SAME verdict scope the compile used, rather
    than deriving a second one that would key differently and record nothing.
    """

    pair: AuthoringRootPair
    identity: RegistryIdentity
    profile_schema_path: Path
    captured_profile_schema: CapturedProfileSchema
    source_receipt: str
    compiler_source_tree_digest: str
    verdicts: ValidationVerdictScope | None


def compilation_receipt(
    registry_root: Path,
    source_root: Path,
    *,
    identity: RegistryIdentity | None = None,
    profile_schema_path: Path | None = None,
    captured_profile_schema: CapturedProfileSchema | None = None,
    verify_evidence_bytes: bool = False,
) -> CompilationReceipt:
    """Derive the identity, receipt and verdict scope one compile of these roots rests on."""
    pair = authoring_root_pair(registry_root, source_root)
    if identity is None:
        identity = resolve_registry_identity(
            pair.registry_root,
            collect_fingerprints=collect_registry_tree_fingerprints,
        )
    profile_path = profile_schema_path or pair.source_root / "registry" / "cadrumo" / "user_profile" / "schema.toml"
    captured = captured_profile_schema or capture_profile_schema_source(profile_path)
    if captured.source_path != profile_path.resolve(strict=True):
        raise RegistryValidationError("captured profile schema path differs from the declared compiler input")
    source_receipt = content_hash_hex(
        {
            "evidence": source_evidence_receipt(
                collect_source_evidence_fingerprints(pair.source_root, use_cache=not verify_evidence_bytes)
            ),
            "profile_path": profile_path.resolve().as_posix(),
            "profile_sha256": sha256_hex(captured.payload),
        }
    )
    # A pre-compile cache key: the closure a publication records is only
    # observable after compiling, so the caches key on the whole source trees.
    source_tree_digest = compiler_source_tree_digest()
    # Every root gets a verdict scope, bundled or staged. The keys are content
    # keys -- relative path, size and content digest per declaration -- so a
    # staged candidate reuses the per-modelo verdicts of the identical bytes it
    # was copied from and only its OWN edited modelo validates again. Gated to
    # the bundled root before, each candidate re-validated the whole corpus.
    verdicts = (
        validation_verdict_scope(
            registry_root=pair.registry_root,
            fingerprints=identity.fingerprints,
            source_receipt=source_receipt,
            compiler_source_tree_digest=source_tree_digest,
        )
        if identity.fingerprints
        else None
    )
    return CompilationReceipt(
        pair=pair,
        identity=identity,
        profile_schema_path=profile_path,
        captured_profile_schema=captured,
        source_receipt=source_receipt,
        compiler_source_tree_digest=source_tree_digest,
        verdicts=verdicts,
    )


def bundled_validation_verdicts() -> ValidationVerdictScope | None:
    """The verdict scope :func:`compiled_bundled_authority` compiles the bundled sources under.

    A gate that re-enters the validator over the bundled corpus passes this, so
    a modelo whose content is unchanged takes its recorded per-modelo verdict
    instead of validating again. Without it such a gate re-proved the whole
    corpus from scratch in every process -- measured at 19.4s for one -- because
    the authority's own validation had been served from the disk verdict and so
    left the validator's in-process memo empty.
    """
    registry_root, source_root = canonical_authoring_root_pair(bundled_path("registry", "aeat"), bundled_path())
    return compilation_receipt(registry_root, source_root).verdicts


def compile_registry_tree(
    registry_root: Path,
    source_root: Path,
    *,
    identity: RegistryIdentity | None = None,
) -> tuple[tuple[ModeloDefinition, ...], RegistryCatalogues]:
    """Load a registry tree and compile every catalogue its validation reads.

    The raw tree load yields the modelos and the hand-authored catalogues only;
    governed facts, the convenio authority and the annual Orden supplements are
    compiled from their own directories. Every validation of a candidate tree
    must see the same compiled catalogues the authority publishes, so this is
    the one place that assembles them. The result is not yet validated.
    """
    from .calculation_projection_deltas import compile_calculation_deltas

    root, sources_root = canonical_authoring_root_pair(registry_root, source_root)
    if identity is None:
        identity = resolve_registry_identity(root, collect_fingerprints=collect_registry_tree_fingerprints)
    authored_facts = compile_authored_fact_catalogue(root)
    authored_support = load_shared_catalogues(root).require_supported_filing_years()
    candidate_tax_id_format = tax_id_format_from_catalogue(authored_facts)
    # A modelo's bindings declare governed vocabulary, so validating them reads
    # facts. They must be the candidate's own facts: the published artifact is
    # what this compile replaces, and reading it here would make the fix for a
    # broken artifact depend on that artifact.
    with validating_governed_facts(CandidateFactAuthority(authored_facts, authored_support)):
        modelos, catalogues = load_registry_tree(
            root,
            identity=identity,
            tax_id_format=candidate_tax_id_format,
        )
    if fact_providers.FACT_PROVIDER_REGISTRATIONS:
        validate_fact_provider_directory_ownership(root)
    with compiling_catalogues(catalogues.legal, catalogues.sources, sources_root):
        facts = (
            compile_registered_fact_providers(root, modelos=modelos)
            if fact_providers.FACT_PROVIDER_REGISTRATIONS
            else authored_facts
        )
        runtime_catalogues = compile_runtime_catalogues(root)
    # Provider-free isolated candidates are supported by the fact-validation
    # contract. They cannot project a treaty override, but remain useful for
    # exercising compiler and publication mechanics without unrelated facts.
    convenio = (
        convenio_authority_from_facts(facts, catalogues.legal, support=catalogues.require_supported_filing_years())
        if fact_providers.FACT_PROVIDER_REGISTRATIONS
        else ConvenioAuthority(treaties={})
    )
    supported_filing_years = catalogues.supported_filing_years
    if supported_filing_years is None:
        raise RegistryValidationError("registry has no supported_filing_years catalogue")
    candidate = CandidateFactAuthority(facts, supported_filing_years)
    with validating_governed_facts(candidate):
        supplementary_ordenes = compile_supplementary_ordenes(
            root,
            source_root=sources_root,
            modelos=modelos,
            sources=catalogues.sources,
            authority=candidate,
            supported_filing_years=supported_filing_years.years,
        )
    duplicate_legal_refs = set(catalogues.legal).intersection(supplementary_ordenes.legal)
    if duplicate_legal_refs:
        raise RegistryValidationError(
            f"annual Orden compiler collided with hand-authored legal refs: {sorted(duplicate_legal_refs)!r}"
        )
    catalogues = catalogues.model_copy(
        update={
            "legal": FrozenMapping({**catalogues.legal, **supplementary_ordenes.legal}),
            "facts": facts,
            "convenio": convenio,
            "supplementary_ordenes": FrozenMapping(supplementary_ordenes.authorities),
            "runtime": runtime_catalogues,
            "calculation_deltas": compile_calculation_deltas(root, sources_root, modelos, catalogues),
        }
    )
    return modelos, catalogues


def load_unvalidated_components(
    registry_root: Path,
    source_root: Path,
    *,
    identity: RegistryIdentity,
) -> StructuralRegistryComponents:
    """Build a diagnostic-only projection without granting publication validity."""
    root, sources_root = canonical_authoring_root_pair(registry_root, source_root)
    modelos, catalogues = load_registry_tree(root, identity=identity)
    return StructuralRegistryComponents(
        modelos=modelos,
        catalogues=catalogues,
        identity_digest=identity.digest,
        profile_schema=capture_profile_schema(
            sources_root / "registry" / "cadrumo" / "user_profile" / "schema.toml",
        )[1],
    )


def compiled_bundled_authority() -> ValidatedRegistryAuthority:
    """Compile the bundled registry sources for development tooling.

    Runtime reads only the digest-checked published artifact. Development tools, screens and tests
    compile the same sources instead. The result is cached by registry identity,
    so an unchanged tree compiles once per process and any change to the sources
    compiles afresh. Across processes the validated copy serves the same inputs
    without compiling them again.
    """
    registry_root, source_root = canonical_authoring_root_pair(bundled_path("registry", "aeat"), bundled_path())
    return compile_validated_authority(registry_root, source_root)


def compile_validated_source_set(source_set: AuthoritySourceSet) -> ValidatedRegistryAuthority:
    """Compile a complete explicit source set, refusing an implicit profile source."""
    roots = canonical_authoring_root_pair(source_set.registry_root, source_set.source_evidence_root)
    expected_profile = source_set.profile_schema_path.resolve(strict=True)
    return compile_validated_authority(*roots, profile_schema_path=expected_profile)


def admitted_revision_id(
    authority: ValidatedRegistryAuthority,
    modelo_id: str,
    *,
    filing_year: int,
    period: str,
    on: date | None = None,
    revision_id: RevisionId | None = None,
    grade: RegistryAuthorityGrade = RegistryAuthorityGrade.FILING,
) -> str:
    """Return the revision identifier the authority's snapshot boundary admits."""
    return str(
        authority.snapshot(
            modelo_id,
            filing_year=filing_year,
            period=period,
            on=on,
            revision_id=revision_id,
            grade=grade,
        ).revision.id
    )
