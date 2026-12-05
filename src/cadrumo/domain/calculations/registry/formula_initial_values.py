"""Initial-value assembly for registry formula evaluation.

The :class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision` declares the
casilla and binding slots that seed
:func:`cadrumo.domain.calculations.registry.formula_runtime.calculate_registry_snapshot`;
materialisation emits
:class:`~cadrumo.domain.calculations.registry.bindings.CasillaObservation` rows carrying
registry provenance.

The numeric channel seeds only numeric casillas. A text-family casilla enters
through the text channel or not at all: with no text value it is absent, and
its absence is carried as the lack of any observation for it -- the same state
the draft, review and export boundaries already read as empty. It is never
seeded with a structural zero, because zero is not a state a text casilla has.

See Also:
    :mod:`cadrumo.domain.calculations.registry.formula_runtime`
        Runtime caller that consumes the initial values and materialised
        observations produced here.
    :mod:`cadrumo.domain.calculations.registry.bindings`
        Binding helpers that resolve bound casilla values and equivalent binding
        groups before provenance materialisation.
    :mod:`cadrumo.domain.calculations.registry.bindings_previous_filing`
        Previous-filing selector model used to decide whether a missing bound
        slot is absent by design for the target period.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from ....core.aggregation import OBSERVATION_BACKED_BINDING_SOURCE_KINDS, BindingSourceKind
from ....core.casilla_id import CasillaId
from ....core.casilla_value_absence import AbsentCasillaReading
from ....core.decimal.constants import ONE, ZERO
from .binding_selector_utils import provider_member
from .binding_targets import bound_casilla_binding_ids, revision_bindings_by_id
from .binding_temporal import SameTargetContext
from .bindings import CasillaObservation, CasillaObservationValueKind, resolve_bound_casilla_binding_value
from .bindings_previous_filing import PreviousFilingProvider
from .casilla_membership import casillas_by_id, text_family_casilla_ids
from .errors import CasillaConstraintViolationError, RegistryValidationError
from .ids import BindingId
from .manual_input_selector import ManualInputProvider
from .schema import BindingDefinition, ModeloRevision
from .schema_base import CasillaDataType
from .schema_input_kind import InputKind
from .schema_surfaces import CasillaDefinition


def materialise_observations(
    *,
    values: Mapping[CasillaId, Decimal],
    text_values: Mapping[CasillaId, str] | None = None,
    computed_provenance: Mapping[CasillaId, CasillaObservation],
    casillas_by_id: Mapping[CasillaId, CasillaDefinition],
    absent_by_design_casilla_ids: frozenset[CasillaId] = frozenset(),
) -> tuple[CasillaObservation, ...]:
    """Project per-casilla runtime state into the canonical observation tuple.

    Each returned
    :class:`~cadrumo.domain.calculations.registry.bindings.CasillaObservation` is either
    preserved from computed provenance or rebuilt from a
    :class:`~cadrumo.domain.calculations.registry.schema_surfaces.CasillaDefinition` legal/source
    reference set.
    """
    resolved_text_values = text_values or {}
    text_casilla_ids = text_family_casilla_ids(casillas_by_id.values())
    materialised: list[CasillaObservation] = []
    for casilla_id in sorted(values.keys() | resolved_text_values.keys()):
        computed = computed_provenance.get(casilla_id)
        if computed is not None:
            _refuse_numeric_text_observation(computed, text_casilla_ids)
            materialised.append(computed)
            continue
        registry_casilla = casillas_by_id.get(casilla_id)
        if registry_casilla is None:
            raise RegistryValidationError(
                f"cannot materialise CasillaObservation for casilla {casilla_id!r}; "
                "missing registry casilla definition would erase legal_refs/source_refs provenance",
            )
        legal_refs = tuple(registry_casilla.legal_refs)
        source_refs = tuple(registry_casilla.source_refs)
        if not legal_refs or not source_refs:
            raise RegistryValidationError(
                f"cannot materialise CasillaObservation for casilla {casilla_id!r}; "
                "registry casilla definition is missing legal_refs/source_refs provenance",
            )
        materialised.append(
            CasillaObservation(
                casilla_id=casilla_id,
                value_kind=(
                    CasillaObservationValueKind.TEXT
                    if casilla_id in resolved_text_values
                    else CasillaObservationValueKind.DECIMAL
                ),
                value=(resolved_text_values[casilla_id] if casilla_id in resolved_text_values else values[casilla_id]),
                legal_refs=legal_refs,
                source_refs=source_refs,
                absent_by_design=casilla_id in absent_by_design_casilla_ids,
            ),
        )
        _refuse_numeric_text_observation(materialised[-1], text_casilla_ids)
    return tuple(materialised)


def _refuse_numeric_text_observation(
    observation: CasillaObservation,
    text_casilla_ids: frozenset[CasillaId],
) -> None:
    """Refuse a numeric observation for a casilla the registry declares as text.

    A text casilla is populated with validated text or absent. A numeric value
    for one can only be a coerced absence -- the structural zero that once
    stood in for "no text" and reached the preview, report and filing file as
    a plausible ``0`` -- or a formula writing a figure into a text box. Both are
    refused here, at the one place every observation is materialised.
    """
    if observation.casilla_id in text_casilla_ids and observation.value_kind == CasillaObservationValueKind.DECIMAL:
        raise RegistryValidationError(
            f"text casilla {observation.casilla_id!r} cannot carry a numeric observation; "
            "a text casilla is either populated with text or absent",
            context={"casilla_id": observation.casilla_id},
        )


@dataclass(frozen=True, slots=True)
class InitialCasillaValues:
    """Seeded casilla state before registry formula evaluation.

    ``values`` holds every numeric casilla that entered with a value, including
    absent-by-design structural zeroes, which ``absent_by_design_casilla_ids``
    names. ``unresolved_casilla_ids`` names bound casillas whose resolver
    reported their binding unresolved and for which no value was supplied: they
    have no value at all, so formulas that read them stay unresolved instead of
    folding the gap into zero.
    """

    values: dict[CasillaId, Decimal]
    absent_by_design_casilla_ids: frozenset[CasillaId]
    unresolved_casilla_ids: frozenset[CasillaId]


def initial_values(
    revision: ModeloRevision,
    inputs: Mapping[CasillaId, Decimal],
    *,
    binding_values: Mapping[BindingId, Decimal],
    target_period: str,
    unresolved_binding_ids: frozenset[BindingId] = frozenset(),
    unresolved_observation_backed_casilla_ids: frozenset[CasillaId] = frozenset(),
    boolean_binding_values: Mapping[BindingId, bool] | None = None,
    redirected_binding_casillas: Mapping[BindingId, tuple[CasillaId, ...]] | None = None,
) -> InitialCasillaValues:
    """Build initial numeric casilla values, absent-by-design and unresolved markers.

    The :class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision` supplies
    :class:`~cadrumo.core.casilla_id.CasillaId` membership, formula
    targets, and :class:`~cadrumo.domain.calculations.registry.ids.BindingId` slots
    before formula evaluation starts. ``unresolved_binding_ids`` are bindings
    whose resolver ran and could not settle a value; a bound casilla fed only by
    such a binding, with no supplied input, is left unresolved. Observation-backed
    casillas remain strict unless their ids are explicitly named in
    ``unresolved_observation_backed_casilla_ids`` by an amendment replay.
    ``boolean_binding_values`` answer a bound yes/no casilla in the record design's
    1/0 encoding; a profile fact nobody stated leaves the box absent rather than no.
    ``redirected_binding_casillas`` names the casillas a binding no casilla binds
    writes through a declared output redirect; such a casilla with no supplied
    input whose binding is unresolved is left unresolved too, never read as zero.
    """
    casillas = casillas_by_id(revision)
    _reject_unknown_inputs(inputs, casillas)
    _reject_non_input_kind_inputs(inputs, casillas, {formula.target_casilla_id for formula in revision.formulas})
    _reject_numeric_inputs_for_text_casillas(inputs, casillas)

    bindings_by_id = revision_bindings_by_id(revision)
    _reject_smuggled_previous_filing_inputs(
        inputs,
        casillas=casillas,
        bindings_by_id=bindings_by_id,
        binding_values=binding_values,
    )
    _reject_inconsistent_previous_filing_projections(
        inputs,
        casillas=casillas,
        bindings_by_id=bindings_by_id,
        binding_values=binding_values,
    )

    _reject_numeric_input_constraint_violations(inputs, casillas)

    return _initial_values_for_casillas(
        revision.casillas,
        inputs=inputs,
        bindings_by_id=bindings_by_id,
        binding_values=binding_values,
        target_period=target_period,
        unresolved_binding_ids=unresolved_binding_ids,
        unresolved_observation_backed_casilla_ids=unresolved_observation_backed_casilla_ids,
        boolean_binding_values=boolean_binding_values or {},
        withheld_redirect_casilla_ids=frozenset(
            casilla_id
            for binding_id, casilla_ids in (redirected_binding_casillas or {}).items()
            if binding_id in unresolved_binding_ids
            for casilla_id in casilla_ids
            if casilla_id not in inputs
        ),
    )


def _reject_numeric_input_constraint_violations(
    inputs: Mapping[CasillaId, Decimal],
    casillas: Mapping[CasillaId, CasillaDefinition],
) -> None:
    """Enforce the selected revision's declared ranges on admitted numeric inputs."""
    for casilla_id, value in inputs.items():
        casilla = casillas[casilla_id]
        constraints = casilla.constraints
        if constraints is None:
            continue
        violation = constraints.violates(value)
        if violation is not None:
            raise CasillaConstraintViolationError(
                f"input casilla {casilla.number!r} violates declared constraint: {violation}",
                translated_message="errors.calc.casilla_constraint_violation",
                context={
                    "casilla_id": casilla_id,
                    "display_number": casilla.number,
                    "value": str(value),
                    "violation": violation,
                    "legal_refs": ",".join(constraints.legal_refs),
                    "source_refs": ",".join(constraints.source_refs),
                },
            )


def initial_value_casilla_ids(revision: ModeloRevision) -> frozenset[CasillaId]:
    """Return casilla ids seeded before registry formula evaluation.

    Source-resolution preview passes can use this to distinguish declared or
    bound input slots from values that only exist after the formula engine runs.
    It is intentionally descriptive only; computed casillas still cannot be
    supplied through the input channel. ``revision`` is the compiled
    :class:`ModeloRevision` whose casillas are scanned for their declared
    ``input_kind``.
    """
    return frozenset(
        casilla.id
        for casilla in revision.casillas
        if casilla.input_kind not in {InputKind.COMPUTED, InputKind.PROJECTION_ONLY}
    )


def binding_values_with_absent_by_design_defaults(
    revision: ModeloRevision,
    binding_values: Mapping[BindingId, Decimal],
    *,
    target_period: str,
) -> dict[BindingId, Decimal]:
    """Add structural zeroes for absent-by-design binding slots.

    The :class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision` binding
    declarations are inspected through
    :class:`~cadrumo.domain.calculations.registry.schema.BindingDefinition` so
    previous-filing and relation-prefill slots can default only when the
    selected target period has no required source period.
    """
    resolved = dict(binding_values)
    equivalent_groups_by_binding = _equivalent_binding_groups(revision)
    for binding in revision.bindings:
        if _can_default_absent_binding(
            binding,
            resolved=resolved,
            equivalent_groups_by_binding=equivalent_groups_by_binding,
            target_period=target_period,
        ):
            resolved[binding.id] = ZERO
    return resolved


def _equivalent_binding_groups(
    revision: ModeloRevision,
) -> dict[BindingId, tuple[BindingId, ...]]:
    """Index each bound binding id by its casilla's equivalent binding group."""
    groups_by_binding: dict[BindingId, tuple[BindingId, ...]] = {}
    for casilla in revision.casillas:
        if casilla.input_kind != InputKind.BOUND:
            continue
        group = bound_casilla_binding_ids(casilla)
        for binding_id in group:
            groups_by_binding[binding_id] = group
    return groups_by_binding


