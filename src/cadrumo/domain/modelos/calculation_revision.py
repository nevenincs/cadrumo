"""One calculation attempt under a modelo work unit.

A work unit owns many calculation revisions. Each ``calculate``
invocation produces a fresh, content-addressed
:class:`CalculationRevision`. The work unit carries pointer fields
that disambiguate which revision is the most recent (``current``)
and which one is the filed answer (``filed``). Without those
pointers, multiple drafts under the same work unit have no canonical
selection â€” every consumer (year-aggregation, amendment delta,
forward-period carry-forward) needs to know which one is THE
revision. Formula provenance for every computed casilla is carried
through :class:`CasillaObservation` entries in the typed observations
envelope.

Lifecycle states:

* ``BORRADOR`` â€” newly calculated; mutable in the sense that
  re-running ``calculate`` creates a new revision rather than
  editing this one. Multiple borradores can coexist.
* ``VERIFICADO_COMPLETO`` â€” ``verify`` ran cleanly: all required
  casillas resolved, zero blocking findings, source trace
  persisted. The revision is immutable from this point on; any
  recalculation produces a fresh borrador instead.
* ``PRESENTADO`` â€” paired with a :class:`ModeloRecord`. The revision
  is the currently-effective filed answer for its (bucket, modelo,
  year, period) tuple. Exactly one presentado revision per tuple at
  any time.
* ``PRESENTADO_SUPERSEDIDO`` â€” a later verified revision was filed
  against the same tuple. The revision and its filing record remain
  in the audit trail.
* ``DESCARTADO`` â€” operator abandoned the revision before filing.

Two CalculationRevisions can never share a ``calculation_revision_id``;
the id is the SHA-256 of the inputs + binding overrides + computed
casilla values (plus the parent work_unit_id), so structurally
identical re-runs produce the same id and re-running ``calculate``
with the same data is naturally idempotent.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from threading import RLock
from typing import Final, Self, TypedDict, override

from pydantic import (
    BaseModel,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    TypeAdapter,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_serializer,
    model_validator,
)

from ...core.casilla_id import CasillaId
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.identity.hex_ids import CalculationRevisionId, SnapshotId, WorkUnitId
from ...core.irnr import M210GrossIncomeSourceMode
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.operator_action_enums import NoRecoveryOutcome
from ...core.time.utc import validate_utc_aware
from ..calculations.record_row_membership import ClosedRecordRowSet
from ..calculations.registry.bindings import CasillaObservation
from ..calculations.registry.form_codes import require_form_width_for
from ..calculations.registry.formula_runtime import RegistryCalculationUnresolvedOutcome
from ..calculations.registry.governed_fact_boundary import (
    authority_context,
    load_governed_model,
    require_explicit_authority,
    validate_governed_model,
)
from ..calculations.registry.governed_fact_scope import GovernedFactSource
from ..calculations.registry.ids import BindingId, RelationId
from ..calculations.registry.irnr_tipo_renta import m210_tipo_renta_code_projection
from ..calculations.registry.schema_references import RegistrySnapshotRef
from ..calculations.row_casilla import DirectRowMaterializationProvenance, RowCasillaKey
from ..calculations.row_coordinate import index_unique_row_coordinates
from ..calculations.row_source_identity import RowBindingKey, RowSourceIdentity
from .calculation_revision_amendment import CalculationRevisionAmendmentIdentity
from .calculation_revision_identity import (
    canonical_row_binding_values,
    canonical_row_casilla_provenance,
    canonical_row_casilla_values,
    canonical_row_source_identities,
    derive_calculation_revision_id_from_identity_inputs,
)
from .calculation_revision_invariants import (
    validate_amendment_metadata,
    validate_annual_summary_handoff_target,
    validate_lifecycle_order,
    validate_observation_projection,
    validate_operator_layer,
    validate_rectificativa_aggregate_context,
    validate_replay_channels,
    validate_revision_identity,
    validate_row_materialization,
    validate_secure_revision_context,
)
from .calculation_revision_m303_handoff import (
    FilingInstanceEvidence,
    M303RegimenSimplificadoAnnualSummaryHandoff,
)
from .calculation_revision_operator_layer import CalculationOperatorLayer
from .calculation_revision_rendering import CalculationRenderingSnapshot, StoredCalculationRendering
from .calculation_revision_sources import (
    ActivityAssetConsumption,
    CalculationSourceIssue,
    CalculationSourceRef,
    validate_revision_source_provenance,
)
from .calculation_screen_stamp import CalculationScreenStamp
from .errors import LedgerFilingCoverageError, ModeloValidatedRecord, ModeloValidationError
from .filing_text import ModeloActorLabel, OperatorReason
from .invoice_fingerprint import InvoiceFingerprintSnapshot
from .ledger_filing_snapshot import LedgerFilingEvidence, LedgerFilingSnapshot
from .profile_read_fingerprint import ProfileReadFingerprint
from .row_models import ModeloDetailRow


class CalculationRevisionState(StrEnum):
    """Closed enumeration of calculation-revision lifecycle states."""

    BORRADOR = "borrador"
    VERIFICADO_COMPLETO = "verificado_completo"
    PRESENTADO = "presentado"
    PRESENTADO_SUPERSEDIDO = "presentado_supersedido"
    DESCARTADO = "descartado"


SEALED_REVISION_STATES: frozenset[CalculationRevisionState] = frozenset(
    {
        CalculationRevisionState.VERIFICADO_COMPLETO,
        CalculationRevisionState.PRESENTADO,
        CalculationRevisionState.PRESENTADO_SUPERSEDIDO,
    },
)
"""States in which a revision is no longer a mutable draft, because something
was verified or filed. :attr:`CalculationRevisionState.BORRADOR` and
:attr:`CalculationRevisionState.DESCARTADO` are excluded.
:attr:`CalculationRevisionState.PRESENTADO_SUPERSEDIDO` IS included -- a
superseded filing still occurred.

This is NOT the same as the narrower "currently authoritative" set, which
additionally excludes :attr:`CalculationRevisionState.PRESENTADO_SUPERSEDIDO`."""

FILED_REVISION_STATES: frozenset[CalculationRevisionState] = frozenset(
    {CalculationRevisionState.PRESENTADO, CalculationRevisionState.PRESENTADO_SUPERSEDIDO},
)
"""The lifecycle states of a calculation recorded as filed, superseded filings included."""


CURRENT_SEALED_REVISION_STATES: frozenset[CalculationRevisionState] = frozenset(
    {
        CalculationRevisionState.VERIFICADO_COMPLETO,
        CalculationRevisionState.PRESENTADO,
    },
)
"""A revision an operator-facing action may select as the CURRENT result --
sealed AND not superseded.

This is :data:`SEALED_REVISION_STATES` minus
:attr:`CalculationRevisionState.PRESENTADO_SUPERSEDIDO`. The two must never be
substituted for one another: this narrower set is for surfaces that present a
revision as the current state of a filing,
while the broader :data:`SEALED_REVISION_STATES` remains correct for surfaces
that need every sealed revision including superseded ones.

