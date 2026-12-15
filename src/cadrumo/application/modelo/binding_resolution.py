"""Application-owned binding input resolution for modelo calculations.

This module prepares binding, enum, and informational inputs for one
:class:`RegistrySnapshot` before the registry
engine evaluates its :class:`ModeloRevision`.
Profile, backend mesh, borrador, and caller values are normalised as
:class:`~cadrumo.application.aggregation.source_mesh.CalculationSourceResolution` tiers, then
the calculation assembly layer overlays them by precedence: profile, backend
mesh, borrador, and finally caller overrides. Each tier resolves every key it
can without looking at the tiers above it, so the overlay alone decides which
value is used and can see every value it replaces.

Projecting resolved binding values onto bound
:class:`~cadrumo.core.casilla_id.CasillaId` inputs is registry-owned rather than an
application concern: see
:func:`~cadrumo.domain.calculations.registry.bindings.resolve_available_bound_inputs_by_casilla_id`.
Completeness and unrouted-input concerns remain advisory or verify-gate
responsibilities rather than a second projection contract.

See Also:
    :mod:`~cadrumo.application.modelo.calculation_resolution`:
        Merges these tiers and builds the canonical engine input maps.
    :mod:`~cadrumo.application.modelo.profile_binding`:
        Resolves profile-sourced bindings into decimal, enum, and date channels.
    :mod:`~cadrumo.application.modelo.borrador_binding`:
        Resolves Modelo 100 borrador snapshots as a precedence tier.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING

from ...core.aggregation import BindingSourceKind
from ...core.casilla_id import CasillaId
from ...core.period import Period
from ...domain.calculations.registry.binding_targets import revision_bindings_by_id
from ...domain.calculations.registry.binding_value_contract import BindingValueChannel
from ...domain.calculations.registry.casilla_membership import casillas_by_id
from ...domain.calculations.registry.governed_fact_boundary import validate_governed_model
from ...domain.calculations.registry.ids import BindingId
from ...domain.calculations.registry.runtime_graph import (
    enum_consumed_binding_ids,
    expression_binding_refs,
)
from ...domain.calculations.registry.schema import (
    ModeloRevision,
    RegistrySnapshot,
)
from ...domain.calculations.registry.schema_input_kind import InputKind
from ...domain.modelos.errors import ModeloError
from ...domain.modelos.filing_record import FilingDeclarationKind
from ..aggregation.source_mesh import CalculationSourceResolution
from .borrador_binding import Modelo100BorradorSourceResolver
from .calculation_input_refusal_doors import semantic_role_ambiguous_verdict
from .calculation_route import require_calculation_route_resolver
from .refusal_door_verdicts import caller_defect_verdict, registry_defect_verdict

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ..live.borrador_100 import Borrador100SnapshotRepository
    from .work_profile import ModeloWorkProfile
from .semantic_role_resolution import AmbiguousSemanticRoleCasillaError, casilla_id_for_unique_revision_semantic_role


def resolve_borrador_source_tier(
    *,
    bucket_id: str,
    snapshot: RegistrySnapshot,
    filing_year: int,
    period: Period,
    borrador_snapshot_id: str | None,
    borrador_snapshot_repository: Borrador100SnapshotRepository | None,
    operation: PinnedAuthorityOperation,
) -> CalculationSourceResolution:
    """Resolve the borrador precedence tier as a source-mesh resolution.

    The :class:`RegistrySnapshot` supplies
    the revision and modelo identity used to resolve the borrador source through
    the source mesh; the returned
    :class:`~cadrumo.application.aggregation.source_mesh.CalculationSourceResolution` carries
    the typed ``borrador_provenance`` (snapshot id + sourced-binding trace) the
    persistence boundary consumes.

    Caller-supplied :class:`~cadrumo.domain.calculations.registry.ids.BindingId` values
    remain higher precedence than the snapshot, but the borrador still states
    every value it holds: the overlay keeps the caller's and compares the two.

    See Also:
        :class:`~cadrumo.application.aggregation.source_mesh.CalculationSourceResolution`:
            The shared carrier used by the precedence overlay.
        :class:`~cadrumo.application.live.borrador_100.Borrador100SnapshotRepository`:
            Loads the optional captured snapshot when a borrador id is supplied.
    """
    return _resolve_borrador_bindings_for_calculation(
        bucket_id=bucket_id,
        modelo=snapshot.modelo.id,
        filing_year=filing_year,
        period=period,
        borrador_snapshot_id=borrador_snapshot_id,
        registry_snapshot=snapshot,
        snapshot_repository=borrador_snapshot_repository,
        operation=operation,
    )


def resolve_profile_source_tier(
    *,
    bucket_id: str,
    snapshot: RegistrySnapshot,
    operation: PinnedAuthorityOperation,
    profile: ModeloWorkProfile,
) -> CalculationSourceResolution:
    """Resolve the profile precedence tier as a source-mesh resolution.

    The :class:`RegistrySnapshot` identifies
    the revision whose ``source = "profile"`` bindings are enrolled through the
    source mesh. Profile is the LOWEST precedence tier, yet it resolves every
    binding it can, including those a higher tier also supplies: the overlay
    keeps the higher tier's value and compares it with the profile's. A fact
    the profile does not hold is absent from the tier rather than refused, so
    a binding a higher tier was meant to supply never fails here.

    See Also:
        :class:`~cadrumo.application.aggregation.source_profile.ProfileSourceResolver`:
            Source resolver that reads the stored user profile facts.
        :func:`~cadrumo.application.modelo.calculation_resolution.resolve_calculation_binding_channels`:
            Places this profile tier below backend, borrador, and caller tiers.

    Returns:
        A :class:`~cadrumo.application.aggregation.source_mesh.CalculationSourceResolution`
        carrying every profile-sourced binding the profile holds a fact for.
    """
    from ..aggregation.source_mesh import CalculationSourceContext
    from ..aggregation.source_profile import ProfileSourceResolver

    resolver = ProfileSourceResolver(registry_snapshot=snapshot, operation=operation)
    require_calculation_route_resolver("pre_mesh", resolver)
    return resolver.resolve(
        validate_governed_model(
            CalculationSourceContext(
                bucket_id=bucket_id,
                modelo=snapshot.modelo.id,
                filing_year=snapshot.filing_year,
                period=Period.from_year_and_code(snapshot.filing_year, snapshot.period),
                revision=snapshot.revision,
                profile=profile,
                operation=operation,
            ),
            authority=operation,
        ),
    )


def reject_binding_channel_mismatch(
    revision: ModeloRevision,
    binding_values: Mapping[BindingId, Decimal],
    enum_binding_values: Mapping[BindingId, str],
    boolean_binding_values: Mapping[BindingId, bool] | None = None,
) -> None:
    """Reject binding values supplied on the wrong engine channel.

    The :class:`ModeloRevision` determines
    channel ownership from formula consumption: enum dispatch bindings must
    arrive through
    ``enum_binding_values``; decimal operands must arrive through
    ``binding_values``. Channel ownership for the BOOLEAN channel comes from the
    binding's own declared value contract rather than from consumption, and is
    enforced for the profile-sourced bindings whose resolver owns that channel.
    A mismatch raises
    :class:`~ModeloError` before the engine sees an
    apparently missing binding.

    See Also:
        :func:`~cadrumo.domain.calculations.registry.runtime_graph.enum_consumed_binding_ids`:
            Identifies bindings consumed by enum-dispatch formulas.
    """
    _reject_binding_channel_mismatch(revision, binding_values, enum_binding_values)
    _reject_boolean_binding_channel_mismatch(revision, binding_values, boolean_binding_values or {})


def lift_previous_filing_casilla_overrides_to_bindings(
    revision: ModeloRevision,
    casilla_inputs: Mapping[CasillaId, Decimal],
    resolved_bindings: Mapping[BindingId, Decimal],
) -> dict[BindingId, Decimal]:
    """Promote eligible previous-filing casilla overrides into binding values.

    The :class:`ModeloRevision` supplies the
    bound casilla and binding metadata. A caller may supply a
    :class:`~cadrumo.core.casilla_id.CasillaId` override for a bound
    casilla whose binding source is ``previous_filing`` when no resolver-produced
    binding value exists. This helper mirrors that override onto the matching
    :class:`~cadrumo.domain.calculations.registry.ids.BindingId` so the registry
    engine's bound-input consistency guards see the same source of truth in both
    channels. Existing resolved bindings are never overwritten.

    See Also:
        :func:`~cadrumo.application.modelo.calculation_resolution.resolve_calculation_binding_channels`:
            Calls this after the precedence overlay settles.
    """
    return _lift_previous_filing_casilla_overrides_to_bindings(revision, casilla_inputs, resolved_bindings)


@dataclass(frozen=True, slots=True)
class DeclarationPeriodInputs:
    """Filing-context metadata projected onto its two typed engine channels.

    ``casilla_inputs`` carries the int-family ``filing_year`` role on the Decimal
    channel; ``text_casilla_inputs`` carries the string-family ``filing_period``
    role, whose registry ``data_type = "period_code"`` binds it to the typed
    text-scalar channel and its ``period_code`` validator, and the
    ``tipo_declaracion`` role, which holds the declaration's kind in its
    period's chain.
    """

    casilla_inputs: dict[CasillaId, Decimal] = field(default_factory=dict)
    text_casilla_inputs: dict[CasillaId, str] = field(default_factory=dict)


def resolve_declaration_period_inputs(
    revision: ModeloRevision,
    *,
    filing_year: int,
    period: Period,
    declaration_kind: FilingDeclarationKind,
) -> DeclarationPeriodInputs:
    """Resolve the declaration's filing context into informational casilla inputs.

    The :class:`ModeloRevision` supplies the
    informational casillas eligible for metadata projection. Only casillas with
    unique ``filing_year``, ``filing_period`` or ``tipo_declaracion`` semantic
    roles are populated. The ``filing_year`` role lands as a
    :class:`~decimal.Decimal` and the ``filing_period`` role as the canonical
    :class:`~cadrumo.core.period.Period` registry token (``"1T"``,
    ``"EXT-1T"``), which is the form AEAT accepts and the only representation
    total over every declared period. The ``tipo_declaracion`` role takes the
    :class:`~cadrumo.domain.modelos.filing_record.FilingDeclarationKind` token
    of the declaration being prepared -- ``original``, ``complementaria``,
    ``sustitutiva`` or ``rectificativa`` -- the same kind its filing record
    carries. A design that expresses that kind only through its complementaria
    and sustitutiva marks still has a kind for an ordinary declaration, so the
    casilla is never left for the operator to retype. A non-informational role
    target raises :class:`~ModeloError`.

    See Also:
        :func:`~cadrumo.application.modelo.semantic_role_resolution.casilla_id_for_unique_revision_semantic_role`:
            Enforces that each populated semantic role resolves to one casilla.
    """
    return _resolve_declaration_period_inputs(
        revision,
        filing_year=filing_year,
        period=period,
        declaration_kind=declaration_kind,
    )


def _reject_binding_channel_mismatch(
    revision: ModeloRevision,
    binding_values: Mapping[BindingId, Decimal],
    enum_binding_values: Mapping[BindingId, str],
) -> None:
    """Refuse bindings supplied through the wrong engine channel."""
    enum_consumed = enum_consumed_binding_ids(revision)
    misrouted_to_decimal = sorted(set(binding_values) & enum_consumed)
    if misrouted_to_decimal:
        raise ModeloError(
            translated_message="errors.error.error_modelos",
            precondition_verdict=caller_defect_verdict("binding_channel_decimal"),
            context={
                "misrouted_binding_ids": ", ".join(misrouted_to_decimal),
                "expected_input_channel": "enum",
                "supplied_input_channel": "decimal",
            },
        )
    misrouted_to_enum = sorted(set(enum_binding_values) & {b.id for b in revision.bindings} - enum_consumed)
    misrouted_to_enum = [
        binding_id for binding_id in misrouted_to_enum if _binding_is_formula_consumed(revision, binding_id)
    ]
    if misrouted_to_enum:
        raise ModeloError(
            translated_message="errors.error.error_modelos",
            precondition_verdict=caller_defect_verdict("binding_channel_enum"),
            context={
                "misrouted_binding_ids": ", ".join(misrouted_to_enum),
                "expected_input_channel": "decimal",
                "supplied_input_channel": "enum",
            },
        )


def _reject_boolean_binding_channel_mismatch(
    revision: ModeloRevision,
    binding_values: Mapping[BindingId, Decimal],
    boolean_binding_values: Mapping[BindingId, bool],
) -> None:
    """Refuse a profile-sourced boolean contract whose value arrived as a Decimal.

    Scoped to ``source = "profile"`` deliberately. The profile resolver is the
    one route that owns a boolean channel end to end, so for its bindings a
    truth value on the Decimal channel can only be a transport defect -- the
    reading that made "this filer holds no right to the mínimo" and "zero euros"
    the same bytes. Bindings fed by manual input or a caller override still
    reach a bound boolean casilla through the Decimal channel by design, and
    widening this refusal to them would reject a legal route rather than a
    defect.
    """
    boolean_profile_binding_ids = {
        binding.id
        for binding in revision.bindings
        if binding.value.channel is BindingValueChannel.BOOLEAN and binding.source is BindingSourceKind.PROFILE
    }
    misrouted = sorted(boolean_profile_binding_ids & set(binding_values) - set(boolean_binding_values))
    if not misrouted:
        return
    raise ModeloError(
        translated_message="errors.error.error_modelos",
        precondition_verdict=caller_defect_verdict("binding_channel_boolean"),
        context={
            "misrouted_binding_ids": ", ".join(misrouted),
            "expected_input_channel": "boolean",
            "supplied_input_channel": "decimal",
        },
    )


def _binding_is_formula_consumed(revision: ModeloRevision, binding_id: BindingId) -> bool:
    """Return whether any formula expression references ``binding_id``."""
    return any(binding_id in expression_binding_refs(formula.expression) for formula in revision.formulas)


def _resolve_borrador_bindings_for_calculation(
    *,
    bucket_id: str,
    modelo: str,
    filing_year: int,
    period: Period,
    borrador_snapshot_id: str | None,
    registry_snapshot: RegistrySnapshot,
    snapshot_repository: Borrador100SnapshotRepository | None,
    operation: PinnedAuthorityOperation,
) -> CalculationSourceResolution:
    """Resolve the optional borrador snapshot, returning its resolution directly.

    The returned
    :class:`~cadrumo.application.aggregation.source_mesh.CalculationSourceResolution` carries
    the typed ``borrador_provenance`` (snapshot id + sourced-binding trace) the
    persistence boundary consumes.
    """
    from ..aggregation.source_mesh import CalculationSourceContext

    resolver = Modelo100BorradorSourceResolver(
        borrador_snapshot_id=borrador_snapshot_id,
        registry_snapshot=registry_snapshot,
        snapshot_repository=snapshot_repository,
        operation=operation,
    )
    require_calculation_route_resolver("pre_mesh", resolver)
    return resolver.resolve(
        validate_governed_model(
            CalculationSourceContext(
                bucket_id=bucket_id,
                modelo=modelo,
                filing_year=filing_year,
                period=period,
                revision=registry_snapshot.revision,
                operation=operation,
            ),
            authority=operation,
        ),
    )


def _lift_previous_filing_casilla_overrides_to_bindings(
    revision: ModeloRevision,
    casilla_inputs: Mapping[CasillaId, Decimal],
    resolved_bindings: Mapping[BindingId, Decimal],
) -> dict[BindingId, Decimal]:
    """Promote operator casilla overrides for previous-filing-bound casillas into bindings."""
    bindings_by_id = revision_bindings_by_id(revision)
    revision_casillas_by_id = casillas_by_id(revision)
    promoted: dict[BindingId, Decimal] = {}
    for casilla_id, value in casilla_inputs.items():
        casilla = revision_casillas_by_id.get(casilla_id)
        if (
            casilla is None
            or casilla.input_kind != InputKind.BOUND
            or not (casilla.binding is not None and casilla.binding)
        ):
            continue
        binding = bindings_by_id.get(casilla.binding)
        if binding is None or binding.source != BindingSourceKind.PREVIOUS_FILING:
            continue
        if casilla.binding in resolved_bindings:
            continue
        promoted[casilla.binding] = value
    return {**resolved_bindings, **promoted}


def _resolve_declaration_period_inputs(
    revision: ModeloRevision,
    *,
    filing_year: int,
    period: Period,
    declaration_kind: FilingDeclarationKind,
) -> DeclarationPeriodInputs:
    """Return informational-casilla inputs sourced from the declaration's filing context."""
    address = resolve_declaration_address_inputs(revision, filing_year=filing_year, period=period)
    resolved_text = dict(address.text_casilla_inputs)
    declaration_kind_id = _informational_semantic_role_casilla_id(revision, "tipo_declaracion")
    if declaration_kind_id is not None:
        resolved_text[declaration_kind_id] = declaration_kind.value
    return DeclarationPeriodInputs(casilla_inputs=dict(address.casilla_inputs), text_casilla_inputs=resolved_text)


