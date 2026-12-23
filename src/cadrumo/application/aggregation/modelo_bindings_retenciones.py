"""Per-perceptor retenciones source resolver for modelo calculation bindings.

The ledger movements a window's invoice and prize readings share are read once
as a :class:`TransactionCatalogue`.
"""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, ClassVar

from ...core.aggregation import BindingSourceKind, CalculationSourceLineageRole
from ...core.i18n.translatable import Translatable as tr
from ...core.modelo import Modelo
from ...core.period import Period
from ...domain.calculations.registry.binding_terminal_origin import TerminalOriginClass
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.retenciones_bindings import (
    resolve_retenciones_aggregation_binding_row_values,
    resolve_retenciones_aggregation_binding_values,
)
from ...domain.filing.declared_party_name_filing import PartyNameRefusals
from ...domain.modelos.calculation_revision_sources import CalculationNoteFact, CalculationNoteSentence
from ..calculations.m111_no_retenciones import M111_NO_RETENCIONES_PROFILE_PATH, is_m111_no_retenciones_period
from ..calculations.m115_no_relevant_payments import (
    M115_NO_RELEVANT_PAYMENT_PROFILE_PATH,
    is_m115_no_relevant_payment_period,
)
from ..invoices.source_resolver_ports import CounterpartyFilingNameReader, InvoiceSourcePersistenceError
from .errors import RetencionesWindowEmptyError, RetencionesWindowUnplacedError
from .ledger_payment_withholding import (
    UncapturedPrizePayment,
    captured_ledger_transaction_ids,
    settles_prize_withholding,
    uncaptured_prize_payments,
)
from .modelo_bindings_support import (
    STORAGE_DEGRADATION_ERRORS,
    empty_source_resolution,
    revision_has_binding_source,
)
from .preconditions import AggregationPreconditionCondition, aggregation_no_recovery_verdict
from .received_invoice_withholding import (
    ReceivedInvoiceWithholding,
    ReceivedInvoiceWithholdingFinding,
    ReceivedInvoiceWithholdingFindingKind,
    captured_invoice_ids,
    holds_received_retencion,
    received_invoice_withholding,
    received_retencion_invoices,
)
from .retencion_observations_repository import (
    RetencionObservationPersistenceError,
    RetencionObservationPorts,
)
from .retencion_rate_advisory import (
    administrador_retencion_rate_advisory_observations,
)
from .retenciones import (
    RetencionesAggregation,
    RetencionObservation,
    aggregate_retenciones_111,
    aggregate_retenciones_115,
    aggregate_retenciones_123,
    aggregate_retenciones_180,
    aggregate_retenciones_190,
    aggregate_retenciones_193,
)
from .source_mesh import (
    CalculationSourceContext,
    CalculationSourceDiagnostic,
    CalculationSourceProvenance,
    CalculationSourceResolution,
)
from .source_resolution_operations import (
    source_context_operation,
    source_provenance_for,
    storage_degradation_resolution,
)
from .withholding_modelo_routing import annual_source_observations_modelo, invoice_evidence_modelos
from .withholding_party_names import PerceptorReference, declare_perceptors, perceptor_name_refusal_diagnostics

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.calculations.registry.ids import BindingId
    from ...domain.calculations.registry.schema import ModeloRevision
    from ...domain.invoices.models import Invoice
    from ...domain.transactions.models import TransactionCatalogue
    from ..invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts, TransactionCatalogueReader

_RETENCIONES_AGGREGATORS = {
    Modelo("111").value: aggregate_retenciones_111,
    Modelo("115").value: aggregate_retenciones_115,
    Modelo("123").value: aggregate_retenciones_123,
    Modelo("180").value: aggregate_retenciones_180,
    Modelo("190").value: aggregate_retenciones_190,
    Modelo("193").value: aggregate_retenciones_193,
}


