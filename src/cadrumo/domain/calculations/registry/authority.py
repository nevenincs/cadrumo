"""Generation-pinned access to compiled registry authority components.

:class:`IndexedRegistryAuthority` is the production boundary.  It admits the
descriptor-selected SQLite generation and loads typed components through one
leased :class:`PinnedAuthorityOperation`.  The eager
:class:`ValidatedRegistryAuthority` remains only for development validation and
the paired pre-cutover JSON benchmark.

Core types:
:class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision`.
"""

from __future__ import annotations

import hmac
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from secrets import token_bytes
from threading import RLock
from typing import TYPE_CHECKING, Final, cast

from ....core.authority_grade import RegistryAuthorityGrade
from ....core.hashing import content_hash_hex, sha256_hex
from ....core.identity.digest import ContentDigest
from ....core.logging import get_logger
from ....core.modelo import Modelo
from . import authority_location
from .authority_artifact import (
    AuthorityComponentKind,
    AuthorityComponentQuery,
    AuthorityComponentReader,
    AuthorityEvidenceProjection,
    AuthorityGenerationPin,
    EvidenceComponentQuery,
    ExportLayoutComponentQuery,
    FormLayoutComponentQuery,
    GovernedFactComponentQuery,
    ModeloDirectoryComponentQuery,
    ModeloRevisionComponentQuery,
    ProfileCreateContext,
    ProfileDecodeContext,
    ProfileSchemaComponentQuery,
    PublishedLegalEvidence,
    PublishedSourceEvidence,
    ReferenceComponentQuery,
    RuntimeCatalogueComponentQuery,
    SnapshotGlobalsComponentQuery,
)
from .authority_deadlines import DeadlineWindow, validated_deadline_windows
from .authority_store import (
    AuthorityStoreError,
    SQLiteAuthorityReader,
)
from .errors import RegistrySnapshotError, RegistryValidationError
from .revision_selection_use import RevisionSelectionUse

if TYPE_CHECKING:
    from collections.abc import Callable, Hashable

    # The typed registry -- modelo schema, governed facts, snapshots and
    # temporal selection -- is imported by the methods that evaluate it. A
    # profile decode needs only the generation pin and the profile schema, and
    # every sign-in pays for whatever this module imports.
    from ...user_profile.schema import ProfileSchemaDefinition
    from .facts.resolution import GovernedFactQuery, ResolvedGovernedFact
    from .facts.schema import GovernedFact
    from .ids import RevisionId
    from .schema import ModeloDefinition, ModeloRevision, RegistrySnapshot
    from .schema_catalogues import RegistryCatalogues
    from .schema_exports import ExportLayoutDefinition
    from .schema_form_layouts import FormLayoutDefinition
    from .schema_references import LegalReference, RegistrySnapshotRef, SourceReference
    from .snapshot_globals import SnapshotGlobalCatalogues, SupportedFilingYearsCatalogue
    from .snapshot_proof import SnapshotCrossCheckProof, SnapshotProofContract
    from .static_inspection import RegistryRevisionInspection
    from .temporal import ModeloRevisionDirectory, RevisionSelectionMetadata

_LOGGER = get_logger(__name__)

_SnapshotKey = tuple[str, int, str, date | None, str | None, RegistryAuthorityGrade]

#: Bound on one operation's remembered public answers; a dated read of every
#: day of several years asks a few tens of thousands of distinct questions.
_ANSWERS_LIMIT: Final = 65_536

_NOT_REMEMBERED: Final = object()


type RegistryAuthorityProjection = RegistryRevisionInspection | RegistrySnapshot


_artifact_process_nonce = token_bytes(32)


@dataclass(frozen=True, slots=True)
class RegistryAuthorityCapture:
    """One isolated law-selected registry projection and its currentness coordinate."""

    projection: RegistryAuthorityProjection
    comparison_domain: ContentDigest
    generation: int

    def require_current(self, current: RegistryAuthorityCurrentCoordinate) -> RegistryAuthorityCapture:
        """Require this immutable artifact capture to match its current coordinate."""
        _require_artifact_coordinate_domain(self.comparison_domain)
        current.require_current(self)
        return self


@dataclass(frozen=True, slots=True)
class RegistryAuthorityCurrentCoordinate:
    """Opaque same-process coordinate for one registry authority owner scope."""

    comparison_domain: ContentDigest
    generation: int

    def require_current(self, captured: RegistryAuthorityCapture) -> RegistryAuthorityCurrentCoordinate:
        """Require a capture from this exact artifact/process coordinate."""
        _require_artifact_coordinate_domain(self.comparison_domain)
        _require_artifact_coordinate_domain(captured.comparison_domain)
        if self.comparison_domain != captured.comparison_domain:
            raise RegistrySnapshotError(
                "registry authority coordinates can compare only within one artifact process domain"
            )
        if self.generation != captured.generation:
            raise RegistrySnapshotError("registry authority capture is no longer current")
        return self


def _artifact_coordinate_domain(identity_digest: str) -> ContentDigest:
    """Mint an opaque coordinate for one constructed artifact incarnation."""
    nonce = content_hash_hex({"identity": identity_digest, "incarnation": token_bytes(32).hex()})[:32]
    signature = hmac.digest(_artifact_process_nonce, nonce.encode("ascii"), "sha256").hex()[:32]
    return nonce + signature


def _require_artifact_coordinate_domain(domain: ContentDigest) -> None:
    """Authenticate a process-local coordinate without retaining past owners."""
    if len(domain) != 64 or not domain.isascii():
        raise RegistrySnapshotError("registry authority coordinate belongs to another process incarnation")
    nonce, signature = domain[:32], domain[32:]
    expected = hmac.digest(_artifact_process_nonce, nonce.encode("ascii"), "sha256").hex()[:32]
    if not hmac.compare_digest(signature, expected):
        raise RegistrySnapshotError("registry authority coordinate belongs to another process incarnation")


_REGISTRY_CAPTURE_GENERATION = 1
"""The one generation a registry capture comparison domain ever holds.

A domain is minted per immutable authority incarnation -- an admitted
generation pin, or one constructed validated authority -- so every capture
under that domain observes the same content. A new generation arrives as a new
incarnation and therefore a new domain; it is never a successor generation
inside an old one.
"""
_PUBLISHED_CAPTURE_DOMAIN_LIMIT = 16
_published_capture_domains: dict[AuthorityGenerationPin, ContentDigest] = {}
_published_capture_domains_lock = RLock()


