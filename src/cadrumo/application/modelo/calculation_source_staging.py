"""Staged source-resolution helpers for bucket aggregation calculations.

These helpers let source resolvers that depend on current-year registry values
run the registry engine once without persisting a calculation revision. The
staged values feed prorrata and bienes-inversion regularizacion resolvers and
add diagnostics for source kinds that would otherwise default to a silent zero.

See Also:
    :func:`~application.modelo.calculation_bucket_actions.calculate_modelo_revision_from_bucket_aggregation_with_diagnostics`
        Bucket-backed calculate path that composes these staging helpers.
    :class:`~application.aggregation.source_mesh.CalculationSourceResolution`
        Source-mesh envelope merged and diagnosed by this module.
    :func:`~application.aggregation.source_resolution_operations.merge_source_resolutions`
        Merge primitive used after staged prorrata and bienes-inversion
        resolutions are produced.
    :func:`~application.aggregation.source_resolution_operations.collect_unhandled_source_diagnostics`
        Diagnostic sweep used to surface declared-but-unhandled source kinds.
    :class:`~application.calculations.prorrata_regularizacion.ProrrataRegularizacionSourceResolver`
        Resolver fed by materialised current-year prorrata registry values.
    :class:`~application.calculations.bienes_inversion_regularizacion.BienesInversionRegularizacionSourceResolver`
        Dependent capital-goods resolver composed with the staged prorrata pass.
    :func:`~domain.calculations.registry.formula_runtime.calculate_registry_snapshot`
        Registry engine invoked without persistence to materialise current-year
        casilla values for staged resolvers.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from types import MappingProxyType

from ...core.aggregation import BindingSourceKind
from ...core.casilla_id import CasillaId
from ...domain.bienes_inversion.register import BienesInversionIvaRegister
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.binding_grade_cap_reach import snapshot_output_redirects
from ...domain.calculations.registry.binding_targets import revision_bindings_by_id
from ...domain.calculations.registry.casilla_membership import casillas_by_id
from ...domain.calculations.registry.formula_initial_values import initial_value_casilla_ids
from ...domain.calculations.registry.formula_runtime import calculate_registry_snapshot
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.ids import (
    BindingId,
    RelationId,
)
from ...domain.calculations.registry.iva_wallet_carry_targets import iva_wallet_owned_binding_ids_for_revision
from ...domain.calculations.registry.prorrata_regularizacion_bindings import (
    PRORRATA_SOURCE_CASILLA_BY_ROLE,
    ProrrataSourceRole,
    prorrata_source_casilla_id,
)
from ...domain.calculations.registry.schema import (
    ModeloRevision,
    RegistrySnapshot,
)
from ...domain.calculations.registry.schema_input_kind import InputKind
from ...domain.modelos.work_unit import WorkUnit
from ...domain.prorrata_register.protocols import ProrrataRegisterRepositoryProtocol
from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ..aggregation.source_mesh import (
    CalculationSourceContext,
    CalculationSourceDiagnostic,
    CalculationSourceResolution,
)
from ..aggregation.source_resolution_operations import collect_unhandled_source_diagnostics, merge_source_resolutions
from ..aggregation.terminal_origin_audit import collect_terminal_origin_diagnostics
from ..bienes_inversion.ports import BienesInversionIvaRegisterRepositoryProtocol
from ..calculations.bienes_inversion_regularizacion import BienesInversionRegularizacionSourceResolver
from ..calculations.observations_repository import CalculationObservationRepositoryProtocol
from ..calculations.prorrata_regularizacion import ProrrataRegularizacionSourceResolver
from ..invoices.catalogue_reads_ports import InvoiceCatalogueReader
from .calculation_modelo_adjustments import m131_objective_estimation_data_base_inputs
from .calculation_resolution import resolve_calculation_inputs
from .calculation_route import CALCULATION_ROUTE_PRE_MESH_SOURCES, require_calculation_route_resolver


@dataclass(frozen=True, slots=True)
class SourceResolutionRegistryValues:
    """Registry-engine values materialised for a staged source resolver."""

    values: Mapping[CasillaId, Decimal]
    initial_casilla_ids: frozenset[CasillaId]
    unresolved_casilla_ids: tuple[CasillaId, ...] = ()
    missing_casilla_ids: tuple[CasillaId, ...] = ()

    def select(self, casilla_ids: Iterable[CasillaId]) -> SourceResolutionRegistryValues:
        """Return a narrowed view for one source resolver's declared dependencies."""
        ordered = tuple(casilla_ids)
        selected = {casilla_id: self.values[casilla_id] for casilla_id in ordered if casilla_id in self.values}
        unresolved = frozenset(self.unresolved_casilla_ids)
        return SourceResolutionRegistryValues(
            values=MappingProxyType(selected),
            initial_casilla_ids=frozenset(
                casilla_id for casilla_id in ordered if casilla_id in self.initial_casilla_ids
            ),
            unresolved_casilla_ids=tuple(casilla_id for casilla_id in ordered if casilla_id in unresolved),
            missing_casilla_ids=tuple(casilla_id for casilla_id in ordered if casilla_id not in selected),
        )