def _can_default_absent_binding(
    binding: BindingDefinition,
    *,
    resolved: Mapping[BindingId, Decimal],
    equivalent_groups_by_binding: Mapping[BindingId, tuple[BindingId, ...]],
    target_period: str,
) -> bool:
    """Return whether ``binding`` may receive an absent-by-design zero."""
    if binding.id in resolved:
        return False
    equivalent_group = equivalent_groups_by_binding.get(binding.id, (binding.id,))
    if any(equivalent_id in resolved for equivalent_id in equivalent_group if equivalent_id != binding.id):
        return False
    return binding_is_absent_by_design(binding, target_period=target_period)


def _reject_unknown_inputs(
    inputs: Mapping[CasillaId, Decimal],
    casillas: Mapping[CasillaId, CasillaDefinition],
) -> None:
    """Reject supplied :class:`~cadrumo.core.casilla_id.CasillaId` keys."""
    unknown = sorted(set(inputs).difference(casillas))
    if unknown:
        raise RegistryValidationError.for_unknown_input_casilla_ids(casilla_ids=unknown)


def _reject_numeric_inputs_for_text_casillas(
    inputs: Mapping[CasillaId, Decimal],
    casillas: Mapping[CasillaId, CasillaDefinition],
) -> None:
    """Refuse a numeric input addressed to a casilla the registry declares as text.

    Text reaches the calculation only through the text channel. Accepting a
    number here would either drop it unseen or let it stand for text, so the
    caller is refused and must route the value by the casilla's declared type.
    """
    text_casilla_ids = text_family_casilla_ids(casillas.values())
    misrouted = sorted(casilla_id for casilla_id in inputs if casilla_id in text_casilla_ids)
    if misrouted:
        raise RegistryValidationError(
            f"text casillas cannot be supplied as numeric inputs: {misrouted!r}",
            context={"casilla_ids": ",".join(misrouted)},
        )


