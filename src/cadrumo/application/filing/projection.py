"""Snapshot-owned repeated-row projection plan for filing export."""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, Field, field_validator, model_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.filing_projection_ref import (
    FilingProjectionRef,
    M303DifferentiatedDeductionProjectionRef,
    M303Exonerado390ActivityProjectionRef,
    M303Exonerado390OperacionesTercerosProjectionRef,
    M303ProrrataActivityProjectionRef,
    M303RegimenSimplificadoActivityProjectionRef,
    M303RegimenSimplificadoFactProjectionRef,
    M303RegimenSimplificadoModuleProjectionRef,
    is_typed_filing_projection_ref,
)
from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.calculations.export_field_kind import CasillaFieldKind
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.ids import RecordId
from ...domain.calculations.registry.m303_differentiated_deduction_projection import (
    project_m303_differentiated_deduction_rows,
)
from ...domain.calculations.registry.m303_prorrata_activity_projection import project_m303_prorrata_activity_rows
from ...domain.calculations.registry.m303_regimen_simplificado_projection import (
    project_m303_regimen_simplificado_rows,
    validate_m303_regimen_simplificado_endpoint_epoch,
)
from ...domain.calculations.registry.schema import RegistrySnapshot
from ...domain.calculations.registry.schema_exports import ExportLayoutDefinition, ExportRecordDefinition
from ...domain.filing.errors import FilingExportDesignIntegrityError, FilingExportValidationError
from ...domain.iva.regimen_simplificado_rows import ActividadNoAgricolaSimplificado
from .export_refusal_doors import ExportRefusalReason, export_design_terminal
from .m303_exonerado_390 import project_m303_exonerado_390_value_arrival
from .producer_snapshot import FilingProducerSnapshot, M303FilingFacts

type _RegimenSimplificadoProjectionRef = (
    M303RegimenSimplificadoActivityProjectionRef
    | M303RegimenSimplificadoFactProjectionRef
    | M303RegimenSimplificadoModuleProjectionRef
)
type _ExoneradoProjectionRef = M303Exonerado390ActivityProjectionRef | M303Exonerado390OperacionesTercerosProjectionRef