The operations replay path (``application.modelo.operation_definitions``'s
export operation) deliberately uses the broader :data:`SEALED_REVISION_STATES`
instead of this set, because a journalled export replay must reproduce its
own history even after the revision it names has been superseded. This
narrower set exists for the operator-facing surfaces that must not do that --
the export archive, for one, refuses a superseded revision as stale (see
:mod:`application.modelo.export_archive`)."""


# Built once: a revision is validated field by field and row by row, and building an adapter costs more than using it.
_CONTEXT_ADAPTER: Final = TypeAdapter(Mapping[str, object])
_OBJECT_TUPLE_ADAPTER: Final = TypeAdapter(tuple[object, ...])
_OBJECT_MAPPING_ADAPTER: Final = TypeAdapter(dict[object, object])
_ROW_IDENTITIES_ADAPTER: Final = TypeAdapter(dict[RowBindingKey, RowSourceIdentity])
_BINDING_ROW_ADAPTER: Final = TypeAdapter(tuple[BindingId, int])
_WIRE_ROWS_ADAPTER: Final = TypeAdapter(tuple[dict[str, object], ...])
_ROW_VALUES_ADAPTER: Final = TypeAdapter(dict[RowCasillaKey, Decimal])
_CASILLA_ROW_ADAPTER: Final = TypeAdapter(tuple[CasillaId, int])
_DECIMAL_ADAPTER: Final = TypeAdapter(Decimal)
_ROW_PROVENANCE_ADAPTER: Final = TypeAdapter(dict[RowCasillaKey, DirectRowMaterializationProvenance])
_STRING_MAPPING_ADAPTER: Final = TypeAdapter(dict[str, object])


def _string_keyed_context(context: object) -> Mapping[str, object] | None:
    """Narrow a pydantic ``ValidationInfo``/serializer ``context`` to a string-keyed mapping.

    Every caller here reads the context by a literal string marker key
    (``"secure_calculation_revision"``); a context that is not a mapping at
    all carries none of those markers and is treated the same as absent.
    """
    if not isinstance(context, Mapping):
        return None
    return _CONTEXT_ADAPTER.validate_python(context)


def empty_row_source_identities() -> dict[RowBindingKey, RowSourceIdentity]:
    return {}


def empty_row_casilla_values() -> dict[RowCasillaKey, Decimal]:
    return {}


def empty_row_casilla_provenance() -> dict[RowCasillaKey, DirectRowMaterializationProvenance]:
    return {}


class CalculationRevisionIdentityInputs(TypedDict):
    """The complete, target-id-free input set for a calculation revision hash."""

    work_unit_id: str
    input_values_by_casilla_id: Mapping[CasillaId, str]
    binding_overrides: Mapping[BindingId, str]
    row_binding_values: Mapping[BindingId, Mapping[str, str]] | None
    row_source_identities: Mapping[RowBindingKey, RowSourceIdentity]
    closed_record_row_sets: Sequence[ClosedRecordRowSet]
    row_casilla_values: Mapping[RowCasillaKey, Decimal]
    row_casilla_provenance: Mapping[RowCasillaKey, DirectRowMaterializationProvenance]
    casilla_values: Mapping[CasillaId, Decimal]
    relation_overrides: Mapping[RelationId, str] | None
    source_transaction_ids: Sequence[str]
    m210_official_tipo_renta_code: str | None
    m210_gross_income_source_mode: M210GrossIncomeSourceMode | None
    borrador_snapshot_id: str | None
    bindings_sourced_from_borrador: Sequence[BindingId]
    detail_rows: Sequence[ModeloDetailRow]
    source_issues: Sequence[CalculationSourceIssue]
    source_provenance: Sequence[CalculationSourceRef]
    filing_instance_evidence: FilingInstanceEvidence | None
    m303_regimen_simplificado_annual_summary_handoff: M303RegimenSimplificadoAnnualSummaryHandoff | None
    amendment_identity: CalculationRevisionAmendmentIdentity | None
    cleared_casilla_ids: Sequence[CasillaId]
    operator_layer: CalculationOperatorLayer | None
    rendering_snapshot: CalculationRenderingSnapshot | None
    screen_stamp: CalculationScreenStamp | None


def calculation_revision_identity_inputs(
    *,
    work_unit_id: str,
    input_values_by_casilla_id: Mapping[CasillaId, str],
    binding_overrides: Mapping[BindingId, str],
    row_binding_values: Mapping[BindingId, Mapping[str, str]] | None = None,
    row_source_identities: Mapping[RowBindingKey, RowSourceIdentity] | None = None,
    closed_record_row_sets: Sequence[ClosedRecordRowSet] = (),
    row_casilla_values: Mapping[RowCasillaKey, Decimal] | None = None,
    row_casilla_provenance: Mapping[RowCasillaKey, DirectRowMaterializationProvenance] | None = None,
    casilla_values: Mapping[CasillaId, Decimal],
    relation_overrides: Mapping[RelationId, str] | None = None,
    source_transaction_ids: Sequence[str] = (),
    m210_official_tipo_renta_code: str | None = None,
    m210_gross_income_source_mode: M210GrossIncomeSourceMode | None = None,
    borrador_snapshot_id: str | None = None,
    bindings_sourced_from_borrador: Sequence[BindingId] = (),
    detail_rows: Sequence[ModeloDetailRow] = (),
    source_issues: Sequence[CalculationSourceIssue] = (),
    source_provenance: Sequence[CalculationSourceRef],
    filing_instance_evidence: FilingInstanceEvidence | None,
    m303_regimen_simplificado_annual_summary_handoff: M303RegimenSimplificadoAnnualSummaryHandoff | None = None,
    amendment_identity: CalculationRevisionAmendmentIdentity | None = None,
    cleared_casilla_ids: Sequence[CasillaId] = (),
    operator_layer: CalculationOperatorLayer | None = None,
    rendering_snapshot: CalculationRenderingSnapshot | None = None,
    screen_stamp: CalculationScreenStamp | None = None,
) -> CalculationRevisionIdentityInputs:
    """Build the one complete target-id-free calculation-revision identity input.

    Every revision-id derivation flows through this builder.  The annual-summary
    handoff is deliberately represented here, rather than selectively added by
    its producer or read-side verifier, so a future identity consumer cannot
    silently omit the cross-model calculation input.
    """
    return {
        "work_unit_id": work_unit_id,
        "input_values_by_casilla_id": input_values_by_casilla_id,
        "binding_overrides": binding_overrides,
        "row_binding_values": row_binding_values,
        "row_source_identities": row_source_identities or {},
        "closed_record_row_sets": closed_record_row_sets,
        "row_casilla_values": row_casilla_values or {},
        "row_casilla_provenance": row_casilla_provenance or {},
        "casilla_values": casilla_values,
        "relation_overrides": relation_overrides,
        "source_transaction_ids": source_transaction_ids,
        "m210_official_tipo_renta_code": m210_official_tipo_renta_code,
        "m210_gross_income_source_mode": m210_gross_income_source_mode,
        "borrador_snapshot_id": borrador_snapshot_id,
        "bindings_sourced_from_borrador": bindings_sourced_from_borrador,
        "detail_rows": detail_rows,
        "source_issues": source_issues,
        "source_provenance": source_provenance,
        "filing_instance_evidence": filing_instance_evidence,
        "m303_regimen_simplificado_annual_summary_handoff": (m303_regimen_simplificado_annual_summary_handoff),
        "amendment_identity": amendment_identity,
        "cleared_casilla_ids": cleared_casilla_ids,
        "operator_layer": operator_layer,
        "rendering_snapshot": rendering_snapshot,
        "screen_stamp": screen_stamp,
    }


def derive_calculation_revision_id(
    *,
    work_unit_id: str,
    input_values_by_casilla_id: Mapping[CasillaId, str],
    binding_overrides: Mapping[BindingId, str],
    row_binding_values: Mapping[BindingId, Mapping[str, str]] | None = None,
    row_source_identities: Mapping[RowBindingKey, RowSourceIdentity] | None = None,
    closed_record_row_sets: Sequence[ClosedRecordRowSet] = (),
    row_casilla_values: Mapping[RowCasillaKey, Decimal] | None = None,
    row_casilla_provenance: Mapping[RowCasillaKey, DirectRowMaterializationProvenance] | None = None,
    casilla_values: Mapping[CasillaId, Decimal],
    relation_overrides: Mapping[RelationId, str] | None = None,
    source_transaction_ids: Sequence[str] = (),
    m210_official_tipo_renta_code: str | None = None,
    m210_gross_income_source_mode: M210GrossIncomeSourceMode | None = None,
    borrador_snapshot_id: str | None = None,
    bindings_sourced_from_borrador: Sequence[BindingId] = (),
    detail_rows: Sequence[ModeloDetailRow] = (),
    source_issues: Sequence[CalculationSourceIssue] = (),
    source_provenance: Sequence[CalculationSourceRef],
    filing_instance_evidence: FilingInstanceEvidence | None,
    m303_regimen_simplificado_annual_summary_handoff: M303RegimenSimplificadoAnnualSummaryHandoff | None = None,
    amendment_identity: CalculationRevisionAmendmentIdentity | None = None,
    cleared_casilla_ids: Sequence[CasillaId] = (),
    operator_layer: CalculationOperatorLayer | None = None,
    rendering_snapshot: CalculationRenderingSnapshot | None = None,
    screen_stamp: CalculationScreenStamp | None = None,
) -> str:
    """Return the deterministic SHA-256 id for a calculation attempt."""
    return derive_calculation_revision_id_from_identity_inputs(
        calculation_revision_identity_inputs(
            work_unit_id=work_unit_id,
            input_values_by_casilla_id=input_values_by_casilla_id,
            binding_overrides=binding_overrides,
            row_binding_values=row_binding_values,
            row_source_identities=row_source_identities,
            closed_record_row_sets=closed_record_row_sets,
            row_casilla_values=row_casilla_values,
            row_casilla_provenance=row_casilla_provenance,
            casilla_values=casilla_values,
            relation_overrides=relation_overrides,
            source_transaction_ids=source_transaction_ids,
            m210_official_tipo_renta_code=m210_official_tipo_renta_code,
            m210_gross_income_source_mode=m210_gross_income_source_mode,
            borrador_snapshot_id=borrador_snapshot_id,
            bindings_sourced_from_borrador=bindings_sourced_from_borrador,
            detail_rows=detail_rows,
            source_issues=source_issues,
            source_provenance=source_provenance,
            filing_instance_evidence=filing_instance_evidence,
            m303_regimen_simplificado_annual_summary_handoff=(m303_regimen_simplificado_annual_summary_handoff),
            amendment_identity=amendment_identity,
            cleared_casilla_ids=cleared_casilla_ids,
            operator_layer=operator_layer,
            rendering_snapshot=rendering_snapshot,
            screen_stamp=screen_stamp,
        ),
    )


def _require_revision_fields(
    revision: CalculationRevision,
    names: tuple[str, ...],
    *,
    present: bool,
) -> None:
    for name in names:
        value_is_present = getattr(revision, name) is not None
        if value_is_present is present:
            continue
        requirement = "carry" if present else "not carry"
        raise ModeloValidationError(
            f"calculation revision in state {revision.state.value!r} must {requirement} {name!r}",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        )


def _validate_state_metadata(revision: CalculationRevision) -> None:
    if revision.state is CalculationRevisionState.BORRADOR:
        _require_revision_fields(
            revision,
            (
                "verified_at",
                "verified_by",
                "filed_at",
                "filed_by",
                "superseded_at",
                "discarded_at",
                "discarded_by",
                "discard_reason",
            ),
            present=False,
        )
    elif revision.state is CalculationRevisionState.VERIFICADO_COMPLETO:
        _require_revision_fields(revision, ("verified_at", "verified_by"), present=True)
        _require_revision_fields(
            revision,
            (
                "filed_at",
                "filed_by",
                "superseded_at",
                "discarded_at",
                "discarded_by",
                "discard_reason",
            ),
            present=False,
        )
    elif revision.state is CalculationRevisionState.PRESENTADO:
        _require_revision_fields(revision, ("verified_at", "verified_by", "filed_at", "filed_by"), present=True)
        _require_revision_fields(
            revision,
            ("superseded_at", "discarded_at", "discarded_by", "discard_reason"),
            present=False,
        )
    elif revision.state is CalculationRevisionState.PRESENTADO_SUPERSEDIDO:
        _require_revision_fields(
            revision,
            ("verified_at", "verified_by", "filed_at", "filed_by", "superseded_at"),
            present=True,
        )
        _require_revision_fields(
            revision,
            ("discarded_at", "discarded_by", "discard_reason"),
            present=False,
        )
    else:
        _require_revision_fields(revision, ("discarded_at", "discarded_by"), present=True)
        _require_revision_fields(
            revision,
            ("verified_at", "verified_by", "filed_at", "filed_by", "superseded_at"),
            present=False,
        )


class CalculationRevision(BaseModel):
    """One calculation attempt attached to a work unit.

    Attributes:
        calculation_revision_id: Lowercase 64-char SHA-256 derived
            from the parent work_unit_id plus the inputs, overrides,
            and casilla outputs. Content-addressed: structurally
            identical re-runs produce the same id.
        work_unit_id: Parent work unit id (also content-addressed).
        registry_snapshot_ref: Complete registry coordinate selected for the
            parent work unit and used to materialize this revision.
        state: Lifecycle state from
            :class:`CalculationRevisionState`.
        input_values_by_casilla_id: Mapping of canonical input casilla values
            captured at calculation time. The string values are
            decimal strings or short literals from the registry
            input contract.
        binding_overrides: Mapping of operator-supplied binding
            overrides applied during this calculation. Empty when
            no binding overrides were used.
        row_binding_values: Mapping of row-indexed binding values produced by
            source meshes for repeating export records. Kept separate from
            ``binding_overrides`` so the row coordinate remains structured.
        row_source_identities: Opaque source identities and content fingerprints
            keyed by the exact binding and row coordinate. Registry row-set
            identities additionally retain their exact selector grouping.
        relation_overrides: Mapping of relation values applied during
            this calculation. Kept separate from ``binding_overrides`` so
            BindingId-keyed snapshots never carry RelationId keys.
        source_transaction_ids: Stable ledger transaction ids that
            contributed to this revision through bucket-local
            aggregation. Empty for calculations that did not consume
            ledger transactions.
        m210_official_tipo_renta_code: The raw, official two-digit M210
            tipo-de-renta code selected for this revision's ledger projection.
            It remains distinct from the conceptual ``tipo_renta`` token used
            by the formula rate path, so an audit can distinguish official
            codes that share one rate concept.
        cleared_casilla_ids: Casillas the caller explicitly withdrew a
            previously declared MANUAL value from. Structurally distinct
            from a casilla that was simply never supplied, even though
            both are absent from ``input_values_by_casilla_id``.
        casilla_values: Mapping of computed casilla values (decimal
            output). The values that would be exported to AEAT if
            this revision were filed.
        created_at: UTC timestamp of revision creation.
        updated_at: UTC timestamp of the most recent state transition.
            Equals ``created_at`` on a fresh draft.
        verified_at: UTC timestamp at which the revision transitioned
            to ``VERIFICADO_COMPLETO``. ``None`` for non-verified
            revisions.
        verified_by: Actor label captured at verification time.
            ``None`` for non-verified revisions.
        filed_at: UTC timestamp at which the revision was filed.
            ``None`` for non-filed revisions.
        filed_by: Actor label captured at filing time. ``None``
            for non-filed revisions.
        superseded_at: UTC timestamp at which a later filed revision
            superseded this one. ``None`` unless ``state is
            PRESENTADO_SUPERSEDIDO``.
        discarded_at: UTC timestamp captured when the revision is moved
            to ``DESCARTADO``. ``None`` otherwise.
        discarded_by: Actor label captured when the revision is moved to
            ``DESCARTADO``. ``None`` otherwise.
        discard_reason: Audit reason captured when the revision is moved
            to ``DESCARTADO``. ``None`` otherwise.
    """

    model_config = STRICT_FROZEN_CONFIG

    calculation_revision_id: CalculationRevisionId
    work_unit_id: WorkUnitId
    registry_snapshot_ref: RegistrySnapshotRef
    state: CalculationRevisionState
    rendering_snapshot: StoredCalculationRendering | None = None
    input_values_by_casilla_id: Mapping[CasillaId, str] = Field(default_factory=dict)
    binding_overrides: Mapping[BindingId, str] = Field(default_factory=dict)
    row_binding_values: Mapping[BindingId, Mapping[str, str]] = Field(default_factory=dict)
    row_source_identities: Mapping[RowBindingKey, RowSourceIdentity] = Field(
        default_factory=empty_row_source_identities,
        repr=False,
    )
    row_casilla_values: Mapping[RowCasillaKey, Decimal] = Field(default_factory=empty_row_casilla_values, repr=False)
    closed_record_row_sets: tuple[ClosedRecordRowSet, ...] = Field(default=(), repr=False)
    row_casilla_provenance: Mapping[RowCasillaKey, DirectRowMaterializationProvenance] = Field(
        default_factory=empty_row_casilla_provenance,
        repr=False,
    )
    relation_overrides: Mapping[RelationId, str] = Field(default_factory=dict)
    source_transaction_ids: tuple[CalculationRevisionId, ...] = Field(default_factory=tuple)
    m210_official_tipo_renta_code: str | None = Field(default=None, min_length=1, max_length=16)
    m210_gross_income_source_mode: M210GrossIncomeSourceMode | None = None
    borrador_snapshot_id: SnapshotId | None = None
    bindings_sourced_from_borrador: tuple[BindingId, ...] = Field(default_factory=tuple)
    # Casillas the caller explicitly withdrew a previously declared MANUAL value
    # from. Kept as its own identity axis, separate from
    # ``input_values_by_casilla_id``, so an explicit clear is structurally
    # distinguishable from a casilla that was simply never supplied: both are
    # absent from ``input_values_by_casilla_id``, but only the cleared one
    # appears here.
    cleared_casilla_ids: tuple[CasillaId, ...] = Field(default_factory=tuple)
    # The caller tier this revision was calculated from, apart from every
    # source tier merged into ``input_values_by_casilla_id`` and
    # ``binding_overrides``. ``None`` means UNKNOWN -- every revision stored
    # before the layer existed -- never "the operator authored nothing"; a
    # calculation that knew its caller tier records an empty layer instead. It
    # joins the content address only when present, so stored ids are unchanged.
    operator_layer: CalculationOperatorLayer | None = Field(default=None, repr=False)
    # The screen declarations of the pinned registry revision this calculation
    # was screened against. ``None`` means UNKNOWN -- every revision stored
    # before stamps existed -- and a check, export or filing refuses it until a
    # recalculation stamps it. It joins the content address only when present.
    screen_stamp: CalculationScreenStamp | None = Field(default=None, repr=False)
    casilla_values: Mapping[CasillaId, Decimal] = Field(default_factory=dict)
    # Typed envelope carrying formula provenance for every computed
    # casilla. Revisions with output values must populate this from the
    # engine's typed entries so operand_refs, operand_values, legal_refs,
    # and source_refs survive the domain boundary.
    observations: tuple[CasillaObservation, ...] = Field(default_factory=tuple)
    # Typed unresolved-outcome envelope carrying the casillas the engine could
    # NOT resolve to a Decimal value (an unresolvable IRNR rate omits its
    # casilla rather than emitting an in-band sentinel magnitude). Populated
    # from the engine result's ``unresolved_outcomes`` so the verification layer
    # can convert each into a BLOCKING finding post-persistence. Rides beside
    # ``observations`` and, like it, is deliberately NOT threaded into
    # ``derive_calculation_revision_id`` (it is derived from the same inputs, not
    # an independent identity axis).
    unresolved_outcomes: tuple[RegistryCalculationUnresolvedOutcome, ...] = Field(default_factory=tuple)
    # Immutable content-addressed snapshot of the ledger state this revision was
    # computed from. Captured at
    # verify/file time over ``source_transaction_ids``; ``None`` for unsnapshotted
    # revisions and for borradores not yet snapshotted. Deliberately NOT threaded
    # into ``derive_calculation_revision_id`` so the content-addressed id is
    # unaffected. A non-ledger modelo carries an empty-but-valid snapshot.
    ledger_filing_snapshot: LedgerFilingSnapshot | None = None
    # Bundled fact basis behind a ledger-derived revision: the typed
    # contributing-row evidence projections plus operator manual
    # fact-basis entries, pegged to the
    # snapshot's ``snapshot_fingerprint``. Where ``ledger_filing_snapshot`` proves
    # *whether* the ledger drifted, this carries *what the ledger said* so the
    # fact basis can be reconstituted and exported as filing evidence. Captured at
    # verify/file time; ``None`` for revisions without ledger evidence. Deliberately
    # NOT threaded into ``derive_calculation_revision_id``.
    ledger_filing_evidence: LedgerFilingEvidence | None = None
    # The invoices this draft's modelo and period read when it was calculated.
    # ``None`` means UNKNOWN: calculated before fingerprints existed, or by a
    # modelo that reads no invoice. Outside the revision id, because it records a
    # read rather than an input, and left out of a dump while absent, so a stored
    # revision serializes exactly as it did before the field existed.
    invoice_fingerprint: InvoiceFingerprintSnapshot | None = Field(default=None, repr=False)
    # The profile facts this draft's calculation read, each with a digest of the
    # value it saw. ``None`` means UNKNOWN: calculated before reads were recorded.
    # Outside the revision id and left out of a dump while absent, for the same
    # reasons as ``invoice_fingerprint``.
    profile_read_fingerprint: ProfileReadFingerprint | None = Field(default=None, repr=False)
    # Complete filing-instance facts are selected before calculation and take
    # part in the content-addressed revision identity. They are never authored
    # or replaced on an existing BORRADOR. Stated explicitly at every
    # construction site, so "no filing facts" is a decision on the record rather
    # than a field nobody supplied.
    filing_instance_evidence: FilingInstanceEvidence | None
    # The one immutable 303 4T -> 390 0A simplified-regime handoff.  It is a
    # calculation input rather than an observation or filing projection, and
    # participates in the revision id through its target-id-free payload.  The
    # persisted carrier is stamped only after that id has been derived.
    m303_regimen_simplificado_annual_summary_handoff: M303RegimenSimplificadoAnnualSummaryHandoff | None = None
    # Resolver-level source-mesh provenance: the typed
    # resolverâ†’source-objectâ†’fingerprint trace projected
    # from the mesh resolution's ``CalculationSourceProvenance`` rows at persist
    # time. Where ``observations`` carry the per-casilla legal/source grounding,
    # this carries WHICH resolver mesh and WHICH upstream source objects produced
    # the revision, and their content fingerprints, so an audit can trace source
    # connectivity and detect upstream drift. The complete canonical trace is an
    # immutable identity axis in ``derive_calculation_revision_id`` so rival source
    # facts cannot collide under first-write-wins catalogue persistence.
    source_provenance: tuple[CalculationSourceRef, ...]
    # Durable source-resolution conditions that prevented an observation from
    # reaching any declared binding.  These are distinct from provenance: an
    # unrouted observation did not produce a calculated output and therefore
    # must not be recorded as its source.  Verification consumes the typed
    # issue later, after calculation diagnostics have left the CLI surface.
    # It participates in the content-addressed identity because its presence
    # blocks verification.
    source_issues: tuple[CalculationSourceIssue, ...] = Field(default_factory=tuple)
    # Operator-supplied detail rows for informational modelos whose
    # content is a list of repeating records rather than scalar casilla
    # values (M184 atribuciÃ³n members, M232 operaciones vinculadas,
    # M349 operadores intracomunitarios, M347 contrapartes).
    # Defaults to () so existing persisted revisions load without schema
    # migration. Included in the content-addressed revision id so
    # structurally identical re-runs with the same rows are idempotent.
    detail_rows: tuple[ModeloDetailRow, ...] = Field(default_factory=tuple)
    created_at: datetime
    updated_at: datetime
    verified_at: datetime | None = None
    verified_by: ModeloActorLabel | None = None
    filed_at: datetime | None = None
    filed_by: ModeloActorLabel | None = None
    superseded_at: datetime | None = None
    discarded_at: datetime | None = None
    discarded_by: ModeloActorLabel | None = None
    discard_reason: OperatorReason | None = None
    amendment_identity: CalculationRevisionAmendmentIdentity | None = None
    amendment_reason: OperatorReason | None = None

    @field_validator(
        "created_at",
        "updated_at",
        "verified_at",
        "filed_at",
        "superseded_at",
        "discarded_at",
    )
    @classmethod
    @pydantic_validation_boundary
    def _lifecycle_instants_are_utc(cls, value: datetime | None) -> datetime | None:
        """Reject naive and non-UTC lifecycle instants before persistence or ordering."""
        if value is None:
            return None
        return validate_utc_aware(value)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _enforce_invariants(self, info: ValidationInfo) -> CalculationRevision:
        validation_context = _string_keyed_context(info.context)
        validate_secure_revision_context(self, validation_context)
        if self.rendering_snapshot is not None and (
            self.rendering_snapshot.registry_snapshot.snapshot_ref != self.registry_snapshot_ref
        ):
            raise ModeloValidationError(
                "saved rendering snapshot belongs to another calculation coordinate",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        validate_revision_source_provenance(self.source_provenance)
        derived = derive_calculation_revision_id_from_revision(self)
        validate_revision_identity(self, derived)
        validate_annual_summary_handoff_target(self)
        validate_replay_channels(self)
        validate_operator_layer(self)
        validate_row_materialization(self)
        validate_observation_projection(self)
        validate_lifecycle_order(self)
        _validate_state_metadata(self)
        validate_amendment_metadata(self)
        validate_rectificativa_aggregate_context(self, validation_context)
        return self

    @property
    def activity_asset_consumption(self) -> ActivityAssetConsumption:
        """The effective claims and schedule fingerprints this calculation consumed.

        Read from the recorded source provenance, which joins the revision identity,
        so the record cannot differ from what the figures rested on.
        """
        return ActivityAssetConsumption.from_source_refs(row.source_ref for row in self.source_provenance)

    @field_validator("source_transaction_ids", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_source_transaction_ids(cls, value: object) -> tuple[str, ...]:
        if not isinstance(value, Sequence) or isinstance(value, str | bytes):
            raise ModeloValidationError(
                "source_transaction_ids must be a sequence",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        normalized: list[str] = []
        for item in _OBJECT_TUPLE_ADAPTER.validate_python(value):
            if not isinstance(item, str):
                raise ModeloValidationError(
                    "source_transaction_ids must contain strings",
                    no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                    record=ModeloValidatedRecord.CALCULATION_REVISION,
                )
            normalized.append(item)
        return tuple(normalized)

    @field_validator("source_transaction_ids")
    @classmethod
    @pydantic_validation_boundary
    def _normalise_source_transaction_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(sorted(item.strip().lower() for item in value))
        if len(set(normalized)) != len(normalized):
            raise ModeloValidationError(
                "source_transaction_ids must not contain duplicates",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        return normalized

    @field_validator("m210_official_tipo_renta_code")
    @classmethod
    @pydantic_validation_boundary
    def _normalize_m210_official_tipo_renta_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        code = value.strip()
        if not code:
            raise ModeloValidationError(
                "m210_official_tipo_renta_code must not be blank",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        return code

    @field_validator("row_binding_values", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _normalise_row_binding_values(cls, value: object) -> Mapping[BindingId, Mapping[str, str]]:
        if value is None:
            empty: dict[BindingId, Mapping[str, str]] = {}
            return empty
        if not isinstance(value, Mapping):
            raise ModeloValidationError(
                "row_binding_values must be a binding -> row-index mapping",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        raw_mapping = _OBJECT_MAPPING_ADAPTER.validate_python(value)
        return canonical_row_binding_values(
            raw_mapping,
            surface="row_binding_values",
        )

    @field_validator("row_source_identities", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _normalise_row_source_identities(
        cls, value: object, info: ValidationInfo
    ) -> Mapping[RowBindingKey, RowSourceIdentity]:
        # Secure persistence has one canonical, duplicate-detectable list form.
        # Ordinary in-process construction retains the ergonomic mapping form.
        validation_context = _string_keyed_context(info.context)
        if (
            validation_context is not None
            and validation_context.get("secure_calculation_revision") is True
            and not isinstance(value, list)
        ):
            raise ModeloValidationError(
                "secure row source identities must use list wire form",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        typed: dict[RowBindingKey, RowSourceIdentity]
        if isinstance(value, Mapping):
            typed = _ROW_IDENTITIES_ADAPTER.validate_python(value)
        elif isinstance(value, (list, tuple)):
            typed = index_unique_row_coordinates(
                (
                    (
                        _BINDING_ROW_ADAPTER.validate_python((raw.get("binding_id"), raw.get("row_index"))),
                        RowSourceIdentity.model_validate(
                            {
                                "source_kind": raw.get("source_kind"),
                                "source_row_identity": raw.get("source_row_identity"),
                                "fingerprint": raw.get("fingerprint"),
                                "row_set_grouping": raw.get("row_set_grouping"),
                            },
                        ),
                    )
                    for raw in _WIRE_ROWS_ADAPTER.validate_python(value)
                ),
                duplicate=lambda _coordinate: ModeloValidationError(
                    "row source identities contain a duplicate coordinate",
                    no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                    record=ModeloValidatedRecord.CALCULATION_REVISION,
                ),
            )
        else:
            raise ModeloValidationError(
                "row source identities must be a coordinate mapping",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        if any(row_index < 1 for _binding_id, row_index in typed):
            raise ModeloValidationError(
                "row source identity contains a non-positive row index",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        return dict(sorted(typed.items()))

    @field_validator("row_casilla_values", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _normalise_row_casilla_values(cls, value: object, info: ValidationInfo) -> Mapping[RowCasillaKey, Decimal]:
        validation_context = _string_keyed_context(info.context)
        if (
            validation_context is not None
            and validation_context.get("secure_calculation_revision") is True
            and not isinstance(value, list)
        ):
            raise ModeloValidationError(
                "secure row casilla values must use list wire form",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        typed: dict[RowCasillaKey, Decimal]
        if isinstance(value, Mapping):
            typed = _ROW_VALUES_ADAPTER.validate_python(value)
        elif isinstance(value, list):
            typed = index_unique_row_coordinates(
                (
                    (
                        _CASILLA_ROW_ADAPTER.validate_python((raw.get("casilla_id"), raw.get("row_index"))),
                        _DECIMAL_ADAPTER.validate_python(raw.get("value")),
                    )
                    for raw in _WIRE_ROWS_ADAPTER.validate_python(value)
                ),
                duplicate=lambda _coordinate: ModeloValidationError(
                    "row casilla values contain a duplicate coordinate",
                    no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                    record=ModeloValidatedRecord.CALCULATION_REVISION,
                ),
            )
        else:
            raise ModeloValidationError(
                "row casilla values must be a coordinate mapping",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        if any(row_index < 1 for _casilla_id, row_index in typed):
            raise ModeloValidationError(
                "row casilla value contains a non-positive row index",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        return dict(sorted(typed.items()))

    @field_validator("row_casilla_provenance", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _normalise_row_casilla_provenance(
        cls, value: object, info: ValidationInfo
    ) -> Mapping[RowCasillaKey, DirectRowMaterializationProvenance]:
        validation_context = _string_keyed_context(info.context)
        if (
            validation_context is not None
            and validation_context.get("secure_calculation_revision") is True
            and not isinstance(value, list)
        ):
            raise ModeloValidationError(
                "secure row casilla provenance must use list wire form",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        typed: dict[RowCasillaKey, DirectRowMaterializationProvenance]
        if isinstance(value, Mapping):
            typed = _ROW_PROVENANCE_ADAPTER.validate_python(value)
        elif isinstance(value, list):
            typed = index_unique_row_coordinates(
                (
                    (
                        _CASILLA_ROW_ADAPTER.validate_python((raw.get("casilla_id"), raw.get("row_index"))),
                        DirectRowMaterializationProvenance.model_validate(
                            {
                                "source_binding_id": raw.get("source_binding_id"),
                                "source_row_index": raw.get("source_row_index"),
                                "source_identity": raw.get("source_identity"),
                                "materialization_rule_id": raw.get("materialization_rule_id"),
                                "materialization_rule_version": raw.get("materialization_rule_version"),
                            }
                        ),
                    )
                    for raw in _WIRE_ROWS_ADAPTER.validate_python(value)
                ),
                duplicate=lambda _coordinate: ModeloValidationError(
                    "row casilla provenance contains a duplicate coordinate",
                    no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                    record=ModeloValidatedRecord.CALCULATION_REVISION,
                ),
            )
        else:
            raise ModeloValidationError(
                "row casilla provenance must be a coordinate mapping",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        if any(row_index < 1 for _casilla_id, row_index in typed):
            raise ModeloValidationError(
                "row casilla provenance contains a non-positive row index",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        return dict(sorted(typed.items()))

    @field_validator("closed_record_row_sets")
    @classmethod
    @pydantic_validation_boundary
    def _canonical_closed_record_rows(cls, value: tuple[ClosedRecordRowSet, ...]) -> tuple[ClosedRecordRowSet, ...]:
        return tuple(sorted(value, key=lambda row_set: row_set.record_id))

    @model_serializer(mode="wrap")
    def _redact_or_persist_row_materialization(
        self,
        handler: SerializerFunctionWrapHandler,
        info: SerializationInfo,
    ) -> object:
        handled = handler(self)
        if not isinstance(handled, dict):
            return handled
        payload = _STRING_MAPPING_ADAPTER.validate_python(handled)
        if self.rendering_snapshot is None:
            payload.pop("rendering_snapshot", None)
        if self.invoice_fingerprint is None:
            # Left out while absent so a stored revision dumps, and digests, as before.
            payload.pop("invoice_fingerprint", None)
        if self.profile_read_fingerprint is None:
            payload.pop("profile_read_fingerprint", None)
        context = _string_keyed_context(getattr(info, "context", None))
        if context is None or context.get("secure_calculation_revision") is not True:
            payload.pop("closed_record_row_sets", None)
            payload.pop("row_source_identities", None)
            payload.pop("row_casilla_values", None)
            payload.pop("row_casilla_provenance", None)
            return payload
        payload["row_source_identities"] = canonical_row_source_identities(self.row_source_identities)
        payload["row_casilla_values"] = canonical_row_casilla_values(self.row_casilla_values)
        payload["row_casilla_provenance"] = canonical_row_casilla_provenance(self.row_casilla_provenance)
        return payload

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate governed Modelo 210 codes and nested evidence/detail rows against ``authority``."""
        selected = require_explicit_authority(authority, subject="CalculationRevision.validate_governed_facts")
        if self.m210_official_tipo_renta_code is not None:
            require_form_width_for(self.m210_official_tipo_renta_code, "m210.tipo_renta_digits", authority=selected)
            if self.m210_official_tipo_renta_code not in m210_tipo_renta_code_projection(authority=selected):
                raise ModeloValidationError(
                    "m210_official_tipo_renta_code must be a registry-projected Modelo 210 code, "
                    f"got {self.m210_official_tipo_renta_code!r}",
                    no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                    record=ModeloValidatedRecord.CALCULATION_REVISION,
                )
        if self.filing_instance_evidence is not None:
            self.filing_instance_evidence.validate_governed_facts(selected)
        if self.ledger_filing_evidence is not None:
            self.ledger_filing_evidence.validate_governed_facts(selected)
        if self.rendering_snapshot is not None:
            self.rendering_snapshot.validate_governed_facts(selected)
        for row in self.detail_rows:
            validate_governed_model(row, authority=selected)
        return self