@dataclass(frozen=True, slots=True)
class _ProrrataRegularizacionInputChannels:
    """Caller-supplied source channels for the staged registry pass."""

    casilla_inputs: Mapping[CasillaId, Decimal] | None
    text_casilla_inputs: Mapping[CasillaId, str] | None
    binding_values: Mapping[BindingId, Decimal] | None
    enum_binding_values: Mapping[BindingId, str] | None
    date_binding_values: Mapping[BindingId, date] | None
    relation_values: Mapping[RelationId, Decimal] | None


PRORRATA_REGULARIZACION_CURRENT_YEAR_CASILLA_IDS: tuple[CasillaId, ...] = tuple(
    PRORRATA_SOURCE_CASILLA_BY_ROLE[role] for role in ProrrataSourceRole
)


def resolve_prorrata_regularizacion_sources(
    *,
    registry_snapshot: RegistrySnapshot,
    work_unit: WorkUnit,
    context: CalculationSourceContext,
    operation: PinnedAuthorityOperation,
    source_resolution: CalculationSourceResolution,
    casilla_inputs: Mapping[CasillaId, Decimal] | None,
    text_casilla_inputs: Mapping[CasillaId, str] | None,
    binding_values: Mapping[BindingId, Decimal] | None,
    enum_binding_values: Mapping[BindingId, str] | None,
    date_binding_values: Mapping[BindingId, date] | None,
    relation_values: Mapping[RelationId, Decimal] | None,
    filing_period_date: date | None,
    prorrata_register_repository: ProrrataRegisterRepositoryProtocol,
    bienes_inversion_repository: BienesInversionIvaRegisterRepositoryProtocol,
    observation_repository: CalculationObservationRepositoryProtocol,
    transaction_repository: TransactionCatalogueRepositoryProtocol,
    invoice_reader: InvoiceCatalogueReader,
    investment_asset_register: BienesInversionIvaRegister | None,
    investment_asset_profile_id: str | None,
) -> CalculationSourceResolution:
    """Resolve prorrata and dependent capital-goods staged mesh sources.

    Args:
        registry_snapshot: The target revision's :class:`RegistrySnapshot`,
            consulted to check whether the revision declares a
            ``prorrata_regularizacion``-sourced binding at all.
        work_unit: The :class:`WorkUnit` addressing the target filing,
            threaded to the staged registry engine run.
        context: The :class:`CalculationSourceContext` the staged prorrata
            and bienes-inversion resolvers resolve against.
        operation: The caller-owned generation-pinned authority operation shared
            by the staged prorrata and bienes-inversion resolvers.
        source_resolution: The upstream :class:`CalculationSourceResolution`
            mesh envelope the staged resolutions are merged into.
        casilla_inputs: Operator- and backend-supplied casilla values that
            seed the staged registry run.
        text_casilla_inputs: Text-typed casilla inputs seeding the staged run.
        binding_values: Caller-supplied Decimal binding values overlaid on the
            source resolution's own binding values.
        enum_binding_values: Caller-supplied enum (string) binding values
            overlaid on the source resolution's enum binding values.
        date_binding_values: Caller-supplied date binding values overlaid on
            the source resolution's date binding values.
        relation_values: Caller-supplied relation values overlaid on the
            source resolution's relation values.
        filing_period_date: The filing period date used for period-sensitive
            resolution.
        prorrata_register_repository: Canonical repository for the work unit's
             prorrata register.
        bienes_inversion_repository: Canonical repository for the work unit's
            capital-goods IVA register.
        observation_repository: Canonical repository for the work unit's
            persisted calculation observations.
        transaction_repository: Bucket-bound transaction catalogue the
            prorrata resolver re-derives earlier liquidations' gross cuotas
            from.
        invoice_reader: The same bucket's invoice catalogue, the IVA source
            of every invoiced operation in those liquidations.
        investment_asset_register: Capital-goods authority the ledger
            aggregation proves investment acquisitions against, when loaded.
        investment_asset_profile_id: Profile owning that register.

    Returns:
        The source resolution unchanged when the revision declares no
        ``prorrata_regularizacion`` binding, otherwise the source resolution
        merged with the staged prorrata and bienes-inversion resolutions.
    """
    snapshot_revision = registry_snapshot.revision
    if not any(binding.source is BindingSourceKind.PRORRATA_REGULARIZACION for binding in snapshot_revision.bindings):
        return source_resolution

    materialised = _materialise_prorrata_regularizacion_source_values(
        registry_snapshot=registry_snapshot,
        work_unit=work_unit,
        source_resolution=source_resolution,
        input_channels=_ProrrataRegularizacionInputChannels(
            casilla_inputs=casilla_inputs,
            text_casilla_inputs=text_casilla_inputs,
            binding_values=binding_values,
            enum_binding_values=enum_binding_values,
            date_binding_values=date_binding_values,
            relation_values=relation_values,
        ),
        filing_period_date=filing_period_date,
        operation=operation,
    )
    prorrata_resolver = ProrrataRegularizacionSourceResolver(
        current_year_values=materialised.values,
        missing_current_year_casilla_ids=materialised.missing_casilla_ids,
        unresolved_current_year_casilla_ids=materialised.unresolved_casilla_ids,
        undeclared_current_year_casilla_ids=undeclared_prorrata_volume_casilla_ids(
            snapshot_revision,
            casilla_inputs=casilla_inputs,
            backend_casilla_inputs=source_resolution.bound_inputs_by_casilla_id,
        ),
        prorrata_register_repository=prorrata_register_repository,
        observation_repository=observation_repository,
        transaction_repository=transaction_repository,
        invoice_reader=invoice_reader,
        investment_asset_register=investment_asset_register,
        investment_asset_profile_id=investment_asset_profile_id,
        registry_snapshot=registry_snapshot,
        operation=operation,
    )
    bienes_resolver = BienesInversionRegularizacionSourceResolver(
        current_year_values=materialised.values,
        missing_current_year_casilla_ids=materialised.missing_casilla_ids,
        unresolved_current_year_casilla_ids=materialised.unresolved_casilla_ids,
        register_repository=bienes_inversion_repository,
        observation_repository=observation_repository,
        operation=operation,
    )
    require_calculation_route_resolver("post_mesh", prorrata_resolver)
    require_calculation_route_resolver("post_mesh", bienes_resolver)
    prorrata_resolution = prorrata_resolver.resolve(context)
    bienes_resolution = bienes_resolver.resolve(context)
    return merge_source_resolutions((source_resolution, prorrata_resolution, bienes_resolution))


