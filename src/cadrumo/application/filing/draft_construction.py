"""Filing-draft construction pipeline.

This defining module owns one coherent cluster: :func:`build_draft` and every
private helper implementing its pipeline -- load the registry snapshot,
classify the snapshot's bindings by kind, validate operator input keys against
that classification, coerce raw input into typed values, assemble the draft
record, and validate the built draft. None of these helpers are called from
outside this pipeline; :func:`build_draft` is the direct public entry point.

Core types:
:class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, NamedTuple

from ...core.aggregation import BindingSourceKind
from ...core.casilla_id import CasillaId
from ...core.parsing.dates import parse_iso8601_date
from ...core.parsing.utils import parse_bool
from ...core.period import Period
from ...core.time.clock import now
from ...domain.calculations.record_row_membership import ClosedRecordRowSet
from ...domain.calculations.registry.binding_targets import (
    bound_casilla_binding_ids,
    revision_bindings_by_id,
)
from ...domain.calculations.registry.binding_value_contract import BindingValueChannel
from ...domain.calculations.registry.casilla_membership import (
    casilla_noncanonical_reference_tokens,
    declared_casilla_ids,
)
from ...domain.calculations.registry.errors import (
    RegistryFailureClassification,
    RegistryFailureCondition,
    RegistrySnapshotError,
    RegistryValidationError,
)
from ...domain.calculations.registry.formula_runtime import (
    RegistryCalculationEntry,
    RegistryCalculationResult,
    calculate_registry_snapshot,
)
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.ids import BindingId, LegalRefId, RelationId, SourceRefId
from ...domain.calculations.registry.manual_input_selector import ManualInputProvider
from ...domain.calculations.registry.relations import relation_prefill_bindings_for_period
from ...domain.calculations.registry.runtime_graph import (
    enum_consumed_binding_ids,
    expression_binding_refs,
    revision_date_binding_ids,
)
from ...domain.calculations.registry.schema import BindingDefinition, RegistrySnapshot
from ...domain.calculations.registry.schema_input_kind import InputKind
from ...domain.calculations.registry.schema_references import RegistrySnapshotRef
from ...domain.calculations.registry.schema_scalars import (
    registry_scalar_value_type,
    validate_registry_text_scalar,
)
from ...domain.calculations.registry.schema_surfaces import CasillaDefinition
from ...domain.calculations.registry.tax_id_format import runtime_tax_id_format
from ...domain.filing.protocols import (
    CasillaCollection,
    CasillaSchemaProvider,
    DeadlineChecker,
    ModeloInputs,
    ModeloProfile,
)
from ...domain.filing.schema import (
    ModeloBindingValue,
    ModeloCasillaProvenance,
    ModeloDraft,
    ModeloScalar,
    ModeloValue,
    ModeloValueKind,
    compute_modelo_draft_id,
    registry_schema_version,
)
from ...domain.filing.validator import ModeloValidator, apply_validation
from ...domain.period import calculation_filing_date
from ...domain.submission.models import ModeloDraftStatus
from .errors import ModeloApplicationError

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation


def build_draft(
    *,
    operation: PinnedAuthorityOperation,
    modelo: str,
    period: Period,
    profile: ModeloProfile,
    inputs: ModeloInputs,
    schema_provider: CasillaSchemaProvider,
    deadline_checker: DeadlineChecker | None = None,
    fail_on_warning: bool = False,
    closed_record_row_sets: tuple[ClosedRecordRowSet, ...] = (),
) -> ModeloDraft:
    """Build and validate a filing draft from a registry snapshot.

    Args:
        operation: The caller-owned authority operation for governed facts the
            calculation formulas resolve.
        modelo: Stable modelo string ID.
        period: Typed :class:`Period` built from a filing year and
            bare registry token.
        profile: :class:`ModeloProfile` the draft would be
            built for.
        inputs: Raw :class:`ModeloInputs`.
        schema_provider: Registry-backed
            :class:`CasillaSchemaProvider`.
        deadline_checker: Optional
            :class:`DeadlineChecker`.
        fail_on_warning: Raise when validation produces any warning or error.
        closed_record_row_sets: Admitted source evidence for complete fixed
            record tables, retained when replaying a calculation revision.

    Returns:
        A fully constructed and validated
        :class:`ModeloDraft`.

    Raises:
        :class:`ModeloBuilderError`: If the registry has no
            matching snapshot, inputs are malformed, or strict validation fails.
    """
    snapshot = load_registry_snapshot(modelo=modelo, period=period, schema_provider=schema_provider)
    filing_year, registry_period = _registry_period(period)
    snapshot_ref = RegistrySnapshotRef(
        modelo=snapshot.modelo.id,
        revision_id=snapshot.revision.id,
        modelo_year=filing_year,
        period=registry_period,
    )
    collection = schema_provider.get_collection(modelo)
    expected_schema_version = registry_schema_version(
        modelo=snapshot.modelo.id,
        revision_id=snapshot.revision.id,
    )
    if collection.schema_version != expected_schema_version:
        raise ModeloApplicationError(
            translated_message="application.filing.build_draft.errors.schema_version_snapshot_mismatch",
            context={
                "modelo": snapshot.modelo.id,
                "provider_schema_version": collection.schema_version,
                "expected_schema_version": expected_schema_version,
                "revision_id": snapshot.revision.id,
            },
        )
    input_channels = draft_input_channels(snapshot, inputs, authority=operation)
    result = _calculate_draft_result(
        snapshot=snapshot,
        operation=operation,
        period=period,
        input_channels=input_channels,
        closed_record_row_sets=closed_record_row_sets,
    )
    value_tuple = _draft_values(
        snapshot=snapshot,
        collection=collection,
        result=result,
        input_channels=input_channels,
    )
    created_at = now()
    draft = _draft_record(
        modelo=modelo,
        period=period,
        profile=profile,
        snapshot_ref=snapshot_ref,
        values=value_tuple,
        binding_values=input_channels.filing_binding_values,
        casilla_provenance=_draft_casilla_provenance(snapshot),
        created_at=created_at,
        schema_version=collection.schema_version,
    )
    return _validate_built_draft(
        draft,
        schema_provider=schema_provider,
        deadline_checker=deadline_checker,
        fail_on_warning=fail_on_warning,
        authority=operation,
    )


class _DraftInputChannels(NamedTuple):
    casilla_inputs: dict[CasillaId, Decimal]
    text_casilla_inputs: dict[CasillaId, str]
    date_casilla_inputs: dict[CasillaId, date]
    binding_inputs: dict[BindingId, Decimal]
    enum_binding_inputs: dict[BindingId, str]
    date_binding_inputs: dict[BindingId, date]
    boolean_binding_inputs: dict[BindingId, bool]
    relation_inputs: dict[RelationId, Decimal]
    filing_binding_values: list[ModeloBindingValue]


def draft_input_channels(
    snapshot: RegistrySnapshot, inputs: ModeloInputs, *, authority: GovernedFactSource
) -> _DraftInputChannels:
    """Partition the supplied modelo inputs into the draft channels the revision declares.

    ``snapshot`` is a :class:`RegistrySnapshot`.
    """
    casilla_ids = set(declared_casilla_ids(snapshot.revision))
    text_casilla_data_types = _text_casilla_data_types(snapshot)
    date_casilla_ids = _date_casilla_ids(snapshot)
    bindings = revision_bindings_by_id(snapshot.revision)
    calculation_binding_ids = formula_binding_ids(snapshot) | snapshot_bound_casilla_binding_ids(snapshot)
    enum_binding_ids = enum_consumed_binding_ids(snapshot.revision)
    date_binding_ids = draft_construction_date_binding_ids(snapshot)
    relation_ids = draft_construction_relation_ids(snapshot)
    boolean_binding_ids = {
        binding_id for binding_id, binding in bindings.items() if binding.value.channel is BindingValueChannel.BOOLEAN
    }
    # A binding the revision declares on the row-set channel holds one value per
    # row; its replayed rows reach the fichero through ``filing_binding_values``
    # and never stand for one scalar answer.
    row_set_binding_ids = {
        binding_id for binding_id, binding in bindings.items() if binding.value.channel is BindingValueChannel.ROW_SET
    }
    # Date, truth-value and relation ids ride dedicated engine channels; never
    # coerce their values through the Decimal binding channel.
    decimal_binding_ids = (
        calculation_binding_ids
        - enum_binding_ids
        - date_binding_ids
        - relation_ids
        - boolean_binding_ids
        - row_set_binding_ids
    )
    _validate_filing_input_keys(
        inputs,
        accepted_ids=casilla_ids | set(bindings) | relation_ids,
        snapshot=snapshot,
    )
    # Date bindings (e.g. taxpayer birth_date for age_at_year_end) and period
    # relations (e.g. prior pagos fraccionados) travel on dedicated engine
    # channels, not the Decimal binding channel. Replay callers merge the
    # calculation revision's BindingId and RelationId snapshots into this flat
    # input map; extract them here by their registry id-sets and route them.
    return _DraftInputChannels(
        casilla_inputs=_decimal_inputs_for_ids(inputs, casilla_ids - set(text_casilla_data_types) - date_casilla_ids),
        text_casilla_inputs=_text_inputs_for_ids(inputs, text_casilla_data_types, authority=authority),
        date_casilla_inputs=date_inputs_for_ids(inputs, date_casilla_ids),
        binding_inputs=_decimal_inputs_for_ids(inputs, decimal_binding_ids),
        enum_binding_inputs=string_inputs_for_ids(inputs, enum_binding_ids),
        date_binding_inputs=date_inputs_for_ids(inputs, date_binding_ids),
        boolean_binding_inputs={
            binding_id: boolean_input(binding_id, inputs[binding_id])
            for binding_id in boolean_binding_ids
            if inputs.get(binding_id) is not None
        },
        relation_inputs=_decimal_inputs_for_ids(inputs, relation_ids),
        filing_binding_values=filing_binding_values(
            inputs, bindings, enum_binding_ids, frozenset(date_binding_ids), authority=authority
        ),
    )


def _calculate_draft_result(
    *,
    snapshot: RegistrySnapshot,
    operation: PinnedAuthorityOperation,
    period: Period,
    input_channels: _DraftInputChannels,
    closed_record_row_sets: tuple[ClosedRecordRowSet, ...],
) -> RegistryCalculationResult:
    try:
        return calculate_registry_snapshot(
            snapshot,
            operation=operation,
            inputs=input_channels.casilla_inputs,
            date_context={"filing_period": filing_period_date(period, authority=operation)},
            binding_values=input_channels.binding_inputs,
            enum_binding_values=input_channels.enum_binding_inputs or None,
            relation_values=input_channels.relation_inputs or None,
            date_binding_values=input_channels.date_binding_inputs or None,
            boolean_binding_values=input_channels.boolean_binding_inputs or None,
            text_inputs=input_channels.text_casilla_inputs or None,
            closed_record_row_sets=closed_record_row_sets,
        )
    except RegistryValidationError as exc:
        raise ModeloApplicationError(
            translated_message="application.filing.build_draft.errors.registry_calculation_failed",
            context={
                "modelo": snapshot.modelo.id,
                "revision_id": snapshot.revision.id,
                "registry_error_type": type(exc).__name__,
            },
        ) from exc


def _draft_values(
    *,
    snapshot: RegistrySnapshot,
    collection: CasillaCollection,
    result: RegistryCalculationResult,
    input_channels: _DraftInputChannels,
) -> tuple[ModeloValue, ...]:
    # A computed casilla's formula_trace_casilla_ids documents the static casilla inputs its
    # formula declares (the validator checks the trace against
    # ``CasillaSchema.formula_input_casilla_ids``). It must NOT be the branch-dependent
    # runtime operand set: ``if_then_else`` short-circuits, so a conditional
    # formula (e.g. M303 ``iva.prorrata-porcentaje``) emits operand_casilla_refs
    # for only the branch actually taken — a subset of the declared inputs —
    # which the formula-divergence rule then rejects, leaving the draft in
    # BORRADOR. Read the deterministic declared input set from the schema
    # collection instead.
    formula_input_casilla_ids_by_casilla = {
        schema.casilla_id: tuple(schema.formula_input_casilla_ids)
        for schema in collection.all()
        if schema.formula is not None
    }
    entries = {entry.target_casilla_id: entry for entry in result.entries}
    values = (
        _draft_value_for_casilla(
            casilla=casilla,
            entries=entries,
            result=result,
            formula_input_casilla_ids_by_casilla=formula_input_casilla_ids_by_casilla,
            input_channels=input_channels,
        )
        for casilla in snapshot.revision.casillas
    )
    return tuple(sorted(values, key=lambda value: value.casilla_id))


def _draft_value_for_casilla(
    *,
    casilla: CasillaDefinition,
    entries: Mapping[CasillaId, RegistryCalculationEntry],
    result: RegistryCalculationResult,
    formula_input_casilla_ids_by_casilla: Mapping[CasillaId, tuple[CasillaId, ...]],
    input_channels: _DraftInputChannels,
) -> ModeloValue:
    if casilla.id in entries:
        entry = entries[casilla.id]
        trace = formula_input_casilla_ids_by_casilla.get(casilla.id)
        if trace is None:
            trace = entry.operand_casilla_refs
        return ModeloValue(
            casilla_id=casilla.id,
            value=result.values[casilla.id],
            kind=ModeloValueKind.COMPUTED,
            source=f"registry formula {entry.formula_id}",
            formula_trace_casilla_ids=trace,
        )
    if casilla.input_kind == InputKind.BOUND:
        value = result.values.get(casilla.id)
        if value is not None:
            return ModeloValue(
                casilla_id=casilla.id,
                value=value,
                kind=ModeloValueKind.INHERITED,
                source=f"registry binding {casilla.binding}",
            )
    if casilla.id in input_channels.casilla_inputs:
        return ModeloValue(
            casilla_id=casilla.id,
            value=input_channels.casilla_inputs[casilla.id],
            kind=ModeloValueKind.LITERAL,
            source="registry input",
        )
    if casilla.id in input_channels.text_casilla_inputs:
        return ModeloValue(
            casilla_id=casilla.id,
            value=input_channels.text_casilla_inputs[casilla.id],
            kind=ModeloValueKind.LITERAL,
            source="registry input",
        )
    if casilla.id in input_channels.date_casilla_inputs:
        return ModeloValue(
            casilla_id=casilla.id,
            value=input_channels.date_casilla_inputs[casilla.id],
            kind=ModeloValueKind.LITERAL,
            source="registry input",
        )
    return ModeloValue(
        casilla_id=casilla.id,
        value=None,
        kind=ModeloValueKind.EMPTY,
        source="registry schema",
    )


def _draft_casilla_provenance(
    snapshot: RegistrySnapshot,
) -> tuple[ModeloCasillaProvenance, ...]:
    return tuple(
        ModeloCasillaProvenance(
            casilla_id=casilla.id,
            formula_id=casilla.formula,
            legal_refs=tuple(casilla.legal_refs),
            source_refs=tuple(casilla.source_refs),
        )
        for casilla in sorted(snapshot.revision.casillas, key=lambda item: item.id)
    )


def _draft_record(
    *,
    modelo: str,
    period: Period,
    profile: ModeloProfile,
    snapshot_ref: RegistrySnapshotRef,
    values: tuple[ModeloValue, ...],
    binding_values: list[ModeloBindingValue],
    casilla_provenance: tuple[ModeloCasillaProvenance, ...],
    created_at: datetime,
    schema_version: str,
) -> ModeloDraft:
    binding_value_tuple = tuple(sorted(binding_values, key=lambda value: value.binding_id))
    # Propagate identity from the validated profile substrate into the
    # draft. ``profile.tax_id`` is already validated against the AEAT
    # checksum via ``SubjectTaxId`` on the profile model, so the
    # post-validation result type-checks at the ModeloDraft boundary
    # and survives every downstream encrypted-persistence roundtrip.
    return ModeloDraft(
        draft_id=compute_modelo_draft_id(
            modelo=modelo,
            period=period,
            profile_tax_id=profile.tax_id,
            snapshot_ref=snapshot_ref,
            values=values,
            binding_values=binding_value_tuple,
        ),
        modelo=modelo,
        period=period,
        profile_tax_id=profile.tax_id,
        subject_tax_id=profile.tax_id,
        snapshot_ref=snapshot_ref,
        status=ModeloDraftStatus.BORRADOR,
        values=values,
        binding_values=binding_value_tuple,
        casilla_provenance=casilla_provenance,
        created_at=created_at,
        updated_at=created_at,
        schema_version=schema_version,
    )


def _validate_built_draft(
    draft: ModeloDraft,
    *,
    schema_provider: CasillaSchemaProvider,
    deadline_checker: DeadlineChecker | None,
    fail_on_warning: bool,
    authority: GovernedFactSource,
) -> ModeloDraft:
    validator = ModeloValidator(schema_provider=schema_provider, deadline_checker=deadline_checker)
    findings = validator.validate(draft, authority=authority)
    if fail_on_warning and findings:
        raise ModeloApplicationError(
            translated_message="application.filing.build_draft.errors.findings_under_fail_on_warning",
            context={
                "modelo": draft.modelo,
                "finding_count": len(findings),
                "codes": tuple(finding.code for finding in findings),
            },
        )
    return apply_validation(draft, findings)


_PROVIDER_SNAPSHOT_FAILURE = RegistryFailureClassification(
    condition=RegistryFailureCondition.DECLARATION_CONSISTENT,
    facts={"declaration": "filing_schema_provider_snapshot", "consistent": False},
)


def load_registry_snapshot(
    *,
    modelo: str,
    period: Period,
    schema_provider: CasillaSchemaProvider,
) -> RegistrySnapshot:
    """Read the exact snapshot already pinned into the filing schema provider."""
    filing_year, registry_period = _registry_period(period)
    try:
        get_snapshot = getattr(schema_provider, "get_snapshot", None)
        if not callable(get_snapshot):
            raise RegistrySnapshotError(
                "filing schema provider carries no generation-pinned snapshot",
                registry_failure=_PROVIDER_SNAPSHOT_FAILURE,
            )
        snapshot = get_snapshot(modelo)
        if not isinstance(snapshot, RegistrySnapshot):
            raise RegistrySnapshotError(
                "filing schema provider returned an invalid registry snapshot",
                registry_failure=_PROVIDER_SNAPSHOT_FAILURE,
            )
        if snapshot.filing_year != filing_year or snapshot.period != registry_period:
            raise RegistrySnapshotError(
                "filing schema provider snapshot does not match the requested period",
                registry_failure=_PROVIDER_SNAPSHOT_FAILURE,
            )
        return snapshot
    except (RegistrySnapshotError, RegistryValidationError, ModeloApplicationError) as exc:
        raise ModeloApplicationError(
            translated_message="application.filing.build_draft.errors.registry_snapshot_unavailable",
            context={
                "modelo": modelo,
                "filing_year": filing_year,
                "period": registry_period,
                "registry_error_type": type(exc).__name__,
            },
        ) from exc


def _registry_period(period: object) -> tuple[int, str]:
    if not isinstance(period, Period):
        raise ModeloApplicationError(
            translated_message="application.filing.build_draft.errors.period_type_invalid",
            context={"observed_type": type(period).__name__},
        )
    return period.filing_year, period.registry_token


def filing_period_date(period: Period, *, authority: GovernedFactSource) -> date:
    """Return the shared calculation filing date for a typed draft period."""
    _registry_period(period)
    return calculation_filing_date(period, authority=authority)


def formula_binding_ids(snapshot: RegistrySnapshot) -> set[BindingId]:
    """Collect the binding ids referenced by the revision's formula expressions.

    ``snapshot`` is a :class:`RegistrySnapshot`.
    """
    return {
        binding_id
        for formula in snapshot.revision.formulas
        for binding_id in expression_binding_refs(formula.expression)
    }


def snapshot_bound_casilla_binding_ids(snapshot: RegistrySnapshot) -> set[BindingId]:
    """Collect the binding ids consumed by the revision's bound casillas.

    ``snapshot`` is a :class:`RegistrySnapshot`.
    """
    return {
        binding_id
        for casilla in snapshot.revision.casillas
        if casilla.input_kind == InputKind.BOUND
        for binding_id in bound_casilla_binding_ids(casilla)
    }


def draft_construction_date_binding_ids(snapshot: RegistrySnapshot) -> set[BindingId]:
    """Collect every date_binding id referenced by the revision's formulas.

    Date bindings (date-valued profile facts such as ``birth_date``,
    consumed by ``age_at_year_end``) travel on the engine's
    ``date_binding_values`` channel, distinct from the Decimal binding
    channel. A draft replay must supply them or the formula runtime
    refuses the calculation. Delegates to the canonical
    :func:`revision_date_binding_ids` registry query (single source of truth).

    ``snapshot`` is a :class:`RegistrySnapshot`.
    """
    return set(revision_date_binding_ids(snapshot.revision))


def draft_construction_relation_ids(snapshot: RegistrySnapshot) -> set[RelationId]:
    """Collect the cross-model relation ids declared on the revision.

    Period relations (e.g. prior pagos fraccionados aggregated into the
    annual settlement) are supplied to the engine on the dedicated
    ``relation_values`` channel. A draft replay extracts them from the
    persisted inputs by this id-set; relations not present in the inputs
    are simply absent from the resolved relation map. The set is scoped to
    the snapshot period, matching the engine's own accepted relation ids.

    ``snapshot`` is a :class:`RegistrySnapshot`.
    """
    return {
        binding.id for binding, _ in relation_prefill_bindings_for_period(snapshot.revision, period=snapshot.period)
    }


def _text_casilla_data_types(snapshot: RegistrySnapshot) -> dict[CasillaId, str]:
    """Map casillas assigned to the registry's typed text-scalar channel."""
    return {
        casilla.id: casilla.data_type
        for casilla in snapshot.revision.casillas
        if registry_scalar_value_type(casilla.data_type) == "str"
    }


