"""Core revision record-section validation helpers.

Validates the primary record sections declared on a
:class:`~domain.calculations.registry.ModeloRevision`: casillas, formulas,
parameters, bindings, and extraction profiles. Each validator checks local
reference closure plus legal/source grounding through
:class:`~domain.calculations.registry.validate_evidence.EvidenceValidator`.

See Also:
    :func:`~domain.calculations.registry._validate_revision_sections.validate_revision_definition`
        Per-revision dispatcher that invokes these record-section validators.
    :mod:`~dev.registry.compiler.validate_formulas`
        Formula-expression validation used by the formula section.
    :mod:`~domain.calculations.registry._validate_extraction_profiles`
        Extraction-profile artefact and specimen gates used by this module.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from cadrumo.core.casilla_id import CasillaId
from cadrumo.domain.calculations.registry.binding_selector_utils import selector_as_dict
from cadrumo.domain.calculations.registry.bindings import (
    validate_binding_selector_shape,
    validate_iva_compensation_annual_partition_revision,
)
from cadrumo.domain.calculations.registry.governed_fact_scope import require_governed_fact_authority
from cadrumo.domain.calculations.registry.ids import BindingId
from cadrumo.domain.calculations.registry.ledger_renta_gastos_estimacion_directa_bindings import (
    ledger_renta_gastos_estimacion_directa_target_failures,
)
from cadrumo.domain.calculations.registry.ledger_renta_gastos_pago_fraccionado_bindings import (
    ledger_renta_gastos_pago_fraccionado_target_failures,
)
from cadrumo.domain.calculations.registry.ledger_renta_income_bindings import ledger_renta_income_target_failures
from cadrumo.domain.calculations.registry.m303_regimen_simplificado_annual_summary_bindings import (
    validate_m303_regimen_simplificado_annual_summary_revision,
)
from cadrumo.domain.calculations.registry.manual_input_selector import is_layout_binding_selector
from cadrumo.domain.calculations.registry.schema import BindingDefinition, FormulaDefinition, ModeloRevision
from cadrumo.domain.calculations.registry.schema_base import REGISTRY_SOURCE_GROUNDING_TIERS
from cadrumo.domain.calculations.registry.schema_references import LegalReference, SourceReference
from cadrumo.domain.calculations.registry.schema_surfaces import CasillaDefinition

from .validate_evidence import EvidenceValidator
from .validate_extraction_profiles import (
    validate_bbox_anchor_consistency,
    validate_declaracion_pdf_round_trip_gate,
    validate_declaracion_pdf_specimen_gate,
    validate_dotted_callable,
    validate_extraction_profile_artefacts,
    validate_provisional_declaracion_pdf_evidence_state,
)
from .validate_helpers import missing_refs
from .validate_parameter_temporal import validate_dated_values, validate_non_filing_axis_admission


def _validate_casilla_grounding(
    failures: list[str],
    *,
    prefix: str,
    casilla: CasillaDefinition,
    legal_refs: Mapping[str, LegalReference],
    source_refs: Mapping[str, SourceReference],
    evidence: EvidenceValidator,
) -> None:
    owner = f"casilla {casilla.id}"
    failures.extend(missing_refs(prefix, owner, casilla.legal_refs, legal_refs, "legal"))
    failures.extend(missing_refs(prefix, owner, casilla.source_refs, source_refs, "source"))
    failures.extend(
        evidence.require_any_source_tier(prefix, owner, casilla.source_refs, REGISTRY_SOURCE_GROUNDING_TIERS)
    )
    if casilla.constraints is not None:
        constraint_owner = f"casilla {casilla.id} constraints"
        failures.extend(missing_refs(prefix, constraint_owner, casilla.constraints.legal_refs, legal_refs, "legal"))
        failures.extend(missing_refs(prefix, constraint_owner, casilla.constraints.source_refs, source_refs, "source"))
        failures.extend(
            evidence.require_any_source_tier(
                prefix,
                constraint_owner,
                casilla.constraints.source_refs,
                REGISTRY_SOURCE_GROUNDING_TIERS,
            ),
        )
    for alias in casilla.aliases:
        alias_owner = f"casilla {casilla.id} alias {alias.localization_key!r}"
        failures.extend(missing_refs(prefix, alias_owner, alias.legal_refs, legal_refs, "legal"))
        failures.extend(missing_refs(prefix, alias_owner, alias.source_refs, source_refs, "source"))
        failures.extend(
            evidence.require_any_source_tier(prefix, alias_owner, alias.source_refs, REGISTRY_SOURCE_GROUNDING_TIERS),
        )


def _validate_casilla_links(
    failures: list[str],
    *,
    prefix: str,
    casilla: CasillaDefinition,
    formulas: Mapping[str, FormulaDefinition],
    bindings: set[BindingId],
) -> None:
    _validate_casilla_formula_link(failures, prefix=prefix, casilla=casilla, formulas=formulas)
    _validate_casilla_binding_links(failures, prefix=prefix, casilla=casilla, bindings=bindings)


def _validate_casilla_formula_link(
    failures: list[str],
    *,
    prefix: str,
    casilla: CasillaDefinition,
    formulas: Mapping[str, FormulaDefinition],
) -> None:
    if casilla.formula is None:
        return
    formula = formulas.get(casilla.formula)
    if formula is None:
        failures.append(f"{prefix}: casilla {casilla.id!r} references unknown formula {casilla.formula!r}")
        return
    if formula.target_casilla_id != casilla.id:
        failures.append(
            f"{prefix}: casilla {casilla.id!r} references formula {casilla.formula!r} "
            f"targeting {formula.target_casilla_id!r}",
        )


def _validate_casilla_binding_links(
    failures: list[str],
    *,
    prefix: str,
    casilla: CasillaDefinition,
    bindings: set[BindingId],
) -> None:
    if casilla.binding is not None and casilla.binding not in bindings:
        failures.append(f"{prefix}: casilla {casilla.id!r} references unknown binding {casilla.binding!r}")
    for binding in casilla.alternate_bindings:
        if binding not in bindings:
            failures.append(f"{prefix}: casilla {casilla.id!r} references unknown alternate binding {binding!r}")


def validate_casilla_section(
    *,
    prefix: str,
    revision: ModeloRevision,
    formulas: Mapping[str, FormulaDefinition],
    bindings: set[BindingId],
    legal_refs: Mapping[str, LegalReference],
    source_refs: Mapping[str, SourceReference],
    evidence: EvidenceValidator,
) -> list[str]:
    """Return casilla metadata, formula, and binding failures.

    The :class:`~domain.calculations.registry.ModeloRevision` supplies
    :class:`~domain.calculations.registry.CasillaDefinition` rows. Each
    casilla, constraint, and alias must be legally/source grounded; formula,
    binding, and alternate-binding references must point at ids in the shared
    revision-validation context. Export references are checked beside the
    export layouts they are derived from.
    """
    failures: list[str] = []
    for casilla in revision.casillas:
        _validate_casilla_grounding(
            failures,
            prefix=prefix,
            casilla=casilla,
            legal_refs=legal_refs,
            source_refs=source_refs,
            evidence=evidence,
        )
        _validate_casilla_links(
            failures,
            prefix=prefix,
            casilla=casilla,
            formulas=formulas,
            bindings=bindings,
        )
    return failures


def validate_parameter_section(
    *,
    prefix: str,
    revision: ModeloRevision,
    legal_refs: Mapping[str, LegalReference],
    source_refs: Mapping[str, SourceReference],
    evidence: EvidenceValidator,
) -> list[str]:
    """Return parameter reference, citation, and dated-value failures.

    The :class:`~domain.calculations.registry.ModeloRevision` supplies
    :class:`~domain.calculations.registry.ParameterDefinition` rows. Each
    parameter must carry known legal/source refs, official-source citations, and
    valid dated-value windows.
    """
    failures: list[str] = []
    for parameter in revision.parameters:
        owner = f"parameter {parameter.id}"
        failures.extend(missing_refs(prefix, owner, parameter.legal_refs, legal_refs, "legal"))
        failures.extend(missing_refs(prefix, owner, parameter.source_refs, source_refs, "source"))
        failures.extend(evidence.require_source_tier(prefix, owner, parameter.source_refs, "official_source_guidance"))
        failures.extend(
            evidence.validate_source_citations(
                prefix,
                owner,
                parameter.source_refs,
                parameter.source_citations,
                "official_source_guidance",
            ),
        )
        failures.extend(validate_dated_values(prefix, parameter.id, parameter.values))
        failures.extend(validate_non_filing_axis_admission(prefix, parameter, legal_refs))
    return failures


def validate_binding_section(
    *,
    prefix: str,
    revision: ModeloRevision,
    legal_refs: Mapping[str, LegalReference],
    source_refs: Mapping[str, SourceReference],
    evidence: EvidenceValidator,
) -> list[str]:
    """Return binding selector-shape, reference, and evidence failures.

    The :class:`~domain.calculations.registry.ModeloRevision` supplies
    :class:`~domain.calculations.registry.BindingDefinition` rows.
    Selectors are validated through the single binding-selector contract; layout
    bindings require layout-authority evidence, while other bindings require
    official-source guidance and source citations.
    """
    authority = require_governed_fact_authority(None, subject="revision binding selector shapes")
    failures: list[str] = []
    for binding in revision.bindings:
        failures.extend(f"{prefix}: {fail}" for fail in validate_binding_selector_shape(binding, authority=authority))
    failures.extend(
        f"{prefix}: {failure}" for failure in validate_m303_regimen_simplificado_annual_summary_revision(revision)
    )
    failures.extend(f"{prefix}: {failure}" for failure in validate_iva_compensation_annual_partition_revision(revision))
    for target_failures in (
        ledger_renta_income_target_failures,
        ledger_renta_gastos_estimacion_directa_target_failures,
        ledger_renta_gastos_pago_fraccionado_target_failures,
    ):
        failures.extend(f"{prefix}: {failure}" for failure in target_failures(revision))
    for binding in revision.bindings:
        owner = f"binding {binding.id}"
        failures.extend(missing_refs(prefix, owner, binding.legal_refs, legal_refs, "legal"))
        failures.extend(missing_refs(prefix, owner, binding.source_refs, source_refs, "source"))
        if _is_layout_binding(binding):
            failures.extend(evidence.require_source_tier(prefix, owner, binding.source_refs, "layout_authority"))
        else:
            failures.extend(
                evidence.require_source_tier(prefix, owner, binding.source_refs, "official_source_guidance"),
            )
            failures.extend(
                evidence.validate_source_citations(
                    prefix,
                    owner,
                    binding.source_refs,
                    binding.source_citations,
                    "official_source_guidance",
                ),
            )
    # The per-source op/fact invariants for every family (invoice, counterpart,
    # the four ledger families, the four detail-record families, withholding, and
    # previous_filing) are run by the single ``validate_binding_selector_shape``
    # dispatch loop above. The prior separate try/except per-family calls here
    # were a redundant second validation path; one path now covers every family.
    return failures


def _is_layout_binding(binding: BindingDefinition) -> bool:
    """Layout-binding predicate, delegated to the typed manual_input shape."""
    return is_layout_binding_selector(selector_as_dict(binding))


def validate_extraction_profile_section(
    *,
    prefix: str,
    modelo_id: str,
    revision: ModeloRevision,
    casillas: set[CasillaId],
    exported_casillas: set[CasillaId],
    legal_refs: Mapping[str, LegalReference],
    source_refs: Mapping[str, SourceReference],
    evidence: EvidenceValidator,
    corpus_root: Path | None = None,
) -> list[str]:
    """Return extraction-profile reference, artefact, and specimen failures.

    The :class:`~domain.calculations.registry.ModeloRevision` supplies
    :class:`~domain.calculations.registry.schema_extraction.ExtractionProfileDefinition`
    rows. Each profile must target declared/exported casillas as required,
    declare layout-authority evidence, use a dotted parser callable, and satisfy
    bundled justificante PDF specimen/round-trip gates when a corpus root is
    available.
    """
    failures: list[str] = []
    for profile in revision.extraction_profiles:
        owner = f"extraction profile {profile.id}"
        failures.extend(missing_refs(prefix, owner, profile.legal_refs, legal_refs, "legal"))
        failures.extend(missing_refs(prefix, owner, profile.source_refs, source_refs, "source"))
        failures.extend(evidence.require_source_tier(prefix, owner, profile.source_refs, "layout_authority"))
        failures.extend(validate_dotted_callable(prefix, owner, profile.parser))
        target_casilla_ids = tuple(t.casilla_id for t in profile.target_casillas)
        for casilla_id in target_casilla_ids:
            if casilla_id not in casillas:
                failures.append(f"{prefix}: {owner} references unknown casilla {casilla_id!r}")
        if profile.surface == "export_record" or "submitted_file" in profile.accepted_artefact_kinds:
            missing_exported_casillas = sorted(set(target_casilla_ids).difference(exported_casillas))
            if missing_exported_casillas:
                failures.append(
                    f"{prefix}: export_record extraction profile {profile.id!r} targets casillas without "
                    f"export fields {missing_exported_casillas!r}",
                )
        failures.extend(validate_extraction_profile_artefacts(prefix, profile))
        failures.extend(validate_provisional_declaracion_pdf_evidence_state(prefix, profile))
        for target in profile.target_casillas:
            failures.extend(validate_bbox_anchor_consistency(prefix, target))
        if corpus_root is not None:
            failures.extend(validate_declaracion_pdf_specimen_gate(prefix, modelo_id, profile, corpus_root))
            failures.extend(validate_declaracion_pdf_round_trip_gate(prefix, modelo_id, profile, corpus_root))
    return failures
