"""Per-revision registry section validation.

Orchestrates validators for a modelo revision and collects their failures. The dispatcher builds a
:class:`~cadrumo.domain.calculations.registry.validate_revision_context.RevisionValidationContext`
once and reuses it across record, surface, dependency, algorithm, completeness,
and closure validators. Legal/source refs are checked through the shared
:class:`~cadrumo.domain.calculations.registry.validate_evidence.EvidenceValidator`.

See Also:
    :class:`cadrumo.domain.calculations.registry.RegistryValidator`
        Registry-level validator that calls :func:`validate_revision_definition`.
    :mod:`cadrumo.domain.calculations.registry._validate_revision_closure`
        Closure validators dispatched after section-level checks.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.domain.calculations.registry.export import derive_export_layouts_from_bindings
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.domain.calculations.registry.revision_context import (
    RevisionValidationContext,
    build_revision_validation_context,
)
from cadrumo.domain.calculations.registry.schema import ModeloDefinition, ModeloRevision
from cadrumo.domain.calculations.registry.schema_base import REGISTRY_SOURCE_GROUNDING_TIERS
from cadrumo.domain.calculations.registry.schema_references import LegalReference, SourceReference
from cadrumo.domain.calculations.registry.snapshot_globals import SupportedFilingYearsCatalogue
from cadrumo.domain.calculations.registry.validate_revision_identity import (
    emit_revision_payload_failures,
    revision_reference_identity_failures,
)

from .validate_applicability_section import validate_applicability_section
from .validate_authority_grade import validate_authority_grade_section
from .validate_below_floor_export_refs import downgrade_below_floor_export_reference_failures
from .validate_binding_grade_caps import validate_binding_grade_cap_section
from .validate_bindings import binding_temporal_support_failures, validate_binding_registration_section
from .validate_complementaria_only_casillas import validate_complementaria_only_section
from .validate_completeness import emit_completeness_gate_failures
from .validate_dependency_sections import (
    validate_dependency_classification_section,
    validate_filing_schedule_section,
)
from .validate_evidence import EvidenceValidator
from .validate_export_exemption import (
    modelo_publishes_a_record_design,
    validate_export_exemption_declarations,
)
from .validate_export_layout_coverage import validate_export_layout_record_coverage
from .validate_exports import validate_export_layout_section
from .validate_form_layouts import validate_form_layout_section
from .validate_formulas import validate_formula_section
from .validate_helpers import missing_refs
from .validate_prevision_social_placements import validate_prevision_social_placement_section
from .validate_record_sections import (
    validate_binding_section,
    validate_casilla_section,
    validate_extraction_profile_section,
    validate_parameter_section,
)
from .validate_registry_surfaces import (
    validate_application_link_section,
    validate_cross_reference_section,
    validate_deadline_window_section,
    validate_verification_expectation_section,
    validate_workbook_parity_section,
)
from .validate_revision_closure import validate_revision_closure_sections, validate_revision_reference_surfaces
from .validate_revision_id_window_agreement import validate_revision_id_window_agreement
from .validate_valid_from_ejercicio_convention import validate_valid_from_ejercicio_convention


def _requires_workbook_parity_coverage(revision: ModeloRevision) -> bool:
    """Whether the revision asserts a filing output that needs a parity anchor.

    A declared filing grade promises a draft/export even when a malformed
    revision currently materialises no layout; it must therefore retain the
    parity prerequisite.  Conversely, an applicability-only revision with no
    materialised layout makes no output claim, and requiring it to cite a
    layout would force an unsupported era to backdate an unrelated design.
    Binding-derived layouts count because they are the layout the renderer uses.
    """
    return revision.effective_authority_grade is RegistryAuthorityGrade.FILING or bool(
        derive_export_layouts_from_bindings(revision)
    )


def _validate_revision_surface_sections(
    failures: list[str],
    *,
    prefix: str,
    modelo_id: str,
    revision: ModeloRevision,
    publishes_record_design: bool,
    context: RevisionValidationContext,
    legal_refs: Mapping[str, LegalReference],
    source_refs: Mapping[str, SourceReference],
    evidence: EvidenceValidator,
    source_root: Path | None,
    justificante_corpus_root: Path | None,
    authority: GovernedFactSource,
) -> None:
    """Append section-surface failures for one revision.

    The :class:`~cadrumo.domain.calculations.registry.ModeloRevision` is validated
    with a shared
    :class:`~cadrumo.domain.calculations.registry.validate_revision_context.RevisionValidationContext`
    so record, surface, dependency, algorithm, export, and extraction-profile
    checks consume the same declared-id indexes.
    """
    failures.extend(
        validate_casilla_section(
            prefix=prefix,
            revision=revision,
            formulas=context.formulas,
            bindings=context.bindings,
            legal_refs=legal_refs,
            source_refs=source_refs,
            evidence=evidence,
        ),
    )
    failures.extend(
        validate_formula_section(
            prefix=prefix,
            revision=revision,
            casillas=context.casillas,
            casilla_by_id=context.casilla_by_id,
            bindings=context.bindings,
            parameters=context.parameters,
            legal_refs=legal_refs,
            source_refs=source_refs,
            evidence=evidence,
        ),
    )
    failures.extend(
        validate_parameter_section(
            prefix=prefix,
            revision=revision,
            legal_refs=legal_refs,
            source_refs=source_refs,
            evidence=evidence,
        ),
    )
    failures.extend(
        validate_binding_section(
            prefix=prefix,
            revision=revision,
            legal_refs=legal_refs,
            source_refs=source_refs,
            evidence=evidence,
        ),
    )
    failures.extend(validate_binding_registration_section(prefix=prefix, revision=revision))
    failures.extend(validate_binding_grade_cap_section(prefix=prefix, revision=revision, legal_refs=legal_refs))
    failures.extend(
        validate_complementaria_only_section(
            prefix=prefix,
            revision=revision,
            source_refs=source_refs,
            evidence=evidence,
        ),
    )
    failures.extend(
        validate_prevision_social_placement_section(
            prefix=prefix,
            revision=revision,
            source_refs=source_refs,
            evidence=evidence,
        ),
    )
    failures.extend(
        validate_dependency_classification_section(
            prefix=prefix,
            revision=revision,
            construct_by_id=context.construct_by_id,
            binding_by_id=context.binding_by_id,
            legal_refs=legal_refs,
            source_refs=source_refs,
            evidence=evidence,
        ),
    )
    failures.extend(
        validate_applicability_section(
            prefix=prefix, modelo=modelo_id, revision=revision, legal_refs=legal_refs, authority=authority
        ),
    )
    failures.extend(
        validate_filing_schedule_section(
            prefix=prefix,
            revision=revision,
            legal_refs=legal_refs,
            source_refs=source_refs,
            evidence=evidence,
        ),
    )
    failures.extend(
        downgrade_below_floor_export_reference_failures(
            validate_export_layout_section(
                prefix=prefix,
                revision=revision,
                casillas=context.casillas,
                bindings=context.bindings,
                casilla_by_id=context.casilla_by_id,
                legal_refs=legal_refs,
                source_refs=source_refs,
                evidence=evidence,
                source_root=source_root,
            ),
            modelo_id=modelo_id,
            revision_id=revision.id,
        ),
    )
    failures.extend(
        validate_export_exemption_declarations(
            prefix=prefix,
            modelo_id=modelo_id,
            revision=revision,
            publishes_record_design=publishes_record_design,
        ),
    )
    failures.extend(
        validate_export_layout_record_coverage(prefix=prefix, revision=revision, source_refs=source_refs),
    )
    _validate_revision_tail_sections(
        failures,
        prefix=prefix,
        modelo_id=modelo_id,
        revision=revision,
        context=context,
        legal_refs=legal_refs,
        source_refs=source_refs,
        evidence=evidence,
        justificante_corpus_root=justificante_corpus_root,
        authority=authority,
    )


def _validate_revision_tail_sections(
    failures: list[str],
    *,
    prefix: str,
    modelo_id: str,
    revision: ModeloRevision,
    context: RevisionValidationContext,
    legal_refs: Mapping[str, LegalReference],
    source_refs: Mapping[str, SourceReference],
    evidence: EvidenceValidator,
    justificante_corpus_root: Path | None,
    authority: GovernedFactSource,
) -> None:
    """Append identity, extraction, and cross-surface validation failures."""
    failures.extend(validate_revision_id_window_agreement(prefix=prefix, revision=revision))
    failures.extend(validate_form_layout_section(prefix=prefix, revision=revision))
    failures.extend(validate_valid_from_ejercicio_convention(prefix=prefix, revision=revision))
    failures.extend(
        validate_extraction_profile_section(
            prefix=prefix,
            modelo_id=modelo_id,
            revision=revision,
            casillas=context.casillas,
            exported_casillas=context.exported_casillas,
            legal_refs=legal_refs,
            source_refs=source_refs,
            evidence=evidence,
            corpus_root=justificante_corpus_root,
        ),
    )
    failures.extend(
        validate_cross_reference_section(
            prefix=prefix,
            revision=revision,
            legal_refs=legal_refs,
            source_refs=source_refs,
            evidence=evidence,
        ),
    )
    failures.extend(
        validate_workbook_parity_section(
            prefix=prefix,
            revision=revision,
            legal_refs=legal_refs,
            source_refs=source_refs,
        ),
    )
    failures.extend(
        validate_verification_expectation_section(
            prefix=prefix,
            revision=revision,
            casillas=context.casillas,
            legal_refs=legal_refs,
            source_refs=source_refs,
            evidence=evidence,
        ),
    )
    failures.extend(
        validate_application_link_section(
            prefix=prefix,
            revision=revision,
            legal_refs=legal_refs,
            source_refs=source_refs,
            evidence=evidence,
        ),
    )
    failures.extend(
        validate_deadline_window_section(
            prefix=prefix,
            revision=revision,
            legal_refs=legal_refs,
            source_refs=source_refs,
            evidence=evidence,
            authority=authority,
        ),
    )


def validate_revision_definition(
    modelo: ModeloDefinition,
    revision: ModeloRevision,
    *,
    legal_refs: Mapping[str, LegalReference],
    source_refs: Mapping[str, SourceReference],
    evidence: EvidenceValidator,
    source_root: Path | None,
    justificante_corpus_root: Path | None,
    support: SupportedFilingYearsCatalogue | None,
    authority: GovernedFactSource,
) -> list[str]:
    """Return all registry validation failures for one modelo revision.

    The :class:`~cadrumo.domain.calculations.registry.ModeloDefinition` supplies the
    modelo scope and the
    :class:`~cadrumo.domain.calculations.registry.ModeloRevision` supplies the
    revision payload. The function applies revision-level reference/evidence
    gates, builds the validation context, dispatches all section validators, then
    runs closure validators before returning the accumulated failures.
    """
    failures: list[str] = []
    prefix = f"modelo {modelo.id} revision {revision.id}"
    failures.extend(missing_refs(prefix, "revision", revision.legal_refs, legal_refs, "legal"))
    failures.extend(missing_refs(prefix, "revision", revision.source_refs, source_refs, "source"))
    # Checked on its own: a default every row overrides reaches no row, so the
    # row-level checks would never see an unknown id in it.
    failures.extend(
        missing_refs(prefix, "revision casilla_source_refs", revision.casilla_source_refs or (), source_refs, "source")
    )
    failures.extend(
        evidence.require_any_source_tier(prefix, "revision", revision.source_refs, REGISTRY_SOURCE_GROUNDING_TIERS),
    )
    validate_revision_reference_surfaces(
        failures,
        prefix=prefix,
        modelo=modelo,
        revision=revision,
        legal_refs=legal_refs,
        source_refs=source_refs,
        evidence=evidence,
    )
    context = build_revision_validation_context(revision)
    if _requires_workbook_parity_coverage(revision) and not context.ids_by_kind["workbook parity reference"]:
        failures.append(f"{prefix}: revision must declare official workbook parity coverage")
    failures.extend(revision_reference_identity_failures(prefix, revision))
    emit_revision_payload_failures(failures, prefix, revision)
    emit_completeness_gate_failures(failures, prefix, revision, modelo_id=modelo.id)
    _validate_revision_surface_sections(
        failures,
        prefix=prefix,
        modelo_id=modelo.id,
        revision=revision,
        publishes_record_design=modelo_publishes_a_record_design(modelo, source_refs),
        context=context,
        legal_refs=legal_refs,
        source_refs=source_refs,
        evidence=evidence,
        source_root=source_root,
        justificante_corpus_root=justificante_corpus_root,
        authority=authority,
    )
    validate_revision_closure_sections(
        failures,
        prefix=prefix,
        modelo_id=modelo.id,
        revision=revision,
        context=context,
        legal_refs=legal_refs,
        source_refs=source_refs,
        evidence=evidence,
        support=support,
    )
    failures.extend(validate_authority_grade_section(prefix, modelo_id=modelo.id, revision=revision))
    if support is not None:
        failures.extend(binding_temporal_support_failures(prefix=prefix, revision=revision, support=support))
    return failures