def _reject_non_input_kind_inputs(
    inputs: Mapping[CasillaId, Decimal],
    casillas: Mapping[CasillaId, CasillaDefinition],
    formula_targets: set[CasillaId],
) -> None:
    """Reject caller values for computed and projection-only registry casillas."""
    computed = sorted(
        casilla_id
        for casilla_id in inputs
        if casillas[casilla_id].input_kind == InputKind.COMPUTED or casilla_id in formula_targets
    )
    if computed:
        raise RegistryValidationError(
            f"computed registry casillas cannot be supplied as inputs: {computed!r}",
            translated_message="errors.calc.computed_supplied_as_input",
            context={"casilla_ids": ",".join(computed)},
        )
    projection_only = sorted(
        casilla_id for casilla_id in inputs if casillas[casilla_id].input_kind == InputKind.PROJECTION_ONLY
    )
    if projection_only:
        raise RegistryValidationError(
            "projection-only registry casillas cannot be supplied as inputs; "
            f"their canonical typed row projection owns the values: {projection_only!r}",
        )


# Observation-backed slot sources: a bound casilla whose binding carries one of
# these sources materialises its value into ``binding_values`` (the
# previous-filing carry resolver or, since the relation became canonical for
# cross-modelo fold-ins, the relation prefill resolver). Both feed the bound
# casilla through the binding_values channel and obey the same
# source-of-truth / projection-consistency invariants below.
#
# The set itself is the canonical one in ``core``. It was previously restated
# here as raw strings, which compared through a ``str()`` coercion and would
# have survived a token rename silently.
_OBSERVATION_BACKED_SLOT_SOURCES = OBSERVATION_BACKED_BINDING_SOURCE_KINDS


