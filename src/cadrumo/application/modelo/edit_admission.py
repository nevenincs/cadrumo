"""Application-owned admission for the Modelo Edit Contract V1.

This producer reads the selected work unit, its current calculation head, the
authority snapshot pinned to the caller's operation, and the public operation
contract set.  It deliberately accepts no workspace projection and no taxpayer
value: an edit baseline is a fresh compare-and-swap coordinate, never a copy of
what a renderer happened to display.

Core types:
:class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.

See Also:
    :class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision`
        The registry declaration supplying casillas, formulas, bindings and layout metadata.

Core types: :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Final, Literal

from pydantic import Field

from ...core.aggregation import BindingSourceKind
from ...core.authority_grade import RegistryAuthorityGrade
from ...core.casilla_id import CasillaId
from ...core.hashing import content_hash_hex
from ...core.time.clock import now as clock_now
from ...domain.calculations.registry.binding_prior_value_rules import set_aside_declaring_binding_ids
from ...domain.calculations.registry.binding_temporal import binding_applies_to_period
from ...domain.calculations.registry.casilla_membership import row_field_template_records_by_casilla
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.calculations.registry.formula_initial_values import previous_filing_has_no_source_period
from ...domain.calculations.registry.ids import BindingId
from ...domain.calculations.registry.schema import BindingDefinition, ModeloRevision, RegistrySnapshot
from ...domain.calculations.registry.schema_base import CasillaDataType
from ...domain.calculations.registry.schema_form_layouts import FormLayoutDefinition
from ...domain.calculations.registry.schema_input_kind import InputKind
from ...domain.calculations.registry.schema_surfaces import CasillaDefinition
from ...domain.modelos.calculation_revision import CalculationRevision, CalculationRevisionCatalogue
from ...domain.modelos.filing_record import ModeloRecordCatalogue
from ...domain.modelos.work_unit import WorkUnit, WorkUnitCatalogue, WorkUnitState
from ..calculations.cross_period_clean_state import attestable_carry_binding_ids
from ..calculations.observations_repository import CalculationObservationRepositoryProtocol
from ..operations.registry import OperationPublicContractSetV1
from .calculation_source_policy import BUCKET_AGGREGATION_LOCK_SOURCES, CALLER_OVERRIDABLE_CARRY_SOURCES
from .edit_contract import EditModel, ModeloEditCompatibilityTupleV1, ModeloEditMutationFamily
from .edit_models import (
    MAX_MODELO_EDIT_SURFACE_ENTRIES,
    ModeloEditAdmissionResultV1,
    ModeloEditAdmittedV1,
    ModeloEditBaselineV1,
    ModeloEditBindingIntentKind,
    ModeloEditCompatibilityRefusalV1,
    ModeloEditDomainRefusalV1,
    ModeloEditNonWritableBindingOverrideSurfaceEntryV1,
    ModeloEditNonWritableReason,
    ModeloEditNonWritableScalarSurfaceEntryV1,
    ModeloEditPermittedSurfaceEntryV1,
    ModeloEditRefusalCode,
    ModeloEditRefusedV1,
    ModeloEditScalarIntentKind,
    ModeloEditSchemaIdentityV1,
    ModeloEditStaleBaselineRefusalV1,
    ModeloEditWritableBindingOverrideSurfaceEntryV1,
    ModeloEditWritableScalarSurfaceEntryV1,
)
from .edit_services import calculation_head_digest, work_unit_record_digest
from .edit_value_grammar import (
    ConsumedBindingChannels,
    ModeloEditValueGrammarV1,
    binding_value_grammar,
    casilla_value_grammar,
)
from .records_none_contradiction import contradicting_records, records_none_binding_sources
from .row_filled_bindings import row_filled_binding_ids

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation


RESPONSIBLE_OWNER = "modelo.edit"
"""Owner recorded on every admission refusal this producer returns."""

MODELO_EDIT_APPLY_DEFINITION_ID = "modelo.edit.apply"
_BASELINE_LIFETIME = timedelta(minutes=5)


def _refused(code: ModeloEditRefusalCode, condition: str, *facts: str) -> ModeloEditRefusedV1:
    return ModeloEditRefusedV1(
        refusal=ModeloEditDomainRefusalV1(
            code=code,
            facts=facts,
            responsible_owner=RESPONSIBLE_OWNER,
            reconsideration_condition=condition,
        )
    )


def _compatibility_refusal(axis: str, condition: str) -> ModeloEditRefusedV1:
    return ModeloEditRefusedV1(
        refusal=ModeloEditCompatibilityRefusalV1(
            requested_axis=axis,
            responsible_owner=RESPONSIBLE_OWNER,
            reconsideration_condition=condition,
        )
    )


def _operation_compatibility(
    contracts: OperationPublicContractSetV1,
) -> ModeloEditCompatibilityTupleV1 | ModeloEditRefusedV1:
    """Resolve every public operation axis the edit baseline must pin exactly."""
    contract = next(
        (item for item in contracts.definitions if item.definition_id == MODELO_EDIT_APPLY_DEFINITION_ID), None
    )
    if contract is None:
        return _compatibility_refusal(
            "operation_definition_id", "compose the modelo.edit.apply public operation contract before admission"
        )
    if contract.result_schema is None:
        return _compatibility_refusal("result_schema", "compose the edit operation result schema before admission")
    if contract.workspace_refresh_target_schema is None:
        return _compatibility_refusal(
            "workspace_refresh_target_schema", "compose the edit operation refresh-target schema before admission"
        )
    if contract.transient_financial_operand is None:
        return _compatibility_refusal("financial_operand_schema", "compose the typed edit operand before admission")
    financial_operand_schema = contract.transient_financial_operand.operand_schema
    return ModeloEditCompatibilityTupleV1(
        contract_set_digest=contracts.contract_set_digest,
        operation_definition_id=contract.definition_id,
        definition_contract_digest=contract.definition_contract_digest,
        request_schema=contract.request_schema,
        result_schema=contract.result_schema,
        review_projection_contract_version=(1 if contract.review_projection_schema is not None else None),
        review_schema=contract.review_projection_schema,
        workspace_refresh_target_schema=contract.workspace_refresh_target_schema,
        financial_operand_schema=financial_operand_schema,
    )


def _schema_identity(snapshot: RegistrySnapshot) -> ModeloEditSchemaIdentityV1:
    revision = snapshot.revision
    return ModeloEditSchemaIdentityV1(
        schema_id=f"modelo-{snapshot.modelo.id}-{revision.id}".lower(),
        schema_fingerprint=content_hash_hex(
            {
                "casilla_ids": sorted(casilla.id for casilla in revision.casillas),
                "binding_ids": sorted(binding.id for binding in revision.bindings),
            }
        ),
        completeness_manifest_digest=content_hash_hex(
            {"completeness_manifest": None}
            if revision.completeness_manifest is None
            else revision.completeness_manifest.model_dump(mode="json")
        ),
    )


def _scalar_entry(
    casilla: CasillaDefinition,
    *,
    row_field_casilla_ids: frozenset[CasillaId],
) -> ModeloEditPermittedSurfaceEntryV1:
    """Classify one casilla: writable only when an operator value can reach the engine as a scalar."""
    if casilla.input_kind is not InputKind.MANUAL:
        return ModeloEditNonWritableScalarSurfaceEntryV1(
            casilla_id=casilla.id,
            reason=(
                ModeloEditNonWritableReason.COMPUTED_BY_FORMULA
                if casilla.input_kind is InputKind.COMPUTED
                else ModeloEditNonWritableReason.SCHEMA_DECLARED_READ_ONLY
            ),
        )
    if casilla.id in row_field_casilla_ids:
        # A row-field template stands for one field of every repeated row; the
        # calculation refuses a scalar value for it.
        return ModeloEditNonWritableScalarSurfaceEntryV1(
            casilla_id=casilla.id, reason=ModeloEditNonWritableReason.ROW_FIELD_TEMPLATE
        )
    grammar = casilla_value_grammar(casilla)
    if not grammar.writable:
        return ModeloEditNonWritableScalarSurfaceEntryV1(
            casilla_id=casilla.id, reason=ModeloEditNonWritableReason.VALUE_CHANNEL_UNAVAILABLE
        )
    return ModeloEditWritableScalarSurfaceEntryV1(
        casilla_id=casilla.id,
        data_type=CasillaDataType(casilla.data_type),
        allowed_intents=(
            ModeloEditScalarIntentKind.SET_TYPED_VALUE,
            ModeloEditScalarIntentKind.CLEAR_DECLARED_VALUE,
            ModeloEditScalarIntentKind.RESTORE_SOURCE_VALUE,
        ),
        grammar=grammar,
    )


def _source_refusal(binding: BindingDefinition) -> ModeloEditNonWritableReason | None:
    """Return why the binding's family or source takes no operator override, or ``None`` when the source admits one."""
    family = binding.absence_attestation
    if family is not None and family.row_grain:
        return ModeloEditNonWritableReason.ROW_FIELD_TEMPLATE
    if binding.source in BUCKET_AGGREGATION_LOCK_SOURCES:
        return ModeloEditNonWritableReason.SOURCE_LOCKED
    if binding.source is not BindingSourceKind.MANUAL_INPUT and binding.source not in CALLER_OVERRIDABLE_CARRY_SOURCES:
        return ModeloEditNonWritableReason.OVERRIDE_POLICY_UNDECIDED
    return None