def _date_casilla_ids(snapshot: RegistrySnapshot) -> set[CasillaId]:
    """Collect casillas assigned to the registry's date channel.

    A date is not a quantity: routed through the Decimal channel an ISO date is
    refused as malformed, so a required date casilla could never be supplied.
    """
    return {
        casilla.id for casilla in snapshot.revision.casillas if registry_scalar_value_type(casilla.data_type) == "date"
    }


def _refuse_non_string_input_keys(inputs: ModeloInputs) -> None:
    non_string = tuple(repr(key) for key in inputs if type(key) is not str)
    if not non_string:
        return
    raise ModeloApplicationError(
        translated_message="application.filing.build_draft.errors.input_key_not_string",
        context={
            "offending_count": len(non_string),
            "input_keys": tuple(sorted(non_string)),
        },
    )


def _refuse_padded_input_keys(inputs: ModeloInputs) -> None:
    padded = tuple(key for key in inputs if key != key.strip())
    if not padded:
        return
    raise ModeloApplicationError(
        translated_message="application.filing.build_draft.errors.input_key_padded",
        context={
            "offending_count": len(padded),
            "input_keys": tuple(sorted(padded)),
        },
    )


def _refuse_noncanonical_casilla_input_keys(inputs: ModeloInputs, snapshot: RegistrySnapshot) -> None:
    noncanonical_tokens = casilla_noncanonical_reference_tokens(snapshot.revision)
    supplied_noncanonical = tuple(key for key in inputs if key in noncanonical_tokens)
    if not supplied_noncanonical:
        return
    raise ModeloApplicationError(
        translated_message="application.filing.build_draft.errors.input_key_noncanonical_casilla",
        context={
            "modelo": snapshot.modelo.id,
            "offending_count": len(supplied_noncanonical),
            "input_keys": tuple(sorted(supplied_noncanonical)),
            "noncanonical_references": tuple(
                {
                    "token": key,
                    "canonical_casilla_ids": tuple(noncanonical_tokens[key]),
                }
                for key in sorted(supplied_noncanonical)
            ),
        },
    )


