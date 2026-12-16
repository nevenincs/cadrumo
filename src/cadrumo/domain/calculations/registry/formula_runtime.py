"""Registry-backed formula runtime using typed operation graphs.

Evaluates
:class:`~domain.calculations.registry.schema_formula.FormulaExpression` trees declared on
a :class:`~domain.calculations.registry.schema.ModeloRevision` against casilla
inputs and binding values drawn from a
:class:`~domain.calculations.registry.schema.RegistrySnapshot`.
The calculation entry point :func:`calculate_registry_snapshot` is the
primary surface used by
:class:`~domain.calculations.registry.authority.ValidatedRegistryAuthority`-backed
callers to produce
:class:`~domain.calculations.registry.bindings.CasillaObservation` rows with full
provenance.

See Also:
    :mod:`domain.calculations.registry.runtime_graph`
        Produces formula evaluation order and dependency projections.
    :mod:`domain.calculations.registry.formula_runtime_ops`
        Arithmetic, rounding, and parameter lookup helpers called by this
        evaluator.
    :mod:`domain.calculations.registry.formula_initial_values`
        Builds the initial casilla value map and materialised observation
        envelope for this runtime.
"""

from __future__ import annotations

from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING, NoReturn

from pydantic import BaseModel, Field, model_validator

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.decimal.constants import ZERO
from ....core.errors.hierarchy import pydantic_validation_boundary
from ....core.models import STRICT_FROZEN_CONFIG
from ...period import calculation_filing_date
from ..record_row_membership import ClosedRecordRowSet, resolve_closed_record_rows
from .binding_targets import bound_casilla_binding_ids
from .binding_value_contract import BindingValueChannel
from .bindings import CasillaObservation
from .casilla_membership import casillas_by_id as casilla_membership_casillas_by_id
from .casilla_membership import duplicate_casilla_ids, text_family_casilla_ids
from .errors import CasillaConstraintViolationError, RegistryValidationError
from .formula_expression import evaluate_expression
from .formula_initial_values import (
    binding_values_with_absent_by_design_defaults,
    initial_values,
    materialise_observations,
)
from .formula_runtime_ops import (
    RegistryUnresolvedOutcomeReason,
    UnresolvedFormulaDependencyError,
    UnresolvedFormulaOutcomeError,
    apply_rounding,
    reject_non_decimal,
    reject_non_string,
    reject_unknown_external_values,
    validated_decimal_input_casilla_ids,
)
from .formula_text_inputs import validate_text_input_targets, validated_text_input_casilla_ids
from .governed_fact_scope import GovernedFactSource
from .ids import (
    BindingId,
    FormulaId,
    LegalRefId,
    RelationId,
    SourceRefId,
)
from .manual_input_selector import ManualInputProvider
from .relations import relation_prefill_bindings_for_period
from .runtime_graph import (
    expression_binding_refs,
    expression_casilla_refs,
    expression_date_binding_refs,
    formula_evaluation_order,
)
from .schema import FormulaDefinition, ModeloRevision, RegistrySnapshot
from .schema_formula import FormulaExpression, ParameterDefinition
from .schema_surfaces import CasillaDefinition

if TYPE_CHECKING:
    from .authority import PinnedAuthorityOperation


class RegistryCalculationEntry(BaseModel):
    """One trace row emitted by the registry formula runtime.

    Carries the per-formula provenance for a single formula-computed
    :class:`~core.casilla_id.CasillaId`. Entries cover only
    casillas computed by a registry formula; input and bound casillas remain in
    :class:`~domain.calculations.registry.bindings.CasillaObservation` storage and
    must be read through :attr:`RegistryCalculationResult.observations`.
    """

    model_config = STRICT_FROZEN_CONFIG

    formula_id: FormulaId
    target_casilla_id: CasillaId
    op: str
    operand_refs: tuple[str, ...]
    operand_casilla_refs: tuple[CasillaId, ...]
    operand_values: tuple[Decimal, ...]
    value: Decimal
    legal_refs: tuple[LegalRefId, ...] = Field(min_length=1)
    source_refs: tuple[SourceRefId, ...] = Field(min_length=1)


class RegistryCalculationUnresolvedOutcome(BaseModel):
    """One formula target that could not produce a Decimal value.

    The outcome rides beside :attr:`RegistryCalculationResult.observations` so
    the engine's value channels remain Decimal-only. Legal/source refs and
    formula lineage mirror :class:`CasillaObservation` for the same target.
    """

    model_config = STRICT_FROZEN_CONFIG

    casilla_id: CasillaId
    reason: RegistryUnresolvedOutcomeReason
    formula_id: FormulaId
    op: str
    operand_refs: tuple[str, ...] = ()
    operand_casilla_refs: tuple[CasillaId, ...] = ()
    operand_values: tuple[Decimal, ...] = ()
    legal_refs: tuple[LegalRefId, ...] = Field(min_length=1)
    source_refs: tuple[SourceRefId, ...] = Field(min_length=1)
    context: Mapping[str, str] = Field(default_factory=dict)