def _placement_refusal(
    binding: BindingDefinition, *, grammar: ModeloEditValueGrammarV1, period: str, row_filled: frozenset[str]
) -> ModeloEditNonWritableReason | None:
    """Return why an override the source admits still cannot be shown or read, or ``None`` when it can."""
    if not grammar.writable:
        return ModeloEditNonWritableReason.VALUE_CHANNEL_UNAVAILABLE
    if binding.id in row_filled:
        return ModeloEditNonWritableReason.ROW_FIELD_TEMPLATE
    if not binding_applies_to_period(binding.applicability, period):
        return ModeloEditNonWritableReason.NOT_READ_BY_CALCULATION
    # A carry with no earlier period to read for this one (the first quarter's
    # earlier-quarter carries) is a proven zero the calculation supplies itself;
    # no figure the filer could state would come from a declaration that exists.
    if previous_filing_has_no_source_period(binding, target_period=period):
        return ModeloEditNonWritableReason.NOT_READ_BY_CALCULATION
    return None


def permitted_binding_entry(
    binding: BindingDefinition,
    *,
    revision: ModeloRevision,
    period: str,
    row_filled: frozenset[str],
    attestable_binding_ids: frozenset[str] = frozenset(),
    channels: ConsumedBindingChannels | None = None,
    contradicted_binding_ids: frozenset[str] = frozenset(),
) -> ModeloEditPermittedSurfaceEntryV1:
    """Classify one binding's override by its source's grounded override policy.

    A manual-input binding and a carry source of the caller-override
    precedence ladder take an operator override; a deterministic source the
    ladder locks does not, because the declaration would stop reflecting the
    records it adds up. Every other source kind has no grounded override
    policy yet and stays read-only as undecided rather than guessed.

    The form serves a field or an answer for exactly the overrides this
    accepts, so an override the form could not show is refused here as well:
    a binding a repeating group fills line by line (``row_filled``, from
    :func:`~.row_filled_bindings.row_filled_binding_ids`) stands for a column
    of lines, and one the calculation does not read for ``period`` changes
    nothing the declaration shows.

    ``attestable_binding_ids`` names the scalar previous-filing and
    relation-prefill bindings the application holds no source for
    (:func:`~cadrumo.application.calculations.cross_period_clean_state.attestable_carry_binding_ids`).
    Only a carry override among them takes a stated figure
    (``ATTEST_PRIOR_VALUE``); where a source exists the dependency follows it,
    so a figure stated over it is refused here and never reads as proof.

    A column whose registry family the filer states row by row is a column of
    lines as well, so it takes no override here; its statements, each naming
    its row, are admitted by :func:`row_statement_entry`.

    ``contradicted_binding_ids`` names the figures the records add up whose statement that the records hold
    nothing the period's own records contradict (:func:`_contradicted_records_none_binding_ids`); they take no
    such statement, only the withdrawal of one already made.

    ``revision`` is the :class:`ModeloRevision`, the registry revision a modelo is calculated against.
    """
    source = binding.source
    records_statement = _records_none_statement_entry(
        binding,
        revision=revision,
        period=period,
        channels=channels,
        contradicted=binding.id in contradicted_binding_ids,
    )
    if records_statement is not None:
        return records_statement
    source_refusal = _source_refusal(binding)
    if source_refusal is not None:
        return ModeloEditNonWritableBindingOverrideSurfaceEntryV1(binding_id=binding.id, reason=source_refusal)
    grammar = binding_value_grammar(binding, revision=revision, channels=channels)
    placement_refusal = _placement_refusal(binding, grammar=grammar, period=period, row_filled=row_filled)
    if placement_refusal is not None:
        return ModeloEditNonWritableBindingOverrideSurfaceEntryV1(binding_id=binding.id, reason=placement_refusal)
    # Only a carry the registry declares a statement of absence for can be
    # stated to hold nothing; on any other binding the statement would assert a figure.
    attestable = binding.absence_attestation is not None
    value_attestable = source in CALLER_OVERRIDABLE_CARRY_SOURCES and binding.id in attestable_binding_ids
    return ModeloEditWritableBindingOverrideSurfaceEntryV1(
        binding_id=binding.id,
        allowed_intents=(
            ModeloEditBindingIntentKind.SET_OVERRIDE_VALUE,
            ModeloEditBindingIntentKind.REMOVE_OVERRIDE,
            *((ModeloEditBindingIntentKind.ATTEST_NO_AMOUNT,) if attestable else ()),
            *((ModeloEditBindingIntentKind.ATTEST_PRIOR_VALUE,) if value_attestable else ()),
        ),
        grammar=grammar,
    )