def undeclared_prorrata_volume_casilla_ids(
    revision: ModeloRevision,
    *,
    casilla_inputs: Mapping[CasillaId, Decimal] | None,
    backend_casilla_inputs: Mapping[CasillaId, Decimal] | None,
) -> tuple[CasillaId, ...]:
    """Return the annual prorrata volume casillas no caller or source supplied.

    The registry engine gives an unsupplied volume its formula default, which
    is not a declared fact: the definitive percentage it yields must not
    settle a regularisation.

    ``revision`` is the :class:`ModeloRevision`, the registry revision a modelo is calculated against.
    """
    volume_ids = tuple(
        casilla_id
        for role in (ProrrataSourceRole.VOLUMEN_CON_DERECHO, ProrrataSourceRole.VOLUMEN_TOTAL)
        if (casilla_id := prorrata_source_casilla_id(revision.bindings, role)) is not None
    )
    supplied = {**dict(backend_casilla_inputs or {}), **dict(casilla_inputs or {})}
    return tuple(casilla_id for casilla_id in volume_ids if casilla_id not in supplied)


def stage_prorrata_definitive_percentage(
    *,
    registry_snapshot: RegistrySnapshot,
    work_unit: WorkUnit,
    source_resolution: CalculationSourceResolution,
    casilla_inputs: Mapping[CasillaId, Decimal] | None,
    text_casilla_inputs: Mapping[CasillaId, str] | None,
    binding_values: Mapping[BindingId, Decimal] | None,
    enum_binding_values: Mapping[BindingId, str] | None,
    date_binding_values: Mapping[BindingId, date] | None,
    relation_values: Mapping[RelationId, Decimal] | None,
    filing_period_date: date | None,
    operation: PinnedAuthorityOperation,
) -> Decimal | None:
    """Return the current calculation's definitive prorrata percentage, when declared.

    Runs the staged registry pass over the already-merged source resolution and
    reads the revision's definitive-percentage casilla. ``None`` when the
    revision declares no prorrata regularisation, a volume casilla was never
    supplied, or the percentage did not resolve -- a default percentage must
    not deduct the settlement liquidation.

    ``registry_snapshot`` is the :class:`RegistrySnapshot`, the pinned registry snapshot.
    """
    revision = registry_snapshot.revision
    definitive_id = prorrata_source_casilla_id(revision.bindings, ProrrataSourceRole.PORCENTAJE_DEFINITIVO)
    if definitive_id is None:
        return None
    if undeclared_prorrata_volume_casilla_ids(
        revision,
        casilla_inputs=casilla_inputs,
        backend_casilla_inputs=source_resolution.bound_inputs_by_casilla_id,
    ):
        return None
    materialised = _materialise_prorrata_regularizacion_source_values(
        registry_snapshot=registry_snapshot,
        work_unit=work_unit,
        source_resolution=source_resolution,
        input_channels=_ProrrataRegularizacionInputChannels(
            casilla_inputs=casilla_inputs,
            text_casilla_inputs=text_casilla_inputs,
            binding_values=binding_values,
            enum_binding_values=enum_binding_values,
            date_binding_values=date_binding_values,
            relation_values=relation_values,
        ),
        filing_period_date=filing_period_date,
        operation=operation,
    )
    if definitive_id in materialised.unresolved_casilla_ids:
        return None
    return materialised.values.get(definitive_id)


