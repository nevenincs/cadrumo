"""Application-owned profile-sourced Modelo binding resolution.

A registry binding with ``source = "profile"`` carries a value the
operator already entered onto their user profile (tax-residence CCAA,
censo status, declaration type, ...). Without an explicit resolution
step the calculation engine never sees those facts: the operator would
have to re-type, via ``--binding KEY=VALUE``, data the profile already
holds, and a formula that consumes an unsupplied profile binding fails
with ``binding ... has no supplied value``.

This module loads the bucket's :class:`UserProfileRecord`, walks every
``source = "profile"`` binding the :class:`RegistrySnapshot` revision declares,
and projects the matching profile fact into the correct engine channel.
The resolved bindings use :class:`ProfileSchemaDefinition` and
:class:`UserProfileFactValue` to translate raw facts.

The :class:`ModeloRevision` on that snapshot is also what decides whether a
derived-fact injector runs at all: the injectors are gated on the revision
declaring a binding that consumes their output, so extending coverage to a
new filing year is registry work rather than a code edit.

Channel selection is the load-bearing decision. The registry runtime
resolves profile bindings through four engine channels:
``date_binding_values`` for date operands, ``enum_binding_values`` for
dispatch keys and calculation-only text inputs, ``boolean_binding_values`` for truth values, and
Decimal-valued ``binding_values`` for numeric operands. The boolean channel
is selected from the binding's OWN declared value contract
(``value.channel = "boolean"``), never from the Python type of the fact that
turned up: a truth value routed by type would follow whatever the profile
happened to store, which is how a yes/no fact came to be labelled as currency.
The remaining three are determined by the consumer shape:
:func:`expression_date_binding_refs` finds date operands,
:func:`enum_consumed_binding_ids` finds enum dispatch operands, and
formula-consumed or bound numeric casillas use the Decimal channel. A
calculation-only typed enum also uses the enum channel. Profile bindings
that only populate identity or export-layout fields are intentionally left
out of the calculation source mesh.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from pydantic import BaseModel

from ...core.aggregation import BindingSourceKind, CalculationSourceLineageRole
from ...core.external_constants import UTF_8_ENCODING
from ...core.hashing import prefixed_digest
from ...domain.calculations.registry.binding_selector_utils import selector_as_dict
from ...domain.calculations.registry.binding_terminal_origin import TerminalOriginClass
from ...domain.calculations.registry.binding_value_contract import BindingValueChannel
from ...domain.calculations.registry.ids import BindingId
from ...domain.calculations.registry.profile_bindings import ProfileProvider
from ...domain.calculations.registry.runtime_graph import (
    enum_consumed_binding_ids,
    expression_binding_refs,
    expression_date_binding_refs,
)
from ...domain.calculations.registry.schema import BindingDefinition, RegistrySnapshot
from ...domain.calculations.registry.schema_base import NUMERIC_CASILLA_DATA_TYPES, CasillaDataType
from ...domain.calculations.registry.schema_formula import FormulaExpression
from ...domain.modelos.calculation_revision_sources import CalculationNoteFact, CalculationNoteSentence
from ...domain.modelos.profile_read_fingerprint import (
    ProfileReadFingerprint,
    ProfileReadSource,
    profile_read_fingerprint,
)
from ...domain.user_profile.errors import ProfileNotFoundError
from ...domain.user_profile.registry_contract import profile_binding_selectors
from ...domain.user_profile.schema import ProfileSchemaDefinition, derived_selector_for_path
from ...domain.user_profile.values import UserProfileFactValue, UserProfileRecord
from ..aggregation.source_mesh import (
    CalculationSourceDiagnostic,
    CalculationSourceProvenance,
    CalculationSourceResolution,
)
from ..user_profile.projections import profile_fact_index, taxpayer_projection_read_fingerprint
from .autonomic_deduccion_dispatch import inject_autonomic_deduccion_facts
from .printed_boxes import first_printed_dependent, printed_boxes
from .profile_binding_refusal_doors import binding_contract_defect_verdict, profile_fact_value_refused_verdict
from .profile_derived_facts import (
    DESCENDANT_GROUP_PATH,
    DESCENDANT_MINIMUM_NOT_COMPUTED_REASON,
    INCOME_FAMILY_EXCLUDED_BINDING_PREFIX,
    ProfileBindingResolutionError,
    declared_profile_selectors,
    family_fact_context,
    inject_derived_activity_tipo_clave_fact,
    inject_derived_anualidades_eligibility_facts,
    inject_derived_cash_election_fact,
    inject_derived_estimation_modality_fact,
    inject_derived_incremento_guarderia_facts,
    inject_derived_marriage_facts,
    inject_derived_minimo_descendientes_facts,
    inject_derived_state_attribution_facts,
    inject_ordinary_work_maritime_facts,
    profile_declares_economic_activity,
    profile_excludes_income_family,
)
from .profile_maternidad_meses import inject_derived_deduccion_maternidad_facts
from .profile_minimo_ascendientes import inject_derived_minimo_ascendientes_facts
from .profile_read_recording import RecordingFactIndex, absent_profile_read_fingerprint, redigest_profile_reads
from .profile_row_binding import profile_row_bindings, resolve_profile_row_values

_BOUND_CHANNEL_CASILLA_DATA_TYPES = NUMERIC_CASILLA_DATA_TYPES | {CasillaDataType.BOOLEAN}
_PROFILE_RESOLVER_ID = "profile"
_PROFILE_OWNED_SOURCES: tuple[BindingSourceKind, ...] = (BindingSourceKind.PROFILE,)
_READS_NOTHING = profile_read_fingerprint(profile_present=True, entries=())
"""A revision whose registry selects no profile binding reads no fact, so no edit moves it."""


if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation


# Marital-status code sets, derived from the enum and the registry rather than restated.
#
# Every predicate below reads ``renta_taxpayer.marital_status``, which the
# profile schema constrains to the codes of :class:`RentaMaritalStatus` -- the
# AEAT ECIVIL filing code. These sets previously also carried word forms
# (``"casado"``, ``"pareja_hecho_registrada"``, ...) belonging to
# :class:`SituacionFamiliar`, a DIFFERENT taxonomy stored at a different field
# (``renta_family.situacion_familiar``). Those words could never match a value
# this field can hold, so they were dead -- and worse than dead: a test passing
# a word form straight to an injector matched on the dead half while every real
# filer took the code half, so dropping a CODE from the set regressed
# production and failed nothing. Measured: removing the partnership code left the word form
# answering True while the code form flipped to False.
#
# Deriving them from the enum removes the foreign vocabulary by construction
# and makes a future divergence a type error rather than a silent miss.
#
# SOURCE CHOICE, deliberate. The Art. 61 norma 1a conjunta question is an
# Art. 82.1 question, and :class:`SituacionFamiliar` is the canonical Art. 82
# authority. This still reads the ECIVIL code because both fields are
# ``required = false`` and are asked side by side in the same setup walk, so
# neither is more reliably populated -- while switching would silently drop the
# prorrata for any profile carrying only the ECIVIL code, which is the
# OVER-granting direction. If the source is ever moved, note that
# ``SituacionFamiliar`` distinguishes registered from unregistered pareja de
# hecho and Art. 82.1.2a is registration-agnostic, so BOTH must count as
# partnered; treating only the registered form as partnered would over-grant
# for an unregistered couple.
_ECONOMIC_ACTIVITY_PREDICATE_BINDING_SUFFIX = "-profile-has-economic-activity"


def _profile_record_fingerprint(profile_record: object | None) -> str | None:
    """Return a stable provenance fingerprint for the loaded profile record."""
    if profile_record is None:
        return None
    payload = profile_record.model_dump_json() if isinstance(profile_record, BaseModel) else repr(profile_record)
    return prefixed_digest(payload.encode(UTF_8_ENCODING))


def _decimal_value(binding_id: BindingId, value: object) -> Decimal:
    # Boolean-typed profile facts arrive as Python ``bool`` now that
    # ``profile_fact_index`` preserves the typed value. ``bool`` is a
    # subclass of ``int``, so ``isinstance(value, bool)`` must be tested
    # before ``isinstance(value, (int, Decimal))`` to avoid the ``1``/``0``
    # integer path silently accepting booleans.
    if isinstance(value, bool):
        return Decimal("1") if value else Decimal("0")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    raise ProfileBindingResolutionError(
        f"profile fact for Decimal-channel binding {binding_id!r} is not decimal-compatible; "
        f"got value type {type(value).__name__!r}. The registry consumes this binding as a "
        f"numeric operand; the profile fact must carry a numeric value",
        translated_message="application.modelo.profile_binding.errors.decimal_value_type_invalid",
        context={"binding_id": binding_id, "value_type": type(value).__name__},
        precondition_verdict=profile_fact_value_refused_verdict(
            "decimal_value_type", {"binding_id": binding_id, "value_type": type(value).__name__}
        ),
    )


def _boolean_value(binding_id: BindingId, value: object) -> bool:
    """Return the truth value for a boolean-contract binding, or refuse.

    Deliberately narrow: only a real :class:`bool` satisfies a boolean value
    contract. A ``Decimal("1")`` is accepted nowhere here, because accepting it
    is the coercion this channel exists to remove -- ``Decimal("1") == True`` in
    Python, so a permissive reading would make the two encodings
    indistinguishable again at exactly the boundary meant to tell them apart.
    """
    if isinstance(value, bool):
        return value
    raise ProfileBindingResolutionError(
        f"profile fact for boolean-channel binding {binding_id!r} is not a boolean; "
        f"got value type {type(value).__name__!r}. The registry declares this binding's "
        f"value contract as boolean; a numeric stand-in for a truth value is refused "
        f"rather than coerced",
        translated_message="application.modelo.profile_binding.errors.boolean_value_type_invalid",
        context={"binding_id": binding_id, "value_type": type(value).__name__},
        precondition_verdict=profile_fact_value_refused_verdict(
            "boolean_value_type", {"binding_id": binding_id, "value_type": type(value).__name__}
        ),
    )


@dataclass(slots=True)
class _ResolvedBindingChannels:
    """Mutable accumulator for the four engine channels a profile binding routes into.

    The Decimal channel carries numeric operands, the enum channel carries
    string dispatch keys, the date channel carries date-typed facts, and the
    boolean channel carries truth values. Object identity of the four dicts is
    preserved across the resolution loop so :func:`_route_resolved_binding`
    mutates the same accumulator in place.
    """

    decimal_values: dict[BindingId, Decimal] = dataclass_field(default_factory=dict)
    enum_values: dict[BindingId, str] = dataclass_field(default_factory=dict)
    date_values: dict[BindingId, date] = dataclass_field(default_factory=dict)
    boolean_values: dict[BindingId, bool] = dataclass_field(default_factory=dict)


def _route_resolved_binding(
    binding_id: BindingId,
    value: UserProfileFactValue,
    *,
    is_date_channel: bool,
    is_enum_channel: bool,
    is_text_input_channel: bool,
    declared_channel: BindingValueChannel,
    channels: _ResolvedBindingChannels,
) -> None:
    """Route one resolved profile fact into its engine channel on ``channels``.

    The binding's AUTHORED value contract decides the transport, for every
    channel. That is the only authority that can be right about a binding whose
    consumers have not been written yet, or whose consumer disappeared: a
    declared date binding with no ``age_at_year_end`` op still holds a date, and
    inferring its transport from the formulas that happen to read it made the
    contract a function of downstream code rather than of the declaration.

    The consumer shape is retained as a CROSS-CHECK rather than dropped. A
    binding a formula consumes as a date operand while declaring some other
    contract is a declaration that disagrees with its own use, and resolving it
    on either channel would silently pick a winner between two authorities; it
    is refused instead. Measured across the bundled registry when this routing
    landed, exactly two declarations disagreed -- a birth date declared ``text``
    and an ISO country code declared ``money`` -- and both were corrected at the
    declaration rather than absorbed here.

    The caller has already skipped ``None`` (absent) facts.
    """
    _reject_channel_declaration_conflict(
        binding_id,
        declared_channel=declared_channel,
        is_date_channel=is_date_channel,
        is_enum_channel=is_enum_channel,
    )
    if declared_channel is BindingValueChannel.DATE:
        # Date-channel bindings carry date-typed facts (e.g. birth_date)
        # consumed by the age_at_year_end op. They must not be projected
        # through the Decimal, enum, or boolean channels.
        if not isinstance(value, date):
            raise ProfileBindingResolutionError(
                f"profile fact for date-channel binding {binding_id!r} must be a date, got {type(value).__name__!r}",
                translated_message="application.modelo.profile_binding.errors.date_value_type_invalid",
                context={"binding_id": binding_id, "value_type": type(value).__name__},
                precondition_verdict=profile_fact_value_refused_verdict(
                    "date_value_type", {"binding_id": binding_id, "value_type": type(value).__name__}
                ),
            )
        channels.date_values[binding_id] = value
        return
    if declared_channel is BindingValueChannel.BOOLEAN:
        channels.boolean_values[binding_id] = _boolean_value(binding_id, value)
        return
    if declared_channel is BindingValueChannel.ENUM or is_enum_channel or is_text_input_channel:
        # Boolean-typed facts must never reach the enum dispatch channel --
        # enum dispatch keys are string category codes, not yes/no flags.
        # A bool here signals a mis-wired registry binding; refuse early
        # rather than letting the engine silently mismatch the dispatch table.
        if isinstance(value, bool):
            raise ProfileBindingResolutionError(
                f"profile fact for enum-channel binding {binding_id!r} resolved to a boolean "
                f"({value!r}); boolean facts are not valid enum dispatch keys",
                translated_message="application.modelo.profile_binding.errors.enum_boolean_invalid",
                context={"binding_id": binding_id, "value_type": "bool"},
                precondition_verdict=binding_contract_defect_verdict(
                    "enum_dispatch_key_type", {"binding_id": binding_id, "value_type": "bool"}
                ),
            )
        # Unaddressed profile TEXT inputs use the existing string channel.
        # Dictionary/XSD-addressed numeric controls retain their established
        # calculation shaping; their export text is resolved separately.
        channels.enum_values[binding_id] = str(value)
        return
    if isinstance(value, bool):
        # A truth value for a contract that is not boolean. Folding it onto the
        # Decimal channel is how "no" became the number zero: the resulting
        # figure is a filing-grade amount the fact never asserted.
        raise ProfileBindingResolutionError(
            f"profile fact for binding {binding_id!r} is a boolean but the binding declares the "
            f"{declared_channel.value!r} value channel; a truth value is not a "
            f"{declared_channel.value} quantity and is refused rather than coerced",
            translated_message="application.modelo.profile_binding.errors.boolean_value_channel_mismatch",
            context={"binding_id": binding_id, "declared_channel": declared_channel.value},
            precondition_verdict=profile_fact_value_refused_verdict(
                "boolean_value_channel", {"binding_id": binding_id, "declared_channel": declared_channel.value}
            ),
        )
    # The resolver projects profile facts into engine channels; it does not
    # invent values the operator never supplied. Per-verb baselines own the
    # "operator declared nothing" semantics for each call site, because the
    # right default differs per verb (single-filer for projection vs.
    # explicit operator entry for work_calculate). The classifier discovered
    # 9 of 12 M100 profile bindings are core inputs whose zero-default
    # corrupts the calculation, not optional levers -- a blanket
    # resolver-side zero is structurally wrong.
    channels.decimal_values[binding_id] = _decimal_value(binding_id, value)


def _reject_channel_declaration_conflict(
    binding_id: BindingId,
    *,
    declared_channel: BindingValueChannel,
    is_date_channel: bool,
    is_enum_channel: bool,
) -> None:
    """Refuse a binding whose consuming formula contradicts its declared contract.

    The cross-check that keeps declared-channel routing honest. Without it,
    moving the authority to the declaration would convert a disagreement into
    silence: a birth date declared ``text`` would simply resolve as text and the
    ``age_at_year_end`` op would then report a missing date binding, blaming the
    profile for a declaration defect.

    The enum direction is asymmetric on purpose. A declared ENUM binding with no
    enum-dispatch consumer is legal -- a calculation-only typed enum, or a
    dispatch key whose consumer lives on another revision -- so only the reverse
    (consumed as enum, declared as something else) is a contradiction.
    """
    if is_date_channel and declared_channel is not BindingValueChannel.DATE:
        raise ProfileBindingResolutionError(
            f"binding {binding_id!r} is consumed as a date operand but declares the "
            f"{declared_channel.value!r} value channel; correct the binding's value contract "
            f"rather than resolving it on a channel its declaration does not name",
            translated_message="application.modelo.profile_binding.errors.channel_declaration_conflict",
            context={"binding_id": binding_id, "declared_channel": declared_channel.value, "consumer_channel": "date"},
            precondition_verdict=binding_contract_defect_verdict(
                "channel_declaration",
                {"binding_id": binding_id, "declared_channel": declared_channel.value, "consumer_channel": "date"},
            ),
        )
    if is_enum_channel and declared_channel not in {BindingValueChannel.ENUM, BindingValueChannel.TEXT}:
        raise ProfileBindingResolutionError(
            f"binding {binding_id!r} is consumed as an enum dispatch key but declares the "
            f"{declared_channel.value!r} value channel; correct the binding's value contract "
            f"rather than resolving it on a channel its declaration does not name",
            translated_message="application.modelo.profile_binding.errors.channel_declaration_conflict",
            context={"binding_id": binding_id, "declared_channel": declared_channel.value, "consumer_channel": "enum"},
            precondition_verdict=binding_contract_defect_verdict(
                "channel_declaration",
                {"binding_id": binding_id, "declared_channel": declared_channel.value, "consumer_channel": "enum"},
            ),
        )


@dataclass(frozen=True, slots=True)
class _ProfileBindingSelection:
    """Profile bindings the source mesh must resolve, plus the date-consumed set."""

    bindings: tuple[BindingDefinition, ...]
    formula_date_consumed: frozenset[BindingId]


@dataclass(frozen=True, slots=True)
class _ProfileFacts:
    """The bucket's resolved profile fact index plus its record fingerprint."""

    fact_index: RecordingFactIndex
    """The index every resolution step reads, recording each read for the revision's profile-read fingerprint."""
    fingerprint: str | None
    decided_derived_paths: frozenset[str] = frozenset()
    """Derived paths an injector decided, including those it decided to leave absent."""
    withheld_derived_paths: frozenset[str] = frozenset()
    """Derived paths withheld because a household row leaves a deciding fact unstated."""
    diagnostics: tuple[CalculationSourceDiagnostic, ...] = ()
    """Diagnostics the injectors raised while deciding their paths, naming the facts behind each withheld path."""