def _records_none_statement_entry(
    binding: BindingDefinition,
    *,
    revision: ModeloRevision,
    period: str,
    channels: ConsumedBindingChannels | None,
    contradicted: bool,
) -> ModeloEditPermittedSurfaceEntryV1 | None:
    """Admit the statement that the records a figure adds up hold nothing, or ``None`` for any other binding.

    The figure stays the records' own: no value is typed over it. The filer may only state that the
    period held none of those records, a zero they stated, and withdraw that statement again. A
    figure the calculation does not read for ``period`` takes neither, and while records of the period
    contradict the statement (``contradicted``) only its withdrawal is admitted.
    """
    family = binding.absence_attestation
    if family is None or not family.records_none or binding.source not in BUCKET_AGGREGATION_LOCK_SOURCES:
        return None
    if not binding_applies_to_period(binding.applicability, period):
        return ModeloEditNonWritableBindingOverrideSurfaceEntryV1(
            binding_id=binding.id, reason=ModeloEditNonWritableReason.NOT_READ_BY_CALCULATION
        )
    return ModeloEditWritableBindingOverrideSurfaceEntryV1(
        binding_id=binding.id,
        allowed_intents=(
            ModeloEditBindingIntentKind.REMOVE_OVERRIDE,
            *(() if contradicted else (ModeloEditBindingIntentKind.ATTEST_NO_AMOUNT,)),
        ),
        grammar=binding_value_grammar(binding, revision=revision, channels=channels),
    )