class RetencionesAggregationSourceResolver:
    """Source mesh resolver for the dedicated per-perceptor retención store.

    Reads the bucket-scoped per-perceptor retención observations
    (:class:`~.retencion_observations_repository.RetencionObservationRepository`)
    for the modelo's period and materialises the declared retenciones aggregation
    bindings through the matching validated aggregator. Modelo 115 consumes the
    quarterly URBAN_RENTAL count/base; annual summary modelos consume the same
    family store for their distinct-NIF count. Modelo 190's percepciones count is
    handled by :class:`~.withholding_source.WithholdingSourceResolver`.

    Beside the store it reads the two records a person keeps that a window's
    captured evidence may not declare yet: the received invoices stating a
    retención (:func:`~.received_invoice_withholding.received_invoice_withholding`)
    and the paid prizes awaiting capture
    (:func:`~.ledger_payment_withholding.uncaptured_prize_payments`). Both
    reach the declaration through the same blocking diagnostics, so a record
    the window is missing is never read as a proven zero.
    """

    resolver_id: ClassVar[str] = "retenciones_aggregation"
    owned_sources: ClassVar[tuple[BindingSourceKind, ...]] = (BindingSourceKind.RETENCIONES_AGGREGATION,)

    def __init__(
        self,
        *,
        ports: RetencionObservationPorts,
        m111_no_retenciones_periods: frozenset[tuple[int, str]] = frozenset(),
        m115_no_relevant_payment_periods: frozenset[tuple[int, str]] = frozenset(),
        invoice_catalogue: InvoiceCatalogueReadPorts | None = None,
        filing_names: CounterpartyFilingNameReader | None = None,
    ) -> None:
        """Use the required retención-observation capability bundle.

        ``m111_no_retenciones_periods`` and ``m115_no_relevant_payment_periods``
        are the periods the profile states paid nothing subject to the modelo's
        retención; only they let an empty window calculate, at zero.
        ``invoice_catalogue`` lets a periodic modelo read the received invoices
        that state a retención beside the stored allocations; without it only
        the store is read. ``filing_names`` is absent where no record naming a
        perceptor is built; no name slot is then filled and none is reported.
        """
        self._ports = ports
        self._m111_no_retenciones_periods = m111_no_retenciones_periods
        self._m115_no_relevant_payment_periods = m115_no_relevant_payment_periods
        self._invoice_catalogue = invoice_catalogue
        self._filing_names = filing_names

    def _degraded(self, error: BaseException) -> CalculationSourceResolution:
        return storage_degradation_resolution(
            resolver_id=self.resolver_id,
            owned_sources=self.owned_sources,
            source_kinds=self.owned_sources,
            error=error,
        )

    def _row_values_and_name_diagnostics(
        self,
        context: CalculationSourceContext,
        aggregation: RetencionesAggregation,
        *,
        operation: PinnedAuthorityOperation,
    ) -> tuple[dict[tuple[BindingId, int], Decimal | str | int | bool], tuple[CalculationSourceDiagnostic, ...]]:
        """Return the type-2 row values and the diagnostics for each perceptor name left unfiled.

        Raises:
            InvoiceSourcePersistenceError: The declared filing names cannot be read.
        """
        if self._filing_names is None:
            return (
                resolve_retenciones_aggregation_binding_row_values(context.revision, aggregation, authority=operation),
                (),
            )
        perceptors = declare_perceptors(
            (
                PerceptorReference(
                    country_code="", tax_id=row.perceptor_nif, row_ref="", printed_name=row.perceptor_name
                )
                for row in aggregation.type2_rows
            ),
            self._filing_names,
            operation=operation,
        )
        refusals = PartyNameRefusals(modelo=str(context.modelo))
        values = resolve_retenciones_aggregation_binding_row_values(
            context.revision,
            aggregation,
            parties=perceptors.parties,
            party_name_refusals=refusals,
            authority=operation,
        )
        return values, perceptor_name_refusal_diagnostics(
            refusals.refusals, perceptors, context=context, resolver_id=self.resolver_id
        )

    @staticmethod
    def aggregate(
        modelo: str,
        observations: tuple[RetencionObservation, ...],
        *,
        period: Period,
        operation: PinnedAuthorityOperation,
    ) -> RetencionesAggregation:
        """Aggregate per-perceptor retención observations for ``modelo``.

        The ONE canonical retenciones aggregation entry point. Both this
        resolver's live calculate path (:meth:`resolve`) and the per-modelo
        aggregation service (:func:`~.service.aggregate_per_modelo`, the CLI
        ``aggregate`` / pull surface) route through this single method over the
        shared :data:`_RETENCIONES_AGGREGATORS` dispatch, so the calculate and
        pull surfaces produce byte-identical aggregation and cannot drift
        (``aeat-calculation-aggregation``). Raises ``KeyError``
        for a non-retenciones modelo, matching the prior service dispatch.
        """
        return _RETENCIONES_AGGREGATORS[modelo](tuple(observations), period=period, operation=operation)

    @staticmethod
    def supports_modelo(modelo: str) -> bool:
        """Return whether this canonical retenciones dispatcher owns ``modelo``."""
        return modelo in _RETENCIONES_AGGREGATORS

    def load_calculation_observations(
        self,
        *,
        modelo: str,
        period: Period,
        revision: ModeloRevision,
        authority: GovernedFactSource,
    ) -> tuple[RetencionObservation, ...] | None:
        """Return the stored retención rows the calculation reads for ``modelo`` in ``period``.

        ``None`` when ``revision`` declares no ``retenciones_aggregation``
        binding, or declares one for a modelo with no retenciones aggregator:
        the calculation then reads nothing from this store, which is a different
        fact from reading an empty window. Modelo 180 reads the year's active
        Modelo 115 windows; every other modelo reads its own window.

        :meth:`resolve` and the per-modelo aggregate report both read through
        here, so the report summarises exactly the rows the calculation
        materialises rather than a window of its own choosing.

        Parameter types: ``revision`` (:class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision`).
        """
        if (
            not revision_has_binding_source(revision, "retenciones_aggregation")
            or modelo not in _RETENCIONES_AGGREGATORS
        ):
            return None
        if (source_modelo := annual_source_observations_modelo(modelo, authority=authority)) is not None:
            return self._ports.repository.load_annual_source_observations(source_modelo, period.filing_year)
        return self._ports.repository.load_observations(modelo, period)

    def invoice_stated_withholding(
        self,
        *,
        bucket_id: str,
        modelo: str,
        period: Period,
        stored: tuple[RetencionObservation, ...],
        authority: PinnedAuthorityOperation,
        movements: MovementsReadOnce | None = None,
    ) -> ReceivedInvoiceWithholding:
        """Read the received invoices a periodic modelo declares, beside the ``stored`` rows.

        The calculation and the per-modelo aggregate report both read through
        here, so the report counts and holds back exactly what the calculation
        does. Annual summaries, and a resolver composed without the invoice
        catalogue, read no invoice. ``movements`` shares one ledger read with the
        window's prize reading.
        """
        if (
            self._invoice_catalogue is None
            or annual_source_observations_modelo(modelo, authority=authority) is not None
            or modelo not in invoice_evidence_modelos(authority=authority)
        ):
            return ReceivedInvoiceWithholding(observations=(), findings=())
        invoices = self._invoice_catalogue.invoice_reader.load(operation=authority)
        if not holds_received_retencion(invoices, bucket_id=bucket_id):
            # Without a received invoice stating a retención no movement is read, so none is decrypted.
            return ReceivedInvoiceWithholding(observations=(), findings=())
        return received_invoice_withholding(
            invoices,
            (movements or MovementsReadOnce(self._invoice_catalogue.transaction_reader)).paying(
                received_retencion_invoices(invoices, bucket_id=bucket_id), operation=authority
            ),
            bucket_id=bucket_id,
            modelo=modelo,
            period=period,
            captured_invoice_ids=captured_invoice_ids(stored),
            authority=authority,
        )

    def uncaptured_prize_withholding(
        self,
        *,
        modelo: str,
        period: Period,
        stored: tuple[RetencionObservation, ...],
        authority: PinnedAuthorityOperation,
        movements: MovementsReadOnce | None = None,
    ) -> tuple[UncapturedPrizePayment, ...]:
        """Read the window's paid prizes that bear retención and no ``stored`` allocation declares.

        A resolver composed without the ledger catalogue reads no movement, so
        it reports nothing rather than reporting an absence it cannot see.
        """
        if self._invoice_catalogue is None or not settles_prize_withholding(modelo, authority=authority):
            return ()
        return uncaptured_prize_payments(
            (movements or MovementsReadOnce(self._invoice_catalogue.transaction_reader)).dated_in(
                period, operation=authority
            ),
            modelo=modelo,
            period=period,
            captured_transaction_ids=captured_ledger_transaction_ids(stored),
            authority=authority,
        )

    def unworkable_window_refusal(
        self, context: CalculationSourceContext
    ) -> RetencionesWindowEmptyError | RetencionesWindowUnplacedError | None:
        """Return the refusal a calculation of ``context``'s window meets before anything is written, or ``None``.

        A window holding no stored and no invoice-stated retención is refused when
        a received invoice states one it cannot place or a paid prize awaits
        capture: every retenciones box would stay unworked, and the caller cannot
        supply them. An empty window is refused only for a modelo with no profile
        detail recording a period without retenciones, since nothing could clear
        its zero; an empty Modelo 111 or 115 window calculates at zero, proven
        only once the profile states the period. A store that cannot be read is
        not judged here: :meth:`resolve` reports it as degraded.
        """
        try:
            stored = self.load_calculation_observations(
                modelo=context.modelo,
                period=context.period,
                revision=context.revision,
                authority=context.operation,
            )
        except (RetencionObservationPersistenceError, *STORAGE_DEGRADATION_ERRORS):
            return None
        if stored is None or stored:
            return None
        movements = self._movements_read_once()
        invoices = self.invoice_stated_withholding(
            bucket_id=context.bucket_id,
            modelo=context.modelo,
            period=context.period,
            stored=stored,
            authority=context.operation,
            movements=movements,
        )
        if invoices.observations:
            return None
        prizes = self.uncaptured_prize_withholding(
            modelo=context.modelo,
            period=context.period,
            stored=stored,
            authority=context.operation,
            movements=movements,
        )
        unplaced = tuple(finding for finding in invoices.findings if finding.blocking)
        if unplaced or prizes:
            return _unplaced_window_refusal(context, unplaced, prizes)
        if invoices.findings or _attestation_door(context) is not None:
            return None
        return _empty_window_refusal(context)

    def _movements_read_once(self) -> MovementsReadOnce | None:
        """One ledger read for the invoice and prize readings of a single window."""
        return (
            None if self._invoice_catalogue is None else MovementsReadOnce(self._invoice_catalogue.transaction_reader)
        )

    def _attested_empty_profile_path(self, context: CalculationSourceContext) -> str | None:
        """Return the profile detail stating ``context``'s period paid nothing subject to its retención, or ``None``."""
        if is_m111_no_retenciones_period(
            source_modelo=context.modelo,
            filing_year=context.filing_year,
            period_token=context.period.registry_token,
            attested_periods=self._m111_no_retenciones_periods,
            operation=context.operation,
        ):
            return M111_NO_RETENCIONES_PROFILE_PATH
        if context.modelo == form_for_role(
            "withholding.lease_periodic", authority=context.operation
        ) and is_m115_no_relevant_payment_period(
            filing_year=context.filing_year,
            period_token=context.period.registry_token,
            attested_periods=self._m115_no_relevant_payment_periods,
        ):
            return M115_NO_RELEVANT_PAYMENT_PROFILE_PATH
        return None

    def _empty_window_resolution(
        self, context: CalculationSourceContext, profile_path: str, *, stated: bool
    ) -> CalculationSourceResolution:
        """Materialise an empty window's zero, resting it on the profile detail at ``profile_path`` once it is stated.

        Stated, the profile's answer is the zero's terminal origin. Unstated,
        nothing proves it: the store's silence cannot tell a period that paid
        nothing subject to retención from one whose payment is missing, so the
        zero is an empty fold with no terminal origin, and its note withholds
        checking, exporting and filing until the profile states the period.
        """
        with source_context_operation(context) as operation:
            aggregation = self.aggregate(context.modelo, (), period=context.period, operation=operation)
            try:
                rows, name_diagnostics = self._row_values_and_name_diagnostics(
                    context, aggregation, operation=operation
                )
            except InvoiceSourcePersistenceError as exc:
                return self._degraded(exc)
        window = f"{context.filing_year}:{context.period.registry_token}"
        if stated:
            source_ref = f"profile:{context.bucket_id}:{profile_path}:{window}"
            note = _attested_empty_diagnostic(self.resolver_id, context, source_ref=source_ref)
            provenance = (
                CalculationSourceProvenance(
                    resolver_id=self.resolver_id,
                    resolved_binding_source=BindingSourceKind.RETENCIONES_AGGREGATION,
                    contributor_source_kind=BindingSourceKind.RETENCIONES_AGGREGATION.value,
                    contributor_binding_source=BindingSourceKind.RETENCIONES_AGGREGATION,
                    lineage_role=CalculationSourceLineageRole.PRIMARY,
                    source_ref=source_ref,
                    parent_source_ref=None,
                    terminal_origin=TerminalOriginClass.PROFILE_FIELD,
                ),
            )
        else:
            source_ref = f"retenciones_window:{context.modelo}:{window}"
            note = _unstated_empty_diagnostic(
                self.resolver_id, context, profile_path=profile_path, source_ref=source_ref
            )
            provenance = ()
        return CalculationSourceResolution(
            resolver_id=self.resolver_id,
            owned_sources=self.owned_sources,
            binding_values=resolve_retenciones_aggregation_binding_values(
                context.revision, aggregation, authority=context.operation
            ),
            row_binding_values=rows,
            diagnostics=(*name_diagnostics, note),
            provenance=provenance,
        )

    def resolve(self, context: CalculationSourceContext) -> CalculationSourceResolution:
        """Resolve the retenciones binding values for the declared modelo context."""
        try:
            observations = self.load_calculation_observations(
                modelo=context.modelo,
                period=context.period,
                revision=context.revision,
                authority=context.operation,
            )
        except (RetencionObservationPersistenceError, *STORAGE_DEGRADATION_ERRORS) as exc:
            return storage_degradation_resolution(
                resolver_id=self.resolver_id,
                owned_sources=self.owned_sources,
                source_kinds=self.owned_sources,
                error=exc,
            )
        if observations is None:
            return empty_source_resolution(self.resolver_id, self.owned_sources)
        movements = self._movements_read_once()
        invoices = self.invoice_stated_withholding(
            bucket_id=context.bucket_id,
            modelo=context.modelo,
            period=context.period,
            stored=observations,
            authority=context.operation,
            movements=movements,
        )
        prizes = self.uncaptured_prize_withholding(
            modelo=context.modelo,
            period=context.period,
            stored=observations,
            authority=context.operation,
            movements=movements,
        )
        observations = (*observations, *invoices.observations)
        findings = (
            *(
                received_invoice_finding_diagnostic(
                    finding, resolver_id=self.resolver_id, source_kind="retenciones_aggregation"
                )
                for finding in invoices.findings
            ),
            *(_uncaptured_prize_diagnostic(self.resolver_id, payment) for payment in prizes),
        )
        if not observations and findings:
            return CalculationSourceResolution(
                resolver_id=self.resolver_id,
                owned_sources=self.owned_sources,
                unresolved_binding_ids=_retenciones_binding_ids(context.revision),
                diagnostics=findings,
            )
        if not observations:
            door = _attestation_door(context)
            if door is None:
                raise _empty_window_refusal(context)
            return self._empty_window_resolution(
                context, door, stated=self._attested_empty_profile_path(context) is not None
            )
        with source_context_operation(context) as operation:
            aggregation = self.aggregate(
                context.modelo,
                tuple(observations),
                period=context.period,
                operation=operation,
            )
            try:
                row_values, name_diagnostics = self._row_values_and_name_diagnostics(
                    context, aggregation, operation=operation
                )
            except InvoiceSourcePersistenceError as exc:
                return self._degraded(exc)
        return CalculationSourceResolution(
            resolver_id=self.resolver_id,
            owned_sources=self.owned_sources,
            binding_values=resolve_retenciones_aggregation_binding_values(
                context.revision, aggregation, authority=context.operation
            ),
            row_binding_values=row_values,
            diagnostics=(
                *name_diagnostics,
                *administrador_retencion_rate_advisory_observations(
                    observations, effective_date=context.period.end_date, authority=context.operation
                ),
                *findings,
            ),
            provenance=source_provenance_for(
                aggregation.rollups,
                lambda rollup: CalculationSourceProvenance(
                    resolver_id=self.resolver_id,
                    resolved_binding_source=BindingSourceKind.RETENCIONES_AGGREGATION,
                    contributor_source_kind="retenciones_aggregation",
                    contributor_binding_source=BindingSourceKind.RETENCIONES_AGGREGATION,
                    lineage_role=CalculationSourceLineageRole.PRIMARY,
                    source_ref=f"perceptor:{rollup.perceptor_nif}",
                    parent_source_ref=None,
                    terminal_origin=TerminalOriginClass.PERCEPTOR_OBSERVATION,
                ),
            ),
        )