def _materialise_prorrata_regularizacion_source_values(
    *,
    registry_snapshot: RegistrySnapshot,
    work_unit: WorkUnit,
    source_resolution: CalculationSourceResolution,
    input_channels: _ProrrataRegularizacionInputChannels,
    filing_period_date: date | None,
    operation: PinnedAuthorityOperation,
) -> SourceResolutionRegistryValues:
    """Materialise the current-year registry inputs for both staged resolvers."""
    snapshot_revision = registry_snapshot.revision
    missing_values = _missing_prorrata_regularizacion_source_values(snapshot_revision)
    if missing_values is not None:
        return missing_values

    caller_binding_values = dict(input_channels.binding_values or {})
    caller_relation_values = dict(input_channels.relation_values or {})
    effective_binding_values = {**dict(source_resolution.binding_values), **caller_binding_values}
    return materialise_registry_values_for_source_resolution(
        registry_snapshot=registry_snapshot,
        work_unit=work_unit,
        casilla_inputs=input_channels.casilla_inputs or {},
        backend_casilla_inputs=source_resolution.bound_inputs_by_casilla_id,
        binding_values=effective_binding_values,
        enum_binding_values={
            **dict(source_resolution.enum_binding_values),
            **dict(input_channels.enum_binding_values or {}),
        },
        date_binding_values={
            **dict(source_resolution.date_binding_values),
            **dict(input_channels.date_binding_values or {}),
        },
        text_casilla_inputs=input_channels.text_casilla_inputs,
        relation_values={**dict(source_resolution.relation_values), **caller_relation_values},
        unresolved_relation_ids=_unresolved_ids_after_overrides(
            source_resolution.unresolved_relation_ids,
            caller_relation_values,
        ),
        unresolved_binding_ids=_unresolved_ids_after_overrides(
            source_resolution.unresolved_binding_ids,
            caller_binding_values,
        ),
        settled_binding_ids=settled_binding_ids(source_resolution),
        staging_binding_defaults=_iva_wallet_staging_defaults(
            registry_snapshot=registry_snapshot,
            effective_binding_values=effective_binding_values,
            authority=operation,
        ),
        filing_period_date=filing_period_date,
        operation=operation,
    ).select(PRORRATA_REGULARIZACION_CURRENT_YEAR_CASILLA_IDS)


