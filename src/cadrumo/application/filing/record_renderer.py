"""Canonical fixed-width filing record renderer for a :class:`ModeloRevision` layout."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from decimal import Decimal

from ...core.casilla_id import CasillaId
from ...core.decimal.coercion import coerce_decimal
from ...core.filing_producer_key import FilingProducerKey
from ...core.prior_domiciliation_election import PriorDomiciliationElection
from ...domain.calculations.export_field_kind import CasillaFieldKind
from ...domain.calculations.registry.export import export_fields_overlap
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.ids import BindingId
from ...domain.calculations.registry.retenciones_bindings import (
    RetencionesAggregationFact,
    RetencionesAggregationProvider,
)
from ...domain.calculations.registry.schema import ModeloRevision, RegistrySnapshot
from ...domain.calculations.registry.schema_exports import (
    ExportFieldDefinition,
    ExportLayoutDefinition,
    ExportRecordDefinition,
)
from ...domain.filing.errors import (
    FilingExportDesignIntegrityError,
    FilingExportRequiredRecordAbsentError,
    FilingExportUnrepresentableCharacterError,
    FilingExportValidationError,
    FilingExportValueOverflowError,
)
from ...domain.filing.schema import ModeloDraft
from ...domain.modelos.perceptor_clave_scope import (
    PerceptorClaveScope,
    governs_perceptor_records,
    resolve_perceptor_clave_scope,
)
from .export_parity import did_page_suppressed
from .export_ratio_scale import casilla_values_as_designed
from .export_refusal_doors import ExportRefusalReason, export_input_decision
from .m347_declarado_row_scope import require_m347_declarado_casillas_have_one_row
from .party_name_slots import require_declared_party_names
from .producer_snapshot import FilingProducerSnapshot
from .projection import FilingProjectionPlan, FilingRecordRenderContext
from .record_field_renderer import format_field, render_record
from .record_types import ProjectionAddress, RecordRenderRow, RenderedRecordOccurrence


def render_layout_records(
    layout: ExportLayoutDefinition,
    *,
    registry_snapshot: RegistrySnapshot,
    draft: ModeloDraft,
    headers: Mapping[FilingProducerKey, object],
    producer_snapshot: FilingProducerSnapshot,
    prior_domiciliation_election: PriorDomiciliationElection,
    casilla_values: dict[CasillaId, object],
    binding_values: dict[tuple[BindingId, int | None], object],
    projection_plan: FilingProjectionPlan,
    projection_values: dict[ProjectionAddress, object],
    authority: GovernedFactSource,
) -> tuple[RenderedRecordOccurrence, ...]:
    """Render admitted records after projection preflight has passed.

    Core types:
    :class:`~cadrumo.domain.filing.schema.ModeloDraft`,
    :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
    """
    occurrences: list[RenderedRecordOccurrence] = []
    designed_values = casilla_values_as_designed(casilla_values, revision=registry_snapshot.revision)
    source_digests = {ref: source.sha256 for ref, source in registry_snapshot.sources.items()}
    clave_scope = (
        resolve_perceptor_clave_scope(period=draft.period, authority=authority)
        if governs_perceptor_records(draft.modelo, authority=authority)
        else None
    )
    for record in sorted(layout.records, key=lambda item: item.order):
        if did_page_suppressed(
            record,
            draft=draft,
            headers=headers,
            prior_domiciliation_election=prior_domiciliation_election,
            revision=registry_snapshot.revision,
        ):
            continue
        rows = _render_rows_for_record(
            record,
            layout=layout,
            registry_snapshot=registry_snapshot,
            binding_values=binding_values,
            casilla_values=casilla_values,
            projection_plan=projection_plan,
            authority=authority,
        )
        if record.required and not rows:
            raise FilingExportRequiredRecordAbsentError(
                export_record_id=record.id,
                precondition_verdict=export_input_decision(ExportRefusalReason.REQUIRED_RECORD_ABSENT),
            )
        require_m347_declarado_casillas_have_one_row(
            record,
            rows=tuple(row for row, _context in rows),
            casilla_values=casilla_values,
        )
        for row, context in rows:
            _guard_record_export(record, casilla_values=casilla_values)
            occurrences.append(
                RenderedRecordOccurrence(
                    record_id=record.id,
                    occurrence=context.occurrence,
                    payload=_render_record_bytes(
                        record,
                        draft=draft,
                        headers=headers,
                        producer_snapshot=producer_snapshot,
                        casilla_values=designed_values,
                        binding_values=binding_values,
                        row=row,
                        render_context=context,
                        projection_values=projection_values,
                        source_digests=source_digests,
                        clave_scope=clave_scope,
                        revision=registry_snapshot.revision,
                        authority=authority,
                    ),
                )
            )
    return tuple(occurrences)


def _render_rows_for_record(
    record: ExportRecordDefinition,
    *,
    layout: ExportLayoutDefinition,
    registry_snapshot: RegistrySnapshot,
    binding_values: dict[tuple[BindingId, int | None], object],
    casilla_values: dict[CasillaId, object],
    projection_plan: FilingProjectionPlan,
    authority: GovernedFactSource,
) -> tuple[tuple[RecordRenderRow, FilingRecordRenderContext], ...]:
    if record.repeat == "projection_rows":
        return tuple(
            (RecordRenderRow(row_index=None, active_binding_ids=frozenset()), context)
            for context in projection_plan.contexts
            if context.record is record
        )
    if any(field.projection_ref is not None for field in record.fields) and not any(
        context.record is record for context in projection_plan.contexts
    ):
        # A projection-owned page whose families produced no content is omitted.
        return ()
    rows = record_render_rows(record, binding_values, casilla_values)
    _require_m180_row_casillas(record, registry_snapshot, binding_values, rows, authority=authority)
    return tuple(
        (
            row,
            FilingRecordRenderContext(
                registry_snapshot=registry_snapshot,
                layout=layout,
                record=record,
                occurrence=occurrence,
            ),
        )
        for occurrence, row in enumerate(rows, 1)
    )


def _require_m180_row_casillas(
    record: ExportRecordDefinition,
    registry_snapshot: RegistrySnapshot,
    binding_values: dict[tuple[BindingId, int | None], object],
    rows: tuple[RecordRenderRow, ...],
    *,
    authority: GovernedFactSource,
) -> None:
    """Enforce the selected M180 casillas on each emitted official type-2 row.

    The design's prose mandates the property province (positions 321-322),
    which the casilla declares required even when the PDF's silent validation
    column leaves its wire field optional. M180's unconditional requirements
    do not describe M190's clave-dependent fields, so this guard stays scoped.
    Binding targets and requiredness come from the same pinned revision.
    """
    if (
        registry_snapshot.modelo.id != form_for_role("withholding.lease_annual", authority=authority)
        or record.repeat != "binding_rows"
    ):
        return
    required_binding_ids = _required_m180_bindings(registry_snapshot)
    binding_fields = _record_binding_fields(record)
    for row_index in sorted({row.row_index for row in rows if row.row_index is not None}):
        _require_populated_row_bindings(
            binding_fields,
            binding_values,
            row_index=row_index,
            registry_required_binding_ids=required_binding_ids,
        )


def _required_m180_bindings(registry_snapshot: RegistrySnapshot) -> frozenset[BindingId]:
    required_casilla_ids = frozenset(casilla.id for casilla in registry_snapshot.revision.casillas if casilla.required)
    required_binding_ids = frozenset(
        binding.id
        for binding in registry_snapshot.revision.bindings
        if isinstance(binding.provider, RetencionesAggregationProvider)
        and binding.provider.fact is RetencionesAggregationFact.ROW_FIELD
        and binding.provider.target_casilla_id in required_casilla_ids
    )
    return required_binding_ids


def _render_record_bytes(
    record: ExportRecordDefinition,
    *,
    draft: ModeloDraft,
    headers: Mapping[FilingProducerKey, object],
    producer_snapshot: FilingProducerSnapshot,
    casilla_values: dict[CasillaId, object],
    binding_values: dict[tuple[BindingId, int | None], object],
    row: RecordRenderRow,
    render_context: FilingRecordRenderContext,
    projection_values: dict[ProjectionAddress, object],
    source_digests: Mapping[str, str],
    clave_scope: PerceptorClaveScope | None,
    revision: ModeloRevision,
    authority: GovernedFactSource,
) -> bytes:
    require_declared_party_names(
        record, modelo=str(draft.modelo), revision=revision, binding_values=binding_values, row=row
    )
    try:
        text = render_record(
            record,
            draft=draft,
            producer_values=headers,
            producer_snapshot=producer_snapshot,
            casilla_values=casilla_values,
            binding_values=binding_values,
            row=row,
            render_context=render_context,
            projection_values=projection_values,
            source_digests=source_digests,
            clave_scope=clave_scope,
            authority=authority,
        )
    except (FilingExportValueOverflowError, FilingExportUnrepresentableCharacterError) as exc:
        # The slot knows its field; only the record knows which design record it is.
        raise exc.in_record(record.record_type) from exc
    line_ending = {"crlf": "\r\n", "lf": "\n"}.get(record.line_ending, "")
    return f"{text}{line_ending}".encode(record.encoding)


def record_render_rows(
    record: ExportRecordDefinition,
    binding_values: dict[tuple[BindingId, int | None], object],
    casilla_values: dict[CasillaId, object],
) -> tuple[RecordRenderRow, ...]:
    """Return the render rows admitted by a record's repeat policy."""
    if record.repeat != "binding_rows":
        return _single_record_render_row(record, binding_values, casilla_values)
    return _binding_record_render_rows(record, binding_values)