class MovementsReadOnce:
    """Ledger movements read once each and shared: by a window's invoice and prize readings, or a year's quarters."""

    __slots__ = ("_dated", "_paying", "_reader")

    def __init__(self, reader: TransactionCatalogueReader) -> None:
        """Read through ``reader``, holding each reading for the next caller."""
        self._reader = reader
        self._dated: dict[Period, TransactionCatalogue] = {}
        self._paying: dict[tuple[str, ...], TransactionCatalogue] = {}

    def dated_in(self, period: Period, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        """The movements any of whose dates lies in ``period``, which holds every prize paid in it."""
        if period not in self._dated:
            self._dated[period] = self._reader.load_dated_in_range(
                period.start_date, period.end_date, operation=operation
            )
        return self._dated[period]

    def paying(self, invoices: tuple[Invoice, ...], *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        """The movements ``invoices`` name or that name them, read by key."""
        invoice_ids = tuple(invoice.invoice_id for invoice in invoices)
        if invoice_ids not in self._paying:
            paying = {transaction_id for invoice in invoices for transaction_id in invoice.linked_transaction_ids}
            citing = self._reader.transaction_ids_citing_invoices(invoice_ids, operation=operation)
            paying.update(transaction_id for transaction_ids in citing.values() for transaction_id in transaction_ids)
            self._paying[invoice_ids] = self._reader.load_by_ids(sorted(paying), operation=operation)
        return self._paying[invoice_ids]


def _attestation_door(context: CalculationSourceContext) -> str | None:
    """Return the profile detail that records a period of ``context``'s modelo without retenciones, or ``None``.

    Modelo 111 and Modelo 115 each have one; no other withholding modelo does.
    """
    if context.modelo == form_for_role("withholding.work_periodic", authority=context.operation):
        return M111_NO_RETENCIONES_PROFILE_PATH
    if context.modelo == form_for_role("withholding.lease_periodic", authority=context.operation):
        return M115_NO_RELEVANT_PAYMENT_PROFILE_PATH
    return None


def _empty_window_refusal(context: CalculationSourceContext) -> RetencionesWindowEmptyError:
    """Refuse a period of a withholding modelo with no attestation door that holds no retención.

    Without a profile detail saying the period paid nothing subject to
    retención, a zero could never be cleared, so the words say only what is
    missing.
    """
    from ..modelo.work_form_wording import period_words
    from ..operations.error_detail import served_words_language

    return RetencionesWindowEmptyError(
        tr("application.aggregation.retenciones.window_empty"),
        context={"modelo": str(context.modelo), "period": period_words(context.period, served_words_language())},
        precondition_verdict=aggregation_no_recovery_verdict(
            AggregationPreconditionCondition.RETENCIONES_OBSERVATIONS_PRESENT,
            facts={
                "modelo": str(context.modelo),
                "filing_year": str(context.filing_year),
                "period": context.period.registry_token,
                "source_kind": "retenciones_aggregation",
            },
        ),
        next_step=None,
    )


def _unplaced_window_refusal(
    context: CalculationSourceContext,
    findings: tuple[ReceivedInvoiceWithholdingFinding, ...],
    prizes: tuple[UncapturedPrizePayment, ...],
) -> RetencionesWindowUnplacedError:
    """Refuse a window whose only retenciones sit on records it cannot place, naming each record in a sentence.

    Where exactly one record is named and it is one movement, the refusal opens
    that movement in the Libro.
    """
    from ..ledger.period_options import ledger_quarter_holding
    from ..modelo.calculation_notes import note_fact_text
    from ..modelo.calculation_preparation import open_movement_step
    from ..modelo.work_form_wording import period_words
    from ..operations.error_detail import served_words_language

    language = served_words_language()
    facts = (*(_finding_fact(finding) for finding in findings), *(_prize_fact(payment) for payment in prizes))
    steps = (
        *((finding.transaction_ids, None) for finding in findings),
        *(((payment.transaction_id,), ledger_quarter_holding(payment.paid_on)) for payment in prizes),
    )
    next_step = None
    if len(steps) == 1 and len(steps[0][0]) == 1:
        (transaction_id,), period = steps[0]
        next_step = open_movement_step(transaction_id, period=period)
    return RetencionesWindowUnplacedError(
        tr("application.aggregation.retenciones.window_unplaced"),
        context={
            "modelo": str(context.modelo),
            "period": period_words(context.period, language),
            "findings": " ".join(note_fact_text(fact, locale=language.value) for fact in facts),
        },
        precondition_verdict=aggregation_no_recovery_verdict(
            AggregationPreconditionCondition.RETENCIONES_OBSERVATIONS_PRESENT,
            facts={
                "modelo": str(context.modelo),
                "filing_year": str(context.filing_year),
                "period": context.period.registry_token,
                "source_kind": "retenciones_aggregation",
            },
        ),
        next_step=next_step,
    )


_FINDING_SENTENCES = {
    ReceivedInvoiceWithholdingFindingKind.INCOME_KIND_UNDECLARED: (
        CalculationNoteSentence.WITHHOLDING_INVOICE_KIND_UNDECLARED
    ),
    ReceivedInvoiceWithholdingFindingKind.ENTITY_PROFESSIONAL_FEE: (
        CalculationNoteSentence.WITHHOLDING_INVOICE_ENTITY_PROFESSIONAL_FEE
    ),
    ReceivedInvoiceWithholdingFindingKind.RECIPIENT_UNKNOWN: (
        CalculationNoteSentence.WITHHOLDING_INVOICE_RECIPIENT_UNKNOWN
    ),
    ReceivedInvoiceWithholdingFindingKind.NON_RESIDENT: CalculationNoteSentence.WITHHOLDING_INVOICE_NON_RESIDENT,
    ReceivedInvoiceWithholdingFindingKind.RATE_UNRECOGNISED: (
        CalculationNoteSentence.WITHHOLDING_INVOICE_RATE_UNRECOGNISED
    ),
    ReceivedInvoiceWithholdingFindingKind.RENT_RATE_UNRECOGNISED: (
        CalculationNoteSentence.WITHHOLDING_INVOICE_RENT_RATE_UNRECOGNISED
    ),
    ReceivedInvoiceWithholdingFindingKind.INVOICE_INCOMPLETE: CalculationNoteSentence.WITHHOLDING_INVOICE_INCOMPLETE,
}
"""The sentence that states each reason a received invoice's whole retención reaches no declaration."""


def _attested_empty_diagnostic(
    resolver_id: str, context: CalculationSourceContext, *, source_ref: str
) -> CalculationSourceDiagnostic:
    """Say the zero rests on the profile's statement, and that no return is due for such a period.

    RIRPF art. 108.1: no negative return is presented for a period in which no
    income subject to retención was paid.
    """
    return CalculationSourceDiagnostic(
        reason="withholding_period_attested_empty",
        source_kind="retenciones_aggregation",
        resolver_id=resolver_id,
        source_ref=source_ref,
        message=(
            f"Modelo {context.modelo} {context.filing_year} {context.period.registry_token} has an explicit "
            "no-relevant-payment attestation; its retention values are materialised as zero. "
            "This is local preparation evidence, not AEAT submission evidence."
        ),
        fact=CalculationNoteFact.of(
            CalculationNoteSentence.WITHHOLDING_PERIOD_ATTESTED_EMPTY,
            modelo=str(context.modelo),
            start=context.period.start_date.isoformat(),
            end=context.period.end_date.isoformat(),
        ),
        legal_refs=("rd-439-2007:art-108",),
    )


def _unstated_empty_diagnostic(
    resolver_id: str, context: CalculationSourceContext, *, profile_path: str, source_ref: str
) -> CalculationSourceDiagnostic:
    """Say the zero rests on nothing yet, and name the profile question that settles it.

    RIRPF art. 108.1: no negative return is presented for a period in which no
    income subject to retención was paid, while one is due where such income
    was paid without retención. Empty records cannot tell the two apart, so the
    zero waits for the person's statement before it is checked or filed.
    """
    return CalculationSourceDiagnostic(
        reason="withholding_period_unstated_empty",
        source_kind="retenciones_aggregation",
        resolver_id=resolver_id,
        source_ref=source_ref,
        message=(
            f"Modelo {context.modelo} {context.filing_year} {context.period.registry_token} holds no retención "
            f"and {profile_path} does not list the period; its retention values are materialised as zero, "
            "unproven until the profile states that nothing subject to retención was paid."
        ),
        fact=CalculationNoteFact.of(
            CalculationNoteSentence.WITHHOLDING_PERIOD_UNSTATED_EMPTY,
            modelo=str(context.modelo),
            start=context.period.start_date.isoformat(),
            end=context.period.end_date.isoformat(),
            field=profile_path,
        ),
        legal_refs=("rd-439-2007:art-108",),
    )


def _partly_paid_diagnostic(
    finding: ReceivedInvoiceWithholdingFinding, *, resolver_id: str, source_kind: str
) -> CalculationSourceDiagnostic:
    """Name an invoice declared in proportion to its payments, with the share declared and the share left out.

    The figure is right for the payments recorded (RIRPF art. 78), so nothing is
    held back; a payment the person made and did not link is what this reveals.
    """
    return CalculationSourceDiagnostic(
        reason="withholding_invoice_partly_paid",
        source_kind=source_kind,
        resolver_id=resolver_id,
        source_ref=f"invoice:{finding.invoice_id}",
        message=(
            f"received invoice {finding.invoice_id} is partly paid: {finding.recognised_retencion} of its "
            f"{finding.retencion} retención is declared and {finding.outstanding_retencion} is "
            "recognised by no payment yet"
        ),
        fact=CalculationNoteFact.of(
            CalculationNoteSentence.WITHHOLDING_INVOICE_PARTLY_PAID,
            invoice=finding.invoice_number,
            counterparty=finding.counterparty_name,
            amount=finding.retencion,
            paid=finding.recognised_retencion,
            remainder=finding.outstanding_retencion,
        ),
    )


def received_invoice_finding_diagnostic(
    finding: ReceivedInvoiceWithholdingFinding, *, resolver_id: str, source_kind: str
) -> CalculationSourceDiagnostic:
    """Hold back the declaration on a received invoice whose stated retención it cannot place.

    The retención was recorded, so completing the declaration without it would
    under-declare; the note names the invoice so the person can put it right. A
    partly paid invoice is declared in proportion, so it is only named.
    """
    if finding.kind is ReceivedInvoiceWithholdingFindingKind.PARTLY_PAID:
        return _partly_paid_diagnostic(finding, resolver_id=resolver_id, source_kind=source_kind)
    return CalculationSourceDiagnostic(
        reason="source_domain_not_ready",
        source_kind=source_kind,
        resolver_id=resolver_id,
        source_ref=f"invoice:{finding.invoice_id}",
        message=(
            f"received invoice {finding.invoice_id} states a retención that reaches no declaration: "
            f"{finding.kind.value}"
        ),
        fact=_finding_fact(finding),
    )


def _finding_fact(finding: ReceivedInvoiceWithholdingFinding) -> CalculationNoteFact:
    """State which received invoice holds a retención no declaration takes, and why."""
    return CalculationNoteFact.of(
        _FINDING_SENTENCES[finding.kind],
        invoice=finding.invoice_number,
        counterparty=finding.counterparty_name,
        amount=finding.retencion,
    )


def _uncaptured_prize_diagnostic(resolver_id: str, payment: UncapturedPrizePayment) -> CalculationSourceDiagnostic:
    """Hold back the declaration on a paid prize no captured allocation declares.

    The movement records that the prize was handed over, so completing the
    declaration without its retención would under-declare; the note names the
    payment's date and amount so the person can capture its terms.
    """
    return CalculationSourceDiagnostic(
        reason="source_domain_not_ready",
        source_kind="retenciones_aggregation",
        resolver_id=resolver_id,
        source_ref=f"ledger_transaction:{payment.transaction_id}",
        message=(
            f"ledger movement {payment.transaction_id} pays a prize that reaches no declaration: "
            f"{CalculationNoteSentence.PRIZE_PAYMENT_WITHHOLDING_UNCAPTURED.value}"
        ),
        fact=_prize_fact(payment),
    )


def _prize_fact(payment: UncapturedPrizePayment) -> CalculationNoteFact:
    """State the date and amount of a paid prize no captured allocation declares."""
    return CalculationNoteFact.of(
        CalculationNoteSentence.PRIZE_PAYMENT_WITHHOLDING_UNCAPTURED,
        rows=(payment.transaction_id,),
        row_date=payment.paid_on.isoformat(),
        amount=payment.net_paid,
    )


def _retenciones_binding_ids(revision: ModeloRevision) -> tuple[BindingId, ...]:
    return tuple(binding.id for binding in revision.bindings if binding.source == "retenciones_aggregation")
