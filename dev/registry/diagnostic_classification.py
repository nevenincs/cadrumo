"""Static filing-revision diagnostics after strict registry admission fails.

The classification capability deliberately exposes immutable inspection facts,
not a runtime registry authority.  It lets export conformance tooling explain a
strict-load refusal without gaining a path to calculate, render, or file.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.domain.calculations.registry.errors import RegistrySnapshotError, RegistryValidationError
from cadrumo.domain.calculations.registry.governed_fact_scope import CandidateFactAuthority, validating_governed_facts
from cadrumo.domain.calculations.registry.ids import ModeloId, RevisionId
from cadrumo.domain.calculations.registry.schema import ModeloDefinition, ModeloRevision, RegistrySnapshot
from cadrumo.domain.calculations.registry.schema_catalogues import RegistryCatalogues
from cadrumo.domain.calculations.registry.snapshot import build_validated_snapshot
from cadrumo.domain.calculations.registry.static_inspection import (
    RegistryRevisionInspection,
    StaticGeneratedArtifactInspection,
    StaticGeneratedArtifactSource,
)

from .compiler.authority_state import source_root_for
from .maintenance_support import coverage_assessment_floor, coverage_assessment_horizon, revision_selection_coordinates

if TYPE_CHECKING:
    from cadrumo.domain.calculations.registry.authority import ValidatedRegistryAuthority


@dataclass(frozen=True, slots=True)
class RegistryDiagnosticFilingRevision:
    """Static filing-revision facts admitted for diagnostic classification.

    This projection carries no :class:`RegistrySnapshot` and no authority
    capability.  Its optional inspection is the existing static-only
    projection used by generated-artifact verification.
    """

    modelo: ModeloId
    revision: RevisionId
    selection_coordinates: tuple[tuple[int, str], ...]
    layout_ids: tuple[str, ...]
    layout_json: str | None
    inspection: StaticGeneratedArtifactInspection | None
    refusal_reason: str | None = None
    refusal_detail: str | None = None


@dataclass(frozen=True, slots=True)
class UnvalidatedRegistryClassification:
    """Narrow, read-only classification capability after strict loading fails.

    It intentionally exposes only static, per-revision classification facts.
    It cannot snapshot, calculate, render, or act as a runtime registry
    authority.
    """

    strict_validation_error: str
    filing_revisions: tuple[RegistryDiagnosticFilingRevision, ...]


def derive_filing_revision_classifications(
    authority: ValidatedRegistryAuthority,
) -> tuple[RegistryDiagnosticFilingRevision, ...]:
    """Copy every filing revision into static law-selection classification facts.

    The supplied authority is used only while this function runs.  Returned
    facts contain immutable coordinates, error text, and minimal static
    layout/inspection projections; they retain no authority, snapshot, or
    service object.
    """
    return _derive_filing_revision_classifications(
        authority.modelos,
        authority.catalogues,
        source_root=source_root_for(authority),
    )


def _selection_coordinates_for_revision(
    modelo: ModeloDefinition,
    revision: ModeloRevision,
    *,
    assessment_horizon: int,
    assessment_floor: int,
) -> tuple[tuple[int, str], ...] | RegistryDiagnosticFilingRevision:
    """Resolve the revision's supported coordinates or preserve selection refusal."""
    try:
        coordinates = revision_selection_coordinates(
            revision,
            assessment_horizon=assessment_horizon,
            assessment_floor=assessment_floor,
        )
    except ValueError as error:
        return RegistryDiagnosticFilingRevision(
            modelo=modelo.id,
            revision=revision.id,
            selection_coordinates=(),
            layout_ids=(),
            layout_json=None,
            inspection=None,
            refusal_reason="law_selection_failed",
            refusal_detail=str(error),
        )
    if not coordinates:
        return RegistryDiagnosticFilingRevision(
            modelo=modelo.id,
            revision=revision.id,
            selection_coordinates=(),
            layout_ids=(),
            layout_json=None,
            inspection=None,
            refusal_reason="law_selection_failed",
            refusal_detail="the revision has no coordinate inside the supported filing-years envelope",
        )
    return coordinates


