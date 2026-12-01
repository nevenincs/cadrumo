"""Review-package build and integrity verification for accountant handoff.

A review package is a shareable, checksum-verifiable ZIP archive assembled
from an already-verified or filed :class:`~CalculationRevision`:
a summary a person reads first, in the operator's language, the fichero-BOE
draft export bytes, the revision's typed casilla observations (regulatory
grounding included), its bundled ledger filing evidence (when present), and a
small package-info descriptor binding everything to the source work unit /
modelo / period. The descriptor names no profile: a package leaves the
machine, and the profile's storage identity has no reader on the other side.

This module builds and verifies review packages. It reuses the corpus-bundle
checksum-manifest primitive (:func:`~core.corpus_manifest.manifest.build_corpus_bundle`
/ :func:`~core.corpus_manifest.manifest.verify_corpus_bundle`) rather than
re-deriving SHA-256 bundling logic: a review package is, mechanically, a
:class:`~core.corpus_manifest.manifest.CorpusManifest`-checksummed zip whose
members happen to be filing artefacts instead of corpus reference files.

Cryptographic signing (ed25519 sender/recipient identity) and the
counter-signed accountant feedback-package round trip are explicitly OUT OF
SCOPE for this module; :func:`verify_review_package` is an INTEGRITY check
only (did every member arrive byte-for-byte as built), not an authenticity
check (who built it). A future slice adds signing and the counter-sign
receipt workflow on top of the manifest this module produces.

The package is a plaintext operator-directed handoff artefact — the operator
explicitly requested a shareable export, mirroring the existing
:meth:`~application.evidence.service.EvidenceBundleService.export` and
:func:`~application.modelo.export.export_modelo_revision` plaintext-export
exceptions. Nothing here mutates encrypted bucket state or persists a new
catalogue record; the ZIP is written directly to the caller-supplied path.

See Also:
    :func:`~application.modelo.export.export_modelo_revision`:
        Produces the fichero-BOE draft bytes bundled into the package.
    :class:`~LedgerFilingEvidence`:
        The bundled ledger fact basis included when present on the revision.
    :func:`~core.corpus_manifest.manifest.build_corpus_bundle`:
        The reused checksum-manifest zip-build primitive.
    :func:`~core.corpus_manifest.manifest.verify_corpus_bundle`:
        The reused checksum-manifest zip-verify primitive.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

from pydantic import BaseModel, Field, StringConstraints, TypeAdapter, model_validator

from ...core.corpus_manifest.errors import CorpusBundleError, CorpusManifestTamperError
from ...core.corpus_manifest.manifest import build_corpus_bundle, verify_corpus_bundle
from ...core.errors.hierarchy import CadrumoError, TerminalPreconditionErrorMixin, pydantic_validation_boundary
from ...core.external_constants import UTF_8_ENCODING, OutputLanguage
from ...core.filing_year import FilingYear
from ...core.identity.hex_ids import CalculationRevisionId, WorkUnitId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...core.time.clock import now
from ...domain.calculations.registry.schema_references import RegistrySnapshotRef
from ...domain.invoices.models import Invoice
from ...domain.modelos.calculation_revision import CURRENT_SEALED_REVISION_STATES, CalculationRevision
from ...domain.modelos.filing_text import ACTOR_LABEL_MAX_LENGTH
from ...domain.modelos.work_unit import WorkUnit
from ..calculations.revision_carry_gate import revision_carry_outcome
from .lifecycle_view_refusal_doors import unit_revisions_verdict
from .refusal_door_verdicts import (
    caller_defect_verdict,
    registry_defect_verdict,
    safety_stop_verdict,
    stored_defect_verdict,
)
from .review_package_summary import ReviewPackageTaxpayer, review_package_summary
from .review_package_text import ReviewPackageNote

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation

#: Wire-format version of the review-package descriptor. Bumped when the
#: package-info schema changes shape. Version 2 stopped naming the profile.
_PACKAGE_INFO_VERSION = 2

#: The descriptor version that still named the profile's storage identity. A
#: package built under it verifies unchanged; the identity it carries is read
#: past, because nothing on either side of the handoff needs it.
_PROFILE_NAMING_PACKAGE_INFO_VERSION = 1
_PROFILE_NAMING_FIELD = "bucket_id"

#: The descriptor read as plain JSON fields, before its model validates it.
_DESCRIPTOR_FIELDS: TypeAdapter[dict[str, object]] = TypeAdapter(dict[str, object])

#: Canonical member names inside every review package. Fixed so a receiving
#: side (a future counter-sign import verb) can address members by name
#: rather than re-deriving them from the manifest.
_PACKAGE_INFO_MEMBER = "package-info.json"
_REVISION_MEMBER = "revision.json"
_EVIDENCE_MEMBER = "evidence.json"
_DRAFT_MEMBER = "draft.fichero-boe"

#: Revision states eligible for review-package build. A draft that has not
#: yet reached verified-complete has no filing-grade grounding to share; a
#: superseded revision is stale and must not be handed to an accountant as
#: current.


ReviewPackageActor = Annotated[
    str,
    StringConstraints(min_length=1, max_length=ACTOR_LABEL_MAX_LENGTH),
]
"""Who built, counter-signed or submitted a review package.