def resolve_declaration_address_inputs(
    revision: ModeloRevision, *, filing_year: int, period: Period
) -> DeclarationPeriodInputs:
    """Resolve the declaration's address, its exercise and period, into informational casilla inputs.

    The :class:`ModeloRevision` names the boxes that carry each role. These
    are the values :func:`resolve_declaration_period_inputs` gives the
    ``filing_year`` and ``filing_period`` roles, known from the work's address
    alone, so a form can show them before anything is calculated.
    """
    resolved: dict[CasillaId, Decimal] = {}
    filing_year_id = _informational_semantic_role_casilla_id(revision, "filing_year")
    if filing_year_id is not None:
        resolved[filing_year_id] = Decimal(filing_year)
    resolved_text: dict[CasillaId, str] = {}
    filing_period_id = _informational_semantic_role_casilla_id(revision, "filing_period")
    if filing_period_id is not None:
        resolved_text[filing_period_id] = period.registry_token
    return DeclarationPeriodInputs(casilla_inputs=resolved, text_casilla_inputs=resolved_text)


def _informational_semantic_role_casilla_id(revision: ModeloRevision, semantic_role: str) -> CasillaId | None:
    try:
        casilla_id = casilla_id_for_unique_revision_semantic_role(revision, semantic_role)
    except AmbiguousSemanticRoleCasillaError as exc:
        raise ModeloError(
            str(exc),
            translated_message="application.modelo.errors.semantic_role_ambiguous",
            context=exc.ambiguity.context(),
            precondition_verdict=semantic_role_ambiguous_verdict(exc.ambiguity.semantic_role),
        ) from exc
    if casilla_id is None:
        return None
    casilla = casillas_by_id(revision).get(casilla_id)
    if casilla is None or casilla.input_kind != InputKind.INFORMATIONAL:
        raise ModeloError(
            translated_message="errors.error.error_modelos",
            precondition_verdict=registry_defect_verdict("informational_semantic_role_casilla"),
            context={
                "semantic_role": semantic_role,
                "casilla_id": casilla_id,
                "casilla_informational": False,
            },
        )
    return casilla_id


__all__ = [
    "DeclarationPeriodInputs",
    "lift_previous_filing_casilla_overrides_to_bindings",
    "reject_binding_channel_mismatch",
    "resolve_borrador_source_tier",
    "resolve_declaration_address_inputs",
    "resolve_declaration_period_inputs",
    "resolve_profile_source_tier",
]