def _static_revision_inspection(
    modelo: ModeloDefinition,
    revision: ModeloRevision,
    catalogues: RegistryCatalogues,
    *,
    source_root: Path,
    selection_coordinates: tuple[tuple[int, str], ...],
) -> StaticGeneratedArtifactInspection | RegistryDiagnosticFilingRevision:
    """Copy static inspection facts or return the declared inspection refusal."""
    try:
        inspection = RegistryRevisionInspection.from_revision(
            modelo=modelo,
            revision=revision,
            source_root=source_root,
            sources=catalogues.sources,
            legal_ref_ids=frozenset(catalogues.legal),
        )
        return _static_generated_artifact_inspection(inspection)
    except ValueError as error:
        return RegistryDiagnosticFilingRevision(
            modelo=modelo.id,
            revision=revision.id,
            selection_coordinates=selection_coordinates,
            layout_ids=tuple(str(layout.id) for layout in revision.export_layouts),
            layout_json=None,
            inspection=None,
            refusal_reason="revision_validation_failed",
            refusal_detail=str(error),
        )


def _filing_snapshots_for_coordinates(
    modelo: ModeloDefinition,
    revision: ModeloRevision,
    catalogues: RegistryCatalogues,
    *,
    selection_coordinates: tuple[tuple[int, str], ...],
    static_inspection: StaticGeneratedArtifactInspection,
) -> tuple[RegistrySnapshot, ...] | RegistryDiagnosticFilingRevision:
    """Build the selected filing snapshots or retain the exact refusal class."""
    try:
        authority = CandidateFactAuthority(catalogues.facts, catalogues.require_supported_filing_years())
        with validating_governed_facts(authority):
            snapshots = tuple(
                build_validated_snapshot(
                    modelo,
                    catalogues,
                    filing_year=filing_year,
                    period=period,
                    authority=authority,
                    grade=RegistryAuthorityGrade.FILING,
                )
                for filing_year, period in selection_coordinates
            )
    except RegistryValidationError as error:
        layout = revision.export_layouts[0] if len(revision.export_layouts) == 1 else None
        return RegistryDiagnosticFilingRevision(
            modelo=modelo.id,
            revision=revision.id,
            selection_coordinates=selection_coordinates,
            layout_ids=tuple(str(item.id) for item in revision.export_layouts),
            layout_json=None if layout is None else layout.model_dump_json(),
            inspection=static_inspection,
            refusal_reason="revision_validation_failed",
            refusal_detail=str(error),
        )
    except RegistrySnapshotError as error:
        return RegistryDiagnosticFilingRevision(
            modelo=modelo.id,
            revision=revision.id,
            selection_coordinates=selection_coordinates,
            layout_ids=(),
            layout_json=None,
            inspection=static_inspection,
            refusal_reason="law_selection_failed",
            refusal_detail=str(error),
        )
    if any(snapshot.revision.id != revision.id for snapshot in snapshots):
        return RegistryDiagnosticFilingRevision(
            modelo=modelo.id,
            revision=revision.id,
            selection_coordinates=selection_coordinates,
            layout_ids=(),
            layout_json=None,
            inspection=static_inspection,
            refusal_reason="law_selection_failed",
            refusal_detail="a filing-grade snapshot selected a different revision",
        )
    return snapshots


def _layout_classification(
    modelo: ModeloDefinition,
    revision: ModeloRevision,
    selection_coordinates: tuple[tuple[int, str], ...],
    static_inspection: StaticGeneratedArtifactInspection,
    snapshots: tuple[RegistrySnapshot, ...],
) -> RegistryDiagnosticFilingRevision:
    """Project one stable filing layout or preserve the diagnostic refusal."""
    layout_ids = tuple(str(layout.id) for layout in snapshots[0].revision.export_layouts)
    if not layout_ids or any(
        tuple(str(layout.id) for layout in snapshot.revision.export_layouts) != layout_ids for snapshot in snapshots
    ):
        return RegistryDiagnosticFilingRevision(
            modelo=modelo.id,
            revision=revision.id,
            selection_coordinates=selection_coordinates,
            layout_ids=layout_ids,
            layout_json=None,
            inspection=static_inspection,
            refusal_reason="layout_unavailable",
            refusal_detail="the filing revision has no stable single layout across its selected coordinates",
        )
    if len(layout_ids) != 1:
        return RegistryDiagnosticFilingRevision(
            modelo=modelo.id,
            revision=revision.id,
            selection_coordinates=selection_coordinates,
            layout_ids=layout_ids,
            layout_json=None,
            inspection=static_inspection,
            refusal_reason="layout_unavailable",
            refusal_detail="conformance supports exactly one generated filing layout per revision",
        )
    return RegistryDiagnosticFilingRevision(
        modelo=modelo.id,
        revision=revision.id,
        selection_coordinates=selection_coordinates,
        layout_ids=layout_ids,
        layout_json=snapshots[0].revision.export_layouts[0].model_dump_json(),
        inspection=static_inspection,
    )