def _observation_backed_bindings_for_bound_casilla(
    casilla: CasillaDefinition,
    bindings_by_id: Mapping[BindingId, BindingDefinition],
) -> tuple[BindingDefinition, ...]:
    """Return bound :class:`~cadrumo.domain.calculations.registry.schema.BindingDefinition` slots."""
    if casilla.input_kind != InputKind.BOUND:
        return ()
    return tuple(
        binding
        for binding_id in bound_casilla_binding_ids(casilla)
        if (binding := bindings_by_id.get(binding_id)) is not None
        and binding.source in _OBSERVATION_BACKED_SLOT_SOURCES
    )


def _reject_smuggled_previous_filing_inputs(
    inputs: Mapping[CasillaId, Decimal],
    *,
    casillas: Mapping[CasillaId, CasillaDefinition],
    bindings_by_id: Mapping[BindingId, BindingDefinition],
    binding_values: Mapping[BindingId, Decimal],
) -> None:
    """Require observation-backed bound casillas to enter through bindings."""
    smuggled_previous_filing_bound = sorted(
        casilla_id
        for casilla_id in inputs
        if _observation_backed_bindings_for_bound_casilla(casillas[casilla_id], bindings_by_id)
        and not any(binding_id in binding_values for binding_id in bound_casilla_binding_ids(casillas[casilla_id]))
    )
    if smuggled_previous_filing_bound:
        raise RegistryValidationError(
            "observation-backed bound registry casillas cannot be supplied via inputs "
            "without a matching binding_values entry; the available bound-input "
            "projection must include the binding value as the "
            f"source of truth: {smuggled_previous_filing_bound!r}",
            translated_message="errors.calc.bound_input_smuggled_without_binding_value",
            context={"casilla_ids": ",".join(smuggled_previous_filing_bound)},
        )