def _refuse_unknown_input_keys(
    inputs: ModeloInputs,
    *,
    accepted_ids: set[BindingId | CasillaId | RelationId],
    snapshot: RegistrySnapshot,
) -> None:
    unknown = tuple(key for key in inputs if key not in accepted_ids)
    if not unknown:
        return
    raise ModeloApplicationError(
        translated_message="application.filing.build_draft.errors.input_key_unknown",
        context={
            "modelo": snapshot.modelo.id,
            "schema_version": registry_schema_version(
                modelo=snapshot.modelo.id,
                revision_id=snapshot.revision.id,
            ),
            "offending_count": len(unknown),
            "input_keys": tuple(sorted(unknown)),
        },
    )


def _validate_filing_input_keys(
    inputs: ModeloInputs,
    *,
    accepted_ids: set[BindingId | CasillaId | RelationId],
    snapshot: RegistrySnapshot,
) -> None:
    """Reject input keys that are not canonical registry input ids."""
    _refuse_non_string_input_keys(inputs)
    _refuse_padded_input_keys(inputs)
    _refuse_noncanonical_casilla_input_keys(inputs, snapshot)
    _refuse_unknown_input_keys(inputs, accepted_ids=accepted_ids, snapshot=snapshot)


def date_inputs_for_ids[InputId: str](inputs: ModeloInputs, input_ids: set[InputId]) -> dict[InputId, date]:
    """Extract ISO-date-shaped inputs for ``input_ids`` as ``date`` values."""
    date_inputs: dict[InputId, date] = {}
    for binding_id in input_ids:
        value = inputs.get(binding_id)
        if value is None:
            continue
        date_inputs[binding_id] = _calendar_date_input(binding_id, value)
    return date_inputs