def _single_record_render_row(
    record: ExportRecordDefinition,
    binding_values: dict[tuple[BindingId, int | None], object],
    casilla_values: dict[CasillaId, object],
) -> tuple[RecordRenderRow, ...]:
    """Emit the one occurrence of a non-repeating record, unless it carries nothing.

    A fixed record deriving fields from a ``binding_record`` is suppressed only
    when it would carry NO operator data at all. Both channels must be consulted,
    because a page can mix them: Modelo 390's pagina 7 files eleven apartado 11
    casillas alongside the apartado 12 prorrata bindings. Testing the binding
    channel alone drops that page for every declarant who has operaciones
    especificas but no prorrata -- and where the record is ``required``, turns the
    whole export into a refusal rather than a silent omission.

    Literal and structural fields deliberately do NOT keep a page alive: an
    otherwise-empty page carrying only its own identifier constants is exactly
    the page this suppression exists to leave out of the fichero.
    """
    if record.record_type == "t3690-estruc-gral":
        return (RecordRenderRow(row_index=None, active_binding_ids=frozenset()),)
    if (
        record.binding_record is not None
        and not _record_has_binding_value(record, binding_values)
        and not _record_has_casilla_value(record, casilla_values)
    ):
        return ()
    return (RecordRenderRow(row_index=None, active_binding_ids=frozenset()),)


