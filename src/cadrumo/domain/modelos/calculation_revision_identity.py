"""Private canonicalization and hashing mechanics for calculation revisions.

The public construction and derivation functions remain canonical in
:mod:`cadrumo.domain.modelos.calculation_revision`. This module owns only the
private deterministic projections they use.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from functools import partial
from typing import TYPE_CHECKING

from pydantic import TypeAdapter, ValidationError

from ...core.casilla_id import CasillaId, validated_casilla_id
from ...core.hashing import content_hash_hex
from ...core.irnr import M210GrossIncomeSourceMode
from ...core.operator_action_enums import NoRecoveryOutcome
from ..calculations.record_row_membership import ClosedRecordRowSet, validate_closed_record_row_sets
from ..calculations.registry.bindings import CasillaObservation
from ..calculations.registry.ids import BindingId, RelationId
from ..calculations.registry.irnr_tipo_renta import m210_tipo_renta_code_projection
from ..calculations.row_casilla import DirectRowMaterializationProvenance, RowCasillaKey
from ..calculations.row_coordinate import index_unique_row_coordinates
from ..calculations.row_source_identity import RowBindingKey, RowSourceIdentity
from ..identifiers import canonical_decimal_string
from .calculation_revision_m303_handoff import FilingInstanceEvidence, M303RegimenSimplificadoAnnualSummaryHandoff
from .calculation_revision_operator_layer import OPERATOR_LAYER_IDENTITY_KEY, CalculationOperatorLayer
from .calculation_screen_stamp import SCREEN_STAMP_IDENTITY_KEY
from .errors import ModeloValidatedRecord, ModeloValidationError
from .m156_rows import Modelo156AfiliadoRow
from .row_models import Modelo210AgrupacionRentaRow, Modelo349OperadorRow, Modelo349RectificacionRow, ModeloDetailRow

if TYPE_CHECKING:
    from .calculation_revision import CalculationRevisionIdentityInputs
    from .calculation_revision_amendment import CalculationRevisionAmendmentIdentity
    from .calculation_revision_sources import CalculationSourceIssue, CalculationSourceRef

_BINDING_ID_ADAPTER: TypeAdapter[BindingId] = TypeAdapter(BindingId)

_RELATION_ID_ADAPTER: TypeAdapter[RelationId] = TypeAdapter(RelationId)
_OBJECT_MAPPING_ADAPTER: TypeAdapter[dict[object, object]] = TypeAdapter(dict[object, object])


def _validated_casilla_id(value: object, *, surface: str) -> CasillaId:
    try:
        return validated_casilla_id(value, surface=surface)
    except ValueError as exc:
        raise ModeloValidationError(
            f"{surface} contains non-canonical casilla.id {value!r}",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        ) from exc


def _validated_binding_id(value: object, *, surface: str) -> BindingId:
    try:
        return _BINDING_ID_ADAPTER.validate_python(value)
    except ValidationError as exc:
        raise ModeloValidationError(
            f"{surface} contains non-canonical binding id {value!r}",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        ) from exc


def _validated_relation_id(value: object, *, surface: str) -> RelationId:
    try:
        return _RELATION_ID_ADAPTER.validate_python(value)
    except ValidationError as exc:
        raise ModeloValidationError(
            f"{surface} contains non-canonical relation id {value!r}",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        ) from exc


def detail_row_amount_text(value: Decimal) -> str:
    """Spell one detail-row amount for the identity payload.

    Non-zero amounts keep ``str(value.normalize())``, scientific notation included,
    because stored revision ids were derived from exactly that spelling and
    :func:`~cadrumo.domain.identifiers.canonical_decimal_string` would respell
    them. Every zero, a negative one included, collapses to ``"0"`` so two
    amounts that are equal never derive different ids.
    """
    return "0" if value.is_zero() else str(value.normalize())


def _detail_row_payload(row: ModeloDetailRow) -> dict[str, object]:
    d: dict[str, object] = {}
    if isinstance(row, Modelo156AfiliadoRow):
        d.update(row_type=row.row_type, nif=row.nif, nombre=row.nombre, numero_afiliacion=row.numero_afiliacion)
        for month in row.cotizaciones:
            d[f"month_{month.month:02d}_status"] = month.status
            d[f"month_{month.month:02d}_amount"] = (
                None if month.amount is None else detail_row_amount_text(month.amount)
            )
        return dict(sorted(d.items()))
    for field_name, field_value in row.model_dump().items():
        if isinstance(field_value, Decimal):
            d[field_name] = detail_row_amount_text(field_value)
        else:
            d[field_name] = str(field_value)
    return dict(sorted(d.items()))


def _detail_row_identity_key(row: ModeloDetailRow) -> str:
    if isinstance(row, Modelo156AfiliadoRow):
        return f"{row.nif}|{row.numero_afiliacion}"
    if isinstance(row, Modelo210AgrupacionRentaRow):
        return row.source_id
    if isinstance(row, (Modelo349OperadorRow, Modelo349RectificacionRow)):
        return row.nif_comunitario
    return row.nif


def _canonical_detail_rows(rows: Sequence[ModeloDetailRow]) -> list[dict[str, object]]:
    """Stable, sort-canonical projection of detail rows for the hash payload.

    Each row is serialised as a sorted dict of its string/decimal fields.
    Rows are sorted by (row_type, nif-like) so insertion order does not affect
    the revision id â€” operators can supply rows in any order. The nif-like field
    varies by row type: nif (M184/M232/M347) or nif_comunitario (M349).

    Occurrence number established as presentation-only: every
    row-producer resolver these detail rows correspond to sorts by an
    equivalent content key before assigning fichero occurrence numbers, so
    two supply orders render identical bytes, not merely the same id here.
    See :class:`~cadrumo.application.modelo.edit_models.
    ModeloEditDetailRowIntentKind` for why ``MOVE_ROW`` has no addressable
    effect for this row family.
    """
    return [_detail_row_payload(r) for r in sorted(rows, key=lambda r: (r.row_type, _detail_row_identity_key(r)))]


def _validated_row_binding_index(value: object, *, surface: str) -> str:
    if isinstance(value, bool):
        raise ModeloValidationError(
            f"{surface} contains non-positive row index {value!r}",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        )
    if isinstance(value, int):
        index = value
    elif isinstance(value, str):
        try:
            index = int(value)
        except ValueError as exc:
            raise ModeloValidationError(
                f"{surface} contains non-positive row index {value!r}",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            ) from exc
    else:
        raise ModeloValidationError(
            f"{surface} contains non-positive row index {value!r}",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        )
    if index < 1:
        raise ModeloValidationError(
            f"{surface} contains non-positive row index {value!r}",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        )
    return str(index)


def _duplicate_row_binding_index(row_index: str, *, surface: str, binding_id: BindingId) -> ModeloValidationError:
    return ModeloValidationError(
        f"{surface} for binding {binding_id!r} contains duplicate row {row_index!r}",
        no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
        record=ModeloValidatedRecord.CALCULATION_REVISION,
    )


def canonical_row_binding_values(
    row_binding_values: Mapping[object, object],
    *,
    surface: str,
) -> dict[BindingId, dict[str, str]]:
    """Return row-binding values with validated keys, canonically sorted, or raise."""
    canonical: dict[BindingId, dict[str, str]] = {}
    for raw_binding_id, raw_rows in row_binding_values.items():
        binding_id = _validated_binding_id(raw_binding_id, surface=surface)
        if not isinstance(raw_rows, Mapping):
            raise ModeloValidationError(
                f"{surface} for binding {binding_id!r} must be a row-index mapping",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        typed_rows = _OBJECT_MAPPING_ADAPTER.validate_python(raw_rows)
        rows = index_unique_row_coordinates(
            (
                (
                    _validated_row_binding_index(raw_row_index, surface=f"{surface}[{binding_id!r}]"),
                    str(raw_value).strip(),
                )
                for raw_row_index, raw_value in typed_rows.items()
            ),
            duplicate=partial(_duplicate_row_binding_index, surface=surface, binding_id=binding_id),
        )
        if rows:
            canonical[binding_id] = dict(sorted(rows.items(), key=lambda item: int(item[0])))
    return dict(sorted(canonical.items()))


def canonical_row_source_identities(
    value: Mapping[RowBindingKey, RowSourceIdentity],
) -> list[dict[str, object]]:
    """Return row source identities as canonically sorted, JSON-shaped rows."""
    canonical: list[dict[str, object]] = []
    for (binding_id, row_index), identity in sorted(value.items()):
        row_identity: dict[str, object] = {
            "binding_id": binding_id,
            "row_index": row_index,
            "source_kind": identity.source_kind.value,
            "source_row_identity": identity.source_row_identity,
            "fingerprint": identity.fingerprint,
        }
        if identity.row_set_grouping is not None:
            row_identity["row_set_grouping"] = identity.row_set_grouping
        canonical.append(row_identity)
    return canonical


def canonical_row_casilla_values(value: Mapping[RowCasillaKey, Decimal]) -> list[dict[str, object]]:
    """Return row casilla values as canonically sorted, JSON-shaped rows."""
    return [
        {"casilla_id": casilla_id, "row_index": row_index, "value": canonical_decimal_string(amount)}
        for (casilla_id, row_index), amount in sorted(value.items())
    ]


def canonical_row_casilla_provenance(
    value: Mapping[RowCasillaKey, DirectRowMaterializationProvenance],
) -> list[dict[str, object]]:
    """Return row casilla materialization provenance as canonically sorted, JSON-shaped rows."""
    return [
        {
            "casilla_id": casilla_id,
            "row_index": row_index,
            "source_binding_id": provenance.source_binding_id,
            "source_row_index": provenance.source_row_index,
            "source_identity": provenance.source_identity.model_dump(mode="json", exclude_none=True),
            "materialization_rule_id": provenance.materialization_rule_id,
            "materialization_rule_version": provenance.materialization_rule_version,
        }
        for (casilla_id, row_index), provenance in sorted(value.items())
    ]


def _base_revision_id_payload(
    *,
    work_unit_id: str,
    input_values_by_casilla_id: Mapping[CasillaId, str],
    binding_overrides: Mapping[BindingId, str],
    casilla_values: Mapping[CasillaId, Decimal],
    source_transaction_ids: Sequence[str],
) -> dict[str, object]:
    """Build the always-present payload keys for the revision-id hash."""
    return {
        "work_unit_id": work_unit_id.strip(),
        "inputs": dict(
            sorted(
                (_validated_casilla_id(k, surface="input_values_by_casilla_id"), v.strip())
                for k, v in input_values_by_casilla_id.items()
            ),
        ),
        "overrides": dict(
            sorted(
                (_validated_binding_id(k, surface="binding_overrides"), v.strip()) for k, v in binding_overrides.items()
            ),
        ),
        "outputs": outputs_for_hash_from_mapping(casilla_values),
        "source_transaction_ids": tuple(sorted(item.strip() for item in source_transaction_ids)),
    }


def _cleared_casillas_revision_id_payload(
    cleared_casilla_ids: Sequence[CasillaId],
) -> dict[str, object]:
    """Build the optional explicit-clear payload key.

    An explicitly cleared casilla participates in identity as its own axis so
    that clearing a previously declared value is structurally distinguishable
    from a casilla that was simply never supplied: both are absent from
    ``input_values_by_casilla_id``, but only the cleared one appears here.
    """
    canonical_cleared = tuple(
        sorted(_validated_casilla_id(item, surface="cleared_casilla_ids") for item in cleared_casilla_ids)
    )
    if canonical_cleared:
        return {"cleared_casilla_ids": canonical_cleared}
    return {}


def _operator_layer_revision_id_payload(
    operator_layer: CalculationOperatorLayer | None,
) -> dict[str, object]:
    """Build the optional operator-layer payload key.

    Present only when the calculation recorded its caller tier. A revision
    stored before the layer existed carries none and hashes exactly as it did,
    so its content-addressed id is unchanged. A recorded layer joins identity
    even when it is empty: "the operator authored nothing" is a known fact that
    a revision whose layer is unknown does not assert.
    """
    if operator_layer is None:
        return {}
    return {OPERATOR_LAYER_IDENTITY_KEY: operator_layer.identity_payload()}


def _m210_revision_id_payload(
    m210_official_tipo_renta_code: str | None,
    m210_gross_income_source_mode: M210GrossIncomeSourceMode | None,
) -> dict[str, object]:
    """Build the optional Modelo 210 payload keys, validating the official code."""
    parts: dict[str, object] = {}
    if m210_official_tipo_renta_code is not None:
        code = m210_official_tipo_renta_code.strip()
        if code not in m210_tipo_renta_code_projection():
            raise ModeloValidationError(
                f"m210_official_tipo_renta_code must be a registry-projected Modelo 210 code, got {code!r}",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        parts["m210_official_tipo_renta_code"] = code
    if m210_gross_income_source_mode is not None:
        parts["m210_gross_income_source_mode"] = m210_gross_income_source_mode.value
    return parts


def _borrador_revision_id_payload(
    borrador_snapshot_id: str | None,
    bindings_sourced_from_borrador: Sequence[BindingId],
) -> dict[str, object]:
    """Build the optional borrador snapshot / sourced-binding payload keys."""
    parts: dict[str, object] = {}
    normalized_borrador_snapshot_id = (
        borrador_snapshot_id.strip() if (borrador_snapshot_id is not None and borrador_snapshot_id) else None
    )
    normalized_borrador_bindings = tuple(
        sorted(
            _validated_binding_id(item, surface="bindings_sourced_from_borrador")
            for item in bindings_sourced_from_borrador
        ),
    )
    if normalized_borrador_snapshot_id is not None:
        parts["borrador_snapshot_id"] = normalized_borrador_snapshot_id
    if normalized_borrador_bindings:
        parts["bindings_sourced_from_borrador"] = normalized_borrador_bindings
    return parts


def source_issues_revision_id_payload(
    source_issues: Sequence[CalculationSourceIssue],
) -> dict[str, object]:
    """Build the optional unresolved-source-issue payload key."""
    # A box, a fact, a stated outcome and a disagreement are appended only when an issue carries
    # one, so every issue stored before issues could carry them keeps the
    # identity it was stored under. The outcome and the disagreement are tagged,
    # so neither can read as a part of the fact before it.
    canonical_source_issues = tuple(
        sorted(
            (
                issue.reason,
                "" if issue.binding_source is None else issue.binding_source.value,
                issue.source_ref or "",
                issue.resolver_id or "",
                issue.message,
                *(() if issue.casilla_id is None else (issue.casilla_id,)),
                *(() if issue.fact is None else issue.fact.identity()),
                *(() if issue.value_outcome is None else (f"value_outcome={issue.value_outcome.value}",)),
                *(() if issue.disagreement is None else (f"disagreement={issue.disagreement.finding_key}",)),
            )
            for issue in source_issues
        )
    )
    if canonical_source_issues:
        return {"source_issues": canonical_source_issues}
    return {}


def _source_provenance_revision_id_payload(
    source_provenance: Sequence[CalculationSourceRef],
) -> dict[str, object]:
    """Build the required, complete order-independent source identity payload.

    ``source_filing_year`` extends a row only when present. Rows persisted
    before the field existed carry ``None`` and hash exactly as they did then,
    so their revisions keep the ids they were stored under.
    """
    canonical_source_provenance = tuple(
        sorted(
            (
                ref.resolver_id,
                ref.resolved_binding_source.value,
                ref.contributor_source_kind,
                ref.contributor_binding_source.value if ref.contributor_binding_source is not None else "",
                ref.lineage_role.value,
                ref.source_ref,
                ref.parent_source_ref or "",
                ref.fingerprint or "",
                tuple(sorted(ref.source_casilla_ids)),
                ref.dependency_treatment,
                *(() if ref.source_filing_year is None else (ref.source_filing_year,)),
            )
            for ref in source_provenance
        )
    )
    return {"source_provenance": canonical_source_provenance}


def _filing_instance_evidence_revision_id_payload(
    evidence: FilingInstanceEvidence | None,
) -> dict[str, object]:
    """Build the immutable filing-instance evidence identity payload."""
    if evidence is None:
        return {}
    return {"filing_instance_evidence": evidence.model_dump(mode="json")}


def _m303_regimen_simplificado_annual_summary_handoff_revision_id_payload(
    handoff: M303RegimenSimplificadoAnnualSummaryHandoff | None,
) -> dict[str, object]:
    """Build the target-id-free immutable annual-summary identity payload."""
    if handoff is None:
        return {}
    return {"m303_regimen_simplificado_annual_summary_handoff": handoff.unsigned_identity_payload()}


def _relation_overrides_revision_id_payload(
    relation_overrides: Mapping[RelationId, str] | None,
) -> dict[str, object]:
    """Build the optional canonical relation-override payload."""
    if not (relation_overrides is not None and relation_overrides):
        return {}
    return {
        "relation_overrides": dict(
            sorted(
                (_validated_relation_id(k, surface="relation_overrides"), v.strip())
                for k, v in relation_overrides.items()
            ),
        ),
    }


def canonical_closed_record_row_sets(row_sets: Sequence[ClosedRecordRowSet]) -> list[dict[str, object]]:
    """Preserve complete membership and all source/scope axes in content identity."""
    validate_closed_record_row_sets(row_sets, supplied_binding_ids=set())
    return [row_set.model_dump(mode="json") for row_set in sorted(row_sets, key=lambda value: value.record_id)]


def _row_identity_revision_id_payload(
    *,
    row_binding_values: Mapping[BindingId, Mapping[str, str]] | None,
    row_source_identities: Mapping[RowBindingKey, RowSourceIdentity],
    closed_record_row_sets: Sequence[ClosedRecordRowSet],
    row_casilla_values: Mapping[RowCasillaKey, Decimal],
    row_casilla_provenance: Mapping[RowCasillaKey, DirectRowMaterializationProvenance],
) -> dict[str, object]:
    """Build the optional payload for repeating-row identity channels."""
    payload: dict[str, object] = {}
    raw_row_bindings: dict[object, object] = {
        binding_id: rows for binding_id, rows in (row_binding_values or {}).items()
    }
    canonical_row_bindings = canonical_row_binding_values(
        raw_row_bindings,
        surface="row_binding_values",
    )
    if canonical_row_bindings:
        payload["row_binding_values"] = canonical_row_bindings
    canonical_row_identities = canonical_row_source_identities(row_source_identities)
    if canonical_row_identities:
        payload["row_source_identities"] = canonical_row_identities
    if closed_record_row_sets:
        payload["closed_record_row_sets"] = canonical_closed_record_row_sets(closed_record_row_sets)
    canonical_casilla_values = canonical_row_casilla_values(row_casilla_values)
    if canonical_casilla_values:
        payload["row_casilla_values"] = canonical_casilla_values
    canonical_casilla_provenance = canonical_row_casilla_provenance(row_casilla_provenance)
    if canonical_casilla_provenance:
        payload["row_casilla_provenance"] = canonical_casilla_provenance
    return payload


def _detail_rows_revision_id_payload(
    detail_rows: Sequence[ModeloDetailRow],
) -> dict[str, object]:
    """Build the optional canonical detail-row payload."""
    canonical_rows = _canonical_detail_rows(tuple(detail_rows))
    if not canonical_rows:
        return {}
    return {"detail_rows": canonical_rows}


def _amendment_revision_id_payload(
    amendment_identity: CalculationRevisionAmendmentIdentity | None,
) -> dict[str, object]:
    """Build the optional immutable amendment identity payload."""
    if amendment_identity is None:
        return {}
    return {"amendment_identity": amendment_identity.model_dump(mode="json")}


def derive_calculation_revision_id_from_identity_inputs(
    identity_inputs: CalculationRevisionIdentityInputs,
) -> str:
    """Hash a value returned only by :func:`calculation_revision_identity_inputs`.

    The id is content-addressed by the parent work unit plus the
    three payload mappings: input casilla values, scalar binding overrides, and
    computed casilla outputs. Row-indexed binding values are carried as their
    own nested map so repeating-record coordinates participate in identity
    without being flattened into synthetic binding ids. Two
    structurally identical re-runs produce the same id; the
    catalogue's content-addressing invariant then makes a second
    ``calculate`` call idempotent (the existing revision is
    returned, no duplicate is persisted).

    ``detail_rows`` carries typed row observations for informational
    modelos (M184, M232) that declare row-producer bindings. When rows
    are present they are serialised into the hash so structurally
    identical re-runs with the same rows produce the same id.

    ``source_issues`` carries unresolved source conditions that block
    verification. It participates in identity so distinct resolution outcomes
    cannot collapse to one revision. Typed filing-instance evidence likewise
    participates, so changing Modelo 303 joint-return or insolvency facts creates
    a distinct immutable revision rather than mutating a draft.
    """
    work_unit_id = identity_inputs["work_unit_id"]
    input_values_by_casilla_id = identity_inputs["input_values_by_casilla_id"]
    binding_overrides = identity_inputs["binding_overrides"]
    row_binding_values = identity_inputs["row_binding_values"]
    row_source_identities = identity_inputs["row_source_identities"]
    closed_record_row_sets = identity_inputs["closed_record_row_sets"]
    row_casilla_values = identity_inputs["row_casilla_values"]
    row_casilla_provenance = identity_inputs["row_casilla_provenance"]
    casilla_values = identity_inputs["casilla_values"]
    relation_overrides = identity_inputs["relation_overrides"]
    source_transaction_ids = identity_inputs["source_transaction_ids"]
    m210_official_tipo_renta_code = identity_inputs["m210_official_tipo_renta_code"]
    m210_gross_income_source_mode = identity_inputs["m210_gross_income_source_mode"]
    borrador_snapshot_id = identity_inputs["borrador_snapshot_id"]
    bindings_sourced_from_borrador = identity_inputs["bindings_sourced_from_borrador"]
    detail_rows = identity_inputs["detail_rows"]
    source_issues = identity_inputs["source_issues"]
    source_provenance = identity_inputs["source_provenance"]
    filing_instance_evidence = identity_inputs["filing_instance_evidence"]
    m303_regimen_simplificado_annual_summary_handoff = identity_inputs[
        "m303_regimen_simplificado_annual_summary_handoff"
    ]
    amendment_identity = identity_inputs["amendment_identity"]
    cleared_casilla_ids = identity_inputs["cleared_casilla_ids"]
    operator_layer = identity_inputs["operator_layer"]
    payload: dict[str, object] = _base_revision_id_payload(
        work_unit_id=work_unit_id,
        input_values_by_casilla_id=input_values_by_casilla_id,
        binding_overrides=binding_overrides,
        casilla_values=casilla_values,
        source_transaction_ids=source_transaction_ids,
    )
    payload.update(_relation_overrides_revision_id_payload(relation_overrides))
    payload.update(
        _m210_revision_id_payload(m210_official_tipo_renta_code, m210_gross_income_source_mode),
    )
    payload.update(
        _row_identity_revision_id_payload(
            row_binding_values=row_binding_values,
            row_source_identities=row_source_identities,
            closed_record_row_sets=closed_record_row_sets,
            row_casilla_values=row_casilla_values,
            row_casilla_provenance=row_casilla_provenance,
        ),
    )
    payload.update(
        _borrador_revision_id_payload(borrador_snapshot_id, bindings_sourced_from_borrador),
    )
    payload.update(_detail_rows_revision_id_payload(detail_rows))
    payload.update(source_issues_revision_id_payload(source_issues))
    payload.update(_source_provenance_revision_id_payload(source_provenance))
    payload.update(_filing_instance_evidence_revision_id_payload(filing_instance_evidence))
    payload.update(
        _m303_regimen_simplificado_annual_summary_handoff_revision_id_payload(
            m303_regimen_simplificado_annual_summary_handoff,
        ),
    )
    payload.update(_amendment_revision_id_payload(amendment_identity))
    payload.update(_cleared_casillas_revision_id_payload(cleared_casilla_ids))
    payload.update(_operator_layer_revision_id_payload(operator_layer))
    screen_stamp = identity_inputs["screen_stamp"]
    if screen_stamp is not None:
        payload[SCREEN_STAMP_IDENTITY_KEY] = screen_stamp.identity_payload()
    rendering = identity_inputs["rendering_snapshot"]
    if rendering is not None:
        payload["rendering_snapshot"] = {
            "authority_generation": rendering.authority_generation,
            "registry_digest": rendering.registry_digest,
            "rendering_digest": rendering.rendering_digest,
        }
    return content_hash_hex(payload)


def derive_export_input_digest(
    *,
    work_unit_id: str,
    casilla_values: Mapping[CasillaId, Decimal],
    row_casilla_values: Mapping[RowCasillaKey, Decimal],
    detail_rows: Sequence[ModeloDetailRow],
    closed_record_row_sets: Sequence[ClosedRecordRowSet],
    cleared_casilla_ids: Sequence[CasillaId],
    amendment_identity: CalculationRevisionAmendmentIdentity | None,
) -> str:
    """Digest what an export file is built from, and nothing a recalculation merely restamps.

    A revision id also covers provenance, source issues and timestamps' inputs,
    so a recalculation that reaches the same figures still gets a new id. This
    digest covers only the figures, rows and amendment context a file renders,
    so two revisions with the same digest would export the same content.
    """
    payload: dict[str, object] = {
        "work_unit_id": work_unit_id.strip(),
        "outputs": outputs_for_hash_from_mapping(casilla_values),
        "row_casilla_values": canonical_row_casilla_values(row_casilla_values),
        "detail_rows": _canonical_detail_rows(tuple(detail_rows)),
        "closed_record_row_sets": canonical_closed_record_row_sets(closed_record_row_sets),
        "cleared_casilla_ids": sorted(
            _validated_casilla_id(item, surface="cleared_casilla_ids") for item in cleared_casilla_ids
        ),
        "amendment_identity": None if amendment_identity is None else amendment_identity.model_dump(mode="json"),
    }
    return content_hash_hex(payload)


def outputs_for_hash_from_mapping(casilla_values: Mapping[CasillaId, Decimal]) -> dict[CasillaId, str]:
    """Canonical ``{casilla_id: canonical_decimal_str}`` projection from the flat mapping.

    Pure function â€” same input â†’ same output, no side effects, no
    dependence on observation order. Used by
    :func:`derive_calculation_revision_id` to produce the ``outputs``
    payload key consumed by the SHA-256 hash, AND by
    :func:`outputs_for_hash_from_observations` to project the typed
    envelope into the same canonical form so the validator's
    consistency check is byte-exact.

    Validated ``casilla_id`` keys, ``_canonical_decimal`` values, sorted by
    casilla_id â€” matches the original inline projection in
    :func:`derive_calculation_revision_id` byte-for-byte. The
    A hash-stability contract guards this projection.
    """
    return dict(
        sorted(
            (_validated_casilla_id(k, surface="casilla_values"), canonical_decimal_string(v))
            for k, v in casilla_values.items()
        ),
    )


def outputs_for_hash_from_observations(
    observations: Sequence[CasillaObservation],
) -> dict[CasillaId, str]:
    """Same canonical projection as :func:`outputs_for_hash_from_mapping`, sourced from observations.

    The typed ``observations`` envelope is the logical source of truth for
    derivation. This helper materialises the same
    ``{casilla_id: canonical_decimal_str}`` projection the flat-mapping
    helper produces, sourced from ``CasillaObservation.value``. The
    validator uses this to assert the persisted ``casilla_values`` field
    is byte-identical to the projection of ``observations``.

    A future cycle drops the flat field and routes the hash directly through
    this helper; currently both fields are kept and this helper is used for
    the consistency check only.

    Core types:
    :class:`~cadrumo.domain.calculations.registry.bindings.CasillaObservation`.
    """
    return outputs_for_hash_from_mapping(
        {obs.casilla_id: obs.value for obs in observations if isinstance(obs.value, Decimal)}
    )