def _published_capture_domain(pin: AuthorityGenerationPin) -> ContentDigest:
    """Return the process-authenticated comparison domain shared by every lease of one pin."""
    with _published_capture_domains_lock:
        domain = _published_capture_domains.get(pin)
        if domain is None:
            domain = _artifact_coordinate_domain(f"{pin.logical_generation}:{pin.reader_incarnation}")
            if len(_published_capture_domains) >= _PUBLISHED_CAPTURE_DOMAIN_LIMIT:
                _published_capture_domains.pop(next(iter(_published_capture_domains)))
            _published_capture_domains[pin] = domain
        return domain


@dataclass(frozen=True, slots=True, weakref_slot=True)
class ValidatedRegistryAuthority:
    """Load, validate, and cache registry material behind one access point."""

    modelos: tuple[ModeloDefinition, ...]
    catalogues: RegistryCatalogues
    modelos_by_id: dict[str, ModeloDefinition]
    snapshots: dict[_SnapshotKey, RegistrySnapshot]
    _identity_digest: str = ""
    evidence: AuthorityEvidenceProjection = field(default_factory=AuthorityEvidenceProjection)
    _profile_schema: ProfileSchemaDefinition | None = field(default=None, repr=False)
    _capture_comparison_domain: ContentDigest | None = field(default=None, init=False, repr=False)
    _state_lock: RLock = field(default_factory=RLock, init=False, repr=False)
    _fact_resolutions: dict[GovernedFactQuery, ResolvedGovernedFact] = field(
        default_factory=dict, init=False, repr=False
    )

    @classmethod
    def from_validated_components(
        cls,
        *,
        modelos: tuple[ModeloDefinition, ...],
        catalogues: RegistryCatalogues,
        identity_digest: str,
        evidence: AuthorityEvidenceProjection | None = None,
        profile_schema: ProfileSchemaDefinition | None = None,
    ) -> ValidatedRegistryAuthority:
        """Construct an immutable runtime projection after development validation.

        This boundary accepts models, catalogues, identity, and optional
        published evidence only. It has no authoring-root or validator input.

        Core types:
        :class:`~cadrumo.domain.calculations.registry.schema.ModeloDefinition`.
        """
        authority = cls(
            modelos=modelos,
            catalogues=catalogues,
            modelos_by_id={modelo.id: modelo for modelo in modelos},
            snapshots={},
            _identity_digest=identity_digest,
            evidence=AuthorityEvidenceProjection() if evidence is None else evidence,
            _profile_schema=profile_schema,
        )
        authority._bind_published_artifact_incarnation()
        return authority

    def profile_schema(self) -> ProfileSchemaDefinition:
        """Return the profile declaration captured in this authority generation."""
        if self._profile_schema is None:
            raise RegistryValidationError("published authority generation contains no profile schema component")
        return self._profile_schema

    def profile_create_context(self) -> ProfileCreateContext:
        """Bind development profile creation to this immutable compiled generation."""
        generation = AuthorityGenerationPin(self._identity_digest, self._identity_digest)
        return ProfileCreateContext(self.profile_schema(), generation)

    def profile_decode_context(self) -> ProfileDecodeContext:
        """Bind development secure decode to this immutable compiled generation."""
        generation = AuthorityGenerationPin(self._identity_digest, self._identity_digest)
        return ProfileDecodeContext(self.profile_schema(), generation)

    def _bind_published_artifact_incarnation(self) -> None:
        """Bind a fresh artifact graph to this process without a mutable root slot."""
        object.__setattr__(self, "_capture_comparison_domain", _artifact_coordinate_domain(self._identity_digest))

    def modelo(self, modelo_id: str | Modelo) -> ModeloDefinition:
        """Return a modelo definition by id.

        Returns:
            The :class:`ModeloDefinition` for ``modelo_id``.
        """
        normalized = Modelo(modelo_id)
        try:
            return self.modelos_by_id[normalized.value]
        except KeyError as exc:
            raise RegistrySnapshotError(
                f"modelo {normalized.value!r} is not present in the calculation registry"
            ) from exc

    def supported_filing_years(self) -> SupportedFilingYearsCatalogue:
        """Return the registry's single filing-year support envelope."""
        return self.catalogues.require_supported_filing_years()

    def resolve_governed_fact(self, query: GovernedFactQuery) -> ResolvedGovernedFact:
        """Resolve one typed governed-fact query through this validated authority."""
        from .facts.resolution import resolve_governed_fact

        with self._state_lock:
            if not self._identity_digest:
                raise RegistryValidationError("governed fact resolution requires an authority identity digest")
            cached = self._fact_resolutions.get(query)
            if cached is not None:
                return cached
            resolved = resolve_governed_fact(
                self.catalogues.facts,
                query,
                authority_digest=self._identity_digest,
                support=self.catalogues.require_supported_filing_years(),
            )
            if len(self._fact_resolutions) >= 1024:
                self._fact_resolutions.pop(next(iter(self._fact_resolutions)))
            self._fact_resolutions[query] = resolved
            return resolved

    def validate_modelo(self, modelo_id: str) -> ModeloDefinition:
        """Validate one modelo once and return its definition.

        Returns:
            The validated :class:`ModeloDefinition` for ``modelo_id``.
        """
        with self._state_lock:
            modelo = self.modelo(modelo_id)
            return modelo

    def inspect_revision(
        self,
        modelo_id: str,
        *,
        filing_year: int,
        period: str,
        on: date | None = None,
    ) -> RegistryRevisionInspection:
        """Project static admission facts for one canonically selected revision.

        The request coordinate selects one revision through the canonical
        temporal resolver, but the returned projection retains neither filing
        year nor period.  It validates the full registry and never constructs
        a :class:`RegistrySnapshot`; callers that need filing eligibility must
        use :meth:`snapshot` instead.
        """
        from .static_inspection import RegistryRevisionInspection
        from .temporal import select_revision

        with self._state_lock:
            modelo = self.modelo(modelo_id)
            revision = select_revision(
                modelo,
                filing_year=filing_year,
                period=period,
                on=on,
                support=self.catalogues.supported_filing_years,
            )
            return RegistryRevisionInspection.from_revision(
                modelo=modelo,
                revision=revision,
                source_root=None,
                sources=self.catalogues.sources,
                legal_ref_ids=frozenset(self.catalogues.legal),
            )

    def validate_registry(self) -> None:
        """Assert that this already-published authority is available."""
        return None

    def snapshot(
        self,
        modelo_id: str,
        *,
        filing_year: int,
        period: str,
        on: date | None = None,
        revision_id: RevisionId | None = None,
        grade: RegistryAuthorityGrade = RegistryAuthorityGrade.FILING,
    ) -> RegistrySnapshot:
        """Return the shared immutable snapshot for one admitted filing context.

        ``grade`` names the rung of authority the CALLER needs and defaults to the
        strictest one, so a caller that says nothing is unchanged. It exists because
        this accessor had no way to ask for a lower rung: it always built at FILING,
        so a modelo whose registry declares ``authority_grade = applicability`` --
        modelo 036, whose censal alta/modificacion/baja is filed on AEAT's sede and
        produces no fichero here -- refused every caller that only wanted to know
        which revision governs an event kind.

        The rung is part of the cache key. Without it a snapshot built for one rung
        would be served to a caller asking for another, which is precisely the silent
        capability claim the grade exists to prevent.
        """
        with self._state_lock:
            return self._cached_snapshot(
                modelo_id,
                filing_year=filing_year,
                period=period,
                on=on,
                revision_id=revision_id,
                grade=grade,
            )

    def _cached_snapshot(
        self,
        modelo_id: str,
        *,
        filing_year: int,
        period: str,
        on: date | None,
        revision_id: RevisionId | None,
        grade: RegistryAuthorityGrade,
    ) -> RegistrySnapshot:
        """Share an admitted immutable projection within the bounded context cache."""
        from .governed_fact_scope import validating_governed_facts
        from .snapshot import build_validated_snapshot

        normalized_modelo_id = Modelo(modelo_id).value
        key = (normalized_modelo_id, filing_year, period, on, revision_id, grade)
        cached = self.snapshots.get(key)
        if cached is not None:
            return cached
        modelo = self.validate_modelo(normalized_modelo_id)
        with validating_governed_facts(self):
            snapshot = build_validated_snapshot(
                modelo,
                self.catalogues,
                filing_year=filing_year,
                period=period,
                authority=self,
                on=on,
                revision_id=revision_id,
                grade=grade,
            )
        if len(self.snapshots) >= 1024:
            self.snapshots.pop(next(iter(self.snapshots)))
        self.snapshots[key] = snapshot
        return snapshot

    def capture_law_selected_projection(
        self,
        modelo_id: str,
        *,
        filing_year: int,
        period: str,
        on: date | None = None,
        grade: RegistryAuthorityGrade | None = None,
    ) -> RegistryAuthorityCapture:
        """Atomically capture a law-selected inspection or grade-admitted snapshot.

        ``grade=None`` deliberately selects the static-inspection authority;
        supplying a grade selects the existing snapshot admission path.  The
        returned projection is deeply immutable and belongs to this generation.
        """
        with self._state_lock:
            projection = (
                self.inspect_revision(
                    modelo_id,
                    filing_year=filing_year,
                    period=period,
                    on=on,
                )
                if grade is None
                else self._cached_snapshot(
                    modelo_id,
                    filing_year=filing_year,
                    period=period,
                    on=on,
                    revision_id=None,
                    grade=grade,
                )
            )
            return RegistryAuthorityCapture(
                projection=projection,
                comparison_domain=self._current_coordinate().comparison_domain,
                generation=_REGISTRY_CAPTURE_GENERATION,
            )

    def read_current_coordinate(self) -> RegistryAuthorityCurrentCoordinate:
        """Return the typed current coordinate for same-domain capture validation."""
        with self._state_lock:
            return self._current_coordinate()

    def _current_coordinate(self) -> RegistryAuthorityCurrentCoordinate:
        comparison_domain = self._capture_comparison_domain
        if comparison_domain is None:
            raise RegistrySnapshotError("registry authority has no published capture coordinate")
        return RegistryAuthorityCurrentCoordinate(
            comparison_domain=comparison_domain,
            generation=_REGISTRY_CAPTURE_GENERATION,
        )

    def deadline_windows(
        self,
        year: int,
        *,
        modelos: tuple[str, ...] | None = None,
    ) -> tuple[DeadlineWindow, ...]:
        """Return canonically owned, validated deadline windows for ``year``.

        Window rows retain their containing revision for provenance, but that
        containment does not choose the governing revision.  The filing
        coordinate does, through the same :func:`select_revision` authority
        used by snapshots.  Non-owning historical copies are therefore never
        projected, including when a fingerprint-certified warm load predates a
        stricter corpus validation verdict.  This is selection, not
        deduplication: every row in the selected revision remains observable.
        """
        return validated_deadline_windows(
            self._selected_modelos(modelos), year, catalogues=self.catalogues, validate_modelo=self.validate_modelo
        )

    def _selected_modelos(self, modelos: tuple[str, ...] | None) -> tuple[ModeloDefinition, ...]:
        if modelos is None:
            return self.modelos
        return tuple(self.modelo(modelo_id) for modelo_id in modelos)