def _binding_record_render_rows(
    record: ExportRecordDefinition,
    binding_values: dict[tuple[BindingId, int | None], object],
) -> tuple[RecordRenderRow, ...]:
    binding_fields = _record_binding_fields(record)
    row_indexes = _binding_row_indexes(binding_fields, binding_values)
    return tuple(
        row
        for row_index in row_indexes
        for row in _binding_record_rows_for_index(binding_fields, binding_values, row_index)
    )


def _binding_row_indexes(
    binding_fields: tuple[ExportFieldDefinition, ...],
    binding_values: dict[tuple[BindingId, int | None], object],
) -> tuple[int, ...]:
    return tuple(
        sorted(
            {
                row_index
                for binding_id, row_index in binding_values
                if row_index is not None
                and any(field.binding == binding_id for field in binding_fields)
                and _is_active_binding_value(binding_values[(binding_id, row_index)])
            },
        ),
    )


def _binding_record_rows_for_index(
    binding_fields: tuple[ExportFieldDefinition, ...],
    binding_values: dict[tuple[BindingId, int | None], object],
    row_index: int,
) -> tuple[RecordRenderRow, ...]:
    _require_populated_row_bindings(binding_fields, binding_values, row_index=row_index)
    active_fields = tuple(
        field
        for field in binding_fields
        if field.binding is not None and _is_active_binding_value(binding_values.get((field.binding, row_index)))
    )
    return tuple(
        RecordRenderRow(
            row_index=row_index,
            active_binding_ids=frozenset(field.binding for field in group if field.binding is not None),
        )
        for group in _compatible_binding_field_groups(active_fields)
    )