def _contradicted_records_none_binding_ids(
    revision: ModeloRevision, head: CalculationRevision | None
) -> frozenset[str]:
    """The figures whose statement that their records hold nothing the period's records contradict in ``head``."""
    return frozenset(
        binding_id
        for binding_id, source in records_none_binding_sources(revision.bindings).items()
        if contradicting_records(source, head)
    )


def row_statement_entry(
    binding: BindingDefinition,
    *,
    revision: ModeloRevision,
    period: str,
    channels: ConsumedBindingChannels | None = None,
) -> ModeloEditWritableBindingOverrideSurfaceEntryV1 | None:
    """Admit the per-row statements of a column whose carry the filer states row by row, or ``None``.

    The column is never overridden as one value: each statement names one row
    of the repeating group and says that row carries nothing pending or the
    amount it carries. A column the calculation does not read for ``period``
    takes none.

    ``revision`` is the :class:`ModeloRevision`, the registry revision a modelo is calculated against.
    """
    family = binding.absence_attestation
    if family is None or not family.row_grain or not binding_applies_to_period(binding.applicability, period):
        return None
    return ModeloEditWritableBindingOverrideSurfaceEntryV1(
        binding_id=binding.id,
        allowed_intents=(
            ModeloEditBindingIntentKind.ATTEST_NO_AMOUNT,
            ModeloEditBindingIntentKind.ATTEST_PRIOR_VALUE,
        ),
        grammar=binding_value_grammar(binding, revision=revision, channels=channels),
    )