@dataclass(frozen=True, slots=True)
class _SnapshotProjectionKey:
    """Every input a pinned snapshot depends on besides its generation."""

    modelo_id: str
    filing_year: int
    period: str
    on: date | None
    revision_id: RevisionId | None
    grade: RegistryAuthorityGrade
    use: RevisionSelectionUse


@dataclass(frozen=True, slots=True, weakref_slot=True)
class PinnedAuthorityOperation:
    """Typed component access confined to one leased authority generation."""

    reader: AuthorityComponentReader
    generation: AuthorityGenerationPin
    _state_lock: RLock = field(default_factory=RLock, init=False, repr=False, compare=False)
    _fact_resolutions: dict[GovernedFactQuery, ResolvedGovernedFact] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    _listed_modelo_ids: list[tuple[str, ...]] = field(default_factory=list, init=False, repr=False, compare=False)
    _answers: dict[Hashable, object] = field(default_factory=dict, init=False, repr=False, compare=False)

    def remembered_answer[T](self, key: Hashable, compute: Callable[[], T]) -> T:
        """Return the public registry answer ``key`` names, computed once while this pinned authority lives.

        ``key`` names every input of ``compute`` besides this generation, and
        only by public registry coordinates: fact and modelo identities, dates,
        closed tokens and the projecting function itself, never a taxpayer
        value. The answers belong to this object and are released with it. A
        refusal is never kept, so it is raised again on the next read.
        """
        answers = self._answers
        found = answers.get(key, _NOT_REMEMBERED)
        if found is not _NOT_REMEMBERED:
            # Cast rationale: a key is stored only here, with the answer of the compute that names it.
            return cast("T", found)  # nosemgrep: no-cast-in-domain-application
        answer = compute()
        with self._state_lock:
            if len(answers) >= _ANSWERS_LIMIT:
                answers.pop(next(iter(answers)))
            answers[key] = answer
        return answer

    def pin(self) -> AuthorityGenerationPin:
        """Return this operation's already-leased generation pin."""
        return self.generation

    def load(self, query: AuthorityComponentQuery, *, pin: AuthorityGenerationPin) -> object:
        """Load an addressed component only through this operation's generation."""
        if pin != self.generation:
            raise RegistrySnapshotError("authority component query crossed an operation generation boundary")
        return self.reader.load(query, pin=self.generation)

    def governed_fact(self, fact_id: str) -> GovernedFact:
        """Load one raw governed fact by canonical identity."""
        from .facts.schema import GovernedFact

        value = self.load(GovernedFactComponentQuery(fact_id), pin=self.generation)
        if not isinstance(value, GovernedFact):
            raise RegistryValidationError("governed fact component decoded to an unexpected type")
        return value

    def snapshot_globals(self) -> SnapshotGlobalCatalogues:
        """Load the registry-wide globals published with this generation."""
        from .snapshot_globals import SnapshotGlobalCatalogues

        value = self.load(SnapshotGlobalsComponentQuery(), pin=self.generation)
        if not isinstance(value, SnapshotGlobalCatalogues):
            raise RegistryValidationError("snapshot globals component decoded to an unexpected type")
        return value

    def supported_filing_years(self) -> SupportedFilingYearsCatalogue:
        """Return the generation's single filing-year support envelope."""
        return self.snapshot_globals().supported_filing_years

    def profile_schema(self, schema_id: str = "cadrumo.user_profile") -> ProfileSchemaDefinition:
        """Load the profile declaration used by this exact operation generation."""
        # The profile schema model tree is only needed by profile-bound operations.
        from ...user_profile.schema import ProfileSchemaDefinition

        value = self.reader.load(ProfileSchemaComponentQuery(schema_id), pin=self.generation)
        if not isinstance(value, ProfileSchemaDefinition):
            raise RegistryValidationError("profile schema component decoded to an unexpected type")
        return value

    def profile_create_context(self) -> ProfileCreateContext:
        """Return the required context for constructing new taxpayer profile values."""
        return ProfileCreateContext(self.profile_schema(), self.generation)

    def profile_decode_context(self) -> ProfileDecodeContext:
        """Return the required context for decoding encrypted taxpayer profile values."""
        return ProfileDecodeContext(self.profile_schema(), self.generation)

    def revision(self, modelo_id: str | Modelo, revision_id: str) -> ModeloRevision:
        """Load one typed base revision without separately addressed export layouts."""
        from .schema import ModeloRevision

        normalized = Modelo(modelo_id).value
        try:
            value = self.reader.load(ModeloRevisionComponentQuery(normalized, revision_id), pin=self.generation)
        except LookupError as exc:
            if normalized not in self.modelo_ids():
                raise RegistrySnapshotError.for_modelo_not_registered(modelo_id=normalized) from exc
            raise RegistrySnapshotError(
                f"modelo {normalized!r} has no revision {revision_id!r}",
                context={"modelo_id": normalized, "revision_id": revision_id},
            ) from exc
        if not isinstance(value, ModeloRevision):
            raise RegistryValidationError("modelo revision component decoded to an unexpected type")
        return value

    def revisions(self, modelo_id: str | Modelo) -> tuple[ModeloRevision, ...]:
        """Load every revision of one modelo, in its directory's order.

        Questions asked across a modelo's editions read what they need from
        these revisions instead of listing and loading revisions themselves.
        """
        directory = self.modelo_directory(modelo_id)
        return tuple(self.revision(directory.modelo_id, str(metadata.id)) for metadata in directory.revisions)

    def require_modelo(self, modelo_id: str | Modelo) -> str:
        """Return the normalized id of a modelo this generation registers, refusing any other.

        Raises:
            RegistrySnapshotError: The generation registers no such modelo.
        """
        normalized = Modelo(modelo_id).value
        if normalized not in self.modelo_ids():
            raise RegistrySnapshotError.for_modelo_not_registered(modelo_id=normalized)
        return normalized

    def revision_with_export_layouts(self, modelo_id: str | Modelo, revision_id: str) -> ModeloRevision:
        """Compose one revision with only its separately addressed export layouts."""
        normalized = Modelo(modelo_id).value
        revision = self.revision(normalized, revision_id)
        layouts = tuple(
            self.export_layout(normalized, revision_id, query.layout_id)
            for query in self.reader.component_queries()
            if isinstance(query, ExportLayoutComponentQuery)
            and query.modelo_id == normalized
            and query.revision_id == revision_id
        )
        return revision.model_copy(update={"export_layouts": layouts})

    def modelo_directory(self, modelo_id: str | Modelo) -> ModeloRevisionDirectory:
        """Load the small selector-complete directory for one modelo."""
        from .temporal import ModeloRevisionDirectory

        normalized = Modelo(modelo_id).value
        try:
            value = self.load(ModeloDirectoryComponentQuery(normalized), pin=self.generation)
        except LookupError as exc:
            raise RegistrySnapshotError.for_modelo_not_registered(modelo_id=normalized) from exc
        if not isinstance(value, ModeloRevisionDirectory):
            raise RegistryValidationError("modelo directory component decoded to an unexpected type")
        return value

    def modelo_ids(self) -> tuple[str, ...]:
        """Return deterministic modelo identities without hydrating directories.

        The generation is pinned, so its modelos are listed once per operation
        rather than by a scan of every component per question.
        """
        if not self._listed_modelo_ids:
            self._listed_modelo_ids.append(
                tuple(
                    query.modelo_id
                    for query in self.reader.component_queries()
                    if isinstance(query, ModeloDirectoryComponentQuery)
                )
            )
        return self._listed_modelo_ids[0]

    def revision_ids(self) -> tuple[tuple[str, str], ...]:
        """Return deterministic modelo/revision identities without hydrating payloads."""
        return tuple(
            (query.modelo_id, query.revision_id)
            for query in self.reader.component_queries()
            if isinstance(query, ModeloRevisionComponentQuery)
        )

    def export_layout_ids(self) -> tuple[tuple[str, str, str], ...]:
        """Return deterministic modelo/revision/layout identities of every export layout without hydrating them."""
        return tuple(
            (query.modelo_id, query.revision_id, query.layout_id)
            for query in self.reader.component_queries()
            if isinstance(query, ExportLayoutComponentQuery)
        )

    def revision_for_context(
        self,
        modelo_id: str | Modelo,
        *,
        filing_year: int,
        period: str,
        on: date | None = None,
        revision_id: RevisionId | None = None,
    ) -> ModeloRevision:
        """Select by complete metadata, then load exactly one complete revision."""
        from .temporal import select_revision_metadata

        normalized = Modelo(modelo_id).value
        selected = select_revision_metadata(
            self.modelo_directory(normalized),
            filing_year=filing_year,
            period=period,
            on=on,
            revision_id=revision_id,
        )
        return self.revision(normalized, selected.id)

    def reachable_authority_grade(
        self,
        modelo_id: str | Modelo,
        *,
        filing_year: int,
        period: str,
    ) -> RegistryAuthorityGrade:
        """Return the highest grade a snapshot of this filing coordinate can be built at.

        The law-selected revision's declared grade, lowered to calculation when
        the revision is carried across a year it does not author. A reader that
        opens a declaration at what its authority claims asks here instead of
        reading the revision, so a projected year is opened at the grade it
        reaches rather than refused at the grade its source edition declares.
        """
        from .schema_references import reachable_authority_grade
        from .temporal import revision_temporal_resolution

        revision = self.revision_for_context(modelo_id, filing_year=filing_year, period=period)
        resolution = revision_temporal_resolution(
            revision,
            filing_year=filing_year,
            period=period,
            support=self.supported_filing_years(),
        )
        return reachable_authority_grade(revision.effective_authority_grade, resolution.projection_direction)

    def reading_snapshot(
        self,
        modelo_id: str | Modelo,
        *,
        filing_year: int,
        period: str,
        on: date | None = None,
    ) -> RegistrySnapshot:
        """Return the snapshot a consumer reads to calculate, preview or report, not to claim for filing.

        An authored year is read at the grade its revision declares, so an
        edition held below filing grade is read at that grade rather than refused.
        A year the selected revision does not author is carried across from the
        nearest edition and reaches calculation grade at most, so it is read at
        that grade instead of being refused as a filing claim. Only the
        filing-claim gates (verification, export, filing) ask :meth:`snapshot`
        for filing grade of a year directly.
        """
        from .schema_references import reachable_authority_grade
        from .temporal import revision_temporal_resolution

        revision = self.revision_for_context(modelo_id, filing_year=filing_year, period=period, on=on)
        resolution = revision_temporal_resolution(
            revision,
            filing_year=filing_year,
            period=period,
            support=self.supported_filing_years(),
        )
        grade = reachable_authority_grade(revision.effective_authority_grade, resolution.projection_direction)
        return self.snapshot(modelo_id, filing_year=filing_year, period=period, on=on, grade=grade)

    def filed_document_ref(
        self,
        modelo_id: str | Modelo,
        *,
        filing_year: int,
        period: str,
    ) -> RegistrySnapshotRef:
        """Return the edition a filed document of this year and period is read and stamped with.

        The one answer for the reader of a document, for the store that takes
        its figures and for every later reader of them. It is marked as a filed
        document's only where that document has a design of its own, authored
        for its year and carrying a file layout; everywhere else it is the
        edition an operation selects.
        """
        from .schema_references import RegistrySnapshotRef
        from .temporal import select_revision_metadata

        normalized = Modelo(modelo_id).value
        own = select_revision_metadata(
            self.modelo_directory(normalized),
            filing_year=filing_year,
            period=period,
            use=RevisionSelectionUse.FILED_DOCUMENT,
        )
        selected = self.revision_for_context(normalized, filing_year=filing_year, period=period).id
        use = RevisionSelectionUse.OPERATION
        if own.id != selected and self.revision_with_export_layouts(normalized, own.id).export_layouts:
            selected, use = own.id, RevisionSelectionUse.FILED_DOCUMENT
        return RegistrySnapshotRef(
            modelo=normalized, revision_id=selected, modelo_year=filing_year, period=period, selected_for=use
        )

    def filed_document_snapshot(
        self,
        modelo_id: str | Modelo,
        *,
        filing_year: int,
        period: str,
    ) -> RegistrySnapshot:
        """Return the snapshot a document already filed is read with.

        A filed document was written in the design in force for its own year and
        period, which can lie outside the years the registry supports. An
        edition authored for exactly that coordinate, and carrying a file
        layout, is used to read it. Every other coordinate is read as
        :meth:`reading_snapshot` reads it.

        This selects a design to read by and nothing more. It is asked for at
        the lowest grade, applies no calculation delta, and leaves the edition a
        calculation, a verification or an export of that year resolves to as it
        was.
        """
        normalized = Modelo(modelo_id).value
        coordinate = self.filed_document_ref(normalized, filing_year=filing_year, period=period)
        if coordinate.selected_for is RevisionSelectionUse.OPERATION:
            return self.reading_snapshot(normalized, filing_year=filing_year, period=period)
        return self._shared_snapshot(
            normalized,
            filing_year=filing_year,
            period=period,
            on=None,
            revision_id=None,
            grade=RegistryAuthorityGrade.APPLICABILITY,
            use=RevisionSelectionUse.FILED_DOCUMENT,
        )

    def snapshot(
        self,
        modelo_id: str | Modelo,
        *,
        filing_year: int,
        period: str,
        on: date | None = None,
        revision_id: RevisionId | None = None,
        grade: RegistryAuthorityGrade = RegistryAuthorityGrade.FILING,
    ) -> RegistrySnapshot:
        """Return one validated snapshot built from same-generation point components.

        A snapshot is validated against this operation's governed facts, none
        read at the run date, so it is shared under the generation and the full
        request coordinate. Sharing needs the reader's
        accounted cache; any other reader builds afresh on every call.
        """
        return self._shared_snapshot(
            Modelo(modelo_id).value,
            filing_year=filing_year,
            period=period,
            on=on,
            revision_id=revision_id,
            grade=grade,
            use=RevisionSelectionUse.OPERATION,
        )

    def _shared_snapshot(
        self,
        normalized: str,
        *,
        filing_year: int,
        period: str,
        on: date | None,
        revision_id: RevisionId | None,
        grade: RegistryAuthorityGrade,
        use: RevisionSelectionUse,
    ) -> RegistrySnapshot:
        from .schema import RegistrySnapshot

        reader = self.reader
        if not isinstance(reader, SQLiteAuthorityReader):
            return self._build_snapshot(
                normalized, filing_year=filing_year, period=period, on=on, revision_id=revision_id, grade=grade, use=use
            )
        key = _SnapshotProjectionKey(
            modelo_id=normalized,
            filing_year=filing_year,
            period=period,
            on=on,
            revision_id=revision_id,
            grade=grade,
            use=use,
        )
        value = reader.retain_projection(
            key,
            pin=self.generation,
            build=lambda: self._build_snapshot(
                normalized, filing_year=filing_year, period=period, on=on, revision_id=revision_id, grade=grade, use=use
            ),
        )
        if not isinstance(value, RegistrySnapshot):
            raise RegistryValidationError("registry snapshot projection resolved to an unexpected type")
        return value

    def retained_projection[T](self, key: Hashable, *, kind: type[T], build: Callable[[], T]) -> T:
        """Share one immutable derivation of this generation's published registry content.

        ``key`` names every input ``build`` reads besides the generation, and
        ``build`` reads only this operation's authority: never profile data,
        and never a snapshot saved with a calculation, whose bytes are not this
        generation's. The value lives in the reader's accounted cache under the
        pinned generation, so a reader for another generation recomputes it.
        Any other reader builds afresh on every call, as :meth:`snapshot` does.
        """
        reader = self.reader
        if not isinstance(reader, SQLiteAuthorityReader):
            return build()
        value = reader.retain_projection(key, pin=self.generation, build=build)
        if not isinstance(value, kind):
            raise RegistryValidationError("registry projection resolved to an unexpected type")
        return value

    def build_unretained_snapshot(
        self,
        modelo_id: str | Modelo,
        /,
        *,
        filing_year: int,
        period: str,
        on: date | None = None,
        revision_id: RevisionId | None = None,
        grade: RegistryAuthorityGrade = RegistryAuthorityGrade.FILING,
    ) -> RegistrySnapshot:
        """Build one validated snapshot exactly as :meth:`snapshot` does, without sharing it.

        This is the same build behind a :meth:`snapshot` cache miss, proof use
        included, but the result is not retained in the reader's accounted
        cache. A caller visiting many coordinates once, such as the publication
        sweep over every declared selector, would otherwise fill the component
        budget with snapshots nobody asks for again and evict the components
        that later requests need. The components the build loads are cached as
        usual.
        """
        return self._build_snapshot(
            Modelo(modelo_id).value,
            filing_year=filing_year,
            period=period,
            on=on,
            revision_id=revision_id,
            grade=grade,
            use=RevisionSelectionUse.OPERATION,
        )

    def snapshot_proof_contract(self) -> SnapshotProofContract | None:
        """Return the snapshot proof contract this generation records, or ``None`` without proofs."""
        reader = self.reader
        return reader.snapshot_proof_contract() if isinstance(reader, SQLiteAuthorityReader) else None

    def _usable_snapshot_proof(
        self,
        selected: RevisionSelectionMetadata,
        normalized: str,
        *,
        filing_year: int,
        period: str,
        grade: RegistryAuthorityGrade,
    ) -> SnapshotCrossCheckProof | None:
        """Return publication's proof for this request when every trust condition holds.

        The admitted physical digest already covers the proof rows. The proof
        additionally needs this process to run the validator that proved it and
        a recorded cell whose revision is the one just selected.

        The validator identity is checked last, once a recorded cell would
        otherwise be used: it re-reads every source module of the validator, and
        a request publication did not prove takes full validation without it.
        """
        from .snapshot_proof import runtime_validator_matches, snapshot_proof_key

        reader = self.reader
        if not isinstance(reader, SQLiteAuthorityReader):
            return None
        contract = reader.snapshot_proof_contract()
        if contract is None:
            return None
        proof = reader.snapshot_proof(
            snapshot_proof_key(selected, modelo_id=normalized, filing_year=filing_year, period=period, grade=grade)
        )
        if proof is None or proof.revision_id != selected.id or not runtime_validator_matches(contract):
            return None
        return proof

    def _build_snapshot(
        self,
        normalized: str,
        *,
        filing_year: int,
        period: str,
        on: date | None,
        revision_id: RevisionId | None,
        grade: RegistryAuthorityGrade,
        use: RevisionSelectionUse,
    ) -> RegistrySnapshot:
        from .governed_fact_scope import validating_governed_facts
        from .schema_catalogues import RegistryCatalogues
        from .snapshot import build_validated_snapshot
        from .snapshot_references import collect_snapshot_ref_ids
        from .temporal import select_revision_metadata

        directory = self.modelo_directory(normalized)
        selected = select_revision_metadata(
            directory,
            filing_year=filing_year,
            period=period,
            on=on,
            revision_id=revision_id,
            use=use,
        )
        revision = self.revision_with_export_layouts(normalized, selected.id)
        modelo = directory.materialize(revision)
        legal_ids, source_ids = collect_snapshot_ref_ids(modelo, revision)
        globals_value = self.snapshot_globals()
        catalogues = RegistryCatalogues(
            legal={reference_id: self.legal_reference(reference_id) for reference_id in sorted(legal_ids)},
            sources={reference_id: self.source_reference(reference_id) for reference_id in sorted(source_ids)},
            convenio=globals_value.convenio,
            supplementary_ordenes=globals_value.supplementary_ordenes,
            supported_filing_years=directory.supported_filing_years,
            calculation_deltas=globals_value.calculation_deltas,
        )
        proof = (
            self._usable_snapshot_proof(selected, normalized, filing_year=filing_year, period=period, grade=grade)
            if on is None and revision_id is None and use is RevisionSelectionUse.OPERATION
            else None
        )
        with validating_governed_facts(self):
            return build_validated_snapshot(
                modelo,
                catalogues,
                filing_year=filing_year,
                period=period,
                authority=self,
                on=on,
                revision_id=revision_id,
                grade=grade,
                revision_directory=directory,
                proof=proof,
                use=use,
            )

    def resolve_governed_fact(self, query: GovernedFactQuery) -> ResolvedGovernedFact:
        """Resolve one fact once per query without revalidating its static component."""
        from .facts.resolution import resolve_validated_governed_fact

        with self._state_lock:
            cached = self._fact_resolutions.get(query)
            if cached is not None:
                return cached
            value = self.governed_fact(query.fact_id)
            resolved = resolve_validated_governed_fact(
                value,
                query,
                authority_digest=self.generation.logical_generation,
                support=self.supported_filing_years(),
            )
            if len(self._fact_resolutions) >= 1024:
                self._fact_resolutions.pop(next(iter(self._fact_resolutions)))
            self._fact_resolutions[query] = resolved
            return resolved

    def runtime_catalogue(self, family: str) -> object:
        """Load one named runtime catalogue family."""
        return self.reader.load(RuntimeCatalogueComponentQuery(family), pin=self.generation)

    def legal_reference(self, reference_id: str) -> LegalReference:
        """Load one legal declaration by canonical identity."""
        from .schema_references import LegalReference

        value = self.load(
            ReferenceComponentQuery(reference_id, AuthorityComponentKind.LEGAL_REFERENCE),
            pin=self.generation,
        )
        if not isinstance(value, LegalReference):
            raise RegistryValidationError("legal reference component decoded to an unexpected type")
        return value

    def source_reference(self, reference_id: str) -> SourceReference:
        """Load one public-source declaration by canonical identity."""
        from .schema_references import SourceReference

        value = self.load(
            ReferenceComponentQuery(reference_id, AuthorityComponentKind.SOURCE_REFERENCE),
            pin=self.generation,
        )
        if not isinstance(value, SourceReference):
            raise RegistryValidationError("source reference component decoded to an unexpected type")
        return value

    def export_layout(
        self,
        modelo_id: str | Modelo,
        revision_id: str,
        layout_id: str,
    ) -> ExportLayoutDefinition:
        """Load one separately addressable export layout."""
        from .schema_exports import ExportLayoutDefinition

        value = self.reader.load(
            ExportLayoutComponentQuery(Modelo(modelo_id).value, revision_id, layout_id),
            pin=self.generation,
        )
        if not isinstance(value, ExportLayoutDefinition):
            raise RegistryValidationError("export layout component decoded to an unexpected type")
        return value

    def form_layout(self, modelo_id: str | Modelo, revision_id: str) -> FormLayoutDefinition | None:
        """Load a revision's declared form layout, or ``None`` when it declares none.

        Absence is the inspection-only arm, not an error: the revision exists
        and has no published layout. An unknown revision still refuses.
        """
        from .schema_form_layouts import FormLayoutDefinition

        normalized = Modelo(modelo_id).value
        query = FormLayoutComponentQuery(normalized, revision_id)
        if query not in self.reader.component_queries():
            self.revision(normalized, revision_id)
            return None
        value = self.reader.load(query, pin=self.generation)
        if not isinstance(value, FormLayoutDefinition):
            raise RegistryValidationError("form layout component decoded to an unexpected type")
        return value

    def snapshot_form_layout(self, snapshot: RegistrySnapshot) -> FormLayoutDefinition | None:
        """Extend the authored layout with the admitted calculation-only evidence input.

        ``snapshot`` is the :class:`RegistrySnapshot` whose layout is extended.
        """
        from .schema_form_layouts import FormPlacementDefinition, FormPlacementKind

        layout = self.form_layout(snapshot.modelo.id, snapshot.revision.id)
        digest = snapshot.calculation_projection_digest
        if layout is None or digest is None:
            return layout
        delta = next(
            (
                item
                for item in self.snapshot_globals().calculation_deltas
                if item.modelo_id == snapshot.modelo.id and content_hash_hex(item.model_dump(mode="json")) == digest
            ),
            None,
        )
        if delta is None:
            raise RegistryValidationError("projected form layout requires its admitted calculation delta")
        placement = FormPlacementDefinition(casilla_id=delta.evidence_casilla_id, kind=FormPlacementKind.WORKING_FIGURE)
        return layout.model_copy(update={"placements": (*layout.placements, placement)})

    def legal_evidence(self, legal_reference_id: str) -> PublishedLegalEvidence:
        """Load one publisher-captured legal evidence projection."""
        value = self.reader.load(
            EvidenceComponentQuery(legal_reference_id, AuthorityComponentKind.LEGAL_EVIDENCE),
            pin=self.generation,
        )
        if not isinstance(value, PublishedLegalEvidence):
            raise RegistryValidationError("legal evidence component decoded to an unexpected type")
        return value

    def capture_law_selected_projection(
        self,
        modelo_id: str,
        *,
        filing_year: int,
        period: str,
        on: date | None = None,
        grade: RegistryAuthorityGrade | None = None,
    ) -> RegistryAuthorityCapture:
        """Capture a law-selected inspection or grade-admitted snapshot from this generation.

        ``grade=None`` selects the static inspection; supplying a grade selects
        the snapshot admission path. The capture compares current against every
        coordinate read from the same admitted generation in this process.
        """
        from .snapshot_references import collect_snapshot_ref_ids
        from .static_inspection import RegistryRevisionInspection
        from .temporal import select_revision_metadata

        normalized = Modelo(modelo_id).value
        projection: RegistryAuthorityProjection
        if grade is None:
            directory = self.modelo_directory(normalized)
            selected = select_revision_metadata(directory, filing_year=filing_year, period=period, on=on)
            revision = self.revision(normalized, selected.id)
            modelo = directory.materialize(revision)
            legal_ids, source_ids = collect_snapshot_ref_ids(modelo, revision)
            projection = RegistryRevisionInspection.from_revision(
                modelo=modelo,
                revision=revision,
                source_root=None,
                sources={source_id: self.source_reference(source_id) for source_id in source_ids},
                legal_ref_ids=frozenset(legal_ids),
            )
        else:
            projection = self.snapshot(normalized, filing_year=filing_year, period=period, on=on, grade=grade)
        return RegistryAuthorityCapture(
            projection=projection,
            comparison_domain=_published_capture_domain(self.generation),
            generation=_REGISTRY_CAPTURE_GENERATION,
        )

    def read_current_coordinate(self) -> RegistryAuthorityCurrentCoordinate:
        """Return the current coordinate captures from this generation compare against."""
        return RegistryAuthorityCurrentCoordinate(
            comparison_domain=_published_capture_domain(self.generation),
            generation=_REGISTRY_CAPTURE_GENERATION,
        )

    def source_evidence(self, source_reference_id: str) -> PublishedSourceEvidence:
        """Load one publisher-captured public source payload."""
        value = self.reader.load(
            EvidenceComponentQuery(source_reference_id, AuthorityComponentKind.SOURCE_EVIDENCE),
            pin=self.generation,
        )
        if not isinstance(value, PublishedSourceEvidence):
            raise RegistryValidationError("source evidence component decoded to an unexpected type")
        return value