def calculation_revision_identity_inputs_from_revision(
    revision: CalculationRevision,
) -> CalculationRevisionIdentityInputs:
    """Project one persisted :class:`~CalculationRevision` through the sole hash-input builder.

    Read-side integrity checks and the model's own invariant both use this
    function.  It prevents those consumers from independently enumerating the
    identity fields and thereby omitting a newly added calculation input.
    """
    return calculation_revision_identity_inputs(
        work_unit_id=revision.work_unit_id,
        input_values_by_casilla_id=revision.input_values_by_casilla_id,
        binding_overrides=revision.binding_overrides,
        row_binding_values=revision.row_binding_values,
        row_source_identities=revision.row_source_identities,
        closed_record_row_sets=revision.closed_record_row_sets,
        row_casilla_values=revision.row_casilla_values,
        row_casilla_provenance=revision.row_casilla_provenance,
        relation_overrides=revision.relation_overrides,
        casilla_values=revision.casilla_values,
        source_transaction_ids=revision.source_transaction_ids,
        m210_official_tipo_renta_code=revision.m210_official_tipo_renta_code,
        m210_gross_income_source_mode=revision.m210_gross_income_source_mode,
        borrador_snapshot_id=revision.borrador_snapshot_id,
        bindings_sourced_from_borrador=revision.bindings_sourced_from_borrador,
        detail_rows=revision.detail_rows,
        source_issues=revision.source_issues,
        source_provenance=revision.source_provenance,
        filing_instance_evidence=revision.filing_instance_evidence,
        m303_regimen_simplificado_annual_summary_handoff=(revision.m303_regimen_simplificado_annual_summary_handoff),
        amendment_identity=revision.amendment_identity,
        cleared_casilla_ids=revision.cleared_casilla_ids,
        operator_layer=revision.operator_layer,
        rendering_snapshot=revision.rendering_snapshot,
        screen_stamp=revision.screen_stamp,
    )