class RegistryCalculationResult(BaseModel):
    """Calculated outputs for one registry snapshot.

    Canonical storage is :attr:`observations`: a typed tuple of
    :class:`~domain.calculations.registry.bindings.CasillaObservation` covering
    every casilla on the
    :class:`~domain.calculations.registry.schema.RegistrySnapshot` revision
    (inputs, bound, and formula-computed), except a text casilla with no
    text value, a bound casilla whose binding its resolver reported
    unresolved, and a formula target that depends on either or on another
    unresolved source: these are absent and carry no observation, never a
    numeric placeholder. Each observation carries
    its final scalar ``value`` plus the legal / source provenance for
    that casilla pulled from the registry. Formula-computed
    observations additionally carry ``formula_id``, ``op``,
    ``operand_refs``, and ``operand_values`` so the full evaluation
    lineage survives the engine boundary.

    The :attr:`values` and :attr:`entries` views are derived convenience
    properties for readers that need the flat ``{casilla_id: Decimal}``
    map or the formula-only :class:`RegistryCalculationEntry` tuple. The typed
    envelope is the contract; the flat views never grow new fields.

    Coverage asymmetry preserved by the derivation:

    * :attr:`values` covers every Decimal observation (inputs, bound,
      computed), keyed by ``casilla_id`` to ``value``. Text observations stay
      exclusively on the canonical typed envelope.
    * :attr:`entries` covers ONLY observations where ``formula_id`` is
      set. ``len(entries) <= len(observations)`` always; equality holds
      only when every casilla is formula-computed (rare in practice).

    Consumers that need provenance for non-computed casillas must iterate
    :attr:`observations` directly; the entries view drops them by design.
    """

    model_config = STRICT_FROZEN_CONFIG

    modelo: str
    revision: str
    observations: tuple[CasillaObservation, ...] = Field(default_factory=tuple)
    unresolved_outcomes: tuple[RegistryCalculationUnresolvedOutcome, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _reject_duplicate_casilla_rows(self) -> RegistryCalculationResult:
        for channel, casilla_ids in (
            ("observations", tuple(item.casilla_id for item in self.observations)),
            ("unresolved_outcomes", tuple(item.casilla_id for item in self.unresolved_outcomes)),
        ):
            duplicates = duplicate_casilla_ids(casilla_ids)
            if duplicates:
                raise RegistryValidationError(
                    f"registry calculation result for modelo {self.modelo!r} revision {self.revision!r} "
                    f"carries more than one {channel} row for casilla(s) {duplicates!r}; "
                    "the derived values mapping cannot represent conflicting rows",
                    context={
                        "modelo": self.modelo,
                        "revision": self.revision,
                        "channel": channel,
                        "casilla_ids": ",".join(duplicates),
                    },
                )
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _reject_resolved_and_unresolved_for_one_casilla(self) -> RegistryCalculationResult:
        """Keep the value and unresolved channels disjoint per casilla.

        A casilla is either resolved to a Decimal or blocked by a typed
        unresolved reason; it is never both. Carrying both makes ``values``
        report a concrete figure while verification separately emits the
        blocking finding for the same casilla, so two downstream surfaces
        disagree about the same filing without either being able to detect it.
        """
        contradictory = tuple(
            sorted(
                {item.casilla_id for item in self.observations}
                & {item.casilla_id for item in self.unresolved_outcomes},
            ),
        )
        if contradictory:
            raise RegistryValidationError(
                f"registry calculation result for modelo {self.modelo!r} revision {self.revision!r} "
                f"carries both a resolved value and an unresolved outcome for casilla(s) "
                f"{contradictory!r}; a casilla resolves to exactly one outcome",
                context={
                    "modelo": self.modelo,
                    "revision": self.revision,
                    "casilla_ids": ",".join(contradictory),
                },
            )
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_observation_provenance(self) -> RegistryCalculationResult:
        for observation in self.observations:
            if not observation.legal_refs or not observation.source_refs:
                raise RegistryValidationError(
                    f"registry calculation result for modelo {self.modelo!r} revision {self.revision!r} "
                    f"contains ungrounded CasillaObservation for casilla {observation.casilla_id!r}; "
                    "legal_refs and source_refs are required",
                    context={
                        "modelo": self.modelo,
                        "revision": self.revision,
                        "casilla_id": observation.casilla_id,
                    },
                )
        for outcome in self.unresolved_outcomes:
            if not outcome.legal_refs or not outcome.source_refs:
                raise RegistryValidationError(
                    f"registry calculation result for modelo {self.modelo!r} revision {self.revision!r} "
                    f"contains ungrounded unresolved outcome for casilla {outcome.casilla_id!r}; "
                    "legal_refs and source_refs are required",
                    context={
                        "modelo": self.modelo,
                        "revision": self.revision,
                        "casilla_id": outcome.casilla_id,
                        "reason": outcome.reason.value,
                    },
                )
        return self

    @property
    def values(self) -> Mapping[CasillaId, Decimal]:
        """Read-only view from registry casilla id to final Decimal value.

        Deliberately a plain ``@property``, not a pydantic
        ``computed_field``: the typed ``observations`` envelope is
        canonical storage; exposing this in JSON would round-trip
        self-incompatibly under ``extra='forbid'`` because the loader
        would refuse the duplicate field on the way back in.
        """
        return {obs.casilla_id: obs.value for obs in self.observations if isinstance(obs.value, Decimal)}

    @property
    def entries(self) -> tuple[RegistryCalculationEntry, ...]:
        """Read-only view of formula-computed :class:`RegistryCalculationEntry` rows.

        Preserves the formula-only entry view with ``target_casilla_id`` and
        ``op`` fields for the application-layer indexers that build
        ``{target_casilla_id: entry}`` dictionaries. Insertion order from
        ``observations`` is preserved; the engine emits in formula
        evaluation order, which matches the original ``entries`` shape.
        """
        entries: list[RegistryCalculationEntry] = []
        for observation in self.observations:
            if observation.formula_id is None:
                continue
            if not isinstance(observation.value, Decimal):
                raise RegistryValidationError(
                    f"formula observation for casilla {observation.casilla_id!r} must carry a Decimal value"
                )
            entries.append(
                RegistryCalculationEntry(
                    formula_id=observation.formula_id,
                    target_casilla_id=observation.casilla_id,
                    op=observation.op or "value",
                    operand_refs=observation.operand_refs,
                    operand_casilla_refs=observation.operand_casilla_refs,
                    operand_values=observation.operand_values,
                    value=observation.value,
                    legal_refs=observation.legal_refs,
                    source_refs=observation.source_refs,
                )
            )
        return tuple(entries)


@dataclass(frozen=True, slots=True)
class _ResolvedCalculationInputs:
    """Validated external channels shared by every formula evaluation stage."""

    revision: ModeloRevision
    resolved_inputs: Mapping[CasillaId, Decimal]
    resolved_date_context: Mapping[str, date]
    supplied_bindings: Mapping[BindingId, Decimal]
    resolved_bindings: Mapping[BindingId, Decimal]
    resolved_enum_bindings: Mapping[BindingId, str]
    resolved_relations: Mapping[RelationId, Decimal]
    resolved_unresolved_relations: frozenset[RelationId]
    resolved_unresolved_bindings: frozenset[BindingId]
    settled_bindings: frozenset[BindingId]
    resolved_date_bindings: Mapping[BindingId, date]
    resolved_boolean_bindings: Mapping[BindingId, bool]
    resolved_text_inputs: Mapping[CasillaId, str]
    record_row_occupancy: Mapping[BindingId, bool]


@dataclass(frozen=True, slots=True)
class _ResolvedDecimalBindingChannels:
    supplied_bindings: Mapping[BindingId, Decimal]
    resolved_bindings: Mapping[BindingId, Decimal]
    resolved_relations: Mapping[RelationId, Decimal]


@dataclass(slots=True)
class _CalculationState:
    """Mutable formula results accumulated in declared evaluation order."""

    values: dict[CasillaId, Decimal]
    absent_by_design_casilla_ids: frozenset[CasillaId]
    formulas: Mapping[CasillaId, FormulaDefinition]
    parameters: Mapping[str, ParameterDefinition]
    casillas_by_id: Mapping[CasillaId, CasillaDefinition]
    text_casilla_ids: frozenset[CasillaId]
    resolved_text_inputs: Mapping[CasillaId, str]
    computed_provenance: dict[CasillaId, CasillaObservation]
    unresolved_outcomes: list[RegistryCalculationUnresolvedOutcome]
    unresolved_casilla_ids: set[CasillaId]
    deferred_binding_ids: frozenset[BindingId] = frozenset()


def _reject_boolean_channel_conflicts(
    revision: ModeloRevision,
    supplied_bindings: Mapping[BindingId, Decimal],
    boolean_bindings: Mapping[BindingId, bool],
) -> None:
    """Refuse a truth value and a Decimal claiming the same binding, or the wrong contract.

    Two refusals, both about the same failure: a boolean fact and a numeric one
    becoming interchangeable. A binding present on BOTH channels has no
    determinable value -- preferring either silently picks a winner between two
    disagreeing sources. A binding present on the boolean channel whose
    declaration does not name the boolean value contract is a resolver routing a
    truth value into a slot the registry says holds a quantity.

    Deliberately NOT symmetric: a boolean-contract binding arriving only on the
    Decimal channel is left alone here, because the caller-override and
    manual-input routes legitimately carry a bound boolean casilla's 1/0 through
    that channel and the registry's own bound-input projection is Decimal-keyed.
    The profile resolver, which owns the facts this channel was added for,
    enforces the stricter direction at its own boundary.
    """
    if not boolean_bindings:
        return
    ambiguous = sorted(set(boolean_bindings) & set(supplied_bindings))
    if ambiguous:
        raise RegistryValidationError(
            f"binding(s) {', '.join(ambiguous)} were supplied on both the boolean and the "
            f"Decimal channel; a truth value and a quantity cannot both be this binding's value",
            translated_message="errors.calc.binding_channel_ambiguous",
            context={"binding_ids": ", ".join(ambiguous)},
        )
    declared_channels = {binding.id: binding.value.channel for binding in revision.bindings}
    reject_unknown_external_values(boolean_bindings, set(declared_channels), "boolean_binding")
    misrouted = sorted(
        binding_id
        for binding_id in boolean_bindings
        if declared_channels[binding_id] is not BindingValueChannel.BOOLEAN
    )
    if misrouted:
        raise RegistryValidationError(
            f"binding(s) {', '.join(misrouted)} were supplied on the boolean channel but do not "
            f"declare the boolean value contract",
            translated_message="errors.calc.binding_channel_not_boolean",
            context={"binding_ids": ", ".join(misrouted)},
        )


def _merge_manual_evidence_inputs[Scalar: (Decimal, str)](
    revision: ModeloRevision,
    casilla_inputs: Mapping[CasillaId, Scalar],
    binding_values: Mapping[BindingId, Scalar] | None,
    *,
    channel: BindingValueChannel,
) -> Mapping[BindingId, Scalar]:
    """Resolve both operator addresses of manual evidence to one consistent value."""
    merged: dict[BindingId, Scalar] = {} if binding_values is None else dict(binding_values)
    for binding in revision.bindings:
        provider = binding.provider
        if (
            not isinstance(provider, ManualInputProvider)
            or not provider.unresolved_when_missing
            or binding.value.channel is not channel
        ):
            continue
        casilla_id = provider.casilla_id
        if casilla_id is None or casilla_id not in casilla_inputs:
            continue
        stated = casilla_inputs[casilla_id]
        if binding.id in merged and merged[binding.id] != stated:
            raise RegistryValidationError(
                f"manual evidence casilla {casilla_id!r} disagrees with binding {binding.id!r}",
                context={"casilla_id": casilla_id, "binding_id": binding.id},
            )
        merged[binding.id] = stated
    return merged


def _resolve_calculation_inputs[InputKey, InputValue, TextInputKey, TextInputValue](
    snapshot: RegistrySnapshot,
    *,
    inputs: Mapping[InputKey, InputValue],
    date_context: Mapping[str, date],
    binding_values: Mapping[BindingId, Decimal] | None,
    enum_binding_values: Mapping[BindingId, str] | None,
    relation_values: Mapping[RelationId, Decimal] | None,
    unresolved_relation_ids: tuple[RelationId, ...],
    unresolved_binding_ids: tuple[BindingId, ...],
    settled_binding_ids: tuple[BindingId, ...],
    date_binding_values: Mapping[BindingId, date] | None,
    boolean_binding_values: Mapping[BindingId, bool] | None,
    text_inputs: Mapping[TextInputKey, TextInputValue] | None,
    closed_record_row_sets: tuple[ClosedRecordRowSet, ...],
    authority: GovernedFactSource,
) -> _ResolvedCalculationInputs:
    """Validate and normalize all external channels before formula traversal."""
    revision = snapshot.revision
    resolved_inputs = validated_decimal_input_casilla_ids(
        inputs,
        revision=revision,
    )
    resolved_text_inputs = validated_text_input_casilla_ids(text_inputs or {})
    resolved_date_context = dict(date_context)
    default_filing_date = (
        calculation_filing_date(snapshot.filing_period, authority=authority)
        if snapshot.filing_period is not None
        else date(snapshot.filing_year, 12, 31)
    )
    resolved_date_context.setdefault("filing_period", default_filing_date)
    decimal_channels = _resolve_decimal_binding_channels(
        snapshot,
        revision=revision,
        binding_values=_merge_manual_evidence_inputs(
            revision, resolved_inputs, binding_values, channel=BindingValueChannel.DECIMAL
        ),
        relation_values=relation_values,
        unresolved_relation_ids=unresolved_relation_ids,
    )
    supplied_bindings = decimal_channels.supplied_bindings
    resolved_bindings = decimal_channels.resolved_bindings
    resolved_relations = decimal_channels.resolved_relations
    resolved_enum_bindings = _merge_manual_evidence_inputs(
        revision, resolved_text_inputs, enum_binding_values, channel=BindingValueChannel.TEXT
    )
    reject_non_string(resolved_enum_bindings, "enum_binding")
    resolved_unresolved_relations = frozenset(unresolved_relation_ids).difference(resolved_relations)
    manual_evidence_bindings = frozenset(
        binding.id
        for binding in revision.bindings
        if isinstance(binding.provider, ManualInputProvider) and binding.provider.unresolved_when_missing
    )
    resolved_unresolved_bindings = manual_evidence_bindings.union(
        unresolved_binding_ids, resolved_unresolved_relations
    ).difference(resolved_bindings, resolved_enum_bindings, boolean_binding_values or {})
    resolved_date_bindings: Mapping[BindingId, date] = date_binding_values or dict[BindingId, date]()
    resolved_boolean_bindings: Mapping[BindingId, bool] = boolean_binding_values or dict[BindingId, bool]()
    _reject_boolean_channel_conflicts(revision, supplied_bindings, resolved_boolean_bindings)
    return _ResolvedCalculationInputs(
        revision=revision,
        resolved_inputs=resolved_inputs,
        resolved_date_context=resolved_date_context,
        supplied_bindings=supplied_bindings,
        resolved_bindings=resolved_bindings,
        resolved_enum_bindings=resolved_enum_bindings,
        resolved_relations=resolved_relations,
        resolved_unresolved_relations=resolved_unresolved_relations,
        resolved_unresolved_bindings=resolved_unresolved_bindings,
        settled_bindings=frozenset(settled_binding_ids),
        resolved_date_bindings=resolved_date_bindings,
        resolved_boolean_bindings=resolved_boolean_bindings,
        resolved_text_inputs=resolved_text_inputs,
        record_row_occupancy={
            binding_id: row.occupied
            for binding_id, row in resolve_closed_record_rows(
                snapshot,
                closed_record_row_sets,
                supplied_binding_ids=frozenset(supplied_bindings)
                | frozenset(resolved_enum_bindings)
                | frozenset(resolved_date_bindings)
                | frozenset(resolved_boolean_bindings),
            ).items()
        },
    )


def _resolve_decimal_binding_channels(
    snapshot: RegistrySnapshot,
    *,
    revision: ModeloRevision,
    binding_values: Mapping[BindingId, Decimal] | None,
    relation_values: Mapping[RelationId, Decimal] | None,
    unresolved_relation_ids: tuple[RelationId, ...],
) -> _ResolvedDecimalBindingChannels:
    empty_bindings: dict[BindingId, Decimal] = {}
    supplied_bindings: Mapping[BindingId, Decimal] = binding_values if binding_values is not None else empty_bindings
    reject_non_decimal(supplied_bindings, "binding")
    resolved_relations = relation_values or {}
    reject_non_decimal(resolved_relations, "relation")
    # Relation-prefill values are keyed by the provider binding id after the
    # schema cut. Keep the dedicated relation channel for source-resolution
    # diagnostics, but project its numeric values into the canonical binding
    # channel before initial casilla assembly and formula traversal.
    supplied_bindings = _merge_relation_values_into_bindings(supplied_bindings, resolved_relations)
    resolved_bindings = binding_values_with_absent_by_design_defaults(
        revision,
        supplied_bindings,
        target_period=snapshot.period,
    )
    # A relation the source resolution reported unresolved has required source
    # filings that are missing, so its slot is not structurally blank; a relation
    # id is its binding's id, so the binding channel must not default it either.
    for unresolved_id in unresolved_relation_ids:
        if unresolved_id not in supplied_bindings:
            resolved_bindings.pop(unresolved_id, None)
    reject_non_decimal(resolved_bindings, "binding")
    return _ResolvedDecimalBindingChannels(
        supplied_bindings=supplied_bindings,
        resolved_bindings=resolved_bindings,
        resolved_relations=resolved_relations,
    )


def _merge_relation_values_into_bindings(
    binding_values: Mapping[BindingId, Decimal],
    relation_values: Mapping[RelationId, Decimal],
) -> dict[BindingId, Decimal]:
    """Project provider-keyed relation values onto the canonical binding channel.

    Relation-prefill resolution retains ``relation_values`` as a named source
    channel for diagnostics and handoff reporting, but the absorbed registry
    schema gives the value one identity: the target binding id. A caller may
    supply both channels only when they agree; silently choosing one would make
    the calculation source non-deterministic.
    """
    merged = dict(binding_values)
    for binding_id, value in relation_values.items():
        if binding_id in merged and merged[binding_id] != value:
            raise RegistryValidationError(
                f"binding {binding_id!r} has conflicting values on the binding and relation channels",
                translated_message="errors.calc.binding_relation_channel_conflict",
                context={"binding_id": binding_id},
            )
        merged[binding_id] = value
    return merged


def _prepare_calculation_state(
    snapshot: RegistrySnapshot,
    resolved: _ResolvedCalculationInputs,
    *,
    unresolved_observation_backed_casilla_ids: frozenset[CasillaId] = frozenset(),
    redirected_binding_casillas: Mapping[BindingId, tuple[CasillaId, ...]] | None = None,
    deferred_binding_ids: frozenset[BindingId] = frozenset(),
    authority: GovernedFactSource,
) -> _CalculationState:
    """Build registry maps and mutable accumulators after channel validation."""
    _validate_external_value_ids(
        snapshot,
        resolved_bindings=resolved.resolved_bindings,
        resolved_relations=resolved.resolved_relations,
        resolved_unresolved_relations=resolved.resolved_unresolved_relations,
        resolved_unresolved_bindings=resolved.resolved_unresolved_bindings,
    )
    seeded = initial_values(
        resolved.revision,
        resolved.resolved_inputs,
        binding_values=resolved.supplied_bindings,
        target_period=snapshot.period,
        boolean_binding_values=resolved.resolved_boolean_bindings,
        # A settled binding has no scalar value because its source answered
        # elsewhere -- nothing applies to the filer, or its values arrived as
        # rows -- not because the source failed: its bound casilla keeps the
        # unsupplied-input reading.
        unresolved_binding_ids=resolved.resolved_unresolved_bindings.difference(resolved.settled_bindings),
        unresolved_observation_backed_casilla_ids=unresolved_observation_backed_casilla_ids,
        redirected_binding_casillas=redirected_binding_casillas,
    )
    formulas = {formula.target_casilla_id: formula for formula in resolved.revision.formulas}
    parameters = {parameter.id: parameter for parameter in resolved.revision.parameters}
    casillas_by_id = casilla_membership_casillas_by_id(resolved.revision)
    resolved_text_inputs = validate_text_input_targets(
        resolved.resolved_text_inputs, casillas_by_id=casillas_by_id, authority=authority
    )
    return _CalculationState(
        values=seeded.values,
        absent_by_design_casilla_ids=seeded.absent_by_design_casilla_ids,
        formulas=formulas,
        parameters=parameters,
        casillas_by_id=casillas_by_id,
        text_casilla_ids=text_family_casilla_ids(casillas_by_id.values()),
        resolved_text_inputs=resolved_text_inputs,
        computed_provenance={},
        unresolved_outcomes=[],
        unresolved_casilla_ids=set(seeded.unresolved_casilla_ids),
        deferred_binding_ids=deferred_binding_ids,
    )


def calculate_registry_snapshot[InputKey, InputValue, TextInputKey, TextInputValue](
    snapshot: RegistrySnapshot,
    *,
    operation: PinnedAuthorityOperation,
    inputs: Mapping[InputKey, InputValue],
    date_context: Mapping[str, date],
    binding_values: Mapping[BindingId, Decimal] | None = None,
    enum_binding_values: Mapping[BindingId, str] | None = None,
    relation_values: Mapping[RelationId, Decimal] | None = None,
    unresolved_relation_ids: tuple[RelationId, ...] = (),
    unresolved_binding_ids: tuple[BindingId, ...] = (),
    settled_binding_ids: tuple[BindingId, ...] = (),
    date_binding_values: Mapping[BindingId, date] | None = None,
    boolean_binding_values: Mapping[BindingId, bool] | None = None,
    text_inputs: Mapping[TextInputKey, TextInputValue] | None = None,
    closed_record_row_sets: tuple[ClosedRecordRowSet, ...] = (),
    formula_overrides: Mapping[CasillaId, CasillaObservation] | None = None,
    retained_formula_observations: Mapping[CasillaId, CasillaObservation] | None = None,
    recalculate_from_casilla_ids: frozenset[CasillaId] = frozenset(),
    recalculate_from_binding_ids: frozenset[BindingId] = frozenset(),
    unresolved_observation_backed_casilla_ids: frozenset[CasillaId] = frozenset(),
    redirected_binding_casillas: Mapping[BindingId, tuple[CasillaId, ...]] | None = None,
    deferred_binding_ids: frozenset[BindingId] = frozenset(),
) -> RegistryCalculationResult:
    """Evaluate all computed formulas for a registry snapshot.

    ``enum_binding_values`` carries string-valued bindings (typically
    profile-sourced enums like ``CCAA``) that the
    ``lookup_bracket_by_ccaa`` op routes against. They are kept in
    a separate mapping from ``binding_values`` so the Decimal-only
    contract on numeric bindings stays intact.

    ``date_binding_values`` carries date-valued profile facts (e.g.
    birth_date) consumed by the ``age_at_year_end`` op.  Date facts
    cannot flow through the Decimal ``binding_values`` channel; keeping
    them in a dedicated channel preserves the Decimal-only invariant.

    ``boolean_binding_values`` carries the truth values of bindings whose
    registry value contract declares the ``boolean`` channel -- an
    applicability flag, a regimen eligibility predicate. The channel exists so
    "no" and "zero euros" are not the same bytes in transport: the projection
    to ``ZERO``/``ONE`` happens where a predicate reads the operand, and a
    binding supplied on both this channel and the Decimal one is refused rather
    than silently preferred.

    The returned :class:`RegistryCalculationResult` stores
    :class:`~domain.calculations.registry.bindings.CasillaObservation` rows for all
    materialised casillas. Input validation is delegated to
    :mod:`domain.calculations.registry.formula_runtime_ops` and
    :mod:`domain.calculations.registry.formula_text_inputs`; initial
    casilla values and absent-by-design markers are delegated to
    :mod:`domain.calculations.registry.formula_initial_values`.

    Args:
        snapshot: The
            :class:`~domain.calculations.registry.schema.RegistrySnapshot` that
            supplies the revision, casilla definitions, and formula graph to
            evaluate.
        operation: The caller-owned authority operation used for governed facts
            reached while evaluating the formulas in this snapshot.
        inputs: Operator-supplied input casilla values; rejected if any value
            is not a :class:`decimal.Decimal`.
        date_context: Date-axis context (e.g. ``filing_period``) consumed by
            date-aware ops; ``filing_period`` defaults to the snapshot's typed
            calculation filing date when present, otherwise its year-end.
        binding_values: Optional resolved numeric binding values keyed by
            :class:`~domain.calculations.registry.schema.BindingDefinition`
            id; Decimal-only.
        enum_binding_values: Optional string-valued bindings (e.g. profile
            CCAA) keyed by binding id; consumed by enum-routed ops.
        relation_values: Optional resolved relation values keyed by
            ``relation.id``; Decimal-only.
        unresolved_relation_ids: Relation ids that source resolution proved
            missing/incomplete but non-blocking. Formula targets depending on
            these ids are omitted instead of zero-contributed; relation ids not
            listed here remain hard validation errors when absent.
        unresolved_binding_ids: Binding ids whose enrolled resolver ran for a
            present source but produced no value (expected-but-missing).
            Formula targets depending on these ids are omitted instead of
            raising ``binding_value_missing``; binding ids not listed here
            remain hard validation errors when absent from ``binding_values``.
            A bound casilla fed through the input channel whose binding is
            listed here and which has no supplied input is omitted as well,
            never seeded as zero, so every formula reading it is omitted too.
        settled_binding_ids: Bindings among ``unresolved_binding_ids``
            whose source answered without a scalar value: its resolver
            established from the filer's typed profile that the source does
            not apply to this filing, or the values arrived on the row
            channel. They stay unresolved as formula operands, but a bound
            casilla fed by one is not left unresolved: it keeps the
            unsupplied-input reading.
        date_binding_values: Optional date-valued profile bindings (e.g.
            ``birth_date``) consumed by date-aware ops.
        boolean_binding_values: Optional truth-valued bindings, keyed by binding
            id, for every binding whose registry value contract declares the
            ``boolean`` channel. A boolean operand is projected to ``ONE``/
            ``ZERO`` at the moment a predicate reads it, never in transport, so
            a yes/no fact and a zero-valued amount stay distinguishable up to
            the point of use.
        text_inputs: Optional string-valued operator inputs keyed by casilla
            id; consumed by text-routed ops.
        closed_record_row_sets: Admitted source evidence for complete fixed
            record tables. Only its positively unused rows can make the
            record_row_unused predicate true; absent evidence remains unknown.
        formula_overrides: Optional saved, explicitly authored formula
            observations. They are installed before formula traversal so their
            dependent formulas use the saved value; unknown or non-formula
            targets are rejected. Normal calculations omit this channel.
        retained_formula_observations: Optional prior formula observations
            used as seeds when an amendment only reevaluates a dependency
            closure. Omit this channel for a full calculation.
        recalculate_from_casilla_ids: Casilla values changed by the amendment;
            their formula descendants are reevaluated when retained observations
            are supplied.
        recalculate_from_binding_ids: Binding values changed by the amendment;
            direct formula consumers and their descendants are reevaluated.
        unresolved_observation_backed_casilla_ids: Bound observation casillas
            whose missing value may be carried as unresolved by a saved
            amendment replay. Ordinary calculation callers leave this empty.
        redirected_binding_casillas: The declared output redirects of the
            revision: each binding no casilla binds and the casillas a peer
            domain writes its value to. A redirected casilla with no supplied
            input whose binding is listed in ``unresolved_binding_ids`` (and
            not settled) is omitted like an unresolved bound casilla, so every
            formula reading it is omitted too, never fed a zero.
        deferred_binding_ids: Bindings whose missing value the caller already
            knows and is looking past to find what else is missing: every
            formula that names one, in any branch, is left unresolved without
            evaluating it, so evaluation goes on to the next input it lacks.
            Ordinary calculation callers leave this empty.
    """
    resolved = _resolve_calculation_inputs(
        snapshot,
        inputs=inputs,
        date_context=date_context,
        binding_values=binding_values,
        enum_binding_values=enum_binding_values,
        relation_values=relation_values,
        unresolved_relation_ids=unresolved_relation_ids,
        unresolved_binding_ids=unresolved_binding_ids,
        settled_binding_ids=settled_binding_ids,
        date_binding_values=date_binding_values,
        boolean_binding_values=boolean_binding_values,
        text_inputs=text_inputs,
        closed_record_row_sets=closed_record_row_sets,
        authority=operation,
    )
    state = _prepare_calculation_state(
        snapshot,
        resolved,
        unresolved_observation_backed_casilla_ids=unresolved_observation_backed_casilla_ids,
        redirected_binding_casillas=redirected_binding_casillas,
        deferred_binding_ids=deferred_binding_ids,
        authority=operation,
    )
    retained, overrides = retained_formula_observations or {}, formula_overrides or {}
    _install_saved_formula_observations(resolved.revision, state, retained=retained, overrides=overrides)
    if retained and (recalculate_from_casilla_ids or recalculate_from_binding_ids):
        _evaluate_amendment_closure(
            snapshot,
            resolved,
            state,
            operation=operation,
            retained=retained,
            overrides=overrides,
            recalculate_from_casilla_ids=recalculate_from_casilla_ids,
            recalculate_from_binding_ids=recalculate_from_binding_ids,
            redirected_binding_casillas=redirected_binding_casillas or {},
        )
    else:
        _evaluate_formulas(snapshot, resolved, state, operation=operation, skipped_targets=frozenset(overrides))
    return _materialise_calculation_result(snapshot, resolved, state)


def _install_saved_formula_observations(
    revision: ModeloRevision,
    state: _CalculationState,
    *,
    retained: Mapping[CasillaId, CasillaObservation],
    overrides: Mapping[CasillaId, CasillaObservation],
) -> None:
    """Seed retained observations, then authored overrides, before formula traversal."""
    formula_targets = {formula.target_casilla_id for formula in revision.formulas}
    _install_retained_formula_observations(state, retained, formula_targets)
    _install_formula_overrides(state, overrides, formula_targets)


def _install_retained_formula_observations(
    state: _CalculationState,
    retained: Mapping[CasillaId, CasillaObservation],
    formula_targets: AbstractSet[CasillaId],
) -> None:
    """Seed prior formula observations an amendment replay does not reevaluate."""
    invalid_retained = set(retained).difference(formula_targets)
    if invalid_retained:
        raise RegistryValidationError(
            f"retained observation target(s) are not formula casillas: {', '.join(sorted(invalid_retained))}",
            translated_message="errors.calc.formula_override_target_invalid",
            context={"casilla_ids": ", ".join(sorted(invalid_retained))},
        )
    for target, observation in retained.items():
        if observation.casilla_id != target:
            raise RegistryValidationError(
                f"retained observation does not match target {target!r}",
                translated_message="errors.calc.formula_override_target_invalid",
                context={"casilla_ids": target},
            )
        if isinstance(observation.value, Decimal):
            state.values[target] = observation.value
            state.computed_provenance[target] = observation


def _install_formula_overrides(
    state: _CalculationState,
    overrides: Mapping[CasillaId, CasillaObservation],
    formula_targets: AbstractSet[CasillaId],
) -> None:
    """Install saved, explicitly authored formula values under their target constraints."""
    invalid = set(overrides).difference(formula_targets)
    if invalid:
        raise RegistryValidationError(
            f"formula override target(s) are not formula casillas: {', '.join(sorted(invalid))}",
            translated_message="errors.calc.formula_override_target_invalid",
            context={"casilla_ids": ", ".join(sorted(invalid))},
        )
    for target, observation in overrides.items():
        if observation.casilla_id != target:
            raise RegistryValidationError(
                f"formula override observation does not match target {target!r}",
                translated_message="errors.calc.formula_override_target_invalid",
                context={"casilla_ids": target},
            )
        formula = state.formulas[target]
        value = observation.value
        if not isinstance(value, Decimal):
            raise RegistryValidationError(
                f"formula override for {target!r} must carry a Decimal value",
                translated_message="errors.calc.formula_override_target_invalid",
                context={"casilla_id": target},
            )
        _validate_formula_target_constraint(target, value, formula, state.casillas_by_id)
        state.values[target] = value
        state.computed_provenance[target] = observation


def _evaluate_amendment_closure(
    snapshot: RegistrySnapshot,
    resolved: _ResolvedCalculationInputs,
    state: _CalculationState,
    *,
    operation: PinnedAuthorityOperation,
    retained: Mapping[CasillaId, CasillaObservation],
    overrides: Mapping[CasillaId, CasillaObservation],
    recalculate_from_casilla_ids: frozenset[CasillaId],
    recalculate_from_binding_ids: frozenset[BindingId],
    redirected_binding_casillas: Mapping[BindingId, tuple[CasillaId, ...]],
) -> None:
    """Reevaluate an amendment's dependency closure over the retained observations."""
    formula_targets = {formula.target_casilla_id for formula in resolved.revision.formulas}
    recalculated_targets = _affected_formula_targets(
        resolved.revision,
        casilla_ids=recalculate_from_casilla_ids,
        binding_ids=recalculate_from_binding_ids,
    )
    # A formula the correction does not reach and the filing never recorded is evaluated like a first
    # calculation, so a figure that reads it sees it resolved or named unresolved rather than missing.
    unrecorded_unreached = frozenset(formula_targets).difference(retained, recalculated_targets)
    _evaluate_formulas(
        snapshot,
        resolved,
        state,
        operation=operation,
        selected_targets=unrecorded_unreached.difference(overrides),
    )
    _evaluate_formulas(
        snapshot,
        resolved,
        state,
        operation=operation,
        selected_targets=recalculated_targets,
        skipped_targets=frozenset(overrides),
    )
    unresolved = set(recalculated_targets).intersection(state.unresolved_casilla_ids)
    if unresolved:
        _raise_unresolved_recalculation(resolved, state, unresolved, redirected_binding_casillas)


def _raise_unresolved_recalculation(
    resolved: _ResolvedCalculationInputs,
    state: _CalculationState,
    unresolved: AbstractSet[CasillaId],
    redirected_binding_casillas: Mapping[BindingId, tuple[CasillaId, ...]],
) -> NoReturn:
    """Refuse a recalculation that left required formulas unresolved, naming unrecorded bindings."""
    missing_bindings = _unrecorded_bindings_read_by(
        resolved.revision,
        set(state.unresolved_casilla_ids),
        resolved.resolved_unresolved_bindings,
        redirected_binding_casillas,
    )
    if missing_bindings:
        raise RegistryValidationError(
            "amendment recalculation reaches formula(s) whose binding the filing never recorded: "
            f"{', '.join(sorted(missing_bindings))}",
            translated_message="errors.calc.formula_recalculation_binding_unrecorded",
            context={
                "casilla_ids": ", ".join(sorted(unresolved)),
                "binding_ids": ", ".join(sorted(missing_bindings)),
            },
        )
    raise RegistryValidationError(
        f"amendment recalculation has unresolved required formula(s): {', '.join(sorted(unresolved))}",
        translated_message="errors.calc.formula_recalculation_unresolved",
        context={"casilla_ids": ", ".join(sorted(unresolved))},
    )


def _evaluate_formulas(
    snapshot: RegistrySnapshot,
    resolved: _ResolvedCalculationInputs,
    state: _CalculationState,
    *,
    operation: PinnedAuthorityOperation,
    skipped_targets: frozenset[CasillaId] = frozenset(),
    selected_targets: frozenset[CasillaId] | None = None,
) -> None:
    """Evaluate each formula in the graph's dependency order at Decimal precision."""
    with localcontext() as ctx:
        ctx.prec = 28
        for target in formula_evaluation_order(resolved.revision):
            if target in skipped_targets:
                continue
            if selected_targets is not None and target not in selected_targets:
                continue
            state.values.pop(target, None)
            state.computed_provenance.pop(target, None)
            state.unresolved_casilla_ids.discard(target)
            _evaluate_formula_target(snapshot, resolved, state, target, operation=operation)


def _unrecorded_bindings_read_by(
    revision: ModeloRevision,
    targets: AbstractSet[CasillaId],
    unrecorded: AbstractSet[BindingId],
    redirected_binding_casillas: Mapping[BindingId, tuple[CasillaId, ...]],
) -> frozenset[BindingId]:
    """Name the unresolved bindings the formulas of ``targets`` read, directly or through a bound casilla.

    A casilla an output redirect writes counts as bound to the redirected binding too.
    """
    formula_targets = {formula.target_casilla_id for formula in revision.formulas}
    bindings_by_casilla = {
        casilla.id: bound_casilla_binding_ids(casilla)
        for casilla in revision.casillas
        if casilla.id not in formula_targets
    }
    for binding_id, casilla_ids in redirected_binding_casillas.items():
        for casilla_id in casilla_ids:
            if casilla_id not in formula_targets:
                bindings_by_casilla[casilla_id] = (*bindings_by_casilla.get(casilla_id, ()), binding_id)
    named: set[BindingId] = set()
    for formula in revision.formulas:
        if formula.target_casilla_id in targets:
            named.update(_bindings_read_by_expression(formula.expression, bindings_by_casilla))
    return frozenset(named.intersection(unrecorded))


def _bindings_read_by_expression(
    expression: FormulaExpression,
    bindings_by_casilla: Mapping[CasillaId, tuple[BindingId, ...]],
) -> set[BindingId]:
    """Collect the bindings an expression reads directly and through its bound casilla operands."""
    read = set(expression_binding_refs(expression))
    for casilla_id in expression_casilla_refs(expression):
        read.update(bindings_by_casilla.get(casilla_id, ()))
    return read


def _affected_formula_targets(
    revision: ModeloRevision,
    *,
    casilla_ids: frozenset[CasillaId],
    binding_ids: frozenset[BindingId],
) -> frozenset[CasillaId]:
    """Find the formula dependency closure of changed casilla and binding values."""
    affected = set(casilla_ids)
    targets: set[CasillaId] = set()
    for target in formula_evaluation_order(revision):
        formula = next(item for item in revision.formulas if item.target_casilla_id == target)
        if affected.intersection(expression_casilla_refs(formula.expression)) or binding_ids.intersection(
            expression_binding_refs(formula.expression)
        ):
            targets.add(target)
            affected.add(target)
    return frozenset(targets)


def _evaluate_formula_target(
    snapshot: RegistrySnapshot,
    resolved: _ResolvedCalculationInputs,
    state: _CalculationState,
    target: CasillaId,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """Evaluate and record one formula target, including deferred outcomes."""
    formula = state.formulas[target]
    if state.deferred_binding_ids and state.deferred_binding_ids.intersection(
        (*expression_binding_refs(formula.expression), *expression_date_binding_refs(formula.expression))
    ):
        state.unresolved_casilla_ids.add(target)
        return
    operand_refs: list[str] = []
    operand_casilla_refs: list[CasillaId] = []
    operand_values: list[Decimal] = []
    not_applied_for: list[str] = []
    try:
        value = evaluate_expression(
            formula.expression,
            operation=operation,
            values=state.values,
            binding_values=resolved.resolved_bindings,
            parameters=state.parameters,
            date_context=resolved.resolved_date_context,
            relation_values=resolved.resolved_relations,
            unresolved_relation_ids=resolved.resolved_unresolved_relations,
            unresolved_binding_ids=resolved.resolved_unresolved_bindings,
            unresolved_casilla_ids=state.unresolved_casilla_ids,
            operand_refs=operand_refs,
            operand_casilla_refs=operand_casilla_refs,
            operand_values=operand_values,
            enum_binding_values=resolved.resolved_enum_bindings,
            date_binding_values=resolved.resolved_date_bindings,
            boolean_binding_values=resolved.resolved_boolean_bindings,
            filing_year=snapshot.filing_year,
            text_values=state.resolved_text_inputs,
            text_casilla_ids=state.text_casilla_ids,
            record_row_occupancy=resolved.record_row_occupancy,
            not_applied_for=not_applied_for,
        )
    except UnresolvedFormulaOutcomeError as exc:
        state.unresolved_casilla_ids.add(target)
        state.unresolved_outcomes.append(
            RegistryCalculationUnresolvedOutcome(
                casilla_id=target,
                reason=exc.reason,
                formula_id=formula.id,
                op=formula.expression.op or "value",
                operand_refs=tuple(operand_refs),
                operand_casilla_refs=tuple(operand_casilla_refs),
                operand_values=tuple(operand_values),
                legal_refs=tuple(formula.legal_refs),
                source_refs=tuple(formula.source_refs),
                # UnresolvedFormulaOutcomeError.context is always a str-keyed,
                # str-valued mapping (its constructor only accepts
                # Mapping[str, str]); the inherited CadrumoError.context attribute
                # is declared dict[str, object] | None for the general error
                # hierarchy, so re-stringify here rather than narrowing the
                # shared base attribute for every CadrumoError subclass.
                context={key: str(value) for key, value in (exc.context or {}).items()},
            ),
        )
        return
    except UnresolvedFormulaDependencyError:
        state.unresolved_casilla_ids.add(target)
        return
    value = apply_rounding(value, formula.rounding)
    _validate_formula_target_constraint(target, value, formula, state.casillas_by_id)
    state.values[target] = value
    state.computed_provenance[target] = CasillaObservation(
        casilla_id=target,
        value=value,
        formula_id=formula.id,
        op=formula.expression.op or "value",
        operand_refs=tuple(operand_refs),
        operand_casilla_refs=tuple(operand_casilla_refs),
        operand_values=tuple(operand_values),
        legal_refs=formula.legal_refs,
        source_refs=formula.source_refs,
        not_applied_for=tuple(not_applied_for),
    )


def _validate_formula_target_constraint(
    target: CasillaId,
    value: Decimal,
    formula: FormulaDefinition,
    casillas_by_id: Mapping[CasillaId, CasillaDefinition],
) -> None:
    """Refuse a calculated value that violates its registry casilla constraint."""
    target_casilla_def = casillas_by_id.get(target)
    if target_casilla_def is None or target_casilla_def.constraints is None:
        return
    violation = target_casilla_def.constraints.violates(value)
    if violation is not None:
        raise CasillaConstraintViolationError(
            f"casilla {target_casilla_def.number!r} ({target_casilla_def.label}) "
            f"violates declared constraint: {violation}",
            translated_message="errors.calc.casilla_constraint_violation",
            context={
                "casilla_id": target,
                "display_number": target_casilla_def.number,
                "value": str(value),
                "violation": violation,
                "formula_id": formula.id,
                "legal_refs": ",".join(target_casilla_def.constraints.legal_refs),
                "source_refs": ",".join(target_casilla_def.constraints.source_refs),
            },
        )


def _materialise_calculation_result(
    snapshot: RegistrySnapshot,
    resolved: _ResolvedCalculationInputs,
    state: _CalculationState,
) -> RegistryCalculationResult:
    """Project evaluated state into observations and validate provenance links."""
    observations = materialise_observations(
        values=state.values,
        text_values=state.resolved_text_inputs,
        computed_provenance=state.computed_provenance,
        casillas_by_id=state.casillas_by_id,
        absent_by_design_casilla_ids=state.absent_by_design_casilla_ids,
    )
    _validate_operand_casilla_refs(observations, known_casilla_ids=frozenset(state.casillas_by_id))
    return RegistryCalculationResult(
        modelo=snapshot.modelo.id,
        revision=resolved.revision.id,
        observations=observations,
        unresolved_outcomes=tuple(state.unresolved_outcomes),
    )


def _validate_external_value_ids(
    snapshot: RegistrySnapshot,
    *,
    resolved_bindings: Mapping[BindingId, Decimal],
    resolved_relations: Mapping[RelationId, Decimal],
    resolved_unresolved_relations: frozenset[RelationId],
    resolved_unresolved_bindings: frozenset[BindingId],
) -> None:
    revision = snapshot.revision
    binding_ids = {binding.id for binding in revision.bindings}
    relation_ids = {binding.id for binding, _ in relation_prefill_bindings_for_period(revision, period=snapshot.period)}
    reject_unknown_external_values(resolved_bindings, binding_ids, "binding")
    reject_unknown_external_values(resolved_relations, relation_ids, "relation")
    reject_unknown_external_values(
        {relation_id: ZERO for relation_id in resolved_unresolved_relations},
        relation_ids,
        "unresolved_relation",
    )
    reject_unknown_external_values(
        {binding_id: ZERO for binding_id in resolved_unresolved_bindings},
        binding_ids,
        "unresolved_binding",
    )


def _validate_operand_casilla_refs(
    observations: tuple[CasillaObservation, ...],
    *,
    known_casilla_ids: frozenset[CasillaId],
) -> None:
    for observation in observations:
        unknown = sorted(set(observation.operand_casilla_refs).difference(known_casilla_ids))
        if unknown:
            raise RegistryValidationError(
                f"formula provenance for casilla {observation.casilla_id!r} references unknown "
                f"operand casilla ids: {unknown!r}",
                context={
                    "casilla_id": observation.casilla_id,
                    "operand_casilla_refs": ",".join(unknown),
                },
            )
        expected: list[CasillaId] = []
        for ref in observation.operand_refs:
            if ref in known_casilla_ids:
                expected.append(validated_casilla_id(ref, surface="formula operand_ref casilla projection"))
        expected_tuple = tuple(expected)
        if observation.operand_casilla_refs != expected_tuple:
            raise RegistryValidationError(
                f"formula provenance for casilla {observation.casilla_id!r} has ambiguous operand refs: "
                f"operand_refs projects to casillas {expected_tuple!r} but operand_casilla_refs is "
                f"{observation.operand_casilla_refs!r}",
                context={
                    "casilla_id": observation.casilla_id,
                    "expected_operand_casilla_refs": ",".join(expected_tuple),
                    "actual_operand_casilla_refs": ",".join(observation.operand_casilla_refs),
                },
            )