def _missing_prorrata_regularizacion_source_values(
    revision: ModeloRevision,
) -> SourceResolutionRegistryValues | None:
    """Return the explicit missing-value carrier when the revision lacks source casillas."""
    revision_casillas = casillas_by_id(revision)
    if all(casilla_id in revision_casillas for casilla_id in PRORRATA_REGULARIZACION_CURRENT_YEAR_CASILLA_IDS):
        return None
    return SourceResolutionRegistryValues(
        values=MappingProxyType({}),
        initial_casilla_ids=initial_value_casilla_ids(revision),
        missing_casilla_ids=PRORRATA_REGULARIZACION_CURRENT_YEAR_CASILLA_IDS,
    )


def _unresolved_ids_after_overrides(
    unresolved_ids: tuple[str, ...],
    override_values: Mapping[str, object],
) -> tuple[str, ...]:
    """Keep unresolved identifiers that no caller override resolves."""
    return tuple(item_id for item_id in unresolved_ids if item_id not in override_values)


def _iva_wallet_staging_defaults(
    *,
    registry_snapshot: RegistrySnapshot,
    effective_binding_values: Mapping[BindingId, Decimal],
    authority: GovernedFactSource,
) -> Mapping[BindingId, Decimal]:
    """Return zero defaults only for unresolved IVA-wallet-owned bindings."""
    revision = registry_snapshot.revision
    return {
        binding_id: Decimal("0.00")
        for binding_id in iva_wallet_owned_binding_ids_for_revision(
            modelo_id=registry_snapshot.modelo.id,
            revision_id=revision.id,
            authority=authority,
        )
        if binding_id not in effective_binding_values
    }


def _effective_staged_binding_inputs(
    *,
    staging_binding_defaults: Mapping[BindingId, Decimal] | None,
    binding_values: Mapping[BindingId, Decimal],
    unresolved_binding_ids: tuple[BindingId, ...],
) -> tuple[dict[BindingId, Decimal], tuple[BindingId, ...]]:
    """Overlay caller values and keep only unresolved bindings still absent."""
    effective_binding_values: dict[BindingId, Decimal] = {}
    if staging_binding_defaults is not None:
        effective_binding_values.update(staging_binding_defaults)
    effective_binding_values.update(binding_values)
    effective_unresolved_binding_ids = tuple(
        binding_id for binding_id in unresolved_binding_ids if binding_id not in effective_binding_values
    )
    return effective_binding_values, effective_unresolved_binding_ids


def _resolved_staging_backend_inputs(
    *,
    work_unit: WorkUnit,
    revision: ModeloRevision,
    effective_binding_values: Mapping[BindingId, Decimal],
    backend_casilla_inputs: Mapping[CasillaId, Decimal] | None,
) -> dict[CasillaId, Decimal]:
    """Combine canonical backend-derived inputs with supplied casilla values."""
    return {
        **m131_objective_estimation_data_base_inputs(
            work_unit=work_unit,
            revision=revision,
            binding_values=effective_binding_values,
        ),
        **dict(backend_casilla_inputs or {}),
    }