Reads the same :data:`~domain.modelos.filing_text.ACTOR_LABEL_MAX_LENGTH` as
:obj:`ModeloActorLabel`, because one operator resolver feeds both. It kept its
own 128 while the filing label capped at 64, and this docstring used to record
that as unexplained; the reconciliation widened the filing label rather than
narrowing this one, so nothing previously accepted is now refused.
"""


class ReviewPackageError(TerminalPreconditionErrorMixin[object], CadrumoError):
    """Base error for review-package build/verify failures."""


class ReviewPackageRevisionStateError(ReviewPackageError):
    """Raised when the source revision is not eligible for a review package.

    Eligible states are ``VERIFICADO_COMPLETO`` and ``PRESENTADO`` (see
    :data:`CURRENT_SEALED_REVISION_STATES`): a review package shares a filing-grade
    figure with an accountant, so a bare draft or a superseded revision is
    refused before any bytes are written.
    """


class ReviewPackageIntegrityError(ReviewPackageError):
    """Raised when a review package fails checksum-manifest verification.

    Wraps the underlying :class:`~core.corpus_manifest.errors.CorpusBundleError`
    family (missing/unexpected/mismatched members, manifest tamper, or a
    structurally invalid archive) behind one review-package-scoped error so
    callers do not need to import the corpus-manifest error hierarchy.
    """


class ReviewPackageManifest(BaseModel):
    """Package-info descriptor embedded in every review package as JSON.

    Distinct from the reused :class:`~core.corpus_manifest.manifest.CorpusManifest`
    (which only knows file names, sizes, and digests): this descriptor
    carries the review-domain identity — which work unit, calculation
    revision, modelo, and period the package represents — so a receiving side
    can address the package without re-parsing the fichero bytes. A recipient
    returning feedback addresses it by ``work_unit_id`` and
    ``calculation_revision_id``; ``registry_snapshot_ref`` lets verification
    re-confirm the registry revision. It names no profile.
    """

    model_config = STRICT_FROZEN_CONFIG

    package_info_version: int = Field(default=_PACKAGE_INFO_VERSION, ge=1)
    work_unit_id: WorkUnitId
    calculation_revision_id: CalculationRevisionId
    registry_snapshot_ref: RegistrySnapshotRef
    modelo: str = Field(min_length=1, max_length=16)
    filing_year: FilingYear
    period: Period
    revision_state: str = Field(min_length=1)
    has_ledger_evidence: bool
    built_at: datetime
    built_by: ReviewPackageActor
    notes: ReviewPackageNote = ""

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _registry_coordinate_matches_manifest(self) -> ReviewPackageManifest:
        expected = RegistrySnapshotRef(
            modelo=self.modelo,
            revision_id=self.registry_snapshot_ref.revision_id,
            modelo_year=self.filing_year,
            period=self.period.registry_token,
        )
        if self.registry_snapshot_ref != expected:
            raise ValueError("review-package registry_snapshot_ref must match modelo, filing_year, and period")
        return self


class ReviewPackageBuildResult(BaseModel):
    """Receipt produced by :func:`build_review_package`."""

    model_config = STRICT_FROZEN_CONFIG

    output_path: Path
    manifest: ReviewPackageManifest
    corpus_root_name: str = Field(min_length=1)
    member_count: int = Field(ge=1)


class ReviewPackageVerification(BaseModel):
    """Outcome of :func:`verify_review_package`.

    ``missing`` / ``unexpected`` / ``mismatched`` mirror
    :class:`~core.corpus_manifest.manifest.CorpusBundleVerification` exactly (the
    review package's checksum layer IS a corpus bundle); ``manifest`` is the
    review-specific :class:`ReviewPackageManifest` recovered from the
    package's ``package-info.json`` member once the archive is confirmed
    clean enough to read it.
    """

    model_config = STRICT_FROZEN_CONFIG

    manifest: ReviewPackageManifest
    missing: tuple[str, ...] = Field(default=())
    unexpected: tuple[str, ...] = Field(default=())
    mismatched: tuple[str, ...] = Field(default=())

    @property
    def is_clean(self) -> bool:
        """Return ``True`` iff every archived member matches its checksum record."""
        return not (self.missing or self.unexpected or self.mismatched)


def build_review_package(
    *,
    revision: CalculationRevision,
    work_unit: WorkUnit,
    draft_bytes: bytes,
    output_path: Path,
    built_by: str,
    operation: PinnedAuthorityOperation,
    invoices: Mapping[str, Invoice],
    taxpayer: ReviewPackageTaxpayer | None,
    language: OutputLanguage,
    notes: str = "",
    generated_at: datetime | None = None,
) -> ReviewPackageBuildResult:
    """Assemble a shareable, checksum-verifiable review package ZIP.

    ``revision`` must be in a filing-grade state (``VERIFICADO_COMPLETO`` or
    ``PRESENTADO``); see :data:`CURRENT_SEALED_REVISION_STATES`. ``work_unit`` is
    the revision's parent (carries ``modelo`` / ``filing_year``
    / ``period``, which :class:`CalculationRevision` itself does not store);
    the caller must confirm ``work_unit.work_unit_id == revision.work_unit_id``
    before calling — this function trusts that binding rather than
    re-resolving it, keeping this module free of a catalogue-repository
    dependency. ``draft_bytes`` is the already-rendered fichero-BOE artefact
    (the caller obtains this from
    :func:`~application.modelo.export.export_modelo_revision`, which owns every
    export-time safety gate — evidence completeness, cross-period clean
    state, IVA wallet reconciliation — so this function does not re-validate
    export eligibility beyond the revision-state check above).

    The package bundles five members under a checksum manifest built by
    :func:`~core.corpus_manifest.manifest.build_corpus_bundle` (reused verbatim,
    not re-derived):

    * the summary, named in ``language`` so it sorts first, which a person
      reads: the modelo, period and state in words, ``taxpayer``, when it was
      prepared, every box the revision sets and the movements it rests on,
      each linked invoice named from ``invoices`` by its number and
      counterparty (see
      :func:`~application.modelo.review_package_summary.review_package_summary`).
    * ``draft.fichero-boe`` — the rendered filing artefact bytes.
    * ``revision.json`` — the full :class:`CalculationRevision`, including
      its typed ``observations`` (legal_refs / source_refs grounding for
      every casilla).
    * ``evidence.json`` — the revision's bundled
      :class:`~LedgerFilingEvidence` when present, or an
      explicit ``{"present": false}`` marker when the revision carries no
      ledger evidence (a non-ledger modelo, or a manual-only filing).
    * ``package-info.json`` — the :class:`ReviewPackageManifest` descriptor.

    Members are packed from memory by
    :func:`~core.corpus_manifest.manifest.build_corpus_bundle`, which writes
    atomically (temp-file-then-rename) so a build failure never leaves a
    partial package at ``output_path``. No member is ever written as a
    plaintext file of its own: only the finished archive reaches disk.

    Raises:
        ReviewPackageRevisionStateError: If ``revision.state`` is not in
            :data:`CURRENT_SEALED_REVISION_STATES`.
        ReviewPackageError: If ``work_unit.work_unit_id`` does not match
            ``revision.work_unit_id``.
    """
    if work_unit.work_unit_id != revision.work_unit_id:
        raise ReviewPackageError(
            translated_message="application.modelo.errors.review_package_generic",
            context={
                "work_unit_id": work_unit.work_unit_id,
                "revision_work_unit_id": revision.work_unit_id,
            },
            precondition_verdict=caller_defect_verdict("review_package_unit_revision_pair"),
        )
    if revision.registry_snapshot_ref != RegistrySnapshotRef(
        modelo=work_unit.modelo,
        revision_id=work_unit.revision_id,
        modelo_year=work_unit.filing_year,
        period=work_unit.period.registry_token,
    ):
        raise ReviewPackageError(
            translated_message="application.modelo.errors.review_package_generic",
            context={"work_unit_id": work_unit.work_unit_id, "detail": "registry snapshot coordinate mismatch"},
            precondition_verdict=stored_defect_verdict("review_package_snapshot_coordinate"),
        )
    carry_outcome = revision_carry_outcome(revision.registry_snapshot_ref, operation=operation)
    if carry_outcome.refused:
        raise ReviewPackageError(
            translated_message="application.modelo.errors.review_package_generic",
            context={
                "work_unit_id": work_unit.work_unit_id,
                "detail": carry_outcome.detail or "registry revision cannot be re-confirmed",
            },
            precondition_verdict=registry_defect_verdict("review_package_revision_reconfirmed"),
        )
    if revision.state not in CURRENT_SEALED_REVISION_STATES:
        raise ReviewPackageRevisionStateError(
            translated_message="application.modelo.errors.review_package_revision_state",
            context={
                "calculation_revision_id": revision.calculation_revision_id,
                "state": revision.state.value,
                "eligible_states": ", ".join(sorted(s.value for s in CURRENT_SEALED_REVISION_STATES)),
            },
            precondition_verdict=unit_revisions_verdict("review_package_revision_state", work_unit.work_unit_id),
        )

    built_at = generated_at or now()
    manifest = ReviewPackageManifest(
        work_unit_id=work_unit.work_unit_id,
        calculation_revision_id=revision.calculation_revision_id,
        registry_snapshot_ref=revision.registry_snapshot_ref,
        modelo=str(work_unit.modelo),
        filing_year=work_unit.filing_year,
        period=work_unit.period,
        revision_state=revision.state.value,
        has_ledger_evidence=_carries_ledger_evidence(revision),
        built_at=built_at,
        built_by=built_by,
        notes=notes,
    )

    evidence_payload = (
        revision.ledger_filing_evidence.model_dump_json(indent=2)
        if revision.ledger_filing_evidence is not None
        else '{"present": false}'
    )

    # The members are plaintext filing evidence, so they are handed to the
    # bundle builder as bytes: none of them exists as a file of its own that a
    # hard process stop could strand beside the destination.
    summary = review_package_summary(
        revision=revision,
        work_unit=work_unit,
        invoices=invoices,
        taxpayer=taxpayer,
        built_at=built_at,
        notes=notes,
        draft_file_name=_DRAFT_MEMBER,
        language=language,
        operation=operation,
    )
    members = {
        summary.file_name: summary.encoded(),
        _DRAFT_MEMBER: draft_bytes,
        _REVISION_MEMBER: revision.model_dump_json(indent=2).encode(UTF_8_ENCODING),
        _EVIDENCE_MEMBER: evidence_payload.encode(UTF_8_ENCODING),
        _PACKAGE_INFO_MEMBER: manifest.model_dump_json(indent=2).encode(UTF_8_ENCODING),
    }
    corpus_root_name = f"review-package:{revision.calculation_revision_id[:16]}"
    corpus_manifest = build_corpus_bundle(
        members,
        corpus_root_name=corpus_root_name,
        output_path=output_path,
        generated_at=built_at,
    )

    return ReviewPackageBuildResult(
        output_path=output_path,
        manifest=manifest,
        corpus_root_name=corpus_root_name,
        member_count=len(corpus_manifest.entries),
    )


def _carries_ledger_evidence(revision: CalculationRevision) -> bool:
    """Whether the revision's bundled evidence names any movement or hand-entered fact.

    An evidence record captured over an empty ledger selection exists but shows
    nothing, so the descriptor does not claim it as ledger evidence.
    """
    evidence = revision.ledger_filing_evidence
    return evidence is not None and bool(evidence.rows or evidence.manual_entries)


def verify_review_package(
    package_path: Path,
    *,
    operation: PinnedAuthorityOperation,
) -> ReviewPackageVerification:
    """Verify a review package's checksum manifest and recover its descriptor.

    Delegates the checksum layer entirely to
    :func:`~core.corpus_manifest.manifest.verify_corpus_bundle` (no hashing logic
    is re-derived here). When the archive is clean, the embedded
    ``package-info.json`` member is loaded and validated into a
    :class:`ReviewPackageManifest`. A dirty archive still returns a best-effort
    manifest recovery when ``package-info.json`` itself matches its checksum
    record (so the caller can report WHICH package failed even when some
    other member is missing or mismatched); if the descriptor itself cannot
    be recovered, verification fails loudly rather than fabricating a
    manifest.

    This is an INTEGRITY check only: it confirms every archived member
    matches the manifest byte-for-byte. It makes no claim about WHO built the
    package (that is the deferred cryptographic-signing slice).

    Raises:
        FileNotFoundError: If ``package_path`` does not exist.
        ReviewPackageIntegrityError: If the archive is not a valid zip, the
            embedded corpus manifest is absent/structurally invalid/tampered,
            or the ``package-info.json`` member cannot be recovered.
    """
    try:
        result = verify_corpus_bundle(package_path)
    except (CorpusBundleError, CorpusManifestTamperError) as exc:
        raise ReviewPackageIntegrityError(
            translated_message="application.modelo.errors.review_package_integrity",
            context={"package_path": str(package_path), "detail": str(exc)},
            precondition_verdict=safety_stop_verdict("review_package_integrity"),
        ) from exc

    manifest = _recover_package_manifest(
        package_path,
        result_missing=result.missing,
        result_mismatched=result.mismatched,
    )
    carry_outcome = revision_carry_outcome(manifest.registry_snapshot_ref, operation=operation)
    if carry_outcome.refused:
        raise ReviewPackageIntegrityError(
            translated_message="application.modelo.errors.review_package_integrity",
            context={
                "package_path": str(package_path),
                "detail": carry_outcome.detail or "registry revision cannot be re-confirmed",
            },
            precondition_verdict=registry_defect_verdict("review_package_revision_reconfirmed"),
        )

    return ReviewPackageVerification(
        manifest=manifest,
        missing=tuple(sorted(m for m in result.missing if m != _PACKAGE_INFO_MEMBER)),
        unexpected=result.unexpected,
        mismatched=tuple(sorted(m for m in result.mismatched if m != _PACKAGE_INFO_MEMBER)),
    )


def _recover_package_manifest(
    package_path: Path,
    *,
    result_missing: tuple[str, ...],
    result_mismatched: tuple[str, ...],
) -> ReviewPackageManifest:
    """Load and validate the embedded ``package-info.json`` descriptor.

    Raises :class:`ReviewPackageIntegrityError` when the descriptor member is
    itself missing, mismatched, or structurally invalid — the descriptor is
    the one member verification cannot proceed without.
    """
    import json
    import zipfile

    from pydantic import ValidationError

    if _PACKAGE_INFO_MEMBER in result_missing or _PACKAGE_INFO_MEMBER in result_mismatched:
        raise ReviewPackageIntegrityError(
            translated_message="application.modelo.errors.review_package_integrity",
            context={
                "package_path": str(package_path),
                "detail": f"embedded descriptor {_PACKAGE_INFO_MEMBER!r} is missing or checksum-mismatched",
            },
            precondition_verdict=safety_stop_verdict("review_package_integrity"),
        )
    try:
        with zipfile.ZipFile(package_path, mode="r") as archive:
            raw = archive.read(_PACKAGE_INFO_MEMBER)
        # ``model_validate_json`` (not ``model_validate`` over ``json.loads``
        # output) so pydantic's own JSON-mode datetime/period parsing applies;
        # the strict frozen config used across this module rejects a bare ISO
        # datetime *string* handed to ``model_validate`` via a plain dict.
        return ReviewPackageManifest.model_validate_json(_without_profile_naming(raw))
    except (KeyError, zipfile.BadZipFile, json.JSONDecodeError, ValidationError) as exc:
        raise ReviewPackageIntegrityError(
            translated_message="application.modelo.errors.review_package_integrity",
            context={"package_path": str(package_path), "detail": str(exc)},
            precondition_verdict=safety_stop_verdict("review_package_integrity"),
        ) from exc


def _without_profile_naming(raw: bytes) -> bytes:
    """A version-one descriptor without the profile identity it named, else ``raw`` unchanged.

    The archive's checksum manifest covers the member as it was built; only the
    parsed descriptor drops the field.
    """
    document = _DESCRIPTOR_FIELDS.validate_json(raw)
    if (
        document.get("package_info_version") == _PROFILE_NAMING_PACKAGE_INFO_VERSION
        and _PROFILE_NAMING_FIELD in document
    ):
        del document[_PROFILE_NAMING_FIELD]
        return _DESCRIPTOR_FIELDS.dump_json(document)
    return raw


def assert_review_package_verifies(
    package_path: Path,
    *,
    operation: PinnedAuthorityOperation,
) -> ReviewPackageManifest:
    """Verify ``package_path`` and raise on any drift; return its descriptor on success.

    Mirrors ``core.corpus_manifest.assert_corpus_bundle_verifies``
    for the review-package surface: the operator-facing assertion a receiving
    side calls before trusting a handed-over package.
    """
    verification = verify_review_package(package_path, operation=operation)
    if not verification.is_clean:
        raise ReviewPackageIntegrityError(
            translated_message="application.modelo.errors.review_package_integrity",
            context={
                "package_path": str(package_path),
                "detail": (
                    f"missing={list(verification.missing)} "
                    f"unexpected={list(verification.unexpected)} "
                    f"mismatched={list(verification.mismatched)}"
                ),
                "missing": ", ".join(verification.missing),
                "unexpected": ", ".join(verification.unexpected),
                "mismatched": ", ".join(verification.mismatched),
            },
            precondition_verdict=safety_stop_verdict("review_package_integrity"),
        )
    return verification.manifest


__all__ = [
    "ReviewPackageBuildResult",
    "ReviewPackageError",
    "ReviewPackageIntegrityError",
    "ReviewPackageManifest",
    "ReviewPackageRevisionStateError",
    "ReviewPackageVerification",
    "assert_review_package_verifies",
    "build_review_package",
    "verify_review_package",
]