def _permitted_surface(
    snapshot: RegistrySnapshot,
    *,
    period: str,
    layout: FormLayoutDefinition | None,
    attestable_binding_ids: frozenset[str],
    head: CalculationRevision | None = None,
) -> tuple[ModeloEditPermittedSurfaceEntryV1, ...]:
    """Classify every casilla and binding of the revision as writable or read-only with its reason."""
    revision = snapshot.revision
    row_filled = row_filled_binding_ids(revision, layout)
    row_field_casilla_ids = frozenset(row_field_template_records_by_casilla(revision))
    entries: list[ModeloEditPermittedSurfaceEntryV1] = [
        _scalar_entry(casilla, row_field_casilla_ids=row_field_casilla_ids) for casilla in revision.casillas
    ]
    channels = ConsumedBindingChannels.of(revision)
    contradicted = _contradicted_records_none_binding_ids(revision, head)
    entries.extend(
        row_statement_entry(binding, revision=revision, period=period, channels=channels)
        or permitted_binding_entry(
            binding,
            revision=revision,
            period=period,
            row_filled=row_filled,
            attestable_binding_ids=attestable_binding_ids,
            channels=channels,
            contradicted_binding_ids=contradicted,
        )
        for binding in revision.bindings
    )

    def address_key(entry: ModeloEditPermittedSurfaceEntryV1) -> tuple[str, str]:
        if isinstance(entry, (ModeloEditWritableScalarSurfaceEntryV1, ModeloEditNonWritableScalarSurfaceEntryV1)):
            return "scalar", entry.casilla_id
        if isinstance(
            entry, (ModeloEditWritableBindingOverrideSurfaceEntryV1, ModeloEditNonWritableBindingOverrideSurfaceEntryV1)
        ):
            return "binding", entry.binding_id
        raise TypeError("the admission producer emitted an unsupported edit surface entry")

    return tuple(sorted(entries, key=address_key))


def _calculation_grade_snapshot(
    work_unit: WorkUnit,
    *,
    operation: PinnedAuthorityOperation,
) -> RegistrySnapshot | ModeloEditRefusedV1:
    """Select the rung of authority an edit needs: the one that computes amounts.

    An edit recalculates in memory exactly as the calculate path does, so a
    revision that honestly declares calculation grade is admitted; one below
    it (applicability only) cannot be calculated at all and is refused here
    rather than raising out of admission.
    """
    try:
        return operation.snapshot(
            str(work_unit.modelo),
            filing_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
            grade=RegistryAuthorityGrade.CALCULATION,
        )
    except RegistryValidationError:
        return _refused(
            ModeloEditRefusalCode.ADMISSION_DENIED,
            "edit a modelo revision whose registry authority reaches calculation grade",
            "registry_authority_grade",
        )