def _is_calculation_only_profile_binding(binding: BindingDefinition) -> bool:
    provider = binding.provider
    if not isinstance(provider, ProfileProvider):
        return False
    return not any((provider.xsd_path, provider.xsd_attribute, provider.dictionary_field))


def _is_relevant_profile_binding(
    binding: BindingDefinition,
    *,
    formula_consumed: set[BindingId],
    formula_date_consumed: set[BindingId],
    bound_casilla_binding_ids: set[BindingId],
) -> bool:
    return binding.source == BindingSourceKind.PROFILE and (
        binding.id in formula_consumed
        or binding.id in formula_date_consumed
        or binding.id in bound_casilla_binding_ids
        or _is_calculation_only_profile_binding(binding)
    )


def _select_profile_bindings(snapshot: RegistrySnapshot) -> _ProfileBindingSelection:
    """Select the ``source = "profile"`` bindings the source mesh must resolve.

    A profile binding matters to the calculation source mesh when a formula
    consumes it, when it feeds a ``bound`` numeric or yes/no input casilla (e.g.
    M303 casilla 65), or when it is a calculation-only selector. The latter has no
    XSD/dictionary export address: M202's INCN applicability fact and M036's
    censo event are registry-owned profile inputs even though neither is read
    by a numeric formula. Identity/export-layout bindings (NIF, display name,
    and similar) retain an export address and must not be pushed through a
    calculation channel: a bound text casilla reads them through
    :func:`~application.modelo.profile_export_binding.resolve_profile_text_casilla_inputs`.
    """
    formula_consumed: set[BindingId] = set()
    formula_date_consumed: set[BindingId] = set()
    for formula in snapshot.revision.formulas:
        formula_consumed.update(expression_binding_refs(formula.expression))
        formula_date_consumed.update(expression_date_binding_refs(formula.expression))
    bound_casilla_binding_ids: set[BindingId] = {
        casilla.binding
        for casilla in snapshot.revision.casillas
        if casilla.binding is not None and casilla.data_type in _BOUND_CHANNEL_CASILLA_DATA_TYPES
    }
    bindings = tuple(
        binding
        for binding in snapshot.revision.bindings
        if _is_relevant_profile_binding(
            binding,
            formula_consumed=formula_consumed,
            formula_date_consumed=formula_date_consumed,
            bound_casilla_binding_ids=bound_casilla_binding_ids,
        )
    )
    return _ProfileBindingSelection(bindings=bindings, formula_date_consumed=frozenset(formula_date_consumed))