def _reject_inconsistent_previous_filing_projections(
    inputs: Mapping[CasillaId, Decimal],
    *,
    casillas: Mapping[CasillaId, CasillaDefinition],
    bindings_by_id: Mapping[BindingId, BindingDefinition],
    binding_values: Mapping[BindingId, Decimal],
) -> None:
    """Reject mismatches between input projections and binding source values."""
    inconsistent: list[tuple[str, str]] = []
    for casilla_id, input_value in inputs.items():
        casilla = casillas[casilla_id]
        if not _observation_backed_bindings_for_bound_casilla(casilla, bindings_by_id):
            continue
        binding_value, present_binding_ids = resolve_bound_casilla_binding_value(casilla, binding_values)
        if binding_value is None:
            continue
        if input_value != binding_value:
            inconsistent.append(
                (
                    casilla_id,
                    f"casilla {casilla_id!r}: inputs={input_value!r} vs "
                    f"binding_values[{present_binding_ids!r}]={binding_value!r}",
                ),
            )
    if inconsistent:
        raise RegistryValidationError(
            "observation-backed bound casilla projection is inconsistent between "
            "inputs and binding_values; the binding_values entry is the source "
            "of truth and the inputs projection must match it: " + "; ".join(message for _, message in inconsistent),
            translated_message="errors.calc.bound_projection_inconsistent",
            context={"casilla_ids": ",".join(casilla_id for casilla_id, _ in inconsistent)},
        )


def _initial_values_for_casillas(
    casillas: tuple[CasillaDefinition, ...],
    *,
    inputs: Mapping[CasillaId, Decimal],
    bindings_by_id: Mapping[BindingId, BindingDefinition],
    binding_values: Mapping[BindingId, Decimal],
    target_period: str,
    unresolved_binding_ids: frozenset[BindingId],
    unresolved_observation_backed_casilla_ids: frozenset[CasillaId],
    boolean_binding_values: Mapping[BindingId, bool],
    withheld_redirect_casilla_ids: frozenset[CasillaId],
) -> InitialCasillaValues:
    """Build initial values for non-computed registry casilla definitions."""
    values: dict[CasillaId, Decimal] = {}
    absent_by_design: set[CasillaId] = set()
    unresolved: set[CasillaId] = set()
    text_casilla_ids = text_family_casilla_ids(casillas)
    for casilla in casillas:
        if casilla.input_kind in {InputKind.COMPUTED, InputKind.PROJECTION_ONLY} or casilla.id in text_casilla_ids:
            continue
        if casilla.id in withheld_redirect_casilla_ids or _bound_casilla_is_unresolved(
            casilla,
            inputs=inputs,
            bindings_by_id=bindings_by_id,
            unresolved_binding_ids=unresolved_binding_ids,
            unresolved_observation_backed_casilla_ids=unresolved_observation_backed_casilla_ids,
        ):
            unresolved.add(casilla.id)
            continue
        answer = _bound_boolean_answer(casilla, inputs, bindings_by_id, boolean_binding_values)
        if answer is not None:
            value, absent = answer
            values[casilla.id] = value
            if absent:
                absent_by_design.add(casilla.id)
            continue
        value, absent = _initial_value_for_casilla(
            casilla,
            inputs=inputs,
            bindings_by_id=bindings_by_id,
            binding_values=binding_values,
            target_period=target_period,
        )
        values[casilla.id] = value
        if absent:
            absent_by_design.add(casilla.id)
    return InitialCasillaValues(
        values=values,
        absent_by_design_casilla_ids=frozenset(absent_by_design),
        unresolved_casilla_ids=frozenset(unresolved),
    )


def _bound_casilla_is_unresolved(
    casilla: CasillaDefinition,
    *,
    inputs: Mapping[CasillaId, Decimal],
    bindings_by_id: Mapping[BindingId, BindingDefinition],
    unresolved_binding_ids: frozenset[BindingId],
    unresolved_observation_backed_casilla_ids: frozenset[CasillaId],
) -> bool:
    """Return whether a bound casilla has no value because its resolver could not settle one.

    Ordinary calculations only carry unresolved bindings for casillas fed
    through the input channel. An amendment can explicitly opt an
    observation-backed slot into this unresolved state to preserve a missing
    historical source without turning it into zero. A supplied input always
    wins, so an operator or resolver value is never discarded.
    """
    if casilla.input_kind != InputKind.BOUND or casilla.id in inputs:
        return False
    if (
        _observation_backed_bindings_for_bound_casilla(casilla, bindings_by_id)
        and casilla.id not in unresolved_observation_backed_casilla_ids
    ):
        return False
    return any(binding_id in unresolved_binding_ids for binding_id in bound_casilla_binding_ids(casilla))