def _calculate_staged_registry_values(
    *,
    registry_snapshot: RegistrySnapshot,
    revision: ModeloRevision,
    work_unit: WorkUnit,
    resolved_backend_inputs: Mapping[CasillaId, Decimal],
    effective_binding_values: Mapping[BindingId, Decimal],
    enum_binding_values: Mapping[BindingId, str] | None,
    date_binding_values: Mapping[BindingId, date] | None,
    casilla_inputs: Mapping[CasillaId, Decimal],
    text_casilla_inputs: Mapping[CasillaId, str] | None,
    relation_values: Mapping[RelationId, Decimal] | None,
    unresolved_relation_ids: tuple[RelationId, ...],
    effective_unresolved_binding_ids: tuple[BindingId, ...],
    settled_binding_ids: tuple[BindingId, ...],
    filing_period_date: date | None,
    operation: PinnedAuthorityOperation,
) -> SourceResolutionRegistryValues:
    """Run the registry engine and retain its staged values and diagnostics."""
    channel_inputs = resolve_calculation_inputs(
        revision=revision,
        filing_year=work_unit.filing_year,
        period=work_unit.period,
        backend_casilla_inputs=resolved_backend_inputs,
        resolved_bindings=effective_binding_values,
        casilla_inputs=casilla_inputs,
        text_casilla_inputs=text_casilla_inputs,
        resolved_text_bindings=enum_binding_values,
    )
    engine_result = calculate_registry_snapshot(
        registry_snapshot,
        operation=operation,
        inputs=channel_inputs.casilla_inputs,
        text_inputs=channel_inputs.text_casilla_inputs or None,
        date_context={"filing_period": filing_period_date} if filing_period_date is not None else {},
        binding_values=effective_binding_values,
        enum_binding_values=enum_binding_values or {},
        relation_values=relation_values or {},
        unresolved_relation_ids=unresolved_relation_ids,
        unresolved_binding_ids=effective_unresolved_binding_ids,
        settled_binding_ids=settled_binding_ids,
        date_binding_values=date_binding_values or None,
        redirected_binding_casillas=snapshot_output_redirects(registry_snapshot, authority=operation),
    )
    return SourceResolutionRegistryValues(
        values=MappingProxyType(dict(engine_result.values)),
        initial_casilla_ids=initial_value_casilla_ids(revision),
        unresolved_casilla_ids=tuple(sorted(outcome.casilla_id for outcome in engine_result.unresolved_outcomes)),
    )


def materialise_registry_values_for_source_resolution(
    *,
    registry_snapshot: RegistrySnapshot,
    work_unit: WorkUnit,
    casilla_inputs: Mapping[CasillaId, Decimal],
    backend_casilla_inputs: Mapping[CasillaId, Decimal] | None,
    binding_values: Mapping[BindingId, Decimal],
    enum_binding_values: Mapping[BindingId, str] | None = None,
    date_binding_values: Mapping[BindingId, date] | None = None,
    text_casilla_inputs: Mapping[CasillaId, str] | None = None,
    relation_values: Mapping[RelationId, Decimal] | None = None,
    unresolved_relation_ids: tuple[RelationId, ...] = (),
    unresolved_binding_ids: tuple[BindingId, ...] = (),
    settled_binding_ids: tuple[BindingId, ...] = (),
    staging_binding_defaults: Mapping[BindingId, Decimal] | None = None,
    filing_period_date: date | None = None,
    operation: PinnedAuthorityOperation,
) -> SourceResolutionRegistryValues:
    """Run the registry engine without persistence so staged resolvers can read current values.

    ``registry_snapshot`` is the compiled :class:`RegistrySnapshot` the engine
    evaluates the staged current-year values against; ``operation`` is the
    pinned authority its output redirects are read through, as calculation reads them.
    """
    revision = registry_snapshot.revision
    effective_binding_values, effective_unresolved_binding_ids = _effective_staged_binding_inputs(
        staging_binding_defaults=staging_binding_defaults,
        binding_values=binding_values,
        unresolved_binding_ids=unresolved_binding_ids,
    )
    resolved_backend_inputs = _resolved_staging_backend_inputs(
        work_unit=work_unit,
        revision=revision,
        effective_binding_values=effective_binding_values,
        backend_casilla_inputs=backend_casilla_inputs,
    )
    return _calculate_staged_registry_values(
        registry_snapshot=registry_snapshot,
        revision=revision,
        work_unit=work_unit,
        resolved_backend_inputs=resolved_backend_inputs,
        effective_binding_values=effective_binding_values,
        enum_binding_values=enum_binding_values,
        date_binding_values=date_binding_values,
        casilla_inputs=casilla_inputs,
        text_casilla_inputs=text_casilla_inputs,
        relation_values=relation_values,
        unresolved_relation_ids=unresolved_relation_ids,
        effective_unresolved_binding_ids=effective_unresolved_binding_ids,
        settled_binding_ids=settled_binding_ids,
        filing_period_date=filing_period_date,
        operation=operation,
    )