class FilingProjectionValue(BaseModel):
    """One produced repeated-row value at its exact record occurrence address."""

    model_config = STRICT_FROZEN_CONFIG

    projection_ref: FilingProjectionRef
    record_id: RecordId
    occurrence: int = Field(gt=0)
    value: str | Decimal | None

    @field_validator("projection_ref", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _require_typed_projection_ref(cls, value: object) -> object:
        if not isinstance(value, BaseModel):
            raise ValueError("filing projection values require an actual typed projection_ref")
        return value


class FilingRecordRenderContext(BaseModel):
    """Snapshot-owned layout record plus its positive emitted occurrence."""

    model_config = STRICT_FROZEN_CONFIG

    registry_snapshot: RegistrySnapshot
    layout: ExportLayoutDefinition
    record: ExportRecordDefinition
    occurrence: int = Field(gt=0)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_snapshot_owned_record(self) -> FilingRecordRenderContext:
        if not any(candidate is self.layout for candidate in self.registry_snapshot.revision.export_layouts):
            raise ValueError("filing render context layout is not owned by its registry snapshot")
        if not any(candidate is self.record for candidate in self.layout.records):
            raise ValueError("filing render context record is not owned by its selected layout")
        return self


class FilingProjectionPlan(BaseModel):
    """Complete projection contexts and values produced before byte rendering."""

    model_config = STRICT_FROZEN_CONFIG

    contexts: tuple[FilingRecordRenderContext, ...]
    values: tuple[FilingProjectionValue, ...]


def build_m303_filing_projection_plan(
    *,
    registry_snapshot: RegistrySnapshot,
    layout: ExportLayoutDefinition,
    producer_snapshot: FilingProducerSnapshot,
    authority: GovernedFactSource,
) -> FilingProjectionPlan:
    """Project every M303 repeated-row family from one selected snapshot and layout.

    Core types:
    :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
    """
    _validate_m303_projection_request(
        registry_snapshot=registry_snapshot,
        layout=layout,
        producer_snapshot=producer_snapshot,
        authority=authority,
    )
    require_regimen_snapshot_matches_registry(registry_snapshot, producer_snapshot)
    contexts, values = _project_layout_records(
        registry_snapshot=registry_snapshot,
        layout=layout,
        producer_snapshot=producer_snapshot,
        authority=authority,
    )
    return FilingProjectionPlan(contexts=contexts, values=values)


def _validate_m303_projection_request(
    *,
    registry_snapshot: RegistrySnapshot,
    layout: ExportLayoutDefinition,
    producer_snapshot: FilingProducerSnapshot,
    authority: GovernedFactSource,
) -> M303FilingFacts:
    """Validate the shared snapshot/layout boundary before projecting rows."""
    facts = producer_snapshot.m303_filing_facts
    if (
        producer_snapshot.modelo != form_for_role("iva.periodic", authority=authority)
        or registry_snapshot.modelo.id != form_for_role("iva.periodic", authority=authority)
        or facts is None
    ):
        raise FilingExportValidationError(
            "M303 filing projection requires one complete Modelo 303 snapshot",
            translated_message="application.filing.export.errors.m303_filing_facts_unsupplied",
            precondition_verdict=export_design_terminal(ExportRefusalReason.PROJECTION_FACTS_UNSUPPLIED),
        )
    if (
        facts.period.filing_year != registry_snapshot.filing_year
        or facts.period.registry_token != registry_snapshot.period
    ):
        raise FilingExportDesignIntegrityError(
            "M303 filing projection snapshot does not match the filing period",
            translated_message="errors.integrity.filing_export_m303_projection_snapshot_period",
        )
    if not any(candidate is layout for candidate in registry_snapshot.revision.export_layouts):
        raise FilingExportDesignIntegrityError(
            "M303 filing projection layout is not owned by the selected snapshot",
            translated_message="errors.integrity.filing_export_m303_projection_layout_unowned",
        )
    return facts


def _project_layout_records(
    *,
    registry_snapshot: RegistrySnapshot,
    layout: ExportLayoutDefinition,
    producer_snapshot: FilingProducerSnapshot,
    authority: GovernedFactSource,
) -> tuple[tuple[FilingRecordRenderContext, ...], tuple[FilingProjectionValue, ...]]:
    """Project each layout record that admits a typed projection family."""
    contexts: list[FilingRecordRenderContext] = []
    values: list[FilingProjectionValue] = []
    for record in layout.records:
        refs = _record_projection_refs(record)
        if not refs:
            continue
        record_contexts, record_values = project_filing_record(
            registry_snapshot=registry_snapshot,
            layout=layout,
            record=record,
            refs=refs,
            producer_snapshot=producer_snapshot,
            authority=authority,
        )
        _require_required_projection_occurrence(
            record,
            record_contexts,
            proven_not_applicable=_regimen_record_scoped_out(refs, producer_snapshot),
        )
        contexts.extend(record_contexts)
        values.extend(record_values)
    return tuple(contexts), tuple(values)


def _regimen_record_scoped_out(
    refs: tuple[FilingProjectionRef, ...],
    producer_snapshot: FilingProducerSnapshot,
) -> bool:
    """Whether the filing evidence explicitly scopes the simplified-regime rows out."""
    if not refs or not all(isinstance(ref, _REGIMEN_REF_TYPES) for ref in refs):
        return False
    facts = _require_m303_projection_facts(producer_snapshot)
    return facts.regimen_simplificado.scope_decision.is_not_claimed


def _require_required_projection_occurrence(
    record: ExportRecordDefinition,
    contexts: tuple[FilingRecordRenderContext, ...],
    *,
    proven_not_applicable: bool,
) -> None:
    # A repeated family whose evidence-bearing scope decision excludes it has
    # zero occurrences by law, not by omission.
    if not contexts and record.required and not proven_not_applicable:
        raise FilingExportDesignIntegrityError(
            f"required projection record {record.id!r} has no applicable emitted occurrence",
            translated_message="errors.integrity.filing_export_projection_occurrence_absent",
            context={"record": record.id},
        )


def _record_projection_refs(record: ExportRecordDefinition) -> tuple[FilingProjectionRef, ...]:
    return tuple(
        field.projection_ref
        for field in record.fields
        if field.kind is CasillaFieldKind.PROJECTION and field.projection_ref is not None
    )


def project_filing_record(
    *,
    registry_snapshot: RegistrySnapshot,
    layout: ExportLayoutDefinition,
    record: ExportRecordDefinition,
    refs: tuple[FilingProjectionRef, ...],
    producer_snapshot: FilingProducerSnapshot,
    authority: GovernedFactSource,
) -> tuple[tuple[FilingRecordRenderContext, ...], tuple[FilingProjectionValue, ...]]:
    """Project one filing record into render contexts and typed field values.

    Core types:
    :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
    """
    facts = _require_m303_projection_facts(producer_snapshot)
    ref_types = {type(ref) for ref in refs}
    if ref_types == {M303ProrrataActivityProjectionRef, M303DifferentiatedDeductionProjectionRef}:
        return _project_prorrata_and_differentiated_record(
            registry_snapshot=registry_snapshot,
            layout=layout,
            record=record,
            refs=refs,
            facts=facts,
            authority=authority,
        )
    if ref_types == {M303ProrrataActivityProjectionRef}:
        return _project_prorrata_record(
            registry_snapshot=registry_snapshot,
            layout=layout,
            record=record,
            refs=refs,
            facts=facts,
            authority=authority,
        )
    if ref_types == {M303DifferentiatedDeductionProjectionRef}:
        return _project_differentiated_record(
            registry_snapshot=registry_snapshot,
            layout=layout,
            record=record,
            refs=refs,
            facts=facts,
            authority=authority,
        )
    if ref_types.issubset(
        {
            M303RegimenSimplificadoActivityProjectionRef,
            M303RegimenSimplificadoFactProjectionRef,
            M303RegimenSimplificadoModuleProjectionRef,
        },
    ):
        return _project_regimen_record(
            registry_snapshot=registry_snapshot,
            layout=layout,
            record=record,
            refs=refs,
            facts=facts,
            authority=authority,
        )
    if ref_types.issubset({M303Exonerado390ActivityProjectionRef, M303Exonerado390OperacionesTercerosProjectionRef}):
        return _project_exonerado_record(
            registry_snapshot=registry_snapshot,
            layout=layout,
            record=record,
            refs=refs,
            facts=facts,
            authority=authority,
        )
    raise FilingExportDesignIntegrityError(
        f"projection record {record.id!r} mixes or uses an unsupported projection-reference family",
        translated_message="errors.integrity.filing_export_projection_family_unsupported",
        context={"record": record.id},
    )


def _project_prorrata_and_differentiated_record(
    *,
    registry_snapshot: RegistrySnapshot,
    layout: ExportLayoutDefinition,
    record: ExportRecordDefinition,
    refs: tuple[FilingProjectionRef, ...],
    facts: M303FilingFacts,
    authority: GovernedFactSource,
) -> tuple[tuple[FilingRecordRenderContext, ...], tuple[FilingProjectionValue, ...]]:
    """Compose the two independent DP30305 value families into its one occurrence.

    The record layout owns the interleaving order.  Each canonical projector is
    called exactly once over only its closed family; this dispatcher then binds
    their typed results back to that authored order.  Any third family remains
    outside this explicit composition and is refused by :func:`project_filing_record`.
    """
    prorrata_contexts, prorrata_values = _project_prorrata_record(
        registry_snapshot=registry_snapshot,
        layout=layout,
        record=record,
        refs=refs,
        facts=facts,
        authority=authority,
    )
    differentiated_contexts, differentiated_values = _project_differentiated_record(
        registry_snapshot=registry_snapshot,
        layout=layout,
        record=record,
        refs=refs,
        facts=facts,
        authority=authority,
    )
    contexts = _compose_single_occurrence_contexts(
        record=record,
        prorrata_contexts=prorrata_contexts,
        differentiated_contexts=differentiated_contexts,
    )
    if not contexts:
        # A page 5 without prorrata or differentiated-sector content is omitted.
        return (), ()
    values_by_reference = {value.projection_ref: value for value in (*prorrata_values, *differentiated_values)}
    if len(values_by_reference) != len(prorrata_values) + len(differentiated_values):
        raise FilingExportDesignIntegrityError(
            f"projection record {record.id!r} emitted duplicate typed projection values",
            translated_message="errors.integrity.filing_export_projection_duplicate_values",
            context={"record": record.id},
        )
    try:
        return contexts, tuple(values_by_reference[reference] for reference in refs)
    except KeyError as exc:
        raise FilingExportDesignIntegrityError(
            f"projection record {record.id!r} did not emit every authored typed projection reference",
            translated_message="errors.integrity.filing_export_projection_references_unemitted",
            context={"record": record.id},
        ) from exc


def _compose_single_occurrence_contexts(
    *,
    record: ExportRecordDefinition,
    prorrata_contexts: tuple[FilingRecordRenderContext, ...],
    differentiated_contexts: tuple[FilingRecordRenderContext, ...],
) -> tuple[FilingRecordRenderContext, ...]:
    """Require both DP30305 families to describe its same one canonical occurrence."""
    all_contexts = (*prorrata_contexts, *differentiated_contexts)
    if not all_contexts:
        return ()
    by_address = {(context.record.id, context.occurrence): context for context in all_contexts}
    if len(by_address) != 1:
        raise FilingExportDesignIntegrityError(
            f"projection record {record.id!r} families do not resolve to one deterministic occurrence",
            translated_message="errors.integrity.filing_export_projection_occurrence_ambiguous",
            context={"record": record.id},
        )
    return tuple(by_address.values())


def _require_m303_projection_facts(producer_snapshot: FilingProducerSnapshot) -> M303FilingFacts:
    facts = producer_snapshot.m303_filing_facts
    if facts is None:
        raise FilingExportValidationError(
            "M303 projection record requires complete filing facts",
            translated_message="application.filing.export.errors.m303_filing_facts_unsupplied",
            precondition_verdict=export_design_terminal(ExportRefusalReason.PROJECTION_FACTS_UNSUPPLIED),
        )
    return facts


def _project_prorrata_record(
    *,
    registry_snapshot: RegistrySnapshot,
    layout: ExportLayoutDefinition,
    record: ExportRecordDefinition,
    refs: tuple[FilingProjectionRef, ...],
    facts: M303FilingFacts,
    authority: GovernedFactSource,
) -> tuple[tuple[FilingRecordRenderContext, ...], tuple[FilingProjectionValue, ...]]:
    _require_nonrepeated_projection_record(record)
    projected = project_m303_prorrata_activity_rows(
        projection_refs=tuple(ref for ref in refs if isinstance(ref, M303ProrrataActivityProjectionRef)),
        register=facts.prorrata_register,
        ejercicio=facts.period.filing_year,
        authority=authority,
    )
    fields = tuple(endpoint for row in projected for endpoint in row.endpoints)
    return _single_occurrence_projection(registry_snapshot, layout, record, fields)


def _project_differentiated_record(
    *,
    registry_snapshot: RegistrySnapshot,
    layout: ExportLayoutDefinition,
    record: ExportRecordDefinition,
    refs: tuple[FilingProjectionRef, ...],
    facts: M303FilingFacts,
    authority: GovernedFactSource,
) -> tuple[tuple[FilingRecordRenderContext, ...], tuple[FilingProjectionValue, ...]]:
    _require_nonrepeated_projection_record(record)
    projected = project_m303_differentiated_deduction_rows(
        projection_refs=tuple(ref for ref in refs if isinstance(ref, M303DifferentiatedDeductionProjectionRef)),
        register=facts.prorrata_register,
        ejercicio=facts.period.filing_year,
        contributions=facts.differentiated_contributions,
        regularisation_result=facts.regularisation_result,
        authority=authority,
    )
    fields = tuple(endpoint for row in projected for endpoint in row.endpoints)
    return _single_occurrence_projection(registry_snapshot, layout, record, fields)


def _project_regimen_record(
    *,
    registry_snapshot: RegistrySnapshot,
    layout: ExportLayoutDefinition,
    record: ExportRecordDefinition,
    refs: tuple[FilingProjectionRef, ...],
    facts: M303FilingFacts,
    authority: GovernedFactSource,
) -> tuple[tuple[FilingRecordRenderContext, ...], tuple[FilingProjectionValue, ...]]:
    if record.repeat != "projection_rows":
        raise FilingExportDesignIntegrityError(
            "regimen-simplificado projection record must repeat projection_rows",
            translated_message="errors.integrity.filing_export_regimen_rows_not_repeated",
        )
    evidence = facts.regimen_simplificado
    regimen_refs = tuple(ref for ref in refs if isinstance(ref, _REGIMEN_REF_TYPES))
    validate_m303_regimen_simplificado_endpoint_epoch(
        regimen_refs, revision_id=registry_snapshot.revision.id, authority=authority
    )
    projected = project_m303_regimen_simplificado_rows(
        projection_refs=regimen_refs,
        rows=evidence.rows,
        orden=evidence.regimen_snapshot.orden.activities,
        agricultural_authority=evidence.regimen_snapshot.orden.agricultural_authority,
        applicable=not evidence.scope_decision.is_not_claimed,
        calculation_result=facts.regimen_simplificado_result,
        censo_iae_epigraphs=frozenset(
            row.iae_epigrafe for row in evidence.rows.activities if isinstance(row, ActividadNoAgricolaSimplificado)
        ),
        authority=authority,
    )
    contexts = tuple(_context(registry_snapshot, layout, record, row.record) for row in projected)
    values = tuple(
        FilingProjectionValue(
            projection_ref=field.projection_ref,
            record_id=record.id,
            occurrence=row.record,
            value=field.value,
        )
        for row in projected
        for field in row.fields
    )
    return contexts, values


def _project_exonerado_record(
    *,
    registry_snapshot: RegistrySnapshot,
    layout: ExportLayoutDefinition,
    record: ExportRecordDefinition,
    refs: tuple[FilingProjectionRef, ...],
    facts: M303FilingFacts,
    authority: GovernedFactSource,
) -> tuple[tuple[FilingRecordRenderContext, ...], tuple[FilingProjectionValue, ...]]:
    _require_nonrepeated_projection_record(record)
    evidence = facts.regimen_simplificado.regimen_snapshot
    projected = (
        None
        if facts.exonerado_390 is None
        else project_m303_exonerado_390_value_arrival(
            registry_snapshot=registry_snapshot,
            projection_refs=tuple(ref for ref in refs if isinstance(ref, _EXONERADO_REF_TYPES)),
            evidence=facts.exonerado_390,
            record_design=evidence.record_design,
            authority=authority,
        )
    )
    return _single_occurrence_projection(
        registry_snapshot,
        layout,
        record,
        () if projected is None else projected.fields,
    )


_REGIMEN_REF_TYPES = (
    M303RegimenSimplificadoActivityProjectionRef,
    M303RegimenSimplificadoFactProjectionRef,
    M303RegimenSimplificadoModuleProjectionRef,
)
_EXONERADO_REF_TYPES = (M303Exonerado390ActivityProjectionRef, M303Exonerado390OperacionesTercerosProjectionRef)


def _single_occurrence_projection(
    registry_snapshot: RegistrySnapshot,
    layout: ExportLayoutDefinition,
    record: ExportRecordDefinition,
    fields: tuple[object, ...],
) -> tuple[tuple[FilingRecordRenderContext, ...], tuple[FilingProjectionValue, ...]]:
    if not fields:
        return (), ()
    context = _context(registry_snapshot, layout, record, 1)
    values: list[FilingProjectionValue] = []
    for field in fields:
        projection_ref = getattr(field, "projection_ref", None)
        if not is_typed_filing_projection_ref(projection_ref):
            raise FilingExportDesignIntegrityError(
                "projector returned a field without an actual typed projection_ref",
                translated_message="errors.integrity.filing_export_projector_field_untyped",
            )
        values.append(
            FilingProjectionValue(
                projection_ref=projection_ref,
                record_id=record.id,
                occurrence=1,
                value=getattr(field, "value", None),
            ),
        )
    return (context,), tuple(values)


def _context(
    snapshot: RegistrySnapshot,
    layout: ExportLayoutDefinition,
    record: ExportRecordDefinition,
    occurrence: int,
) -> FilingRecordRenderContext:
    return FilingRecordRenderContext(
        registry_snapshot=snapshot,
        layout=layout,
        record=record,
        occurrence=occurrence,
    )


def _require_nonrepeated_projection_record(record: ExportRecordDefinition) -> None:
    if record.repeat is not None:
        raise FilingExportDesignIntegrityError(
            f"projection record {record.id!r} uses repeat={str(record.repeat)!r} for a non-repeated family",
            translated_message="errors.integrity.filing_export_projection_repeat_mismatch",
            context={"record": record.id, "repeat": str(record.repeat)},
        )


def require_regimen_snapshot_matches_registry(
    registry_snapshot: RegistrySnapshot,
    producer_snapshot: FilingProducerSnapshot,
) -> None:
    """Require the producer snapshot's M303 regimen facts to match the registry snapshot.

    ``registry_snapshot`` is a :class:`RegistrySnapshot`.
    """
    facts = producer_snapshot.m303_filing_facts
    if facts is None:
        raise FilingExportValidationError(
            "M303 projection requires complete filing facts",
            translated_message="application.filing.export.errors.m303_filing_facts_unsupplied",
            precondition_verdict=export_design_terminal(ExportRefusalReason.PROJECTION_FACTS_UNSUPPLIED),
        )
    evidence = facts.regimen_simplificado.regimen_snapshot
    record_design = registry_snapshot.sources.get(evidence.record_design.id)
    if record_design is None or record_design != evidence.record_design:
        raise FilingExportDesignIntegrityError(
            "M303 filing evidence record design is not owned by the selected snapshot",
            translated_message="errors.integrity.filing_export_m303_evidence_design_unowned",
        )
    if (
        evidence.orden.ejercicio != registry_snapshot.filing_year
        or evidence.orden.registry_revision_id != registry_snapshot.revision.id
        or evidence.orden.source_ref not in registry_snapshot.sources
    ):
        raise FilingExportDesignIntegrityError(
            "M303 filing evidence annual Orden does not match the selected snapshot",
            translated_message="errors.integrity.filing_export_m303_evidence_orden_mismatch",
        )


__all__ = [
    "FilingProjectionPlan",
    "FilingProjectionValue",
    "FilingRecordRenderContext",
    "build_m303_filing_projection_plan",
    "project_filing_record",
]