def _require_populated_row_bindings(
    binding_fields: tuple[ExportFieldDefinition, ...],
    binding_values: dict[tuple[BindingId, int | None], object],
    *,
    row_index: int,
    registry_required_binding_ids: frozenset[BindingId] = frozenset(),
) -> None:
    """Refuse an emitted row that omits a registry-required binding field.

    Positioned records begin as a space-filled buffer.  Without this guard an
    omitted required binding can reach the parser as a blank byte range after
    a write.  Requiredness belongs to the declaration, not to parser recovery:
    a conditional absence must be declared optional before the renderer may
    leave its slot untouched. Model-specific semantic guards may also supply
    bindings whose target casillas require a value in every emitted row.
    """
    missing = tuple(
        field.id
        for field in binding_fields
        if (field.required or field.binding in registry_required_binding_ids)
        and field.binding is not None
        and (
            (value := binding_values.get((field.binding, row_index))) is None
            or (isinstance(value, str) and not value.strip())
        )
    )
    if missing:
        raise FilingExportValidationError(
            f"binding-row {row_index} omits required export field(s): {', '.join(sorted(map(str, missing)))}",
            translated_message="application.filing.export.errors.record_binding_row_omits_fields",
            context={"row": row_index, "fields": ", ".join(sorted(map(str, missing)))},
            precondition_verdict=export_input_decision(ExportRefusalReason.REQUIRED_BINDING_OMITTED),
        )


def preflight_projection_plan(plan: FilingProjectionPlan) -> dict[ProjectionAddress, object]:
    """Prove an exact admitted/produced projection bijection before any bytes."""
    context_addresses = tuple((context.record.id, context.occurrence) for context in plan.contexts)
    _raise_duplicate_projection_addresses(
        context_addresses,
        message="filing projection plan contains duplicate record occurrences",
    )
    expected_fields = _expected_projection_fields(plan.contexts)
    produced_addresses = tuple((value.record_id, value.occurrence, value.projection_ref) for value in plan.values)
    _raise_duplicate_projection_addresses(
        produced_addresses,
        message="filing projectors produced duplicate projection addresses",
    )
    expected = frozenset(expected_fields)
    actual = frozenset(produced_addresses)
    _require_exact_projection_addresses(expected, actual)
    values: dict[ProjectionAddress, object] = {
        address: value.value for address, value in zip(produced_addresses, plan.values, strict=True)
    }
    _validate_projection_values(expected_fields, values)
    return values


def _duplicate_projection_addresses(addresses: tuple[object, ...]) -> tuple[object, ...]:
    return tuple(address for address, count in Counter(addresses).items() if count > 1)


def _raise_duplicate_projection_addresses(addresses: tuple[object, ...], *, message: str) -> None:
    duplicates = _duplicate_projection_addresses(addresses)
    if duplicates:
        raise FilingExportDesignIntegrityError(
            f"{message}: {duplicates!r}",
            translated_message="errors.integrity.filing_export_projection_address_duplicate",
            context={"addresses": ", ".join(map(str, duplicates))},
        )


