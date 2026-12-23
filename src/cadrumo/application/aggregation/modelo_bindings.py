"""Repository-backed source-mesh resolvers for modelo registry bindings.

This module is the calculation-facing bridge from bucket-local stores to
:class:`~.source_mesh.CalculationSourceResolution`. Each resolver owns one
:class:`~core.aggregation.BindingSourceKind`, reads the active
:class:`~.source_mesh.CalculationSourceContext`, and materialises binding
values declared on the snapshot's
:class:`~domain.calculations.registry.schema.ModeloRevision`.

The IVA, Renta income, Renta expense, and M130 gasto resolvers delegate their
ledger projection to :mod:`~.iva_ledger`, :mod:`~.renta_income_ledger`,
:mod:`~.renta_ledger`, and :mod:`~.renta_gasto_ledger`. The retenciones
resolver reads the dedicated per-perceptor store through
:mod:`~.retencion_observations_repository`. The separate
:mod:`~.oss_ioss` and :mod:`~.withholding_source` modules follow the same
source-mesh contract for Modelo 369 and Modelo 190 detail counts.

Invoice-backed checks use
:class:`~adapters.persistence.profile.invoices.InvoiceCatalogueRepository` only as supporting
evidence: Modelo 303 domestic IVA remains ledger-owned, while Renta expense
aggregation can attach purchase-invoice evidence to transaction rows before
producing the shared :class:`~.source_mesh.CalculationSourceResolution`.

Declarable observations that no registry binding consumes are reported as
source diagnostics rather than silently blanking the filed calculation;
:class:`InvoiceCatalogue`, the profile's invoice catalogue.
:class:`TransactionCatalogue` holds the ledger movements a resolver reads for its window.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import ClassVar, Final

from ...core.aggregation import BindingSourceKind, BindingValueOutcome, CalculationSourceLineageRole
from ...core.casilla_id import CasillaId
from ...core.i18n.translatable import Translatable as tr
from ...core.irnr import M210GrossIncomeSourceMode
from ...core.period import Period, PeriodError, StandardPeriodCode
from ...core.tipos_actividad import TipoActividad
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.authority_artifact import ProfileDecodeContext
from ...domain.calculations.registry.binding_temporal import NonCalculation
from ...domain.calculations.registry.binding_terminal_origin import TerminalOriginClass
from ...domain.calculations.registry.errors import RegistryError
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.ids import BindingId
from ...domain.calculations.registry.irnr_ledger_bindings import (
    LedgerIrnrIncomeProvider,
    resolve_ledger_irnr_income_aggregation_binding_values,
    unsupported_ledger_irnr_income_observations,
)
from ...domain.calculations.registry.ledger_renta_income_bindings import (
    LedgerRentaIncomeProvider,
    RentaIncomeObservationProtocol,
    UngroundedRentaIncome,
    WithholdingDerivationPartition,
    declared_withholding_binding_ids,
    ledger_renta_withholding_derivation_partition,
    ledger_renta_withholding_value_outcomes,
    renta_income_target_casilla,
    resolve_ledger_renta_income_aggregation_binding_values,
    ungrounded_ledger_renta_income_observations,
    unrouted_ledger_renta_income_quantities,
    unsupported_ledger_renta_income_observations,
)
from ...domain.calculations.registry.schema import ModeloRevision
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.models import Invoice
from ...domain.iva.schema import InvoiceKind
from ...domain.modelos.row_models import Modelo210AgrupacionRentaRow
from ...domain.renta.retencion_soportada_applicability import (
    RetencionSoportadaApplicability,
    arrendamiento_actividad_applicability,
)
from ...domain.renta.retenciones_routing_integrity import resolve_m130_retenciones_route
from ...domain.transactions.irpf_categories import has_activity_irpf_category, has_employment_irpf_category
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ...domain.transactions.tipo_actividad_partitions import (
    agrarian_instalment_activity_codes,
    tipo_actividad_code_set,
)
from ..actividad_asset.ports import ActivityAssetHistoryRepository
from ..invoices.catalogue_reads_ports import (
    InvoiceCatalogueReadPersistenceError,
    InvoiceCatalogueReadPorts,
)
from .activity_applicability import ActivityLedgerApplicability, activity_ledger_applicability
from .errors import AggregationValidationError
from .income_family_not_computed import income_family_not_computed_diagnostics
from .irnr_income_ledger import IrnrIncomeObservation, aggregate_irnr_income_ledger_from_repositories
from .modelo_bindings_actividad_assets import (
    ActivityAssetDisposalExcess,
    activity_asset_disposal_excess,
    activity_asset_disposal_excess_m131_findings,
)
from .modelo_bindings_invoice_iva import (
    out_of_window_summary_diagnostics,
)
from .modelo_bindings_support import (
    STORAGE_DEGRADATION_ERRORS,
    empty_source_resolution,
    revision_has_binding_source,
)
from .movements_left_out import LEFT_OUT_UNPLACED_CAUSES, issues_not_left_out, left_out_movement_diagnostics
from .renta_exchange_differences import exchange_gains
from .renta_imputation import (
    ActivityImputationCriterion,
    ImputationCriteria,
    ImputationFilingHistory,
    ImputationUnresolved,
    accrual_default_provenance,
    accruing_invoices,
    criterion_dependent_invoices,
    declared_imputation_criteria,
    imputation_blocking_diagnostics,
    ledger_sum_outcome,
    linked_accrual_date,
)
from .renta_income_diagnostics import (
    accrued_withholding_unpaid_diagnostics,
    before_activity_start_diagnostics,
    exchange_difference_diagnostics,
    fitted_diagnostic_id_list,
    paid_after_cut_off_diagnostics,
    part_payment_diagnostics,
    rectification_diagnostics,
    rectificativa_netting_diagnostics,
    rental_activity_component_diagnostics,
    unusable_sales_invoice_diagnostics,
)
from .renta_income_ledger import (
    RentaIncomeLedgerAggregation,
    RentalActivityScreen,
    aggregate_renta_income_ledger_from_repositories,
    aggregate_renta_m100_income_ledger_from_repositories,
    aggregate_renta_m131_agrario_income_ledger_from_repositories,
    instalment_basis_observations,
    payment_dated_renta_m100_income_observations,
)
from .renta_income_models import (
    CollectionExchangeGain,
    RentaIncomeLedgerAggregationIssue,
    RentaIncomeLedgerAggregationIssueReason,
    RentaIncomeObservation,
)
from .renta_shared_receipts import divide_shared_receipts, with_shared_payment_rows
from .renta_unplaced_rows import unplaced_row_diagnostics, unplaced_rows
from .retencion_rate_advisory import (
    inferred_actividad_retencion_rate_advisory_observations,
)
from .retencion_soportada_source import declared_activity_epigraphs
from .source_mesh import (
    DIAGNOSTIC_MESSAGE_MAX_LENGTH,
    CalculationSourceContext,
    CalculationSourceDiagnostic,
    CalculationSourceProvenance,
    CalculationSourceResolution,
)
from .source_resolution_operations import sorted_source_ids as sorted_ids
from .source_resolution_operations import (
    source_context_operation,
    source_issue_diagnostics,
    source_provenance_for,
    storage_degradation_resolution,
    unresolved_binding_diagnostics,
)
from .undeclared_activity_advisory import undeclared_activity_income_advisory_observations

#: The catalogue root of the sentence naming why one receipt is placed in no ejercicio and what places it.
_UNPLACED_ROW_LOCALE_ROOT: Final[str] = "aggregation.renta_income_ledger.unplaced"

_M131_AGRARIAN_ACTIVITY_SELECTOR = "modelo-131:selector-m036-volumen-ingresos-agrario"
_M100_RENTAL_ACTIVITY_SELECTOR = "modelo-100:selector-m036-arrendadores-inmuebles"


def _unresolved_rows(
    issues: Iterable[RentaIncomeLedgerAggregationIssue],
) -> tuple[RentaIncomeLedgerAggregationIssue, ...]:
    """The receipts no ejercicio takes, each with one reason of its own beside the unsettled criterion.

    A receipt above its invoice is reported by the row and again by the invoice; the
    invoice's reason comes last and is the one that says what to correct.
    """
    found: dict[tuple[str, bool], RentaIncomeLedgerAggregationIssue] = {}
    for issue in issues:
        if (
            issue.reason is RentaIncomeLedgerAggregationIssueReason.IMPUTATION_UNRESOLVED
            and issue.unplaced_by not in LEFT_OUT_UNPLACED_CAUSES
        ):
            hinges = issue.unplaced_by is ImputationUnresolved.CRITERION_UNSETTLED
            found[issue.transaction_id, hinges] = issue
    return tuple(found.values())


def _agrarian_quarter_target_casilla(context: CalculationSourceContext) -> CasillaId | None:
    """Return the box a revision declares for its agrarian activities' quarter, when it splits them out."""
    return next(
        (
            binding.provider.target_casilla_id
            for binding in context.revision.bindings
            if isinstance(binding.provider, LedgerRentaIncomeProvider) and binding.provider.agrarian_quarter
        ),
        None,
    )