def derive_calculation_revision_id_from_revision(revision: CalculationRevision) -> str:
    """Derive a :class:`~CalculationRevision` id from its complete canonical input set."""
    return derive_calculation_revision_id_from_identity_inputs(
        calculation_revision_identity_inputs_from_revision(revision),
    )


class RevisionsValidatedOnFirstRead(Mapping[str, CalculationRevision]):
    """A stored catalogue's revisions, each decoded and fully validated the first time it is read.

    Every stored key, and the work unit each stored revision names, is known
    without decoding, so membership, length and one work unit's revisions read
    no other revision. ``decode`` runs every check a whole read of that
    revision runs and raises what that read raises; a revision it returns is
    kept, so each is validated once, and one that it refuses is refused to
    every reader that reaches it while the others still read. A returned
    revision must carry its key as its id and the work unit it was stored
    under, so the work unit known without decoding is the validated one.
    Iterating every value validates every revision, in stored order.

    :meth:`with_revision` gives the revisions with one inserted or replaced,
    and :meth:`without` with one removed, leaving every other still
    undecoded; each mapping so derived keeps the
    :attr:`origin` it descends from, whose stored bytes its undecoded
    revisions are.
    """

    __slots__ = ("_decode", "_lock", "_origin", "_validated", "_work_units")

    def __init__(
        self,
        work_units: Mapping[str, str],
        decode: Callable[[str], CalculationRevision],
        *,
        validated: Mapping[str, CalculationRevision] | None = None,
        origin: RevisionsValidatedOnFirstRead | None = None,
    ) -> None:
        """Know each stored key with its work unit; ``validated`` holds revisions already validated from them."""
        self._work_units = dict(work_units)
        self._decode = decode
        self._lock = RLock()
        self._origin = self if origin is None else origin
        self._validated: dict[str, CalculationRevision] = {}
        for key, revision in (validated or {}).items():
            self._validated[key] = self._belonging(key, revision)

    @property
    def origin(self) -> RevisionsValidatedOnFirstRead:
        """The mapping read from storage that this one descends from, itself when it was read so."""
        return self._origin

    def work_unit_of(self, key: str) -> str:
        """The work unit the revision under ``key`` names, decoding nothing."""
        return self._work_units[key]

    def with_revision(self, revision: CalculationRevision) -> RevisionsValidatedOnFirstRead:
        """These revisions with ``revision`` inserted or replaced under its id, decoding no other."""
        key = revision.calculation_revision_id
        work_units = dict(self._work_units)
        work_units[key] = revision.work_unit_id
        with self._lock:
            validated = dict(self._validated)
        validated[key] = revision
        return RevisionsValidatedOnFirstRead(work_units, self._decode, validated=validated, origin=self._origin)

    def without(self, key: str) -> RevisionsValidatedOnFirstRead:
        """These revisions with the one under ``key`` removed, decoding no other."""
        work_units = {stored: unit for stored, unit in self._work_units.items() if stored != key}
        with self._lock:
            validated = {stored: revision for stored, revision in self._validated.items() if stored != key}
        return RevisionsValidatedOnFirstRead(work_units, self._decode, validated=validated, origin=self._origin)

    def _belonging(self, key: str, revision: CalculationRevision) -> CalculationRevision:
        if key not in self._work_units or revision.calculation_revision_id != key:
            raise ModeloValidationError(
                f"catalogue key {key!r} does not match calculation_revision_id {revision.calculation_revision_id!r}",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        if revision.work_unit_id != self._work_units[key]:
            raise ModeloValidationError(
                f"calculation revision {key!r} names another work unit than it was stored under",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        return revision

    @override
    def __getitem__(self, key: str) -> CalculationRevision:
        """The revision under ``key``, decoded and validated on its first read."""
        if key not in self._work_units:
            raise KeyError(key)
        held = self._validated.get(key)
        if held is not None:
            return held
        # Readers of one revision decode it once; the others wait for it.
        with self._lock:
            held = self._validated.get(key)
            if held is None:
                held = self._validated[key] = self._belonging(key, self._decode(key))
            return held

    @override
    def __iter__(self) -> Iterator[str]:
        """Every stored key in stored order, decoding nothing."""
        return iter(self._work_units)

    @override
    def __len__(self) -> int:
        """How many revisions are stored, decoding nothing."""
        return len(self._work_units)

    @override
    def __contains__(self, key: object) -> bool:
        """Whether a revision is stored under ``key``, decoding nothing."""
        return key in self._work_units

    def already_validated(self, key: str) -> CalculationRevision | None:
        """The revision under ``key`` when it has been validated, decoding nothing."""
        return self._validated.get(key)

    def for_work_unit(self, work_unit_id: str) -> tuple[CalculationRevision, ...]:
        """Every revision stored under ``work_unit_id``, in stored order, validating no other."""
        return tuple(self[key] for key, unit in self._work_units.items() if unit == work_unit_id)


class CalculationRevisionCatalogue(BaseModel):
    """Immutable catalogue of every calculation revision in storage."""

    model_config = STRICT_FROZEN_CONFIG

    revisions: Mapping[str, CalculationRevision] = Field(default_factory=dict)

    @classmethod
    def validated_on_first_read(cls, revisions: RevisionsValidatedOnFirstRead) -> CalculationRevisionCatalogue:
        """A catalogue over stored revisions that are validated as they are read.

        The key invariant is the mapping's own, checked as each revision is
        validated, so nothing is decoded here.
        """
        return cls.model_construct(revisions=revisions)

    @field_serializer("revisions", mode="wrap")
    def _serialize_revisions(
        self, revisions: Mapping[str, CalculationRevision], handler: SerializerFunctionWrapHandler
    ) -> object:
        # The serializer reads a plain dict; revisions validated on first read are all validated here.
        return handler(revisions if isinstance(revisions, dict) else dict(revisions))

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _enforce_keys_match(self) -> CalculationRevisionCatalogue:
        for key, revision in self.revisions.items():
            if key != revision.calculation_revision_id:
                raise ModeloValidationError(
                    f"catalogue key {key!r} does not match "
                    f"calculation_revision_id {revision.calculation_revision_id!r}",
                    no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                    record=ModeloValidatedRecord.CALCULATION_REVISION,
                )
        return self

    def get(self, calculation_revision_id: CalculationRevisionId) -> CalculationRevision | None:
        """Return the revision under this id, or ``None`` when the catalogue holds none.

        Returns:
            The :class:`CalculationRevision` for ``calculation_revision_id``,
            or ``None`` if the catalogue does not carry it.
        """
        return self.revisions.get(calculation_revision_id)

    def values(self):
        """Return a view of every revision in the catalogue.

        Returns:
            A view over the catalogue's :class:`CalculationRevision` records.
        """
        return self.revisions.values()

    def for_work_unit(self, work_unit_id: str) -> tuple[CalculationRevision, ...]:
        """Return every revision attached to one work unit.

        Returns:
            Tuple of :class:`CalculationRevision` records for the given work unit.
        """
        revisions = self.revisions
        if isinstance(revisions, RevisionsValidatedOnFirstRead):
            return revisions.for_work_unit(work_unit_id)
        return tuple(rev for rev in revisions.values() if rev.work_unit_id == work_unit_id)

    def already_validated(self, calculation_revision_id: str) -> CalculationRevision | None:
        """The revision under this id when the catalogue holds it validated, decoding none.

        A catalogue whose revisions are validated on first read answers
        ``None`` for one not read yet; any other holds every revision validated.
        """
        revisions = self.revisions
        if isinstance(revisions, RevisionsValidatedOnFirstRead):
            return revisions.already_validated(calculation_revision_id)
        return revisions.get(calculation_revision_id)

    def __len__(self) -> int:
        """Return how many revisions the catalogue holds."""
        return len(self.revisions)

    def __contains__(self, key: object) -> bool:
        """Report catalogue membership for a revision record or a bare revision id.

        Accepts either a :class:`CalculationRevision` or its id string so a
        caller holding only one of the two need not convert first; any other
        type is simply absent rather than an error.
        """
        revision_id = key.calculation_revision_id if isinstance(key, CalculationRevision) else key
        return isinstance(revision_id, str) and revision_id in self.revisions

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate every revision in the catalogue against ``authority``."""
        selected = require_explicit_authority(
            authority,
            subject="CalculationRevisionCatalogue.validate_governed_facts",
        )
        for revision in self.revisions.values():
            revision.validate_governed_facts(selected)
        return self


def load_calculation_revision(
    data: object,
    *,
    authority: GovernedFactSource,
    context: Mapping[str, object] | None = None,
    strict: bool | None = None,
) -> CalculationRevision:
    """Validate serialized ``data`` into a :class:`CalculationRevision` under ``authority``."""
    selected = require_explicit_authority(authority, subject="load_calculation_revision")
    if context is None:
        return load_governed_model(CalculationRevision, data, authority=selected, strict=strict)
    revision = CalculationRevision.model_validate(
        data,
        strict=strict,
        context=authority_context(selected, extra=context),
    )
    return validate_governed_model(revision, authority=selected)


def load_calculation_revision_catalogue(
    data: object,
    *,
    authority: GovernedFactSource,
    context: Mapping[str, object] | None = None,
    strict: bool | None = None,
) -> CalculationRevisionCatalogue:
    """Validate serialized ``data`` into a :class:`CalculationRevisionCatalogue` under ``authority``."""
    selected = require_explicit_authority(authority, subject="load_calculation_revision_catalogue")
    if context is None:
        return load_governed_model(CalculationRevisionCatalogue, data, authority=selected, strict=strict)
    catalogue = CalculationRevisionCatalogue.model_validate(
        data,
        strict=strict,
        context=authority_context(selected, extra=context),
    )
    return validate_governed_model(catalogue, authority=selected)


def assert_revision_snapshot_evidence_coverage(revision: CalculationRevision) -> None:
    """Cross-check a loaded revision's snapshot and evidence contributor coverage.

    Args:
        revision: The :class:`CalculationRevision` loaded from persistence.

    Post-roundtrip validator (per the modelo-export-evidence-parity discipline):
    when both ``ledger_filing_snapshot`` and ``ledger_filing_evidence`` are
    present, their ``rows`` contributor (transaction_id) sets MUST be equal. A
    revision with neither (a non-ledger or borrador revision) passes trivially.
    Raises :class:`LedgerFilingCoverageError` naming the divergent contributors.
    """
    snapshot = revision.ledger_filing_snapshot
    evidence = revision.ledger_filing_evidence
    if snapshot is None or evidence is None:
        return
    snapshot_ids = {row.transaction_id for row in snapshot.rows}
    evidence_ids = {row.transaction_id for row in evidence.rows}
    if snapshot_ids != evidence_ids:
        missing = sorted(snapshot_ids - evidence_ids)
        extra = sorted(evidence_ids - snapshot_ids)
        raise LedgerFilingCoverageError(
            f"calculation revision {revision.calculation_revision_id!r} ledger evidence does not cover the "
            f"fingerprint snapshot: missing_from_evidence={missing} extra_in_evidence={extra}",
            translated_message="errors.integrity.ledger_filing_evidence_diverges_from_snapshot",
            context={
                "calculation_revision_id": str(revision.calculation_revision_id),
                "missing_count": str(len(missing)),
                "extra_count": str(len(extra)),
            },
        )


__all__ = [
    "CalculationRevision",
    "CalculationRevisionAmendmentIdentity",
    "CalculationRevisionCatalogue",
    "CalculationRevisionState",
    "FilingInstanceEvidence",
    "M303RegimenSimplificadoAnnualSummaryHandoff",
    "RevisionsValidatedOnFirstRead",
    "assert_revision_snapshot_evidence_coverage",
    "calculation_revision_identity_inputs",
    "calculation_revision_identity_inputs_from_revision",
    "derive_calculation_revision_id",
    "derive_calculation_revision_id_from_revision",
    "load_calculation_revision",
    "load_calculation_revision_catalogue",
]