def _classify_filing_revision(
    modelo: ModeloDefinition,
    revision: ModeloRevision,
    catalogues: RegistryCatalogues,
    *,
    source_root: Path,
    assessment_horizon: int,
    assessment_floor: int,
) -> RegistryDiagnosticFilingRevision:
    """Run the ordered selection, static-inspection, snapshot, and layout stages."""
    coordinates = _selection_coordinates_for_revision(
        modelo,
        revision,
        assessment_horizon=assessment_horizon,
        assessment_floor=assessment_floor,
    )
    if isinstance(coordinates, RegistryDiagnosticFilingRevision):
        return coordinates
    static_inspection = _static_revision_inspection(
        modelo,
        revision,
        catalogues,
        source_root=source_root,
        selection_coordinates=coordinates,
    )
    if isinstance(static_inspection, RegistryDiagnosticFilingRevision):
        return static_inspection
    snapshots = _filing_snapshots_for_coordinates(
        modelo,
        revision,
        catalogues,
        selection_coordinates=coordinates,
        static_inspection=static_inspection,
    )
    if isinstance(snapshots, RegistryDiagnosticFilingRevision):
        return snapshots
    return _layout_classification(modelo, revision, coordinates, static_inspection, snapshots)


def _derive_filing_revision_classifications(
    modelos: tuple[ModeloDefinition, ...],
    catalogues: RegistryCatalogues,
    *,
    source_root: Path,
) -> tuple[RegistryDiagnosticFilingRevision, ...]:
    """Classify structural data without constructing a validated authority."""
    assessment_horizon = coverage_assessment_horizon(catalogues)
    assessment_floor = coverage_assessment_floor(catalogues)
    classified: list[RegistryDiagnosticFilingRevision] = []
    for modelo in sorted(modelos, key=lambda item: item.id):
        for revision in sorted(modelo.revisions.values(), key=lambda item: item.id):
            if revision.authority_grade is not RegistryAuthorityGrade.FILING:
                continue
            classified.append(
                _classify_filing_revision(
                    modelo,
                    revision,
                    catalogues,
                    source_root=source_root,
                    assessment_horizon=assessment_horizon,
                    assessment_floor=assessment_floor,
                )
            )
    return tuple(classified)


def load_registry_diagnostic_classification(
    root: Path,
    *,
    source_root: Path,
    strict_validation_error: RegistryValidationError,
) -> UnvalidatedRegistryClassification:
    """Create the narrow static classifier after a recorded strict-load failure.

    The returned capability deliberately is not a registry authority.  It can
    only classify independently validated revision facts into diagnostic
    residue; filing, export, and calculation callers must load a validated
    authority through :func:`dev.registry.compiler.authority.compile_validated_authority`.
    """
    from .compiler.authority import load_unvalidated_components
    from .compiler.authority_state import canonical_authoring_root_pair
    from .compiler.identity import resolve_registry_identity
    from .compiler.loader_fingerprints import collect_registry_tree_fingerprints

    resolved_root, resolved_source_root = canonical_authoring_root_pair(root, source_root)
    identity = resolve_registry_identity(
        resolved_root,
        collect_fingerprints=collect_registry_tree_fingerprints,
    )
    authority = load_unvalidated_components(
        resolved_root,
        resolved_source_root,
        identity=identity,
    )
    return UnvalidatedRegistryClassification(
        strict_validation_error=str(strict_validation_error),
        filing_revisions=_derive_filing_revision_classifications(
            authority.modelos,
            authority.catalogues,
            source_root=resolved_source_root,
        ),
    )


def _static_generated_artifact_inspection(inspection: RegistryRevisionInspection) -> StaticGeneratedArtifactInspection:
    """Copy only the fields the shared generated-artifact verifier reads."""
    return StaticGeneratedArtifactInspection(
        modelo_id=inspection.modelo_id,
        revision_id=inspection.revision_id,
        revision_source_refs=tuple(inspection.revision_source_refs),
        sources=MappingProxyType(
            {
                source_ref: StaticGeneratedArtifactSource.from_source(source)
                for source_ref, source in inspection.sources.items()
            }
        ),
        legal_ref_ids=frozenset(inspection.legal_ref_ids),
        casilla_ids=frozenset(inspection.casilla_ids),
        binding_ids=frozenset(inspection.binding_ids),
        projection_endpoints=tuple(endpoint.model_copy(deep=True) for endpoint in inspection.projection_endpoints),
    )