def settled_binding_ids(source_resolution: CalculationSourceResolution) -> tuple[BindingId, ...]:
    """Return the bindings whose source answered without a scalar value.

    A binding the owning resolver declared inapplicable to the filer, or
    whose values arrived on the row channel, stays in the unresolved set for
    formula operands; the registry engine must still not read its bound
    casilla as a source that failed.
    """
    return tuple(
        sorted(
            {
                *source_resolution.inapplicable_binding_ids,
                *(binding_id for binding_id, _row_index in source_resolution.row_binding_values),
            }
        )
    )


def add_unhandled_source_diagnostics(
    revision: ModeloRevision,
    source_resolution: CalculationSourceResolution,
) -> CalculationSourceResolution:
    """Add advisories for declared binding sources not handled by the mesh.

    ``revision`` is the compiled :class:`ModeloRevision` whose declared binding
    sources are checked against the mesh's owned-source set.
    """
    diagnostics = collect_unhandled_source_diagnostics(
        revision,
        handled_sources=frozenset(source_resolution.owned_sources) | CALCULATION_ROUTE_PRE_MESH_SOURCES,
    )
    if not diagnostics:
        return source_resolution
    return source_resolution.model_copy(update={"diagnostics": source_resolution.diagnostics + diagnostics})


def add_terminal_origin_diagnostics(
    revision: ModeloRevision,
    source_resolution: CalculationSourceResolution,
) -> CalculationSourceResolution:
    """Add advisories where a resolved value's origin departs from its declaration.

    ``revision`` is the compiled :class:`ModeloRevision` whose bindings carry
    the terminal-origin expectation the mesh's provenance is audited against.
    """
    diagnostics = collect_terminal_origin_diagnostics(revision, source_resolution)
    if not diagnostics:
        return source_resolution
    return source_resolution.model_copy(update={"diagnostics": source_resolution.diagnostics + diagnostics})


def withhold_unresolved_binding_values(source_resolution: CalculationSourceResolution) -> CalculationSourceResolution:
    """Take the value off every binding a resolver reported unresolved, so nothing is worked out from it.

    An ``unresolved_binding`` diagnostic says the binding's figure cannot be
    known, yet a resolver can still hand over the sum of what it could place:
    a zero, or a partial total. Read as a value, that figure would feed every
    formula above the box while the box alone carried the warning. Moving the
    binding to ``unresolved_binding_ids`` leaves the box absent, so each result
    that depends on it stays unworked too. A value the operator states for the
    binding still takes precedence later, as for any other unresolved binding.
    """
    withheld = {
        diagnostic.binding_id
        for diagnostic in source_resolution.diagnostics
        if diagnostic.reason == "unresolved_binding"
        and diagnostic.binding_id is not None
        and diagnostic.binding_id in source_resolution.binding_values
    }
    if not withheld:
        return source_resolution
    return source_resolution.model_copy(
        update={
            "binding_values": {
                binding_id: value
                for binding_id, value in source_resolution.binding_values.items()
                if binding_id not in withheld
            },
            "value_outcomes": {
                binding_id: outcome
                for binding_id, outcome in source_resolution.value_outcomes.items()
                if binding_id not in withheld
            },
            "unresolved_binding_ids": tuple(sorted({*source_resolution.unresolved_binding_ids, *withheld})),
        }
    )