class IndexedRegistryAuthority:
    """Own the admitted SQLite reader and issue generation-pinned operation leases."""

    def __init__(self, descriptor_path: Path) -> None:
        """Open one descriptor-selected generation without hydrating components."""
        self._descriptor_path = descriptor_path.resolve()
        self._reader = SQLiteAuthorityReader(self._descriptor_path)
        self._operation = PinnedAuthorityOperation(self._reader, self._reader.pin())
        self._descriptor_digest = sha256_hex(self._descriptor_path.read_bytes())
        self._retired_readers: list[SQLiteAuthorityReader] = []
        self._reader_lock = RLock()

    @contextmanager
    def operation(self) -> Generator[PinnedAuthorityOperation]:
        """Pin one reader incarnation for a complete application operation."""
        from .governed_fact_scope import validating_governed_facts

        with self.lease_operation() as operation, validating_governed_facts(operation):
            yield operation

    @contextmanager
    def lease_operation(self) -> Generator[PinnedAuthorityOperation]:
        """Retain a reader across tasks without borrowing another task's fact scope.

        Long-lived hosts pair this physical lease with a separate
        ``validating_governed_facts`` scope in each task performing work.
        Ordinary callers use ``operation`` to acquire both together.
        """
        reader, operation = self._authority_for_operation()
        try:
            with reader.lease() as generation:
                if generation != operation.generation:
                    raise RegistrySnapshotError("authority operation generation disagrees with its reader lease")
                yield operation
        finally:
            self._close_retired_readers()

    def close(self) -> None:
        """Close the reader after every operation lease has ended.

        Every reader is checked before any is closed, so a refusal leaves the
        owner whole: a retired generation still serving an operation must not
        leave the current one closed behind it.
        """
        with self._reader_lock:
            readers = (self._reader, *self._retired_readers)
            if any(reader.active_leases for reader in readers):
                raise AuthorityStoreError("cannot close an authority reader while operations hold leases")
            for reader in readers:
                reader.close()
            self._retired_readers.clear()

    def _authority_for_operation(self) -> tuple[SQLiteAuthorityReader, PinnedAuthorityOperation]:
        """Return the shared operation cache for the currently admitted reader generation."""
        with self._reader_lock:
            descriptor_digest = sha256_hex(self._descriptor_path.read_bytes())
            if descriptor_digest == self._descriptor_digest:
                return self._reader, self._operation
            replacement = SQLiteAuthorityReader(self._descriptor_path)
            self._retired_readers.append(self._reader)
            self._reader = replacement
            self._operation = PinnedAuthorityOperation(replacement, replacement.pin())
            self._descriptor_digest = descriptor_digest
            return replacement, self._operation

    def _close_retired_readers(self) -> None:
        """Close old generations once their last in-flight operation releases."""
        with self._reader_lock:
            still_leased: list[SQLiteAuthorityReader] = []
            for reader in self._retired_readers:
                if reader.active_leases:
                    still_leased.append(reader)
                else:
                    reader.close()
            self._retired_readers = still_leased