def _calendar_date_input(input_id: str, value: object) -> date:
    """Share one calendar-date refusal between calculation and filing values."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    refusal = ModeloApplicationError(
        translated_message="application.filing.build_draft.errors.date_binding_not_iso",
        context={"binding_id": input_id, "supplied_value": value},
    )
    if isinstance(value, str):
        try:
            parsed = parse_iso8601_date(value)
        except ValueError as exc:
            raise refusal from exc
        if parsed is not None:
            return parsed
    raise refusal


def _decimal_inputs_for_ids[InputId: str](
    inputs: ModeloInputs,
    input_ids: set[InputId],
) -> dict[InputId, Decimal]:
    decimal_inputs: dict[InputId, Decimal] = {}
    for input_id in input_ids:
        value = inputs.get(input_id)
        if value is None:
            continue
        decimal_inputs[input_id] = decimal_input(input_id, value)
    return decimal_inputs


def _text_inputs_for_ids(
    inputs: ModeloInputs, input_data_types: Mapping[CasillaId, str], *, authority: GovernedFactSource
) -> dict[CasillaId, str]:
    text_inputs: dict[CasillaId, str] = {}
    for input_id, data_type in input_data_types.items():
        value = inputs.get(input_id)
        if value is None:
            continue
        if not isinstance(value, str):
            raise ModeloApplicationError(
                translated_message="application.filing.build_draft.errors.text_casilla_not_string",
                context={
                    "casilla_id": input_id,
                    "data_type": data_type,
                    "observed_type": type(value).__name__,
                },
            )
        try:
            text_inputs[input_id] = validate_registry_text_scalar(
                data_type,
                value,
                tax_id_format=runtime_tax_id_format(authority=authority) if data_type == "nif" else None,
            )
        except RegistryValidationError as exc:
            raise ModeloApplicationError(
                translated_message="application.filing.build_draft.errors.text_casilla_invalid",
                context={
                    "casilla_id": input_id,
                    "data_type": data_type,
                    "registry_error_type": type(exc).__name__,
                },
            ) from exc
    return text_inputs


def string_inputs_for_ids(inputs: ModeloInputs, input_ids: frozenset[BindingId]) -> dict[BindingId, str]:
    """Select the string-valued inputs among the given binding ids, skipping absent ones."""
    # Enum-channel bindings carry string values; skip None and non-string entries.
    string_inputs: dict[BindingId, str] = {}
    for binding_id in input_ids:
        value = inputs.get(binding_id)
        if value is None:
            continue
        if not isinstance(value, str):
            continue
        string_inputs[binding_id] = value
    return string_inputs


def binding_provenance(
    binding: BindingDefinition,
) -> tuple[BindingSourceKind, tuple[LegalRefId, ...], tuple[SourceRefId, ...]]:
    """Extract the typed source kind and grounding from a binding definition.

    The ``binding`` is the registry ``BindingDefinition`` already held by
    the filing builder; its ``source`` is a typed
    :class:`BindingSourceKind` and its ``legal_refs`` / ``source_refs``
    carry the binding's regulatory grounding. Carrying them onto every
    :class:`ModeloBindingValue` brings bound values to
    provenance parity with casillas (the casilla half already populates
    :class:`ModeloCasillaProvenance`).
    """
    source = binding.source
    legal_refs = binding.legal_refs
    source_refs = binding.source_refs
    if not legal_refs or not source_refs:
        raise ModeloApplicationError(
            translated_message="application.filing.build_draft.errors.binding_provenance_missing",
            context={
                "binding_id": binding.id,
                "source": source.value,
                "legal_ref_count": len(legal_refs),
                "source_ref_count": len(source_refs),
            },
        )
    return source, legal_refs, source_refs


def filing_binding_values(
    inputs: ModeloInputs,
    bindings: Mapping[BindingId, BindingDefinition],
    enum_binding_ids: frozenset[BindingId] = frozenset(),
    non_decimal_binding_ids: frozenset[BindingId] = frozenset(),
    *,
    authority: GovernedFactSource,
) -> list[ModeloBindingValue]:
    """Project literal filing bindings while preserving their registry provenance."""
    values: list[ModeloBindingValue] = []
    for binding_id, binding in bindings.items():
        if (binding_id in enum_binding_ids or binding_id in non_decimal_binding_ids) and not isinstance(
            binding.provider, ManualInputProvider
        ):
            # Enum-channel bindings, date bindings, and period relations flow
            # through _calculate_registry_snapshot's dedicated channels
            # (enum_binding_values / date_binding_values / relation_values);
            # Calculation-only bindings carry no fichero addressing. A manual
            # record field may also feed a text formula; it keeps its export
            # slot and is serialized according to its declared scalar type.
            continue
        if binding_id not in inputs:
            continue
        raw_value = inputs[binding_id]
        source, legal_refs, source_refs = binding_provenance(binding)
        if isinstance(raw_value, list | tuple):
            values.extend(
                ModeloBindingValue(
                    binding_id=binding_id,
                    value=binding_input(binding_id, row_value, binding, authority=authority),
                    kind=ModeloValueKind.LITERAL,
                    source=source,
                    legal_refs=legal_refs,
                    source_refs=source_refs,
                    row_index=index,
                )
                for index, row_value in enumerate(raw_value, start=1)
            )
            continue
        if isinstance(raw_value, Mapping):
            values.extend(
                ModeloBindingValue(
                    binding_id=binding_id,
                    value=binding_input(binding_id, row_value, binding, authority=authority),
                    kind=ModeloValueKind.LITERAL,
                    source=source,
                    legal_refs=legal_refs,
                    source_refs=source_refs,
                    row_index=binding_row_index(binding_id, row_key),
                )
                for row_key, row_value in raw_value.items()
            )
            continue
        values.append(
            ModeloBindingValue(
                binding_id=binding_id,
                value=binding_input(binding_id, raw_value, binding, authority=authority),
                kind=ModeloValueKind.LITERAL,
                source=source,
                legal_refs=legal_refs,
                source_refs=source_refs,
            ),
        )
    return values


def _refuse_binding_row_index(binding_id: BindingId, row_key: object) -> ModeloApplicationError:
    """Return the refusal for a row key that is not a positive integer."""
    return ModeloApplicationError(
        translated_message="application.filing.build_draft.errors.binding_row_key_not_positive_integer",
        context={
            "binding_id": binding_id,
            "observed_type": type(row_key).__name__,
            "minimum_row_key": 1,
        },
    )


def binding_row_index(binding_id: BindingId, row_key: object) -> int:
    """Normalize a binding row key to an integer index, refusing booleans and non-numeric keys."""
    if isinstance(row_key, bool):
        raise _refuse_binding_row_index(binding_id, row_key)
    if isinstance(row_key, int):
        index = row_key
    elif isinstance(row_key, str):
        try:
            index = int(row_key)
        except ValueError as exc:
            raise _refuse_binding_row_index(binding_id, row_key) from exc
    else:
        raise _refuse_binding_row_index(binding_id, row_key)
    if index < 1:
        raise _refuse_binding_row_index(binding_id, row_key)
    return index


def _binding_data_type(binding: BindingDefinition) -> str:
    """Return the scalar type the binding's value contract declares.

    A row field's scalar type is registry data: the binding declares it on its
    typed value contract, drawn from the closed vocabulary, so an unsupported
    value is refused at registry build rather than at emission. The type is
    never inferred from the row field's NAME, which could not be correct in
    general: ``operation_kind_code`` is a typed enum on modelo 232 and a plain
    string on modelo 360.

    The alternative to reading the declaration is emitting a name or a tax id
    into a filing artefact as a decimal, which is byte-valid and wrong and
    indistinguishable from a real value.
    """
    return str(binding.value.data_type)


def binding_input(
    binding_id: BindingId, value: object, binding: BindingDefinition, *, authority: GovernedFactSource
) -> ModeloScalar:
    """Route one binding input to the channel its declared data type belongs to.

    The runtime family comes from the registry classifier rather than a local
    comparison against literal type names. The registry owns the scalar
    taxonomy, so a family it adds — the eleven specific text families beyond
    generic ``text``, for instance — is routed here without this function
    being edited, and a data type the registry does not declare is refused by
    the classifier instead of falling through a chain of string equalities.
    """
    data_type = _binding_data_type(binding)
    try:
        family = registry_scalar_value_type(data_type)
    except RegistryValidationError as exc:
        raise ModeloApplicationError(
            translated_message="application.filing.build_draft.errors.binding_data_type_unsupported",
            context={"binding_id": binding_id, "data_type": data_type},
        ) from exc
    if _empty_numeric_binding(family, value):
        # Row producers leave inapplicable amounts empty (for example M347's
        # quarterly amounts on an annual computation basis). Preserve absence
        # so the declared export slot decides its fill and requiredness.
        return None
    if family == "str":
        return _text_binding_input(binding_id, value, data_type, authority=authority)
    if family == "int":
        return _integer_binding_input(binding_id, value, data_type)
    if family == "bool":
        return boolean_input(binding_id, value)
    if family == "decimal":
        return decimal_input(binding_id, value)
    if family == "date":
        return None if value is None else _calendar_date_input(binding_id, value)
    raise ModeloApplicationError(
        translated_message="application.filing.build_draft.errors.binding_family_has_no_input_channel",
        context={
            "binding_id": binding_id,
            "data_type": data_type,
            "value_family": family,
        },
    )


def _empty_numeric_binding(family: str, value: object) -> bool:
    return family in {"int", "decimal"} and (value is None or value == "")


def _text_binding_input(binding_id: BindingId, value: object, data_type: str, *, authority: GovernedFactSource) -> str:
    # Coerce first so the generic ``text`` channel keeps accepting a
    # non-string scalar (an integer ``rectified_year``); the canonical
    # validator is an identity for ``text`` and a real check for the
    # specific families, which previously bypassed their validators.
    try:
        return validate_registry_text_scalar(
            data_type,
            str(value),
            tax_id_format=runtime_tax_id_format(authority=authority) if data_type == "nif" else None,
        )
    except RegistryValidationError as exc:
        raise ModeloApplicationError(
            translated_message="application.filing.build_draft.errors.binding_text_value_invalid",
            context={
                "binding_id": binding_id,
                "data_type": data_type,
                "registry_error_type": type(exc).__name__,
            },
        ) from exc


def _integer_binding_input(binding_id: BindingId, value: object, data_type: str) -> int:
    decimal_value = decimal_input(binding_id, value)
    if decimal_value != decimal_value.to_integral_value():
        raise ModeloApplicationError(
            translated_message="application.filing.build_draft.errors.binding_value_not_integer",
            context={"binding_id": binding_id, "data_type": data_type},
        )
    return int(decimal_value)


def _refuse_decimal_input(input_id: str, value: object) -> ModeloApplicationError:
    """Return the refusal for an input that cannot carry a Decimal amount."""
    return ModeloApplicationError(
        translated_message="application.filing.build_draft.errors.input_not_decimal",
        context={"input_id": input_id, "observed_type": type(value).__name__},
    )


def decimal_input(input_id: str, value: object) -> Decimal:
    """Coerce an input value to Decimal, refusing booleans and unparseable values."""
    if isinstance(value, bool):
        raise _refuse_decimal_input(input_id, value)
    if isinstance(value, Decimal):
        parsed = value
    elif isinstance(value, int | str):
        try:
            parsed = Decimal(value)
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise _refuse_decimal_input(input_id, value) from exc
    else:
        raise _refuse_decimal_input(input_id, value)
    if not parsed.is_finite():
        raise _refuse_decimal_input(input_id, value)
    return parsed


def boolean_input(input_id: str, value: object) -> bool:
    """Coerce a binding input to a boolean, refusing a word nothing can read.

    Resolves through the one canonical vocabulary rather than the two sets
    that used to be spelled out here. Those sets were not a superset of the
    canonical one and not a subset either: they took ``s`` which the canonical
    vocabulary lacked, and missed ``sí`` which it had. Two overlapping
    dialects of the same idea is how ``si`` came to mean yes at this boundary
    and no at the maritime reader.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        parsed = parse_bool(value)
        if parsed is not None:
            return parsed
    raise ModeloApplicationError(
        translated_message="application.filing.build_draft.errors.binding_value_not_boolean",
        context={"binding_id": input_id, "observed_type": type(value).__name__},
    )