def _irnr_handoff_bound_inputs(
    revision: ModeloRevision,
    binding_values: Mapping[BindingId, Decimal],
) -> dict[CasillaId, Decimal]:
    """Hand each ledger IRNR handoff binding's resolved value to the casilla its provider targets.

    The casilla is a manual box the filer types outside ledger mode, so no casilla
    binds it; the binding declares itself an application handoff and this resolver,
    reached only in ledger mode, writes its value there.
    """
    inputs: dict[CasillaId, Decimal] = {}
    for binding in revision.bindings:
        if not isinstance(binding.provider, LedgerIrnrIncomeProvider):
            continue
        if not isinstance(binding.applicability, NonCalculation):
            continue
        value = binding_values.get(binding.id)
        if value is None:
            continue
        target = binding.provider.target_casilla_id
        inputs[target] = inputs.get(target, Decimal("0")) + value
    return inputs


def _irnr_income_target_casilla(context: CalculationSourceContext) -> CasillaId:
    providers = tuple(
        binding.provider
        for binding in context.revision.bindings
        if isinstance(binding.provider, LedgerIrnrIncomeProvider) and str(binding.provider.modelo) == context.modelo
    )
    targets = {provider.target_casilla_id for provider in providers}
    if len(targets) != 1:
        raise RegistryError(
            "selected revision must declare exactly one IRNR income aggregation target",
            context={"modelo": context.modelo, "target_count": len(targets)},
        )
    return next(iter(targets))


def modelo_bindings_activity_category_matcher(operation: PinnedAuthorityOperation) -> Callable[[Transaction], bool]:
    """Build a predicate matching transactions with an activity IRPF category."""

    def matcher(transaction: Transaction) -> bool:
        return has_activity_irpf_category(
            transaction.irpf_category,
            direction=transaction.direction,
            authority=operation,
        )

    return matcher


def modelo_bindings_employment_category_matcher(operation: PinnedAuthorityOperation) -> Callable[[Transaction], bool]:
    """Build a predicate matching transactions with an employment IRPF category."""

    def matcher(transaction: Transaction) -> bool:
        return has_employment_irpf_category(
            transaction.irpf_category,
            direction=transaction.direction,
            authority=operation,
        )

    return matcher


def _rental_activity_screen(
    context: CalculationSourceContext, period: Period, operation: PinnedAuthorityOperation
) -> RentalActivityScreen:
    """Read which tipos de actividad are rentals, and whether the profile declares one for the ejercicio."""
    return RentalActivityScreen(
        codes=tipo_actividad_code_set(
            _M100_RENTAL_ACTIVITY_SELECTOR, effective_date=period.end_date, authority=operation
        ),
        declared=arrendamiento_actividad_applicability(
            declared_activity_epigraphs(context), effective_date=period.end_date, authority=operation
        )
        is RetencionSoportadaApplicability.DECLARED,
    )