def _current_edit_calculation_head(
    work_unit: WorkUnit, calculation_catalogue: CalculationRevisionCatalogue, current_revision_id: str | None
) -> CalculationRevision | ModeloEditRefusedV1 | None:
    """Refuse a missing or foreign current head before selecting authority."""
    head = None
    if current_revision_id is not None:
        head = calculation_catalogue.get(current_revision_id)
        if head is None or head.work_unit_id != work_unit.work_unit_id:
            return _refused(
                ModeloEditRefusalCode.CALCULATION_HEAD_CONFLICT,
                "refresh the selected work unit and calculation catalogue before admission",
                "current_calculation_revision_id",
            )
    return head


def _active_work_unit(work_unit_id: str, work_catalogue: WorkUnitCatalogue) -> WorkUnit | ModeloEditRefusedV1:
    """Resolve the work unit afresh, refusing an absent or discarded one."""
    work_unit = work_catalogue.get(work_unit_id)
    if work_unit is None:
        return _refused(ModeloEditRefusalCode.TARGET_ABSENT, "select an existing work unit", "work_unit_absent")
    if work_unit.state is WorkUnitState.DESCARTADO:
        return _refused(ModeloEditRefusalCode.ADMISSION_DENIED, "select an active work unit", "work_unit_discarded")
    return work_unit


def _offered_attestable_binding_ids(
    snapshot: RegistrySnapshot,
    *,
    operation: PinnedAuthorityOperation,
    observation_repository: CalculationObservationRepositoryProtocol | None,
    filing_catalogue: ModeloRecordCatalogue | None,
) -> frozenset[BindingId]:
    """The carry bindings a stated figure may be offered for; none without the sources that show the gap.

    A carry that declares boxes setting its held return aside is offered even
    over a held return, since the same edit may mark the box; the edit itself
    admits the statement only while a declared box is marked.
    """
    if observation_repository is None or filing_catalogue is None:
        return frozenset[BindingId]()
    return attestable_carry_binding_ids(
        snapshot,
        operation=operation,
        observation_repository=observation_repository,
        filing_catalogue=filing_catalogue,
    ) | set_aside_declaring_binding_ids(snapshot.revision)


@dataclass(frozen=True, slots=True)
class ModeloEditGround:
    """What an edit of one declaration rests on: its active work unit, its head and its calculation-grade snapshot."""

    work_unit: WorkUnit
    head: CalculationRevision | None
    snapshot: RegistrySnapshot


def modelo_edit_ground(
    *,
    work_unit_id: str,
    work_catalogue: WorkUnitCatalogue,
    calculation_catalogue: CalculationRevisionCatalogue,
    operation: PinnedAuthorityOperation,
) -> ModeloEditGround | ModeloEditRefusedV1:
    """Decide whether the declaration can be worked on at all, issuing no baseline.

    These are the admission's own first checks, in its order: an active work
    unit, a current head of its own, a registry revision reaching calculation
    grade, and that revision being the one the unit was worked under. A read
    that only needs to know whether the declaration can be worked out applies
    the same checks here, so it reaches the refusal the admission would.
    """
    work_unit = _active_work_unit(work_unit_id, work_catalogue)
    if isinstance(work_unit, ModeloEditRefusedV1):
        return work_unit
    head = _current_edit_calculation_head(work_unit, calculation_catalogue, work_unit.current_calculation_revision_id)
    if isinstance(head, ModeloEditRefusedV1):
        return head
    snapshot = _calculation_grade_snapshot(work_unit, operation=operation)
    if isinstance(snapshot, ModeloEditRefusedV1):
        return snapshot
    if snapshot.revision.id != work_unit.revision_id:
        return _refused(
            ModeloEditRefusalCode.REGISTRY_SCHEMA_CONFLICT,
            "refresh the selected work unit against its pinned authority revision",
            "law_selected_revision_id",
        )
    return ModeloEditGround(work_unit=work_unit, head=head, snapshot=snapshot)