def _present_source_gap_diagnostics(
    missing: tuple[tuple[BindingId, CasillaId, BindingSourceKind], ...],
    source_resolution: CalculationSourceResolution,
    not_missing: set[BindingId],
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Add only unresolved source gaps not already represented by a boxed diagnostic."""
    reported_with_box = {
        diagnostic.binding_id
        for diagnostic in source_resolution.diagnostics
        if diagnostic.reason == "unresolved_binding" and diagnostic.casilla_id is not None
    }
    diagnostics = tuple(
        CalculationSourceDiagnostic(
            reason="unresolved_binding",
            source_kind=str(source),
            binding_id=binding_id,
            casilla_id=casilla_id,
            message=(
                f"binding {binding_id!r} (casilla {casilla_id!r}) declares present source "
                f"{source!r} whose resolver produced no value; the bound casilla would otherwise "
                "default to a silent zero. Supply the source records before filing."
            ),
        )
        for binding_id, casilla_id, source in missing
        if binding_id not in not_missing and binding_id not in reported_with_box
    )
    return diagnostics


def add_expected_missing_binding_diagnostics(
    revision: ModeloRevision,
    source_resolution: CalculationSourceResolution,
) -> CalculationSourceResolution:
    """Mark present-source, no-value binding gaps unresolved instead of silent.

    ``revision`` is the compiled :class:`ModeloRevision` whose bound casillas
    are checked for present-source, no-value binding gaps. Every gap is marked
    unresolved, so the engine never reads it as a scalar value. Two are not
    reported, because nothing is missing: a binding the owning resolver
    declared inapplicable to the filer, and a row binding whose values arrived
    on the row channel (one per activity or asset row) rather than as a scalar.

    A gap the owning resolver already reported is reported once: a resolver
    diagnostic that names the box stands, and one that names only the binding
    gives way to the diagnostic naming its box, so one cause never shows at two
    levels.
    """
    missing = expected_but_missing_binding_ids(
        revision,
        owned_sources=frozenset(source_resolution.owned_sources),
        resolved_binding_values=source_resolution.binding_values,
    )
    if not missing:
        return source_resolution
    unresolved_binding_ids = tuple(
        sorted(
            {
                *source_resolution.unresolved_binding_ids,
                *(
                    binding_id
                    for binding_id, _casilla_id, _source in missing
                    if binding_id not in source_resolution.enum_binding_values
                ),
            }
        )
    )
    not_missing = {
        *source_resolution.inapplicable_binding_ids,
        *source_resolution.enum_binding_values,
        *(binding_id for binding_id, _row_index in source_resolution.row_binding_values),
    }
    diagnostics = _present_source_gap_diagnostics(missing, source_resolution, not_missing)
    boxed = {diagnostic.binding_id for diagnostic in diagnostics}
    kept = tuple(
        diagnostic
        for diagnostic in source_resolution.diagnostics
        if diagnostic.reason != "unresolved_binding"
        or diagnostic.casilla_id is not None
        or diagnostic.binding_id not in boxed
    )
    return source_resolution.model_copy(
        update={
            "unresolved_binding_ids": unresolved_binding_ids,
            "diagnostics": kept + diagnostics,
        },
    )


def expected_but_missing_binding_ids(
    revision: ModeloRevision,
    *,
    owned_sources: frozenset[BindingSourceKind],
    resolved_binding_values: Mapping[BindingId, Decimal],
) -> tuple[tuple[BindingId, CasillaId, BindingSourceKind], ...]:
    """Return direct bound bindings whose present source resolved no value.

    ``revision`` is the compiled :class:`ModeloRevision` whose bindings and
    casillas are scanned for present-source, no-value gaps.

    This is the generic, all-modelos silent-zero report. It does not refuse the
    calculation: what it reports blocks filing only where the form prints the
    box (a printed box's gap persists with the calculation and the
    calculation-note gate refuses checking, exporting and recording on it), and
    is worth checking on a working figure. It is deliberately narrower than the
    M202-only hard-blocking gate in
    :func:`~cadrumo.application.modelo.required_binding_gate.require_modelo_required_bindings_resolved`,
    which refuses the calculation outright on ANY declared non-constant binding
    with no resolved value at all and carries no exclusion for the three source
    kinds below. The two gates are not duplicates: this one reports a narrower
    "present source produced no value" shape without refusing the calculation,
    appropriate for modelos where a missing binding does not by itself make the
    figures uncomputable;
    M202's stricter gate reflects that a pago fraccionado cannot be computed
    with any declared input absent (Ley 27/2014 art. 40.2/40.3). Do not widen
    this advisory to M202-level strictness, and do not narrow M202's gate to
    this advisory's exclusions — the divergence is intentional.
    """
    non_silent_sources = frozenset(
        {BindingSourceKind.PREVIOUS_FILING, BindingSourceKind.RELATION_PREFILL, BindingSourceKind.MANUAL_INPUT},
    )
    bindings_by_id = revision_bindings_by_id(revision)
    missing: list[tuple[BindingId, CasillaId, BindingSourceKind]] = []
    for casilla in revision.casillas:
        if casilla.input_kind != InputKind.BOUND or casilla.binding is None:
            continue
        binding = bindings_by_id.get(casilla.binding)
        if binding is None:
            continue
        source = binding.source
        if source in non_silent_sources or source not in owned_sources or binding.id in resolved_binding_values:
            continue
        missing.append((binding.id, casilla.id, source))
    return tuple(missing)