def _bound_boolean_answer(
    casilla: CasillaDefinition,
    inputs: Mapping[CasillaId, Decimal],
    bindings_by_id: Mapping[BindingId, BindingDefinition],
    boolean_binding_values: Mapping[BindingId, bool],
) -> tuple[Decimal, bool] | None:
    """Answer a bound yes/no casilla from its profile fact; ``None`` when another route owns it."""
    if casilla.input_kind != InputKind.BOUND or casilla.data_type != CasillaDataType.BOOLEAN or casilla.id in inputs:
        return None
    binding_ids = bound_casilla_binding_ids(casilla)
    for binding_id in binding_ids:
        truth = boolean_binding_values.get(binding_id)
        if truth is not None:
            return (ONE if truth else ZERO), False
    bindings = (bindings_by_id[binding_id] for binding_id in binding_ids)
    if any(binding.source == BindingSourceKind.PROFILE for binding in bindings):
        return ZERO, True
    return None


def _initial_value_for_casilla(
    casilla: CasillaDefinition,
    *,
    inputs: Mapping[CasillaId, Decimal],
    bindings_by_id: Mapping[BindingId, BindingDefinition],
    binding_values: Mapping[BindingId, Decimal],
    target_period: str,
) -> tuple[Decimal, bool]:
    """Resolve one manual or observation-backed initial casilla value."""
    bindings = _observation_backed_bindings_for_bound_casilla(casilla, bindings_by_id)
    if not bindings:
        return _manual_initial_value(casilla, inputs, bindings_by_id, binding_values), False
    value, _present_binding_ids = resolve_bound_casilla_binding_value(casilla, binding_values)
    if value is not None:
        return value, False
    if any(binding_is_absent_by_design(binding, target_period=target_period) for binding in bindings):
        return ZERO, True
    binding_ids = bound_casilla_binding_ids(casilla)
    raise RegistryValidationError(
        f"bound casilla {casilla.id!r} requires resolved value for one of {binding_ids!r}",
        translated_message="errors.calc.bound_casilla_binding_value_missing",
        context={"casilla_id": casilla.id, "binding_id": ",".join(binding_ids)},
    )


def _manual_initial_value(
    casilla: CasillaDefinition,
    inputs: Mapping[CasillaId, Decimal],
    bindings_by_id: Mapping[BindingId, BindingDefinition],
    binding_values: Mapping[BindingId, Decimal],
) -> Decimal:
    """Prefer a supplied input, then the resolved value of a required manual binding."""
    binding = bindings_by_id.get(casilla.binding) if casilla.binding is not None else None
    if (
        binding is not None
        and isinstance(binding.provider, ManualInputProvider)
        and binding.provider.unresolved_when_missing
        and casilla.id not in inputs
        and binding.id in binding_values
    ):
        return binding_values[binding.id]
    return AbsentCasillaReading.UNSUPPLIED_INPUT.read(inputs, casilla.id)


def binding_is_absent_by_design(binding: BindingDefinition, *, target_period: str) -> bool:
    """Decide whether a missing bound slot is structural for ``target_period``."""
    # A relation_prefill slot legitimately blanks when no prior filing exists to
    # fold in (the relation resolver returns no value and the operator fills it
    # by hand). Treat an unresolved relation_prefill slot as absent-by-design
    # rather than raising — the same operator-manual fallback the relation
    # resolver documents.
    if binding.source == BindingSourceKind.RELATION_PREFILL:
        return True
    return previous_filing_has_no_source_period(binding, target_period=target_period)


def previous_filing_has_no_source_period(binding: BindingDefinition, *, target_period: str) -> bool:
    """Whether a period-anchored previous-filing carry names no earlier period to read for ``target_period``.

    The carry then holds nothing by its own definition, a proven zero rather
    than a missing figure: a same-ejercicio quarter span has no earlier quarter
    before the first one, so nothing exists that a filer could state for it.
    """
    if binding.source != BindingSourceKind.PREVIOUS_FILING:
        return False
    try:
        selector = provider_member(binding, PreviousFilingProvider)
    except ValueError:
        return False
    if not _previous_filing_selector_has_period_anchor(selector):
        return False
    return selector.required_period_anchors_for_target(target_period) == ()


def _previous_filing_selector_has_period_anchor(selector: PreviousFilingProvider) -> bool:
    """Check whether a previous-filing selector is anchored to target periods."""
    return not isinstance(selector.temporal, SameTargetContext)