def _expected_projection_fields(
    contexts: tuple[FilingRecordRenderContext, ...],
) -> dict[ProjectionAddress, tuple[ExportRecordDefinition, ExportFieldDefinition]]:
    expected_fields: dict[ProjectionAddress, tuple[ExportRecordDefinition, ExportFieldDefinition]] = {}
    for context in contexts:
        for field in context.record.fields:
            if field.kind is not CasillaFieldKind.PROJECTION or field.projection_ref is None:
                continue
            address = (context.record.id, context.occurrence, field.projection_ref)
            if address in expected_fields:
                raise FilingExportDesignIntegrityError(
                    f"filing layout admits duplicate projection address {address!r}",
                    translated_message="errors.integrity.filing_export_layout_projection_address_duplicate",
                    context={"address": str(address)},
                )
            expected_fields[address] = (context.record, field)
    return expected_fields


def _require_exact_projection_addresses(
    expected: frozenset[ProjectionAddress],
    actual: frozenset[ProjectionAddress],
) -> None:
    if actual != expected:
        missing = tuple(sorted(repr(address) for address in expected - actual))
        extraneous = tuple(sorted(repr(address) for address in actual - expected))
        raise FilingExportDesignIntegrityError(
            f"filing projection plan is not an exact layout bijection; missing={missing!r}, extraneous={extraneous!r}",
            translated_message="errors.integrity.filing_export_projection_plan_not_bijection",
            context={"missing": ", ".join(map(str, missing)), "extraneous": ", ".join(map(str, extraneous))},
        )


def _validate_projection_values(
    expected_fields: dict[ProjectionAddress, tuple[ExportRecordDefinition, ExportFieldDefinition]],
    values: dict[ProjectionAddress, object],
) -> None:
    for address, (record, field) in expected_fields.items():
        try:
            format_field(field, values[address], record=record)
        except (FilingExportValueOverflowError, FilingExportUnrepresentableCharacterError) as exc:
            raise exc.in_record(record.record_type) from exc


def _record_binding_fields(record: ExportRecordDefinition) -> tuple[ExportFieldDefinition, ...]:
    return tuple(
        field for field in record.fields if field.kind == CasillaFieldKind.BINDING and field.binding is not None
    )


def _is_active_binding_value(value: object) -> bool:
    return value is not None and value != ""


def _compatible_binding_field_groups(
    fields: tuple[ExportFieldDefinition, ...],
) -> tuple[tuple[ExportFieldDefinition, ...], ...]:
    groups: list[list[ExportFieldDefinition]] = []
    for field in sorted(fields, key=lambda item: (item.offset or 0, str(item.id))):
        for group in groups:
            if not any(export_fields_overlap(field, existing) for existing in group):
                group.append(field)
                break
        else:
            groups.append([field])
    return tuple(tuple(group) for group in groups)


def _record_has_binding_value(
    record: ExportRecordDefinition,
    binding_values: dict[tuple[BindingId, int | None], object],
) -> bool:
    binding_ids = {field.binding for field in _record_binding_fields(record)}
    return any(
        binding_id in binding_ids and value not in {None, ""} for (binding_id, _), value in binding_values.items()
    )


def _record_has_casilla_value(
    record: ExportRecordDefinition,
    casilla_values: dict[CasillaId, object],
) -> bool:
    return any(
        field.kind == CasillaFieldKind.CASILLA
        and field.casilla_id is not None
        and casilla_values.get(field.casilla_id) not in {None, ""}
        for field in record.fields
    )


def _guard_record_export(record: ExportRecordDefinition, *, casilla_values: dict[CasillaId, object]) -> None:
    if record.requires_positive_casilla_id is None:
        return
    raw = casilla_values.get(record.requires_positive_casilla_id)
    amount = coerce_decimal(raw, default=Decimal("0")) or Decimal("0")
    if amount <= 0:
        raise FilingExportValidationError(
            f"export record {record.id!r} requires positive casilla {record.requires_positive_casilla_id!r}",
            translated_message="application.filing.export.errors.record_requires_positive_casilla",
            context={"record_id": record.id, "casilla": str(record.requires_positive_casilla_id)},
            precondition_verdict=export_input_decision(ExportRefusalReason.POSITIVE_CASILLA_REQUIRED),
        )


__all__ = [
    "preflight_projection_plan",
    "record_render_rows",
    "render_layout_records",
]