def admit_modelo_edit_baseline(
    *,
    work_unit_id: str,
    work_catalogue: WorkUnitCatalogue,
    calculation_catalogue: CalculationRevisionCatalogue,
    operation: PinnedAuthorityOperation,
    operation_contracts: OperationPublicContractSetV1,
    issued_at: datetime | None = None,
    observation_repository: CalculationObservationRepositoryProtocol | None = None,
    filing_catalogue: ModeloRecordCatalogue | None = None,
) -> ModeloEditAdmissionResultV1:
    """Produce a five-minute, value-free edit baseline from live authoritative state.

    The supplied ``work_unit_id`` is resolved from the catalogue afresh.  The
    authority snapshot is selected from that unit's complete coordinate and
    fixed revision, so an unpinned workspace read cannot redirect an edit to a
    later registry revision. The concurrency coordinates are the edited work
    unit's own record and its current calculation head, so work on any other
    declaration of the profile does not stale this baseline. Every
    precondition failure is a typed refusal, never an exception.

    A stated figure (``ATTEST_PRIOR_VALUE``) is offered only when the caller
    supplies the ``observation_repository`` and ``filing_catalogue`` that show
    the application holds no source for the carry; without them none is offered.
    """
    ground = modelo_edit_ground(
        work_unit_id=work_unit_id,
        work_catalogue=work_catalogue,
        calculation_catalogue=calculation_catalogue,
        operation=operation,
    )
    if isinstance(ground, ModeloEditRefusedV1):
        return ground
    work_unit, head, snapshot = ground.work_unit, ground.head, ground.snapshot
    current_revision_id = work_unit.current_calculation_revision_id
    compatibility = _operation_compatibility(operation_contracts)
    if isinstance(compatibility, ModeloEditRefusedV1):
        return compatibility
    issue_time = issued_at if issued_at is not None else clock_now()
    surface = _permitted_surface(
        snapshot,
        period=work_unit.period.registry_token,
        layout=operation.form_layout(str(work_unit.modelo), snapshot.revision.id),
        attestable_binding_ids=_offered_attestable_binding_ids(
            snapshot,
            operation=operation,
            observation_repository=observation_repository,
            filing_catalogue=filing_catalogue,
        ),
        head=head,
    )
    if len(surface) > MAX_MODELO_EDIT_SURFACE_ENTRIES:
        return _refused(
            ModeloEditRefusalCode.REGISTRY_SCHEMA_CONFLICT,
            "publish a supported modelo edit surface within the operation contract bound",
            "edit_surface_exceeds_contract_limit",
        )
    schema_identity = _schema_identity(snapshot)
    record_digest = work_unit_record_digest(work_unit)
    head_digest = calculation_head_digest(head)
    permitted_surface_digest = content_hash_hex([entry.model_dump(mode="json") for entry in surface])
    expires_at = issue_time + _BASELINE_LIFETIME
    baseline_id = content_hash_hex(
        {
            "compatibility": compatibility.model_dump(mode="json"),
            "bucket_id": work_unit.bucket_id,
            "modelo": str(work_unit.modelo),
            "filing_year": work_unit.filing_year,
            "period": work_unit.period.model_dump(mode="json"),
            "work_unit_id": work_unit.work_unit_id,
            "work_unit_record_digest": record_digest,
            "calculation_head_digest": head_digest,
            "current_calculation_revision_id": current_revision_id,
            "law_selected_revision_id": work_unit.revision_id,
            "schema_identity": schema_identity.model_dump(mode="json"),
            "schema_version": 1,
            "permitted_surface_digest": permitted_surface_digest,
            "mutation_family": ModeloEditMutationFamily.CALCULATE,
            "issued_at": issue_time.isoformat(),
            "expires_at": expires_at.isoformat(),
        }
    )
    return ModeloEditAdmittedV1(
        baseline=ModeloEditBaselineV1(
            compatibility=compatibility,
            bucket_id=work_unit.bucket_id,
            modelo=work_unit.modelo,
            filing_year=work_unit.filing_year,
            period=work_unit.period,
            work_unit_id=work_unit.work_unit_id,
            work_unit_record_digest=record_digest,
            calculation_head_digest=head_digest,
            current_calculation_revision_id=current_revision_id,
            law_selected_revision_id=work_unit.revision_id,
            schema_identity=schema_identity,
            schema_version=1,
            permitted_surface=surface,
            permitted_surface_digest=permitted_surface_digest,
            mutation_family=ModeloEditMutationFamily.CALCULATE,
            issued_at=issue_time,
            expires_at=expires_at,
            baseline_id=baseline_id,
        )
    )