def _rental_tag_missing_diagnostics(
    context: CalculationSourceContext, aggregation: RentaIncomeLedgerAggregation, *, resolver_id: str
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Withhold the activity credit while a rental year holds withholding-bearing rows with no tipo de actividad."""
    untagged = aggregation.rental_tag_missing
    if not untagged:
        return ()
    return unresolved_binding_diagnostics(
        revision=context.revision,
        source_kind="ledger_renta_income_aggregation",
        binding_ids=tuple(sorted(declared_withholding_binding_ids(context.revision))),
        resolver_id=resolver_id,
        message=(
            f"ejercicio {context.filing_year} includes a rental activity, and {len(untagged)} receipt(s) bearing "
            "a retencion record no tipo de actividad, so whether their withholding is the activity's or the "
            "rental's is unknown; set tipo_actividad on each (A01 for the rental): "
            + fitted_diagnostic_id_list(sorted(untagged), budget=DIAGNOSTIC_MESSAGE_MAX_LENGTH // 2)
        )[:DIAGNOSTIC_MESSAGE_MAX_LENGTH],
    )


class LedgerRentaIncomeAggregationSourceResolver:
    """Resolve ``ledger_renta_income_aggregation`` actividad-income bindings.

    Owns :attr:`BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION`. Modelo 130
    uses the cumulative-quarter income path, while Modelo 100 uses the annual
    activity-income path over the same ledger eligibility rules.
    """

    resolver_id: ClassVar[str] = "ledger_renta_income_aggregation"
    owned_sources: ClassVar[tuple[BindingSourceKind, ...]] = (BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION,)

    def __init__(
        self,
        *,
        ports: InvoiceCatalogueReadPorts,
        activity_asset_history_repository: ActivityAssetHistoryRepository,
        transaction_repository: TransactionCatalogueRepositoryProtocol,
        imputation_filings: Callable[[CalculationSourceContext], ImputationFilingHistory] | None = None,
    ) -> None:
        """Bind the catalogue ports and the register, whose bajas can add income to Modelos 130 and 131."""
        self._ports = ports
        self._imputation_filings = imputation_filings
        self._activity_asset_history_repository = activity_asset_history_repository
        self._transaction_repository = transaction_repository

    def resolve(self, context: CalculationSourceContext) -> CalculationSourceResolution:
        """Resolve Renta activity-income observations for one context."""
        if not revision_has_binding_source(context.revision, "ledger_renta_income_aggregation"):
            return empty_source_resolution(self.resolver_id, self.owned_sources)

        aggregation_period = aggregation_period_for_modelo(
            filing_year=context.filing_year,
            code=context.period.registry_token,
        )
        # One source kind, three windows and three targets. Modelo 100 (annual
        # IRPF) folds actividad income over the full ejercicio into casilla 0171;
        # Modelo 130 uses the cumulative-quarter path into casilla 01; Modelo 131
        # takes the quarter alone into casilla 05 and, unlike the other two,
        # narrows the rows first -- to the art. 110.1.c activity set, and away from
        # the subvenciones de capital and indemnizaciones that article excludes.
        target_casilla_id = renta_income_target_casilla(context.revision, modelo=context.modelo)
        criteria = declared_imputation_criteria(
            context.profile.record if context.profile is not None else None,
            self._imputation_filings(context) if self._imputation_filings is not None else None,
        )
        payment_year_values: dict[BindingId, Decimal] = {}
        instalment_basis_values: dict[BindingId, Decimal] = {}
        income_family_diagnostics: tuple[CalculationSourceDiagnostic, ...] = ()
        with source_context_operation(context) as operation:
            profile_decode_context = operation.profile_decode_context()
            activity_category_matcher = modelo_bindings_activity_category_matcher(operation)
            employment_category_matcher = modelo_bindings_employment_category_matcher(operation)
            try:
                if context.modelo == form_for_role("renta.annual", authority=context.operation):
                    rental = _rental_activity_screen(context, aggregation_period, operation)
                    aggregation = self._aggregate_annual(
                        context,
                        aggregation_period,
                        target_casilla_id,
                        criteria,
                        rental=rental,
                        activity_category_matcher=activity_category_matcher,
                        employment_category_matcher=employment_category_matcher,
                    )
                    payment_year_values = self._payment_year_withholding(
                        context,
                        aggregation_period,
                        criteria,
                        rental=rental,
                        target_casilla_id=target_casilla_id,
                        activity_category_matcher=activity_category_matcher,
                        employment_category_matcher=employment_category_matcher,
                    )
                    instalment_basis_values = self._instalment_basis_withholding(context, aggregation)
                    income_family_diagnostics = income_family_not_computed_diagnostics(
                        context,
                        self._ports.transaction_reader.partition_by_date_range(
                            aggregation_period.start_date, aggregation_period.end_date, operation=context.operation
                        ).in_window.values(),
                        authority=operation,
                        resolver_id=self.resolver_id,
                    )
                elif context.modelo == form_for_role("renta.objective_instalment", authority=context.operation):
                    aggregation = self._aggregate_objective_instalment(
                        context,
                        aggregation_period,
                        target_casilla_id,
                        operation=operation,
                        activity_category_matcher=activity_category_matcher,
                        employment_category_matcher=employment_category_matcher,
                    )
                else:
                    aggregation = self._aggregate_quarter(
                        context,
                        aggregation_period,
                        target_casilla_id,
                        criteria,
                        operation=operation,
                        activity_category_matcher=activity_category_matcher,
                        employment_category_matcher=employment_category_matcher,
                    )
                disposal_excess = (
                    ()
                    if context.modelo == form_for_role("renta.annual", authority=context.operation)
                    else activity_asset_disposal_excess(
                        self._activity_asset_history_repository.load(),
                        context=context,
                        period=aggregation_period,
                        transactions=self._transaction_repository,
                        operation=operation,
                    )
                )
            except (InvoiceCatalogueReadPersistenceError, *STORAGE_DEGRADATION_ERRORS) as exc:
                return storage_degradation_resolution(
                    resolver_id=self.resolver_id,
                    owned_sources=self.owned_sources,
                    source_kinds=self.owned_sources,
                    error=exc,
                )
        applicability = activity_ledger_applicability(context, self.owned_sources, authority=context.operation)
        resolution = self._assemble_resolution(
            context,
            aggregation,
            profile_decode_context,
            disposal_excess,
            criteria,
            applicability,
            authority=context.operation,
        )
        return resolution.model_copy(
            update={
                "diagnostics": (*resolution.diagnostics, *income_family_diagnostics),
                "inapplicable_binding_ids": applicability.inapplicable_binding_ids,
                "payment_year_binding_values": payment_year_values,
                "instalment_basis_binding_values": instalment_basis_values,
            }
        )

    def _aggregate_annual(
        self,
        context: CalculationSourceContext,
        period: Period,
        target_casilla_id: CasillaId,
        criteria: ImputationCriteria,
        *,
        rental: RentalActivityScreen,
        activity_category_matcher: Callable[[Transaction], bool],
        employment_category_matcher: Callable[[Transaction], bool],
    ) -> RentaIncomeLedgerAggregation:
        """Aggregate the Modelo 100 activity income over the full ejercicio."""
        return aggregate_renta_m100_income_ledger_from_repositories(
            bucket_id=context.bucket_id,
            period=period,
            modelo=context.modelo,
            target_casilla_id=target_casilla_id,
            activity_category_matcher=activity_category_matcher,
            employment_category_matcher=employment_category_matcher,
            ports=self._ports,
            criteria=criteria,
            rental=rental,
            authority=context.operation,
        )

    def _aggregate_objective_instalment(
        self,
        context: CalculationSourceContext,
        period: Period,
        target_casilla_id: CasillaId,
        *,
        operation: PinnedAuthorityOperation,
        activity_category_matcher: Callable[[Transaction], bool],
        employment_category_matcher: Callable[[Transaction], bool],
    ) -> RentaIncomeLedgerAggregation:
        """Aggregate the Modelo 131 quarter, narrowed to the agrarian activity set."""
        agrarian_activity_codes = frozenset(
            TipoActividad(code)
            for code in tipo_actividad_code_set(
                _M131_AGRARIAN_ACTIVITY_SELECTOR,
                effective_date=period.end_date,
                authority=operation,
            )
        )
        return aggregate_renta_m131_agrario_income_ledger_from_repositories(
            bucket_id=context.bucket_id,
            period=period,
            modelo=context.modelo,
            target_casilla_id=target_casilla_id,
            agrarian_activity_codes=agrarian_activity_codes,
            activity_category_matcher=activity_category_matcher,
            employment_category_matcher=employment_category_matcher,
            ports=self._ports,
            operation=operation,
        )

    def _aggregate_quarter(
        self,
        context: CalculationSourceContext,
        period: Period,
        target_casilla_id: CasillaId,
        criteria: ImputationCriteria,
        *,
        operation: PinnedAuthorityOperation,
        activity_category_matcher: Callable[[Transaction], bool],
        employment_category_matcher: Callable[[Transaction], bool],
    ) -> RentaIncomeLedgerAggregation:
        """Aggregate the cumulative-quarter income, adding the agrarian rows its own box takes."""
        agrarian_target = _agrarian_quarter_target_casilla(context)
        agrarian_codes = frozenset[TipoActividad]()
        if agrarian_target is not None:
            agrarian_codes = agrarian_instalment_activity_codes(
                effective_date=period.end_date,
                authority=operation,
            )
        aggregation = aggregate_renta_income_ledger_from_repositories(
            bucket_id=context.bucket_id,
            period=period,
            modelo=context.modelo,
            target_casilla_id=target_casilla_id,
            activity_category_matcher=activity_category_matcher,
            employment_category_matcher=employment_category_matcher,
            ports=self._ports,
            criteria=criteria,
            excluded_activity_codes=agrarian_codes,
            authority=operation,
        )
        if agrarian_target is None:
            return aggregation
        agrarian = aggregate_renta_m131_agrario_income_ledger_from_repositories(
            bucket_id=context.bucket_id,
            period=period,
            modelo=context.modelo,
            target_casilla_id=agrarian_target,
            agrarian_activity_codes=agrarian_codes,
            activity_category_matcher=activity_category_matcher,
            employment_category_matcher=employment_category_matcher,
            ports=self._ports,
            operation=operation,
            criteria=criteria,
        )
        return aggregation.model_copy(
            update={
                "observations": (*aggregation.observations, *agrarian.observations),
                "issues": (*aggregation.issues, *agrarian.issues),
                "imputation_years": tuple(sorted({*aggregation.imputation_years, *agrarian.imputation_years})),
            }
        )

    def _instalment_basis_withholding(
        self, context: CalculationSourceContext, aggregation: RentaIncomeLedgerAggregation
    ) -> dict[BindingId, Decimal]:
        """State each declared retención binding as the year's last pago fraccionado would credit it."""
        withholding_ids = declared_withholding_binding_ids(context.revision)
        if not withholding_ids:
            return {}
        restated = instalment_basis_observations(
            aggregation.observations,
            self._ports.transaction_reader.load_by_ids(
                sorted({observation.transaction_id for observation in aggregation.observations}),
                operation=context.operation,
            ),
            cut_off=context.period.end_date,
        )
        values = resolve_ledger_renta_income_aggregation_binding_values(context.revision, restated)
        return {binding_id: value for binding_id, value in values.items() if binding_id in withholding_ids}

    def _payment_year_withholding(
        self,
        context: CalculationSourceContext,
        period: Period,
        criteria: ImputationCriteria,
        *,
        rental: RentalActivityScreen,
        target_casilla_id: CasillaId,
        activity_category_matcher: Callable[[Transaction], bool],
        employment_category_matcher: Callable[[Transaction], bool],
    ) -> dict[BindingId, Decimal]:
        """State each declared retención binding's figure by payment year, when accrual can move a receipt."""
        withholding_ids = declared_withholding_binding_ids(context.revision)
        if (
            not withholding_ids
            or criteria.usable(context.filing_year, authority=context.operation)
            is not ActivityImputationCriterion.DEVENGO
        ):
            return {}
        paid = payment_dated_renta_m100_income_observations(
            bucket_id=context.bucket_id,
            period=period,
            target_casilla_id=target_casilla_id,
            activity_category_matcher=activity_category_matcher,
            employment_category_matcher=employment_category_matcher,
            ports=self._ports,
            rental=rental,
            authority=context.operation,
        )
        values = resolve_ledger_renta_income_aggregation_binding_values(context.revision, paid)
        return {binding_id: value for binding_id, value in values.items() if binding_id in withholding_ids}

    def _assemble_resolution(
        self,
        context: CalculationSourceContext,
        aggregation: RentaIncomeLedgerAggregation,
        profile_decode_context: ProfileDecodeContext,
        disposal_excess: tuple[ActivityAssetDisposalExcess, ...],
        criteria: ImputationCriteria,
        applicability: ActivityLedgerApplicability,
        *,
        authority: PinnedAuthorityOperation,
    ) -> CalculationSourceResolution:
        declared_excess = _declared_disposal_excess(context, disposal_excess)
        binding_values = resolve_ledger_renta_income_aggregation_binding_values(
            context.revision,
            (
                *aggregation.observations,
                *declared_excess,
                *aggregation.accrued_unpaid,
                *aggregation.rectificativa_corrections,
                *_declared_exchange_gains(context, aggregation),
            ),
        )
        unresolved_rows = _unresolved_rows(aggregation.issues)
        # Fail-closed advisory parity with the IVA screen: a non-zero declarable
        # income whose target_casilla_id matches no ledger_renta_income_aggregation
        # binding would otherwise be silently dropped (no-silent-under-declaration).
        unrouted = unsupported_ledger_renta_income_observations(context.revision, aggregation.observations)
        # Second, distinct screen: rows a binding DOES consume but whose
        # contribution rests on bank cash because no invoice substrate was
        # recorded. The fallback is deliberately kept (dropping an untagged
        # income row under-declares by its whole value), so this is the only
        # thing standing between the operator and a silently mis-measured
        # income casilla.
        ungrounded = ungrounded_ledger_renta_income_observations(context.revision, aggregation.observations)
        # Third screen, on the axis the two above cannot see. Both of those key
        # on the ROW, and every observation is built with target_casilla_id="01"
        # whatever fact a binding reads off it -- so a row consumed for its
        # income reads as routed while a SECOND, independent quantity it carries
        # (the retención suffered) reaches no binding at all. Without this the
        # taxpayer's whole retención credit can disappear with both other
        # screens clean.
        unrouted_quantities = unrouted_ledger_renta_income_quantities(context.revision, aggregation.observations)
        # Fourth screen, reading the one axis the three above cannot: a row the
        # retención binding DOES consume, by a binding that deliberately leaves
        # its figure out. An excluded row and a row that suffered nothing both
        # contribute nothing, so the difference has to travel beside the value.
        derivation = ledger_renta_withholding_derivation_partition(context.revision, aggregation.observations)
        source_transaction_ids = sorted_ids(
            _one_per_movement(aggregation.observations), lambda observation: observation.transaction_id
        )
        diagnostics = (
            self._ledger_screening_diagnostics(context, aggregation, criteria, applicability)
            + self._imputation_diagnostics(context, aggregation, criteria, binding_values, unresolved_rows)
            + _unrouted_observation_diagnostics(context, unrouted, resolver_id=self.resolver_id)
            + tuple(
                CalculationSourceDiagnostic(
                    reason="unrouted_declarable_quantity",
                    source_kind="ledger_renta_income_aggregation",
                    resolver_id=self.resolver_id,
                    message=(
                        f"{len(quantity.observations)} income row(s) carry {quantity.total} EUR of "
                        f"{quantity.fact!r}, which no ledger_renta_income_aggregation binding on revision "
                        f"{context.revision.id!r} draws; that amount is not declared on this calculation. "
                        f"The rows themselves ARE consumed for their income, so no other screen reports them"
                    ),
                )
                for quantity in unrouted_quantities
            )
            + self._advisory_diagnostics(
                context,
                aggregation,
                profile_decode_context,
                disposal_excess,
                ungrounded=ungrounded,
                derivation=derivation,
            )
        )
        value_outcomes = _resolved_income_value_outcomes(
            context,
            aggregation,
            binding_values,
            invoices=self._ports.invoice_reader.load(operation=authority),
            criteria=criteria,
            authority=authority,
        )
        diagnostics = _named_routed_withholding_box(context, diagnostics)
        # A binding reported unresolved hands nothing on, the casilla 06 handoff included:
        # the calculation withholds its value, so the box it is routed to must not hold it.
        withheld = {item.binding_id for item in diagnostics if item.reason == "unresolved_binding"}
        bound_inputs = _m130_retenciones_backend_inputs(
            context,
            {binding_id: value for binding_id, value in binding_values.items() if binding_id not in withheld},
        )
        return CalculationSourceResolution(
            resolver_id=self.resolver_id,
            owned_sources=self.owned_sources,
            binding_values=binding_values,
            bound_inputs_by_casilla_id=bound_inputs,
            source_transaction_ids=source_transaction_ids,
            diagnostics=diagnostics,
            value_outcomes=value_outcomes,
            provenance=(
                *self._income_provenance(declared_excess, aggregation, _declared_exchange_gains(context, aggregation)),
                *self._accrual_default_provenance(context, aggregation, criteria, unresolved_rows),
            ),
        )

    def _ledger_screening_diagnostics(
        self,
        context: CalculationSourceContext,
        aggregation: RentaIncomeLedgerAggregation,
        criteria: ImputationCriteria,
        applicability: ActivityLedgerApplicability,
    ) -> tuple[CalculationSourceDiagnostic, ...]:
        """Report the window, issue, unpaid-withholding, part-payment and late-payment findings."""
        rectification_invoices = self._ports.invoice_reader.load(operation=context.operation)
        return (
            out_of_window_summary_diagnostics(
                aggregation.out_of_window_summary,
                source_kind="ledger_renta_income_aggregation",
                resolver_id=self.resolver_id,
            )
            + source_issue_diagnostics(
                issues_not_left_out(aggregation.issues),
                source_kind="ledger_renta_income_aggregation",
                resolver_id=self.resolver_id,
                suppressed_reasons=frozenset({RentaIncomeLedgerAggregationIssueReason.IMPUTATION_UNRESOLVED})
                | applicability.not_activity_row_reasons,
            )
            + left_out_movement_diagnostics(
                aggregation.issues,
                source_kind="ledger_renta_income_aggregation",
                resolver_id=self.resolver_id,
                suppressed_reasons=applicability.not_activity_row_reasons,
            )
            + accrued_withholding_unpaid_diagnostics(aggregation.accrued_unpaid, resolver_id=self.resolver_id)
            + before_activity_start_diagnostics(aggregation.before_activity_start, resolver_id=self.resolver_id)
            + exchange_difference_diagnostics(aggregation.exchange_differences, resolver_id=self.resolver_id)
            + part_payment_diagnostics(aggregation.observations, resolver_id=self.resolver_id)
            + paid_after_cut_off_diagnostics(aggregation.observations, resolver_id=self.resolver_id)
            + rental_activity_component_diagnostics(aggregation.observations, resolver_id=self.resolver_id)
            + _rental_tag_missing_diagnostics(context, aggregation, resolver_id=self.resolver_id)
            + rectificativa_netting_diagnostics(aggregation.rectificativa_corrections, resolver_id=self.resolver_id)
            + rectification_diagnostics(
                self._retention_receipts(context, rectification_invoices),
                rectification_invoices,
                bucket_id=context.bucket_id,
                year=context.filing_year,
                criteria=criteria,
                resolver_id=self.resolver_id,
                authority=context.operation,
            )
        )

    def _imputation_diagnostics(
        self,
        context: CalculationSourceContext,
        aggregation: RentaIncomeLedgerAggregation,
        criteria: ImputationCriteria,
        binding_values: Mapping[BindingId, Decimal],
        unresolved_rows: tuple[RentaIncomeLedgerAggregationIssue, ...],
    ) -> tuple[CalculationSourceDiagnostic, ...]:
        """Report what blocks the imputation election, except for the objective-estimation modelo.

        A row placement question withholds only the boxes that row can reach. The
        agrarian quarter box admits only rows tagged with an agrarian activity and the
        cumulative box never does, so each is asked about its own rows: a filer with no
        agrarian row has nothing to place there, whatever the criterion.
        """
        if context.modelo == form_for_role("renta.objective_instalment", authority=context.operation):
            return ()
        agrarian_target = _agrarian_quarter_target_casilla(context)
        agrarian_bindings = frozenset(
            binding.id
            for binding in context.revision.bindings
            if isinstance(binding.provider, LedgerRentaIncomeProvider)
            and agrarian_target is not None
            and binding.provider.target_casilla_id == agrarian_target
        )
        agrarian_row_ids = (
            self._agrarian_row_ids(
                context,
                (
                    *(issue.transaction_id for issue in unresolved_rows),
                    *(observation.transaction_id for observation in aggregation.observations),
                ),
            )
            if agrarian_bindings
            else frozenset[str]()
        )
        agrarian_unresolved = tuple(issue for issue in unresolved_rows if issue.transaction_id in agrarian_row_ids)
        main_unresolved = tuple(issue for issue in unresolved_rows if issue.transaction_id not in agrarian_row_ids)
        held_rows = tuple(issue.transaction_id for issue in unplaced_rows(main_unresolved))
        main_observations = tuple(
            observation
            for observation in aggregation.observations
            if observation.transaction_id not in agrarian_row_ids
        )
        agrarian_observations = tuple(
            observation for observation in aggregation.observations if observation.transaction_id in agrarian_row_ids
        )
        invoices = self._ports.invoice_reader.load(operation=context.operation)
        window_start = date(context.filing_year, 1, 1)
        main = imputation_blocking_diagnostics(
            source_kind="ledger_renta_income_aggregation",
            resolver_id=self.resolver_id,
            revision=context.revision,
            binding_ids=tuple(binding_id for binding_id in binding_values if binding_id not in agrarian_bindings),
            criteria=criteria,
            year=context.filing_year,
            activity_present=bool(
                main_observations
                or main_unresolved
                or accruing_invoices(
                    invoices.values(),
                    kind=InvoiceKind.ISSUED,
                    bucket_id=context.bucket_id,
                    start=window_start,
                    end=context.period.end_date,
                    criteria=criteria,
                    authority=context.operation,
                )
            ),
            criterion_dependent=self._criterion_dependent_income(
                context, criteria, invoices, start=window_start, held_rows=held_rows
            ),
            routed_casillas=_routed_withholding_casillas(context),
            unresolved_details=(
                *(issue.detail for issue in main_unresolved),
                *(
                    f"{ImputationUnresolved.EUR_VALUE_UNKNOWN.value}: issued invoice {number} accrues with no "
                    "EUR value; stamp its rate"
                    for number in aggregation.accrued_without_eur_value
                ),
                *aggregation.rectificativa_refused,
            ),
            unplaced_rows=held_rows,
            touched_years=aggregation.imputation_years,
            authority=context.operation,
        )
        agrarian = imputation_blocking_diagnostics(
            source_kind="ledger_renta_income_aggregation",
            resolver_id=self.resolver_id,
            revision=context.revision,
            binding_ids=tuple(binding_id for binding_id in binding_values if binding_id in agrarian_bindings),
            criteria=criteria,
            year=context.filing_year,
            activity_present=bool(agrarian_observations or agrarian_unresolved),
            unresolved_details=tuple(issue.detail for issue in agrarian_unresolved),
            unplaced_rows=tuple(issue.transaction_id for issue in unplaced_rows(agrarian_unresolved)),
            touched_years=aggregation.imputation_years,
            authority=context.operation,
        )
        return (
            main
            + agrarian
            + unplaced_row_diagnostics(
                unresolved_rows,
                locale_root=_UNPLACED_ROW_LOCALE_ROOT,
                source_kind="ledger_renta_income_aggregation",
                resolver_id=self.resolver_id,
            )
        )

    def _criterion_dependent_income(
        self,
        context: CalculationSourceContext,
        criteria: ImputationCriteria,
        invoices: InvoiceCatalogue,
        *,
        start: date,
        held_rows: Collection[str],
    ) -> tuple[str, ...]:
        """While the year's criterion is unsettled, name the issued invoices it would place differently."""
        if criteria.unsettled(context.filing_year, authority=context.operation) is None:
            return ()

        end = context.period.end_date
        accruing = [
            invoice
            for invoice in invoices.values()
            if (accrual := linked_accrual_date(invoice, kind=InvoiceKind.ISSUED, authority=context.operation))
            is not None
            and start <= accrual <= end
        ]
        linked = {row_id for invoice in accruing for row_id in invoice.linked_transaction_ids}
        reader = self._ports.transaction_reader
        # A receipt paying several invoices settles each by its part, as the income rows read it.
        divided = divide_shared_receipts(
            with_shared_payment_rows(
                reader.load_by_ids(sorted(linked), operation=context.operation),
                invoices,
                reader,
                bucket_id=context.bucket_id,
                operation=context.operation,
            ),
            invoices,
            bucket_id=context.bucket_id,
            authority=context.operation,
        )

        def receipts(invoice: Invoice) -> tuple[Transaction, ...]:
            return tuple(
                row
                for row_id in invoice.linked_transaction_ids
                if (row := divided.transactions.get(row_id)) is not None
            )

        held_parts = [part for part, movement in divided.sources.items() if movement.transaction_id in held_rows]
        return criterion_dependent_invoices(
            (divided.invoices.invoices[invoice.invoice_id] for invoice in accruing),
            receipts,
            kind=InvoiceKind.ISSUED,
            bucket_id=context.bucket_id,
            start=start,
            end=end,
            held_rows=(*held_rows, *held_parts),
            authority=context.operation,
        )

    def _agrarian_row_ids(self, context: CalculationSourceContext, among: Iterable[str]) -> frozenset[str]:
        """Return the ones among ``among`` tagged with an activity the agrarian quarter box admits."""
        with source_context_operation(context) as operation:
            codes = agrarian_instalment_activity_codes(effective_date=context.period.end_date, authority=operation)
        return frozenset(
            row.transaction_id
            for row in self._ports.transaction_reader.load_by_ids(
                sorted(set(among)), operation=context.operation
            ).values()
            if row.tipo_actividad in codes
        )

    def _retention_receipts(
        self, context: CalculationSourceContext, invoices: InvoiceCatalogue
    ) -> TransactionCatalogue:
        """Read the receipts citing an invoice of the bucket that states a retención, the only rows it can pay late."""
        bearing = sorted(
            invoice.invoice_id
            for invoice in invoices.values()
            if invoice.bucket_id == context.bucket_id and invoice.retention_amount not in (None, 0)
        )
        if not bearing:
            return TransactionCatalogue.from_transactions((), authority=context.operation)
        citing = self._ports.transaction_reader.transaction_ids_citing_invoices(bearing, operation=context.operation)
        return self._ports.transaction_reader.load_by_ids(
            sorted({row for rows in citing.values() for row in rows}), operation=context.operation
        )

    def _advisory_diagnostics(
        self,
        context: CalculationSourceContext,
        aggregation: RentaIncomeLedgerAggregation,
        profile_decode_context: ProfileDecodeContext,
        disposal_excess: tuple[ActivityAssetDisposalExcess, ...],
        *,
        ungrounded: UngroundedRentaIncome,
        derivation: WithholdingDerivationPartition,
    ) -> tuple[CalculationSourceDiagnostic, ...]:
        """Report the grounding, derivation, invoice, rate, silence and disposal advisories."""
        return (
            _ungrounded_income_diagnostics(ungrounded, resolver_id=self.resolver_id)
            + _withholding_derivation_diagnostics(derivation, resolver_id=self.resolver_id)
            + unusable_sales_invoice_diagnostics(aggregation.observations, resolver_id=self.resolver_id)
            + inferred_actividad_retencion_rate_advisory_observations(
                aggregation.observations,
                bucket_id=context.bucket_id,
                profile_decode_context=profile_decode_context,
                resolver_id=self.resolver_id,
                profile=context.profile,
                authority=context.operation,
            )
            # Fourth screen, and the only one that can speak when there are NO
            # observations at all. Every screen above reasons about rows that
            # reached the aggregation; an activity-narrowed projection whose rows
            # were all excluded produces an empty set, so each of them is silent
            # by construction and their silence must not read as confirmation
            # that the casilla is legitimately zero.
            + undeclared_activity_income_advisory_observations(
                aggregation,
                context.revision,
                resolver_id=self.resolver_id,
            )
            + (
                activity_asset_disposal_excess_m131_findings(disposal_excess, resolver_id=self.resolver_id)
                if context.modelo == form_for_role("renta.objective_instalment", authority=context.operation)
                else ()
            )
        )

    def _accrual_default_provenance(
        self,
        context: CalculationSourceContext,
        aggregation: RentaIncomeLedgerAggregation,
        criteria: ImputationCriteria,
        unresolved_rows: Sequence[RentaIncomeLedgerAggregationIssue],
    ) -> tuple[CalculationSourceProvenance, ...]:
        """State each ejercicio whose income accrual placed as the legal default, the window's when it holds any.

        The objective-estimation instalment takes its volume by bank date and reads no criterion.
        """
        if context.modelo == form_for_role("renta.objective_instalment", authority=context.operation):
            return ()
        placed = (
            aggregation.observations
            or aggregation.accrued_unpaid
            or aggregation.rectificativa_corrections
            or unresolved_rows
        )
        return accrual_default_provenance(
            (*aggregation.imputation_years, *((context.filing_year,) if placed else ())),
            criteria,
            resolver_id=self.resolver_id,
            source=BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION,
            authority=context.operation,
        )

    def _income_provenance(
        self,
        declared_excess: tuple[ActivityAssetDisposalExcess, ...],
        aggregation: RentaIncomeLedgerAggregation,
        gains: tuple[CollectionExchangeGain, ...],
    ) -> tuple[CalculationSourceProvenance, ...]:
        """Trace the disposal excess, the unpaid accrued invoices, the exchange gains and each income row."""
        return (
            _disposal_excess_provenance(declared_excess, resolver_id=self.resolver_id)
            + tuple(
                CalculationSourceProvenance(
                    resolver_id=self.resolver_id,
                    resolved_binding_source=BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION,
                    contributor_source_kind="ledger_renta_income_aggregation",
                    contributor_binding_source=BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION,
                    lineage_role=CalculationSourceLineageRole.PRIMARY,
                    source_ref=accrued.transaction_id,
                    parent_source_ref=None,
                    terminal_origin=TerminalOriginClass.LEDGER_AGGREGATE,
                )
                for accrued in (*aggregation.accrued_unpaid, *aggregation.rectificativa_corrections, *gains)
            )
            + source_provenance_for(
                _one_per_movement(aggregation.observations),
                lambda observation: CalculationSourceProvenance(
                    resolver_id=self.resolver_id,
                    resolved_binding_source=BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION,
                    contributor_source_kind="ledger_renta_income_aggregation",
                    contributor_binding_source=BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION,
                    lineage_role=CalculationSourceLineageRole.PRIMARY,
                    source_ref=f"transaction:{observation.transaction_id}",
                    parent_source_ref=None,
                    terminal_origin=TerminalOriginClass.LEDGER_AGGREGATE,
                ),
            )
        )


def _one_per_movement(observations: Sequence[RentaIncomeObservation]) -> tuple[RentaIncomeObservation, ...]:
    """Return the first observation of each movement: one that pays several invoices has one for each."""
    first: dict[str, RentaIncomeObservation] = {}
    for observation in observations:
        first.setdefault(observation.transaction_id, observation)
    return tuple(first.values())


def _unrouted_observation_diagnostics(
    context: CalculationSourceContext,
    unrouted: Sequence[RentaIncomeObservationProtocol],
    *,
    resolver_id: str,
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Name each income observation that no income binding consumes."""
    return tuple(
        CalculationSourceDiagnostic(
            reason="unrouted_observation",
            source_kind="ledger_renta_income_aggregation",
            resolver_id=resolver_id,
            message=(
                f"declarable renta income observation (target_casilla_id="
                f"{observation.target_casilla_id!r}, gross_amount={observation.gross_amount}) "
                f"is not consumed by any ledger_renta_income_aggregation binding on revision "
                f"{context.revision.id!r}; its income is not declared on this calculation"
            ),
        )
        for observation in unrouted
    )


def _declared_disposal_excess(
    context: CalculationSourceContext,
    disposal_excess: tuple[ActivityAssetDisposalExcess, ...],
) -> tuple[ActivityAssetDisposalExcess, ...]:
    """Keep the disposal excess a direct-estimation calculation declares as income."""
    if context.modelo != form_for_role("renta.direct_instalment", authority=context.operation):
        return ()
    return tuple(row for row in disposal_excess if not row.agrarian and row.error is None)


def _declared_exchange_gains(
    context: CalculationSourceContext, aggregation: RentaIncomeLedgerAggregation
) -> tuple[CollectionExchangeGain, ...]:
    """Return the exchange gains the pago fraccionado adds to its income; the annual return has a box of its own."""
    if context.modelo != form_for_role("renta.direct_instalment", authority=context.operation):
        return ()
    return exchange_gains(
        aggregation.exchange_differences,
        target_casilla_id=renta_income_target_casilla(context.revision, modelo=context.modelo),
    )


def _resolved_income_value_outcomes(
    context: CalculationSourceContext,
    aggregation: RentaIncomeLedgerAggregation,
    binding_values: Mapping[BindingId, Decimal],
    *,
    invoices: InvoiceCatalogue,
    criteria: ImputationCriteria,
    authority: GovernedFactSource,
) -> dict[BindingId, BindingValueOutcome]:
    """State what each resolved income-source value rests on, withholding and income alike.

    An issued invoice accruing in the window with its money banked outside it
    leaves no row here, so it counts against a zero as a row would; for a
    withholding binding only an invoice stating a retencion does.
    """
    with source_context_operation(context):
        accruing = accruing_invoices(
            invoices.values(),
            kind=InvoiceKind.ISSUED,
            bucket_id=context.bucket_id,
            start=date(aggregation.period.filing_year, 1, 1),
            end=aggregation.period.end_date,
            criteria=criteria,
            authority=authority,
        )
    withholding = ledger_renta_withholding_value_outcomes(context.revision, aggregation.observations)
    bearing_invoice = any(invoice.retention_amount for invoice in accruing)
    outcomes: dict[BindingId, BindingValueOutcome] = {}
    for binding_id, value in binding_values.items():
        stated = withholding.get(binding_id)
        if stated is None:
            outcomes[binding_id] = ledger_sum_outcome(
                value,
                rows_present=bool(aggregation.observations or aggregation.accrued_unpaid),
                accruing_invoice_present=bool(accruing),
            )
        else:
            outcomes[binding_id] = BindingValueOutcome.FROM_BEARING_ROWS if bearing_invoice else stated
    return outcomes


def _disposal_excess_provenance(
    declared_excess: tuple[ActivityAssetDisposalExcess, ...],
    *,
    resolver_id: str,
) -> tuple[CalculationSourceProvenance, ...]:
    """Name the register disposals whose excess the income binding drew on."""
    return tuple(
        CalculationSourceProvenance(
            resolver_id=resolver_id,
            resolved_binding_source=BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION,
            contributor_source_kind="activity_asset_disposal_excess",
            contributor_binding_source=None,
            lineage_role=CalculationSourceLineageRole.PRIMARY,
            source_ref=row.source_ref,
            parent_source_ref=None,
            terminal_origin=TerminalOriginClass.LEDGER_AGGREGATE,
        )
        for row in declared_excess
    )


def _ungrounded_income_consequence(facts: frozenset[str]) -> str:
    """Describe what a missing base does to the income casilla, per declared fact.

    The two base-reading facts fail in opposite directions, so naming the
    consequence precisely is what makes the advisory actionable: an operator
    who reads "contributed nothing" knows the return is under-declared, while
    "bank cash stood in for the base" warns the figure may be wrong either way.

    Kept short deliberately: this text shares its 512-character diagnostic
    budget with the dropped-retención-credit clause added in
    :func:`_ungrounded_income_diagnostics`, so headroom here is headroom for
    the transaction-id sample, not free prose.
    """
    folds_cash = "ingresos_integros_sum" in facts
    contributes_zero = "taxable_base_sum" in facts
    if folds_cash and contributes_zero:
        return "bank cash filled the ingresos_integros_sum binding while taxable_base_sum got nothing"
    if contributes_zero:
        return "these rows contributed nothing to taxable_base_sum, under-declaring by their full base"
    return "bank cash stood in for the base imponible, which is not the ingresos íntegros this casilla declares"


INFERRED_RETENCION_EXCLUDED_SOURCE_KIND = "inferred_actividad_retencion_excluded"
"""Source kind for the retención rows a declared-only credit leaves out."""

UNRESOLVED_RETENCION_SOURCE_KIND = "unresolved_actividad_retencion"
"""Source kind for the retención rows whose figure is unknown rather than zero."""


def _withholding_derivation_diagnostics(
    derivation: WithholdingDerivationPartition,
    *,
    resolver_id: str,
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Report what the declared-only retención credit left out.

    Two findings, each about a distinct state the resolved value cannot carry.

    An INFERRED row holds a figure reconstructed from invoice gross minus cash
    received. It is excluded on purpose, and it is also recoverable: the operator
    records the retención on the invoice and the figure becomes a declared one.
    So the count and the amount are both reported, because the amount is what
    the taxpayer is currently not claiming.

    An UNRESOLVED row has no determinable figure at all: no substrate to derive
    one from, or an inference the registry's maximum supported rate refused.
    Reporting it as zero would assert a proven nothing-withheld, which is exactly
    the collapse ``no-silent-under-declaration`` forbids.

    How far the credit itself reaches is not this resolver's statement: a
    binding that reads it declares its own grade cap, and the canonical
    resolution step reports a capped value for every resolver together.

    Returns an empty tuple when the revision declares no declared-only retención
    binding and the rows carried nothing, which is how a revision without the
    credit stays silent.
    """
    findings: list[CalculationSourceDiagnostic] = []
    if derivation.inferred_observations:
        sampled = sorted(observation.transaction_id for observation in derivation.inferred_observations)
        findings.append(
            CalculationSourceDiagnostic(
                reason="inferred_retencion_excluded_from_credit",
                resolver_id=resolver_id,
                source_kind=INFERRED_RETENCION_EXCLUDED_SOURCE_KIND,
                message=(
                    f"{len(derivation.inferred_observations)} issued-invoice row(s) carry "
                    f"{derivation.inferred_total} EUR of retención reconstructed from invoice gross minus "
                    f"cash received. A reconstruction is not the recorded figure a credit against the cuota "
                    f"rests on, so that amount is NOT claimed. Transactions: {', '.join(sampled)}"
                ),
                remedy=(
                    "Record the retención the client practised on each issued invoice, or obtain the "
                    "payer's certificate, and recalculate; the figure then enters the credit as a "
                    "declared one."
                ),
            ),
        )
    if derivation.unresolved_observations:
        sampled = sorted(observation.transaction_id for observation in derivation.unresolved_observations)
        findings.append(
            CalculationSourceDiagnostic(
                reason="unresolved_retencion_substrate",
                resolver_id=resolver_id,
                source_kind=UNRESOLVED_RETENCION_SOURCE_KIND,
                message=(
                    f"{len(derivation.unresolved_observations)} issued-invoice row(s) leave the retención "
                    f"UNKNOWN rather than absent: the substrate does not determine one, or the implied rate "
                    f"exceeded the maximum the registry supports and the figure was refused. Neither is a "
                    f"proven nothing withheld. Transactions: {', '.join(sampled)}"
                ),
                remedy=(
                    "Record the invoice base and the retención for each transaction, then recalculate; "
                    "until then the credit is incomplete by an unknown amount."
                ),
            ),
        )
    return tuple(findings)


def _ungrounded_income_diagnostics(
    ungrounded: UngroundedRentaIncome,
    *,
    resolver_id: str,
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Project base-less income contributions into ONE advisory per aggregation.

    Deliberately aggregate rather than per-row: an advisory that fires once per
    transaction trains operators to ignore it, and the actionable unit here is
    "how much of my declared income has no invoice behind it", not each row.
    The count and the summed cash are always exact; only the transaction-id
    list is abbreviated, and the omitted count is stated so the truncation is
    visible rather than silent.

    The id list is fitted to the diagnostic's own character budget rather than
    to a fixed number of ids. Bounding by id COUNT was a proxy for the real
    constraint: :class:`CalculationSourceDiagnostic` caps ``message`` at
    :data:`DIAGNOSTIC_MESSAGE_MAX_LENGTH`, transaction ids are long and
    variable-length, and three of them already overflowed a five-id sample --
    raising ``ValidationError`` from inside the advisory and taking down the
    whole calculation. A safety net that crashes as soon as it has several
    things to report is worse than none, so the budget is now measured, not
    assumed.

    The message names both halves of the harm, not just the income
    mis-measurement. Every row this screen catches has grounding
    ``CASH_FALLBACK`` (no declared ``taxable_base``), and the withheld-amount
    inference in ``_renta_income_ledger`` refuses to run without that same
    base -- so each of these rows *also* contributes zero to the
    ``declared_withheld_amount_sum`` binding, silently dropping the ISSUED-side
    retención credit (RIRPF art. 110.3.a) alongside the income figure. This is
    the credit the taxpayer is owed on income already invoiced to a client; it
    is unrelated to the per-perceptor retenedor-liability store a RECEIVED
    invoice routes into, which this screen never reads. The count and summed
    cash reused below are the same values the income clause already computed,
    not a second derivation.

    Returns an empty tuple when every consumed row declared its substrate.
    """
    observations = ungrounded.observations
    if not observations:
        return ()
    total = sum((observation.gross_amount for observation in observations), Decimal("0"))
    sampled = sorted(observation.transaction_id for observation in observations)
    preamble = (
        f"{len(observations)} actividad-económica income row(s) totalling {total} EUR lack a "
        f"taxable_base, so {_ungrounded_income_consequence(ungrounded.facts)}. Their retención "
        f"credit is also lost, since it needs the same missing base. Classify each transaction "
        f"in the ledger with its taxable base. Transactions: "
    )
    return (
        CalculationSourceDiagnostic(
            reason="ungrounded_income_substrate",
            source_kind="ledger_renta_income_aggregation",
            resolver_id=resolver_id,
            message=preamble + fitted_diagnostic_id_list(sampled, budget=DIAGNOSTIC_MESSAGE_MAX_LENGTH - len(preamble)),
        ),
    )


def _routed_withholding_casillas(context: CalculationSourceContext) -> dict[BindingId, CasillaId]:
    """The box the calculation hands the ledger's retenciones to, by the binding no casilla binds."""
    route = resolve_m130_retenciones_route(effective_date=context.period.end_date, authority=context.operation)
    if context.modelo != route.modelo_id:
        return {}
    return {route.binding_id: route.output_casilla}


def _named_routed_withholding_box(
    context: CalculationSourceContext, diagnostics: tuple[CalculationSourceDiagnostic, ...]
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Name casilla 06 on a withheld retención binding that the calculation hands to that box.

    No casilla binds the routed binding, so its diagnostic would otherwise name no box and
    the box it feeds would carry no warning while its figure is withheld.
    """
    route = resolve_m130_retenciones_route(effective_date=context.period.end_date, authority=context.operation)
    if context.modelo != route.modelo_id:
        return diagnostics
    return tuple(
        diagnostic.model_copy(update={"casilla_id": route.output_casilla})
        if diagnostic.reason == "unresolved_binding"
        and diagnostic.binding_id == route.binding_id
        and diagnostic.casilla_id is None
        else diagnostic
        for diagnostic in diagnostics
    )


def _m130_retenciones_backend_inputs(
    context: CalculationSourceContext,
    binding_values: Mapping[BindingId, Decimal],
) -> dict[CasillaId, Decimal]:
    """Redirect the selected registry binding route to its declared endpoint."""
    route = resolve_m130_retenciones_route(effective_date=context.period.end_date, authority=context.operation)
    if context.modelo != route.modelo_id:
        return {}
    value = binding_values.get(route.binding_id)
    if value is None:
        return {}
    return {route.output_casilla: value}


class LedgerIrnrIncomeAggregationSourceResolver:
    """Resolve the selected-code M210 ``ledger_irnr_income_aggregation`` source.

    This resolver owns M210 ``rendimientos_integros`` only when the persisted
    gross-income source mode is ``ledger``.
    It passes the durable official tipo-renta selection through to the classifier
    rather than using the conceptual rate token, so codes such as ``01`` and
    ``03`` cannot be merged merely because they share a rate concept.
    """

    resolver_id: ClassVar[str] = "ledger_irnr_income_aggregation"
    owned_sources: ClassVar[tuple[BindingSourceKind, ...]] = (BindingSourceKind.LEDGER_IRNR_INCOME_AGGREGATION,)

    def __init__(self, *, transaction_repository: TransactionCatalogueRepositoryProtocol) -> None:
        """Bind the transaction repository for this source."""
        self._transaction_repository = transaction_repository

    def resolve(self, context: CalculationSourceContext) -> CalculationSourceResolution:
        """Resolve IRNR income for the calculation context."""
        if context.m210_gross_income_source_mode is not M210GrossIncomeSourceMode.LEDGER:
            # The registry declares the optional M210 source unconditionally so
            # its selector remains validated.  Manual mode deliberately elects
            # not to produce a value, though, and that is a handled source
            # state—not an unenrolled-source advisory on every manual M210 run.
            return empty_source_resolution(self.resolver_id, self.owned_sources)
        if not revision_has_binding_source(context.revision, "ledger_irnr_income_aggregation"):
            return empty_source_resolution(self.resolver_id, self.owned_sources)
        selected_official_tipo_renta_code = context.m210_official_tipo_renta_code
        if selected_official_tipo_renta_code is None:
            return CalculationSourceResolution(
                resolver_id=self.resolver_id,
                owned_sources=self.owned_sources,
                diagnostics=(
                    CalculationSourceDiagnostic(
                        reason="source_domain_not_ready",
                        source_kind="ledger_irnr_income_aggregation",
                        resolver_id=self.resolver_id,
                        message=(
                            "M210 ledger income binding requires the durable official tipo-renta code selection; "
                            "the conceptual formula token cannot select a ledger source"
                        ),
                    ),
                ),
            )

        aggregation_period = aggregation_period_for_modelo(
            filing_year=context.filing_year,
            code=context.period.registry_token,
        )
        target_casilla_id = _irnr_income_target_casilla(context)
        with source_context_operation(context) as operation:
            try:
                aggregation = aggregate_irnr_income_ledger_from_repositories(
                    bucket_id=context.bucket_id,
                    period=aggregation_period,
                    revision=context.revision,
                    modelo=context.modelo,
                    target_casilla_id=target_casilla_id,
                    selected_official_tipo_renta_code=selected_official_tipo_renta_code,
                    transaction_repository=self._transaction_repository,
                    operation=operation,
                )
            except STORAGE_DEGRADATION_ERRORS as exc:
                return storage_degradation_resolution(
                    resolver_id=self.resolver_id,
                    owned_sources=self.owned_sources,
                    source_kinds=self.owned_sources,
                    error=exc,
                )

        binding_values = resolve_ledger_irnr_income_aggregation_binding_values(
            context.revision,
            aggregation.observations,
        )
        unrouted = unsupported_ledger_irnr_income_observations(context.revision, aggregation.observations)
        return CalculationSourceResolution(
            resolver_id=self.resolver_id,
            owned_sources=self.owned_sources,
            binding_values=binding_values,
            bound_inputs_by_casilla_id=_irnr_handoff_bound_inputs(context.revision, binding_values),
            detail_rows=_irnr_annual_agrupacion_renta_rows(context, aggregation.observations),
            source_transaction_ids=sorted_ids(aggregation.observations, lambda observation: observation.transaction_id),
            diagnostics=out_of_window_summary_diagnostics(
                aggregation.out_of_window_summary,
                source_kind="ledger_irnr_income_aggregation",
                resolver_id=self.resolver_id,
            )
            + source_issue_diagnostics(
                issues_not_left_out(aggregation.issues),
                source_kind="ledger_irnr_income_aggregation",
                resolver_id=self.resolver_id,
            )
            + left_out_movement_diagnostics(
                aggregation.issues,
                source_kind="ledger_irnr_income_aggregation",
                resolver_id=self.resolver_id,
            )
            + tuple(
                CalculationSourceDiagnostic(
                    reason="unrouted_observation",
                    source_kind="ledger_irnr_income_aggregation",
                    resolver_id=self.resolver_id,
                    message=(
                        "declarable M210 IRNR gross-income observation "
                        f"(target_casilla_id={observation.target_casilla_id!r}, "
                        f"gross_income_amount={observation.gross_income_amount}) is not consumed by any "
                        "ledger_irnr_income_aggregation binding on revision "
                        f"{context.revision.id!r}; its income is not declared on this calculation"
                    ),
                )
                for observation in unrouted
            ),
            provenance=source_provenance_for(
                aggregation.observations,
                lambda observation: CalculationSourceProvenance(
                    resolver_id=self.resolver_id,
                    resolved_binding_source=BindingSourceKind.LEDGER_IRNR_INCOME_AGGREGATION,
                    contributor_source_kind="ledger_irnr_income_aggregation",
                    contributor_binding_source=BindingSourceKind.LEDGER_IRNR_INCOME_AGGREGATION,
                    lineage_role=CalculationSourceLineageRole.PRIMARY,
                    source_ref=f"transaction:{observation.transaction_id}",
                    parent_source_ref=None,
                    terminal_origin=TerminalOriginClass.LEDGER_AGGREGATE,
                ),
            ),
        )


def _irnr_annual_agrupacion_renta_rows(
    context: CalculationSourceContext,
    observations: Sequence[IrnrIncomeObservation],
) -> tuple[Modelo210AgrupacionRentaRow, ...]:
    """Derive annual M210 grouping evidence from the admitted classifications."""
    if context.period.standard_code is not StandardPeriodCode.ANNUAL:
        return ()
    return tuple(
        Modelo210AgrupacionRentaRow(
            source_id=observation.transaction_id,
            tipo_renta_code=observation.official_tipo_renta_code,
            importe=observation.gross_income_amount,
            tipo_gravamen=observation.applicable_rate,
            pagador_mode=observation.payer_mode,
            pagador_id=observation.payer_id,
            deriva_de_bien_derecho=observation.asset_or_right_id is not None,
            bien_derecho_id=observation.asset_or_right_id,
        )
        for observation in observations
    )


def aggregation_period_for_modelo(*, filing_year: int, code: str) -> Period:
    """Translate a canonical ``StandardPeriodCode`` token to a core period.

    Accepts only the span-shaped canonical AEAT tokens the calc engine and the
    CLI ledger filter share: quarters (``1T``-``4T``), the annual period
    (``0A``), and months (``01``-``12``). The result is the typed core
    :class:`Period` consumed by ledger filters. Any other token raises
    :class:`AggregationValidationError`.
    """
    normalized = code.strip().upper()
    try:
        resolved = Period.from_year_and_code(filing_year, normalized)
    except PeriodError as exc:
        raise AggregationValidationError(
            tr("aggregation.modelo_bindings.errors.unsupported_period"),
            context={"filing_year": str(filing_year), "period": code},
        ) from exc
    if not resolved.has_date_span():
        raise AggregationValidationError(
            tr("aggregation.modelo_bindings.errors.unsupported_period"),
            context={"filing_year": str(filing_year), "period": code},
        )
    return resolved