_bundled_indexed_authority_lock = RLock()
bundled_indexed_authority_owner: IndexedRegistryAuthority | None = None
"""The process-shared owner :func:`bundled_indexed_authority` returns; ``None`` before first use and after release."""


def bundled_indexed_authority() -> IndexedRegistryAuthority:
    """Return the process-shared descriptor-following indexed authority owner."""
    global bundled_indexed_authority_owner
    with _bundled_indexed_authority_lock:
        if bundled_indexed_authority_owner is None:
            bundled_indexed_authority_owner = IndexedRegistryAuthority(
                authority_location.bundled_authority_descriptor_path()
            )
        return bundled_indexed_authority_owner


def release_bundled_indexed_authority() -> bool:
    """Close the process-shared authority owner and forget it, unless an operation still holds it.

    :func:`bundled_indexed_authority` admits its database on first use and then
    holds it open for as long as the process keeps the owner. A long-lived host
    releases it on its orderly shutdown, so the database's file handles close
    then rather than at interpreter teardown. A later
    :func:`bundled_indexed_authority` call admits whatever generation the
    selector names at that point. Releasing when no owner is open does nothing.

    An operation still holding a lease keeps the owner open and shared, since
    closing it would fail that operation mid-read. That refusal is logged rather
    than raised: a host releases on its way out, and a raise there would replace
    the exit it is completing.

    Returns:
        Whether the process holds no shared owner afterwards.
    """
    global bundled_indexed_authority_owner
    with _bundled_indexed_authority_lock:
        if bundled_indexed_authority_owner is None:
            return True
        try:
            bundled_indexed_authority_owner.close()
        except AuthorityStoreError as refusal:
            _LOGGER.warning("the shared registry authority stayed open: %s", str(refusal))
            return False
        bundled_indexed_authority_owner = None
        return True