#: Every baseline coordinate a renewal must find unchanged before it may adopt
#: the fresh admission silently. Issue time, expiry and the baseline identity
#: derived from them are deliberately absent: they are the lifetime, not a fact
#: about the declaration.
_RENEWAL_COORDINATES: Final = (
    "compatibility",
    "bucket_id",
    "modelo",
    "filing_year",
    "period",
    "work_unit_id",
    "work_unit_record_digest",
    "calculation_head_digest",
    "current_calculation_revision_id",
    "law_selected_revision_id",
    "schema_identity",
    "schema_version",
    "permitted_surface_digest",
    "mutation_family",
)


class ModeloEditRenewedV1(EditModel):
    """A renewal that found nothing but the baseline's lifetime changed."""

    outcome: Literal["renewed"] = "renewed"
    baseline: ModeloEditBaselineV1


type ModeloEditRenewalResultV1 = Annotated[
    ModeloEditRenewedV1 | ModeloEditRefusedV1,
    Field(discriminator="outcome"),
]


def renew_modelo_edit_baseline(
    baseline: ModeloEditBaselineV1,
    *,
    work_catalogue: WorkUnitCatalogue,
    calculation_catalogue: CalculationRevisionCatalogue,
    operation: PinnedAuthorityOperation,
    operation_contracts: OperationPublicContractSetV1,
    issued_at: datetime | None = None,
    observation_repository: CalculationObservationRepositoryProtocol | None = None,
    filing_catalogue: ModeloRecordCatalogue | None = None,
) -> ModeloEditRenewalResultV1:
    """Re-admit ``baseline`` and adopt the result only when nothing but its lifetime changed.

    An editor renews at review and again just before submitting, so the
    five-minute lifetime never surfaces while nothing has happened. When any
    real coordinate moved -- the work unit's record, its calculation head, the
    authority revision, the schema or the permitted surface -- the renewal is
    refused as a stale baseline naming every coordinate that moved. It never
    rebases the operator's staged edits onto the new state.
    """
    admission = admit_modelo_edit_baseline(
        work_unit_id=baseline.work_unit_id,
        work_catalogue=work_catalogue,
        calculation_catalogue=calculation_catalogue,
        operation=operation,
        operation_contracts=operation_contracts,
        issued_at=issued_at,
        observation_repository=observation_repository,
        filing_catalogue=filing_catalogue,
    )
    if isinstance(admission, ModeloEditRefusedV1):
        return admission
    fresh = admission.baseline
    moved = tuple(name for name in _RENEWAL_COORDINATES if getattr(fresh, name) != getattr(baseline, name))
    if moved:
        return ModeloEditRefusedV1(
            refusal=ModeloEditStaleBaselineRefusalV1(
                baseline_id=baseline.baseline_id,
                mismatching_coordinates=moved[:8],
                responsible_owner=RESPONSIBLE_OWNER,
                reconsideration_condition="review the staged edits against the declaration's new state",
            )
        )
    return ModeloEditRenewedV1(baseline=fresh)


__all__ = [
    "MODELO_EDIT_APPLY_DEFINITION_ID",
    "RESPONSIBLE_OWNER",
    "ModeloEditGround",
    "ModeloEditRenewalResultV1",
    "ModeloEditRenewedV1",
    "admit_modelo_edit_baseline",
    "modelo_edit_ground",
    "permitted_binding_entry",
    "renew_modelo_edit_baseline",
    "row_statement_entry",
]