def _stored_profile_record(bucket_id: str, *, operation: PinnedAuthorityOperation) -> object | None:
    """Load the bucket's stored profile record, or ``None`` when it has none."""
    from ..user_profile.profile_record_repository import ProfileRecordRepository

    try:
        return ProfileRecordRepository.for_current_session(
            bucket_id,
            profile_decode_context=operation.profile_decode_context(),
        ).load(bucket_id)
    except ProfileNotFoundError:
        return None


def _load_profile_facts(
    snapshot: RegistrySnapshot,
    *,
    bucket_id: str,
    profile_record: object | None,
    schema: ProfileSchemaDefinition | None,
    selected_bindings: tuple[BindingDefinition, ...],
    operation: PinnedAuthorityOperation,
) -> _ProfileFacts | None:
    """Load and derive the bucket's profile fact index, or ``None`` when absent."""
    record = profile_record if profile_record is not None else _stored_profile_record(bucket_id, operation=operation)
    if record is None:
        return None
    profile_record_fingerprint = _profile_record_fingerprint(record)
    if schema is None:
        schema = operation.profile_schema()
    resolved_schema = schema
    fact_index = RecordingFactIndex(profile_fact_index(record, resolved_schema))
    family_context = family_fact_context(snapshot, operation=operation)
    inject_derived_marriage_facts(fact_index, snapshot.filing_year, authority=operation)
    inject_ordinary_work_maritime_facts(fact_index)
    decided_derived_paths = frozenset(
        (
            *inject_derived_cash_election_fact(fact_index, record, snapshot.filing_year, operation=operation),
            *inject_derived_estimation_modality_fact(fact_index, operation=operation),
            *inject_derived_activity_tipo_clave_fact(fact_index),
        )
    )
    declared_selectors = declared_profile_selectors(snapshot.revision)
    inject_derived_anualidades_eligibility_facts(
        fact_index,
        snapshot,
        context=family_context,
        operation=operation,
    )
    descendientes_withheld = inject_derived_minimo_descendientes_facts(
        fact_index,
        snapshot,
        context=family_context,
        operation=operation,
    )
    inject_derived_deduccion_maternidad_facts(
        fact_index,
        snapshot,
        declared_selectors,
        context=family_context,
        operation=operation,
    )
    ascendientes = inject_derived_minimo_ascendientes_facts(
        fact_index,
        snapshot,
        declared_selectors,
        context=family_context,
        bucket_id=bucket_id,
    )
    autonomicas = inject_autonomic_deduccion_facts(
        fact_index, snapshot, schema=resolved_schema, context=family_context, bucket_id=bucket_id, authority=operation
    )
    inject_derived_incremento_guarderia_facts(
        fact_index,
        snapshot,
        declared_selectors,
        context=family_context,
        operation=operation,
    )
    if "tax_residence.state_attribution_ratio" in {
        selector for binding in selected_bindings for selector in profile_binding_selectors(binding.provider)
    }:
        inject_derived_state_attribution_facts(
            fact_index,
            effective_date=date(snapshot.filing_year, 1, 1),
            operation=operation,
        )
    return _ProfileFacts(
        fact_index=fact_index,
        fingerprint=profile_record_fingerprint,
        decided_derived_paths=(
            decided_derived_paths | descendientes_withheld | ascendientes.withheld_paths | autonomicas.decided_paths
        ),
        withheld_derived_paths=descendientes_withheld | ascendientes.withheld_paths | autonomicas.withheld_paths,
        # A deducción resting on the mínimo owes the facts the mínimo owes, so one note serves both.
        diagnostics=(
            *_unstated_household_diagnostics(
                snapshot, selected_bindings, descendientes_withheld, group=DESCENDANT_GROUP_PATH, bucket_id=bucket_id
            ),
            *ascendientes.diagnostics,
            *(note for note in autonomicas.diagnostics if note not in ascendientes.diagnostics),
        ),
    )


def _unstated_household_diagnostics(
    snapshot: RegistrySnapshot,
    bindings: tuple[BindingDefinition, ...],
    withheld: frozenset[str],
    *,
    group: str,
    bucket_id: str,
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Name the household group a withheld derived fact waits on, once per binding it leaves without a value.

    The note names the group, not the derived path, so the filer is sent to the
    place in the profile where the group's people, or that there are none, are stated.
    It withholds nothing: the calculation goes ahead without the minimum and says so.
    """
    if not withheld:
        return ()
    diagnostics: list[CalculationSourceDiagnostic] = []
    for binding in bindings:
        if not withheld.intersection(profile_binding_selectors(binding.provider)):
            continue
        box = first_printed_dependent(snapshot, binding.id)
        diagnostics.append(
            CalculationSourceDiagnostic(
                reason=DESCENDANT_MINIMUM_NOT_COMPUTED_REASON,
                source_kind=BindingSourceKind.PROFILE.value,
                resolver_id=_PROFILE_RESOLVER_ID,
                binding_id=binding.id,
                casilla_id=box,
                source_ref=f"profile:{bucket_id}:rows:{group}",
                message=(
                    f"the profile states neither a row of {group!r} nor that there is none; the minimum "
                    "is left out of the result until the filer states them, or that there are none"
                ),
                fact=(
                    CalculationNoteFact.of(
                        CalculationNoteSentence.PROFILE_FACT_UNRECORDED,
                        field=group,
                        box=printed_boxes(snapshot.revision, None).number(box),
                    )
                    if box is not None
                    else None
                ),
            )
        )
    return tuple(diagnostics)


def resolve_profile_binding_channels(
    bindings: tuple[BindingDefinition, ...],
    fact_index: Mapping[str, UserProfileFactValue],
    *,
    caller_binding_ids: frozenset[BindingId],
    formula_date_consumed: frozenset[BindingId],
    enum_bindings: frozenset[BindingId],
) -> _ResolvedBindingChannels:
    """Resolve each selected binding into the Decimal / enum / date / boolean channels."""
    channels = _ResolvedBindingChannels()
    for binding in bindings:
        binding_id = binding.id
        if binding_id in caller_binding_ids:
            continue
        value = resolve_profile_binding_value(binding, fact_index)
        if value is None:
            continue
        _route_resolved_binding(
            binding_id,
            value,
            is_date_channel=binding_id in formula_date_consumed,
            is_enum_channel=binding_id in enum_bindings or binding.value.typed_enum is not None,
            is_text_input_channel=(
                binding.value.channel is BindingValueChannel.TEXT and _is_calculation_only_profile_binding(binding)
            ),
            declared_channel=binding.value.channel,
            channels=channels,
        )
    return channels


def _profile_value_channel_ids(
    decimal_values: Mapping[BindingId, Decimal],
    enum_values: Mapping[BindingId, str],
    date_values: Mapping[BindingId, date],
    boolean_values: Mapping[BindingId, bool],
) -> frozenset[BindingId]:
    """Union the four value channels a profile resolution populates."""
    return frozenset(set(decimal_values) | set(enum_values) | set(date_values) | set(boolean_values))


def profile_resolved_binding_ids(resolution: CalculationSourceResolution) -> frozenset[BindingId]:
    """Return the binding ids a profile resolution actually satisfied.

    :class:`CalculationSourceResolution` is the shared envelope for every
    source resolver and carries eight value channels; a profile resolution
    populates exactly four of them. Which four is a fact about this
    resolver, so it is stated here once rather than re-encoded by each
    consumer -- the Modelo binding-readiness gate and the operator state
    projection previously open-coded the same union independently, and a
    fourth channel would have been picked up by whichever site was edited.

    Args:
        resolution: The result returned by
            :func:`resolve_profile_sourced_bindings`.

    Returns:
        The binding ids the profile satisfied, across all populated channels.
    """
    return _profile_value_channel_ids(
        resolution.binding_values,
        resolution.enum_binding_values,
        resolution.date_binding_values,
        resolution.boolean_binding_values,
    )


def resolve_profile_sourced_bindings(
    snapshot: RegistrySnapshot,
    *,
    bucket_id: str,
    profile_record: object | None = None,
    caller_binding_ids: frozenset[BindingId] = frozenset(),
    schema: ProfileSchemaDefinition | None = None,
    operation: PinnedAuthorityOperation,
) -> CalculationSourceResolution:
    """Resolve every ``source = "profile"`` binding the revision declares.

    Args:
        snapshot: The :class:`RegistrySnapshot` whose revision's profile bindings
            are resolved against the bucket's user profile facts.
        bucket_id: Stable bucket identifier used to load the user profile.
        profile_record: Optional :class:`UserProfileRecord` override for testing.
        caller_binding_ids: Binding ids already supplied by the caller; these are
            skipped so caller overrides take precedence over the profile.
        schema: Optional profile schema definition override.
        operation: Caller-held pinned authority operation for every governed
            schema, vocabulary, and catalogue lookup in this resolution.

    Walks the registry revision's ``source = "profile"`` bindings,
    matches each against a fact on the bucket's user profile, and routes
    the value into the Decimal, enum, date, or boolean channel: boolean from
    the binding's own declared value contract, the other three from the
    consuming formula, bound numeric casilla, or calculation-only selector
    with no export address.

    A binding the profile cannot satisfy is skipped silently: the engine
    surfaces the missing-binding error only if a formula needs it. The one
    exception is a fact a ``text_equal`` comparison reads: it is reported
    unresolved, with a diagnostic naming the profile path, because the
    comparison cannot be decided and the filer can answer it.
    A bucket with no profile yields an empty result.

    Returns a :class:`CalculationSourceResolution` with resolved binding
    values split across the Decimal, enum, date, and boolean engine channels and a
    :class:`CalculationSourceProvenance` row per profile-sourced binding.

    See Also:
        :func:`enum_consumed_binding_ids`:
            Identifies profile bindings consumed as enum dispatch keys.
        :func:`expression_date_binding_refs`:
            Identifies profile bindings consumed by date-aware formula ops.
    """
    selection = _select_profile_bindings(snapshot)
    if not selection.bindings and not profile_row_bindings(snapshot):
        return CalculationSourceResolution(
            resolver_id=_PROFILE_RESOLVER_ID,
            owned_sources=_PROFILE_OWNED_SOURCES,
            profile_read_fingerprint=_READS_NOTHING,
        )
    resolved_schema = schema or operation.profile_schema()
    facts = _load_profile_facts(
        snapshot,
        bucket_id=bucket_id,
        profile_record=profile_record,
        schema=resolved_schema,
        selected_bindings=selection.bindings,
        operation=operation,
    )
    if facts is None:
        return CalculationSourceResolution(
            resolver_id=_PROFILE_RESOLVER_ID,
            owned_sources=_PROFILE_OWNED_SOURCES,
            profile_read_fingerprint=absent_profile_read_fingerprint(),
        )
    channels = resolve_profile_binding_channels(
        selection.bindings,
        facts.fact_index,
        caller_binding_ids=caller_binding_ids,
        formula_date_consumed=selection.formula_date_consumed,
        enum_bindings=enum_consumed_binding_ids(snapshot.revision),
    )
    decimal_values = channels.decimal_values
    enum_values = channels.enum_values
    unanswered_text_bindings = _unanswered_text_comparison_bindings(
        snapshot, selection.bindings, enum_values, caller_binding_ids=caller_binding_ids
    )
    withheld_bindings = _withheld_binding_ids(
        selection.bindings,
        facts.withheld_derived_paths,
        caller_binding_ids=caller_binding_ids,
        unanswered=unanswered_text_bindings,
    )
    date_values = channels.date_values
    boolean_values = channels.boolean_values
    sourced = tuple(
        sorted(_profile_value_channel_ids(decimal_values, enum_values, date_values, boolean_values)),
    )
    fingerprint = facts.fingerprint if sourced else None
    rows = resolve_profile_row_values(
        snapshot,
        facts.fact_index,
        bucket_id=bucket_id,
        fingerprint=facts.fingerprint,
        caller_binding_ids=caller_binding_ids,
        resolver_id=_PROFILE_RESOLVER_ID,
    )
    return CalculationSourceResolution(
        resolver_id=_PROFILE_RESOLVER_ID,
        owned_sources=_PROFILE_OWNED_SOURCES,
        profile_read_fingerprint=facts.fact_index.read_fingerprint(),
        binding_values=decimal_values,
        enum_binding_values=enum_values,
        date_binding_values=date_values,
        boolean_binding_values=boolean_values,
        row_binding_values=rows.row_binding_values,
        unresolved_binding_ids=(*(binding.id for binding in unanswered_text_bindings), *withheld_bindings),
        diagnostics=(
            *_unanswered_text_binding_diagnostics(snapshot, unanswered_text_bindings, bucket_id=bucket_id),
            *facts.diagnostics,
            *derived_binding_diagnostics(
                selection.bindings,
                facts.fact_index,
                resolved_schema,
                bucket_id=bucket_id,
                decided_derived_paths=facts.decided_derived_paths,
            ),
            *rows.diagnostics,
        ),
        provenance=_binding_provenance(sourced, bucket_id=bucket_id, fingerprint=fingerprint) + rows.provenance,
    )


def _withheld_binding_ids(
    bindings: Sequence[BindingDefinition],
    withheld_derived_paths: frozenset[str],
    *,
    caller_binding_ids: frozenset[BindingId],
    unanswered: Sequence[BindingDefinition],
) -> tuple[BindingId, ...]:
    """The bindings a withheld derived fact leaves without a value, apart from caller-supplied and unanswered ones."""
    return tuple(
        binding.id
        for binding in bindings
        if binding.id not in caller_binding_ids
        and binding not in unanswered
        and withheld_derived_paths.intersection(profile_binding_selectors(binding.provider))
    )


def _binding_provenance(
    sourced: Sequence[BindingId], *, bucket_id: str, fingerprint: str | None
) -> tuple[CalculationSourceProvenance, ...]:
    """One profile provenance row per binding the profile supplied a value for."""
    return tuple(
        CalculationSourceProvenance(
            resolver_id=_PROFILE_RESOLVER_ID,
            resolved_binding_source=BindingSourceKind.PROFILE,
            contributor_source_kind=BindingSourceKind.PROFILE.value,
            contributor_binding_source=BindingSourceKind.PROFILE,
            lineage_role=CalculationSourceLineageRole.PRIMARY,
            source_ref=f"profile:{bucket_id}:binding:{binding_id}",
            parent_source_ref=None,
            terminal_origin=TerminalOriginClass.PROFILE_FIELD,
            fingerprint=fingerprint,
        )
        for binding_id in sourced
    )


def current_profile_read_fingerprint(
    snapshot: RegistrySnapshot,
    recorded: ProfileReadFingerprint,
    *,
    bucket_id: str,
    profile_record: object | None,
    operation: PinnedAuthorityOperation,
) -> ProfileReadFingerprint:
    """Digest the reads ``recorded`` names over the profile as it stands now.

    A record read is digested over the stored facts. The derived index is
    rebuilt, through the same derivation the calculation ran, only when the
    revision read it, so a recorded read of a derived selector is digested over
    the selector as the current inputs derive it.

    Parameter types: ``snapshot`` (:class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`).

    Raises:
        ProfileBindingResolutionError: The current profile cannot be derived,
            for example a stored date that no longer parses.
    """
    record = profile_record if profile_record is not None else _stored_profile_record(bucket_id, operation=operation)
    if not isinstance(record, UserProfileRecord):
        return redigest_profile_reads(
            recorded, fact_index=None, record_facts=None, projection_fingerprint=lambda _selector: None
        )
    fact_index: dict[str, UserProfileFactValue] | None = None
    if any(entry.source is ProfileReadSource.INDEX for entry in recorded.entries):
        facts = _load_profile_facts(
            snapshot,
            bucket_id=bucket_id,
            profile_record=record,
            schema=None,
            selected_bindings=_select_profile_bindings(snapshot).bindings,
            operation=operation,
        )
        fact_index = None if facts is None else dict(dict[str, UserProfileFactValue].items(facts.fact_index))
    schema = operation.profile_schema()
    return redigest_profile_reads(
        recorded,
        fact_index=fact_index,
        record_facts=record.facts,
        projection_fingerprint=lambda selector: taxpayer_projection_read_fingerprint(
            record, selector, schema=schema, authority=operation
        ),
    )


def _text_compared_binding_ids(snapshot: RegistrySnapshot) -> frozenset[BindingId]:
    """Return the bindings a ``text_equal`` comparison reads, which have no value to fall back on."""
    compared: set[BindingId] = set()

    def collect(expression: FormulaExpression) -> None:
        if expression.op == "text_equal":
            compared.update(arg.binding for arg in expression.args if arg.binding is not None)
        for arg in expression.args:
            collect(arg)

    for formula in snapshot.revision.formulas:
        collect(formula.expression)
    return frozenset(compared)


def _unanswered_text_comparison_bindings(
    snapshot: RegistrySnapshot,
    bindings: tuple[BindingDefinition, ...],
    enum_values: Mapping[BindingId, str],
    *,
    caller_binding_ids: frozenset[BindingId],
) -> tuple[BindingDefinition, ...]:
    """Select the compared profile facts the profile leaves unanswered.

    A ``text_equal`` comparison over a fact the profile never recorded cannot be decided, so
    the boxes that depend on it stay unresolved. Naming the binding lets the filer answer it,
    in the profile or as a binding value on the work, instead of reading an unexplained gap.
    """
    compared = _text_compared_binding_ids(snapshot)
    return tuple(
        binding
        for binding in bindings
        if binding.id in compared and binding.id not in enum_values and binding.id not in caller_binding_ids
    )


def _unanswered_text_binding_diagnostics(
    snapshot: RegistrySnapshot, bindings: tuple[BindingDefinition, ...], *, bucket_id: str
) -> tuple[CalculationSourceDiagnostic, ...]:
    diagnostics: list[CalculationSourceDiagnostic] = []
    for binding in bindings:
        selectors = profile_binding_selectors(binding.provider)
        box = first_printed_dependent(snapshot, binding.id)
        diagnostics.append(
            CalculationSourceDiagnostic(
                reason="unresolved_binding",
                source_kind=BindingSourceKind.PROFILE.value,
                resolver_id=_PROFILE_RESOLVER_ID,
                binding_id=binding.id,
                casilla_id=box,
                source_ref=f"profile:{bucket_id}:binding:{binding.id}",
                message=(
                    "the profile records no "
                    + ", ".join(selectors)
                    + "; record it, or supply the binding value, to calculate the boxes that depend on it"
                ),
                fact=(
                    CalculationNoteFact.of(
                        CalculationNoteSentence.PROFILE_FACT_UNRECORDED,
                        field=selectors[0],
                        box=printed_boxes(snapshot.revision, None).number(box),
                    )
                    if len(selectors) == 1 and box is not None
                    else None
                ),
            )
        )
    return tuple(diagnostics)


def derived_binding_diagnostics(
    bindings: tuple[BindingDefinition, ...],
    fact_index: Mapping[str, UserProfileFactValue],
    schema: ProfileSchemaDefinition,
    *,
    bucket_id: str,
    decided_derived_paths: frozenset[str] = frozenset(),
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Advise on a SELECTED derived binding that still resolved to nothing.

    Narrow by construction, and that narrowness is the whole design. A blanket
    "profile binding resolved to nothing" advisory would fire constantly on
    optional facts an ordinary filer legitimately leaves blank, and an
    operator who learns to ignore an advisory is worse off than one who never
    saw it.

    A DERIVED path is different: the engine owns it and every derived injector
    now writes unconditionally, with a zero default where the law says zero.
    So a derived binding that is selected and still resolves to nothing cannot
    be an ordinary absence -- no injector claimed it, which means a structural
    gap (a registry year with no injector coverage, or a pattern whose
    consuming binding drifted). Every fire is real.

    Some derived paths are legitimately absent: the estimation modality and the
    cash election are left unset when the regime or criterion is undeclared or
    the block does not apply. Their injectors return the paths they decided, and
    ``decided_derived_paths`` keeps such a decided absence from reading as a gap.
    """
    diagnostics: list[CalculationSourceDiagnostic] = []
    for binding in bindings:
        if resolve_profile_binding_value(binding, fact_index) is not None:
            continue
        for selector in profile_binding_selectors(binding.provider):
            derived = derived_selector_for_path(selector, schema.derived_selectors)
            if derived is None or selector in decided_derived_paths:
                continue
            diagnostics.append(
                CalculationSourceDiagnostic(
                    reason="unresolved_derived_binding",
                    source_kind=BindingSourceKind.PROFILE.value,
                    resolver_id=_PROFILE_RESOLVER_ID,
                    binding_id=binding.id,
                    source_ref=f"profile:{bucket_id}:binding:{binding.id}",
                    message=(
                        f"binding {binding.id!r} selects the engine-derived path {selector!r} "
                        f"but no value was computed for it; the aggregate derived from "
                        f"{', '.join(derived.derived_from)} is missing from this calculation"
                    ),
                ),
            )
            break
    return tuple(diagnostics)


def _profile_selector_value(
    selector: str,
    fact_index: Mapping[str, UserProfileFactValue],
) -> UserProfileFactValue | None:
    """Read and normalize one profile selector, treating blank text as absent."""
    value = fact_index.get(selector)
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    return value


def _first_profile_binding_selector_value(
    binding: BindingDefinition,
    fact_index: Mapping[str, UserProfileFactValue],
    *,
    gate_selector: object | None,
) -> UserProfileFactValue | None:
    """Resolve the first non-gate selector value in declared selector order."""
    for selector in profile_binding_selectors(binding.provider):
        if gate_selector is not None and selector == gate_selector:
            continue
        value = _profile_selector_value(selector, fact_index)
        if value is not None:
            return value
    return None


def resolve_profile_binding_value(
    binding: BindingDefinition,
    fact_index: Mapping[str, UserProfileFactValue],
) -> UserProfileFactValue | None:
    """Return the typed profile fact value for one profile binding, or None if absent.

    A repeating binding has no scalar value: its rows travel the row-set channel
    through :func:`resolve_profile_row_values`, and its count path is a dependency,
    not a value it may stand in for.
    """
    if isinstance(binding.provider, ProfileProvider) and binding.provider.repeating:
        return None
    if binding.id.endswith(_ECONOMIC_ACTIVITY_PREDICATE_BINDING_SUFFIX):
        return profile_declares_economic_activity(fact_index)
    if binding.id.startswith(INCOME_FAMILY_EXCLUDED_BINDING_PREFIX):
        return profile_excludes_income_family(
            fact_index, binding.id.removeprefix(INCOME_FAMILY_EXCLUDED_BINDING_PREFIX)
        )
    # ``profile_binding_selectors`` returns the binding's DEPENDENCY set -- every
    # fact it references -- and that includes ``required_when_profile_key``. The
    # gate fact states WHETHER the binding applies, never WHAT it holds, so it
    # must not stand in as a value. Without this, a gated binding whose real
    # fact is absent silently resolves to its precondition: a conjunta filing
    # missing the spouse's birth date wrote the joint declaration-type code into
    # DPFNAC_C, and a missing EU country wrote a boolean into ZRUE2 -- wrong
    # values on a filed artefact, indistinguishable from real ones. Measured
    # across the whole registry: 12 gated bindings, all Modelo 100, every one
    # declaring a real profile_key/profile_keys, so skipping the gate here
    # can never leave a binding with nothing to resolve from.
    # Read through the registry's own selector normaliser rather than getattr.
    # ``selector`` is legally ``BindingSelector | Mapping``, and on the Mapping
    # shape a getattr returns None, which does not weaken this gate -- it deletes
    # it, silently, and reinstates exactly the regression described above. The
    # accessor answers both shapes, so the gate cannot be defeated by an input
    # shape the type already permits.
    gate_selector = selector_as_dict(binding).get("required_when_profile_key")
    return _first_profile_binding_selector_value(
        binding,
        fact_index,
        gate_selector=gate_selector,
    )
