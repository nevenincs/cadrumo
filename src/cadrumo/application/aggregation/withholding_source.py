"""Calc-mesh source resolver for the per-perceptor-clave withholding store.

Reads the dedicated :class:`PercepcionObservationRepository` for the modelo's
annual window and materialises the Modelo 190 "número total de percepciones" box
with the DISTINCT (perceptor, clave, subclave) count (the ``percepcion_count``
withholding fact) — replacing the wrong sum-of-quarterly-M111-perceptor-counts
relations. The pull and calculate surfaces read this ONE store
(``aeat-calculation-aggregation``).

Each annual modelo declares how its source is composed in
the routing fact's annual composition: Modelo 190 folds the active quarterly
Modelo 111 projections and, beside them, the retenciones the received invoices
state that Modelo 111 counts in each quarter
(:mod:`~cadrumo.application.aggregation.annual_invoice_percepciones`), and Modelo 193 adds the pending and settled
disclosure phases of captured Modelo 123 capital allocations to its manual
window. Every other modelo reads its own window.

Lives in its own module (rather than ``modelo_bindings.py``) so the percepciones
source is isolated from the contended retenciones/ledger mesh surface; it is
enrolled in ``merge_source_resolutions`` exactly like the other source resolvers.
It reads the withholding bindings declared on the snapshot's :class:`ModeloRevision`
and returns its result as a :class:`CalculationSourceResolution`.

Empty-store behaviour materialises an explicit ZERO count AND surfaces a
non-blocking advisory (NOT a hard refusal) — a legitimate nil-percepciones
filer must still be able to calculate, and the bound casilla requires its
fact (``no-silent-under-declaration``: the zero is loud, not silent). The
advisory carries the ``withholding_detail_absent`` reason, which survives onto
the persisted revision so
:mod:`~cadrumo.application.modelo.withholding_detail_gate` can refuse the
verified-complete transition: that zero is never filing grade unless the
absence is proven, and refusing it HERE would split the calculate surface from
the pull surface that shares this resolver.

A settled prior-accrual Modelo 193 row carries amounts no official source
settles, so each one surfaces its own non-blocking advisory beside its values.

Both annual compositions read quarterly windows of their periodic modelo only.
When the filer's canonical filing schedule does not assign that modelo all four
quarters of the year (a monthly large-company filer, or one no schedule
covers), the source refuses rather than total the quarters it can see.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar

from ...core.aggregation import BindingSourceKind, CalculationSourceLineageRole
from ...core.hashing import sha256_hex
from ...core.i18n.translatable import Translatable as tr
from ...core.modelo import Modelo
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.binding_terminal_origin import TerminalOriginClass
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.ids import LegalRefId, SourceRefId
from ...domain.calculations.registry.schema import ModeloRevision
from ...domain.calculations.registry.withholding_bindings import (
    WithholdingObservation,
    resolve_withholding_binding_row_values,
    resolve_withholding_binding_values,
)
from ...domain.filing.declared_party_name_filing import PartyNameRefusals
from ..invoices.catalogue_reads_ports import InvoiceCatalogueReadPersistenceError, InvoiceCatalogueReadPorts
from ..invoices.source_resolver_ports import CounterpartyFilingNameReader, InvoiceSourcePersistenceError
from .annual_invoice_percepciones import (
    AnnualInvoicePercepciones,
    annual_invoice_diagnostics,
    read_annual_invoice_percepciones,
)
from .errors import AggregationValidationError
from .m193_phase_materialization import (
    Modelo193PhaseAmountField,
    Modelo193PhaseRow,
    materialize_modelo_193_disclosure_phases,
    modelo_193_pending_disclosure_years,
)
from .percepciones_observations_repository import (
    PercepcionObservationPersistenceError,
    PercepcionObservationPorts,
)
from .retencion_observations_repository import (
    RetencionObservationPersistenceError,
    RetencionObservationPorts,
)
from .source_mesh import (
    CalculationSourceContext,
    CalculationSourceDiagnostic,
    CalculationSourceProvenance,
    CalculationSourceResolution,
)
from .source_resolution_operations import source_context_operation, storage_degradation_resolution
from .withholding_filing_cadence import (
    WithholdingFilerCadence,
    require_quarterly_withholding_source,
    withholding_filer_cadence_for_work_profile,
)
from .withholding_modelo_routing import AnnualWithholdingComposition, annual_withholding_composition
from .withholding_party_names import (
    DeclaredPerceptors,
    PerceptorReference,
    declare_perceptors,
    perceptor_name_refusal_diagnostics,
)

if TYPE_CHECKING:
    from ...core.period import Period

_WITHHOLDING_SOURCE = BindingSourceKind.WITHHOLDING


def _revision_declares_withholding_scalar(revision: ModeloRevision) -> bool:
    """True when the revision carries any scalar withholding binding to materialise."""
    return any(binding.source == BindingSourceKind.WITHHOLDING for binding in revision.bindings)


def withholding_binding_grounding(revision: ModeloRevision) -> tuple[tuple[LegalRefId, ...], tuple[SourceRefId, ...]]:
    """Return the sorted legal and source references the revision's withholding bindings declare.

    Read off the compiled declarations rather than restated here, so a diagnostic
    or finding about the withholding detail carries the provisions the registry
    itself attaches to that detail. ``revision`` is the compiled :class:`ModeloRevision` whose
    bindings are read.
    """
    bindings = tuple(binding for binding in revision.bindings if binding.source == BindingSourceKind.WITHHOLDING)
    legal_refs = tuple(sorted({ref for binding in bindings for ref in binding.legal_refs}))
    source_refs = tuple(sorted({ref for binding in bindings for ref in binding.source_refs}))
    return legal_refs, source_refs


def annual_withholding_periodic_source(modelo: str, *, authority: GovernedFactSource) -> Modelo | None:
    """Return the periodic withholding modelo whose windows ``modelo``'s annual source reads.

    ``None`` for a modelo that reads its own window, which is every modelo
    the routing fact does not name. Exposed so a later filing-grade
    gate can name the periodic source whose absence it is judging without
    restating the composition table: that table decides which quarters this
    resolver totals, so the gate's question and the resolver's answer have to
    come from the same declaration.
    """
    return annual_withholding_composition(Modelo(modelo).value, authority=authority).periodic_source


def _provenance(observations: tuple[WithholdingObservation, ...]) -> tuple[CalculationSourceProvenance, ...]:
    return tuple(
        CalculationSourceProvenance(
            resolver_id=WithholdingSourceResolver.resolver_id,
            resolved_binding_source=BindingSourceKind.WITHHOLDING,
            contributor_source_kind=_WITHHOLDING_SOURCE,
            contributor_binding_source=BindingSourceKind.WITHHOLDING,
            lineage_role=CalculationSourceLineageRole.PRIMARY,
            source_ref=_percepcion_source_ref(observation),
            parent_source_ref=None,
            terminal_origin=TerminalOriginClass.PERCEPTOR_OBSERVATION,
        )
        for observation in observations
    )


def _phase_contributor_provenance(
    phase_rows: tuple[Modelo193PhaseRow, ...],
    *,
    source_modelo: Modelo,
) -> tuple[CalculationSourceProvenance, ...]:
    """Link each phase row's annual detail to the captured allocation it derives from."""
    return tuple(
        CalculationSourceProvenance(
            resolver_id=WithholdingSourceResolver.resolver_id,
            resolved_binding_source=BindingSourceKind.WITHHOLDING,
            contributor_source_kind=row.source_kind.value,
            contributor_binding_source=row.source_kind,
            lineage_role=CalculationSourceLineageRole.CONTRIBUTOR,
            source_ref=f"retencion:{_phase_allocation_token(row)}",
            parent_source_ref=_percepcion_source_ref(row.annual_detail),
            terminal_origin=TerminalOriginClass.PERCEPTOR_OBSERVATION,
            source_modelo=source_modelo.value,
            source_filing_year=row.original_accrual_year,
        )
        for row in phase_rows
    )


def _percepcion_source_ref(observation: WithholdingObservation) -> str:
    return f"percepcion:{_provenance_token(observation)}"


def _provenance_token(observation: WithholdingObservation) -> str:
    """Return a stable opaque per-allocation provenance reference."""
    value = ":".join(
        (
            observation.perceptor_tax_id,
            observation.clave,
            observation.subclave or "-",
            observation.source_id,
            observation.source_allocation_id or observation.transaction_date.isoformat(),
        )
    )
    return sha256_hex(value.encode("utf-8"))


def _invoice_contributor_provenance(
    invoices: AnnualInvoicePercepciones, *, source_modelo: Modelo | None
) -> tuple[CalculationSourceProvenance, ...]:
    """Link each invoice-stated annual row to the received invoice it derives from."""
    if source_modelo is None:
        return ()
    return tuple(
        CalculationSourceProvenance(
            resolver_id=WithholdingSourceResolver.resolver_id,
            resolved_binding_source=BindingSourceKind.WITHHOLDING,
            contributor_source_kind=BindingSourceKind.PAYABLE_INVOICE.value,
            contributor_binding_source=BindingSourceKind.PAYABLE_INVOICE,
            lineage_role=CalculationSourceLineageRole.CONTRIBUTOR,
            source_ref=f"invoice:{observation.source_id}",
            parent_source_ref=_percepcion_source_ref(observation),
            terminal_origin=TerminalOriginClass.PERCEPTOR_OBSERVATION,
            source_modelo=source_modelo.value,
            source_filing_year=observation.transaction_date.year,
        )
        for observation in invoices.observations
    )


def _phase_allocation_token(row: Modelo193PhaseRow) -> str:
    """Return an opaque reference to the recognition and settlement behind one phase row."""
    value = ":".join(
        (
            row.phase.value,
            row.source_kind.value,
            row.source_object_id,
            row.allocation_id,
            row.recognition_event_id,
            row.settlement_event_id or "-",
        )
    )
    return sha256_hex(value.encode("utf-8"))


_AMOUNT_FIELD_LABELS: Mapping[Modelo193PhaseAmountField, str] = MappingProxyType(
    {
        Modelo193PhaseAmountField.BASE_RETENCIONES: "base retenciones e ingresos a cuenta",
        Modelo193PhaseAmountField.RETENCION_PRACTICADA: "retenciones e ingresos a cuenta",
    }
)


def _settled_amount_authority_diagnostics(
    phase_rows: tuple[Modelo193PhaseRow, ...],
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Surface each settled prior-accrual row's unresolved amount authority, one advisory per row.

    ``source_ref`` is the row's contributor provenance reference, so a consumer
    joins the advisory to the captured allocation it speaks about.
    """
    diagnostics: list[CalculationSourceDiagnostic] = []
    for row in phase_rows:
        advisory = row.amount_authority_advisory
        if advisory is None:
            continue
        fields = " and ".join(f"{_AMOUNT_FIELD_LABELS[field]} ({field.value})" for field in advisory.affected_fields)
        diagnostics.append(
            CalculationSourceDiagnostic(
                reason=advisory.reason,
                source_kind=_WITHHOLDING_SOURCE,
                resolver_id=WithholdingSourceResolver.resolver_id,
                source_ref=f"retencion:{_phase_allocation_token(row)}",
                message=(
                    f"Modelo {advisory.modelo} {advisory.filing_year}: a record settles income accrued in "
                    f"{advisory.accrual_year} from captured capital withholding (Modelo "
                    f"{advisory.source_modelo} allocation, {row.phase.value} disclosure phase). Its "
                    f"{fields} carry the accrual amounts; no official source settles what this "
                    f"payment-year record declares there; the withholding was declared in the "
                    f"{advisory.accrual_year} Modelo {advisory.source_modelo}."
                ),
                remedy=(
                    "Confirm the base and withholding amounts of this record with AEAT before filing; "
                    "they are not filing grade."
                ),
            )
        )
    return tuple(diagnostics)


@dataclass(frozen=True, slots=True)
class AnnualWithholdingDetail:
    """The per-perceptor-clave rows one modelo's calculation reads.

    ``window`` is the percepción window its composition reads. ``phase_rows``
    are the disclosure phases materialised beside it from the captured
    allocations of ``phase_source_modelo``, which is ``None`` when the
    composition adds no phase rows. ``invoices`` are the rows and findings of the
    received invoices ``periodic_modelo`` counts in the year's quarters.
    """

    window: tuple[WithholdingObservation, ...]
    phase_rows: tuple[Modelo193PhaseRow, ...]
    phase_source_modelo: Modelo | None
    invoices: AnnualInvoicePercepciones
    periodic_modelo: Modelo | None

    @property
    def observations(self) -> tuple[WithholdingObservation, ...]:
        """Return every row the calculation materialises: the window, the invoices' rows, then each phase row's."""
        return (*self.window, *self.invoices.observations, *(row.annual_detail for row in self.phase_rows))


def _refuse_allocation_collisions(
    *,
    modelo: str,
    filing_year: int,
    window: tuple[WithholdingObservation, ...],
    phase_rows: tuple[Modelo193PhaseRow, ...],
) -> None:
    """Refuse a phase row whose allocation the manual window already declares.

    Both sides would carry the same economic allocation into the annual rows;
    keeping either silently double-counts or drops it, so the operator decides.
    """
    window_allocations = {(observation.source_id, observation.source_allocation_id) for observation in window}
    colliding = sorted(
        {
            (row.source_object_id, row.allocation_id)
            for row in phase_rows
            if (row.source_object_id, row.allocation_id) in window_allocations
        }
    )
    if colliding:
        raise AggregationValidationError(
            tr("aggregation.retenciones.errors.m193_phase_allocation_collision"),
            context={
                "modelo": modelo,
                "filing_year": str(filing_year),
                "source_allocations": ", ".join(
                    f"{source_id}/{allocation_id}" for source_id, allocation_id in colliding
                ),
            },
        )


def _refuse_unscheduled_quarters(
    composition: AnnualWithholdingComposition,
    *,
    modelo: str,
    cadence: Callable[[], WithholdingFilerCadence],
) -> None:
    """Refuse an annual composition whose periodic modelo the filer does not file quarterly all year."""
    source_modelo = composition.periodic_source
    if source_modelo is None:
        return
    require_quarterly_withholding_source(
        cadence(),
        annual_modelo=modelo,
        source_modelo=source_modelo.value,
    )


def _work_profile_cadence(
    context: CalculationSourceContext,
    *,
    operation: PinnedAuthorityOperation,
) -> WithholdingFilerCadence:
    """Resolve the filer cadence from the profile the calculation loaded, under ``operation``'s generation."""
    return withholding_filer_cadence_for_work_profile(
        context.profile,
        filing_year=context.filing_year,
        operation=operation,
    )


class WithholdingSourceResolver:
    """Source mesh resolver for the dedicated per-perceptor-clave withholding store.

    Materialises the Modelo 190 "número total de percepciones" box with the
    DISTINCT (perceptor_tax_id, clave, subclave) count (the ``percepcion_count``
    fact) over the persisted withholding detail — the percepciones counterpart of
    :class:`~.modelo_bindings_retenciones.RetencionesAggregationSourceResolver` (which counts
    distinct perceptores for M180/M193). The pull and calculate surfaces read this
    one store (one-aggregation-path).
    """

    resolver_id: ClassVar[str] = _WITHHOLDING_SOURCE.value
    owned_sources: ClassVar[tuple[BindingSourceKind, ...]] = (_WITHHOLDING_SOURCE,)

    def __init__(
        self,
        *,
        ports: PercepcionObservationPorts,
        retencion_ports: RetencionObservationPorts,
        invoice_catalogue: InvoiceCatalogueReadPorts | None = None,
        filing_names: CounterpartyFilingNameReader | None = None,
    ) -> None:
        """Bind the bucket-scoped percepciones, retención and invoice capabilities.

        ``invoice_catalogue`` is absent where only stored rows are read; no
        received invoice is then counted and none is reported.
        ``filing_names`` is absent where no record naming a perceptor is built;
        no name slot is then filled and none is reported.
        """
        self._ports = ports
        self._retencion_ports = retencion_ports
        self._invoice_catalogue = invoice_catalogue
        self._filing_names = filing_names

    def _window(
        self,
        composition: AnnualWithholdingComposition,
        *,
        modelo: str,
        period: Period,
    ) -> tuple[WithholdingObservation, ...]:
        repository = self._ports.repository
        if composition.periodic_percepciones is not None:
            return repository.load_annual_source_observations(
                composition.periodic_percepciones.value,
                period.filing_year,
            )
        return repository.load_observations(modelo, period)

    def _invoice_rows(
        self,
        composition: AnnualWithholdingComposition,
        *,
        bucket_id: str,
        filing_year: int,
        window: tuple[WithholdingObservation, ...],
        operation: PinnedAuthorityOperation,
    ) -> AnnualInvoicePercepciones:
        """Return the rows of the received invoices the composition's periodic modelo counts beside ``window``."""
        if self._invoice_catalogue is None or composition.periodic_percepciones is None:
            return AnnualInvoicePercepciones()
        return read_annual_invoice_percepciones(
            bucket_id=bucket_id,
            periodic_modelo=composition.periodic_percepciones.value,
            filing_year=filing_year,
            stored_percepciones=window,
            retencion_ports=self._retencion_ports,
            invoice_catalogue=self._invoice_catalogue,
            operation=operation,
        )

    def _disclosure_phase_rows(
        self,
        composition: AnnualWithholdingComposition,
        *,
        filing_year: int,
        operation: PinnedAuthorityOperation,
    ) -> tuple[Modelo193PhaseRow, ...]:
        if composition.capital_disclosure_retenciones is None:
            return ()
        allocations = self._retencion_ports.repository.load_source_observations_through_year(
            composition.capital_disclosure_retenciones.value,
            filing_year,
        )
        pending_disclosure_years = modelo_193_pending_disclosure_years(operation)
        return materialize_modelo_193_disclosure_phases(
            allocations,
            filing_year=filing_year,
            pending_disclosure_years=pending_disclosure_years,
            authority=operation,
        )

    def load_calculation_detail(
        self,
        *,
        bucket_id: str,
        modelo: str,
        period: Period,
        revision: ModeloRevision,
        cadence: Callable[[], WithholdingFilerCadence],
        operation: PinnedAuthorityOperation,
    ) -> AnnualWithholdingDetail | None:
        """Return the per-perceptor-clave rows the calculation reads for ``modelo`` in ``period``.

        ``None`` when ``revision`` declares no withholding binding: the
        calculation then reads nothing from this store, which is a different
        fact from reading an empty window. Otherwise the modelo's declared
        composition decides the rows, and ``cadence`` is asked for the filer's
        schedule only when that composition reads periodic windows, which must
        then cover all four quarters. A phase row repeating an allocation the
        window already declares is refused.

        :meth:`resolve` and the per-modelo aggregate report both read through
        here, so the report projects exactly the rows the calculation
        materialises rather than a window of its own choosing.

        Parameter types: ``revision`` (:class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision`).
        """
        if not _revision_declares_withholding_scalar(revision):
            return None
        composition = annual_withholding_composition(modelo, authority=operation)
        _refuse_unscheduled_quarters(composition, modelo=modelo, cadence=cadence)
        window = self._window(composition, modelo=modelo, period=period)
        phase_rows = self._disclosure_phase_rows(composition, filing_year=period.filing_year, operation=operation)
        _refuse_allocation_collisions(
            modelo=modelo,
            filing_year=period.filing_year,
            window=window,
            phase_rows=phase_rows,
        )
        return AnnualWithholdingDetail(
            window=window,
            phase_rows=phase_rows,
            phase_source_modelo=composition.capital_disclosure_retenciones,
            invoices=self._invoice_rows(
                composition,
                bucket_id=bucket_id,
                filing_year=period.filing_year,
                window=window,
                operation=operation,
            ),
            periodic_modelo=composition.periodic_percepciones,
        )

    def _declared_perceptors(
        self,
        observations: tuple[WithholdingObservation, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> DeclaredPerceptors | None:
        """Return each perceptor with its declared filing name, or ``None`` where names are not read."""
        if self._filing_names is None:
            return None
        return declare_perceptors(
            (
                PerceptorReference(
                    country_code=observation.country_code or "",
                    tax_id=observation.perceptor_tax_id,
                    row_ref=observation.source_id,
                    printed_name=observation.perceptor_legal_name,
                )
                for observation in observations
            ),
            self._filing_names,
            operation=operation,
        )

    def resolve(self, context: CalculationSourceContext) -> CalculationSourceResolution:
        """Resolve withholding totals from the bucket-scoped observation store."""
        try:
            with source_context_operation(context) as operation:
                detail = self.load_calculation_detail(
                    bucket_id=context.bucket_id,
                    modelo=context.modelo,
                    period=context.period,
                    revision=context.revision,
                    cadence=lambda: _work_profile_cadence(context, operation=operation),
                    operation=operation,
                )
        except (
            PercepcionObservationPersistenceError,
            RetencionObservationPersistenceError,
            InvoiceCatalogueReadPersistenceError,
        ) as exc:
            return storage_degradation_resolution(
                resolver_id=self.resolver_id,
                owned_sources=self.owned_sources,
                source_kinds=self.owned_sources,
                error=exc,
            )
        if detail is None:
            return CalculationSourceResolution(resolver_id=self.resolver_id, owned_sources=self.owned_sources)
        observations = detail.observations
        # resolve_withholding_binding_values over an EMPTY set materialises the
        # scalar facts as zero (distinct of nothing) — the bound casilla still gets
        # its fact, so a nil-percepciones filer can calculate; the advisory below
        # makes the zero loud (no-silent-under-declaration), never a hard refusal.
        binding_values = resolve_withholding_binding_values(context.revision, observations, authority=context.operation)
        try:
            with source_context_operation(context) as operation:
                perceptors = self._declared_perceptors(observations, operation=operation)
        except InvoiceSourcePersistenceError as exc:
            return storage_degradation_resolution(
                resolver_id=self.resolver_id,
                owned_sources=self.owned_sources,
                source_kinds=self.owned_sources,
                error=exc,
            )
        party_name_refusals = PartyNameRefusals(modelo=str(context.modelo)) if perceptors is not None else None
        row_binding_values = resolve_withholding_binding_row_values(
            context.revision,
            observations,
            parties=() if perceptors is None else perceptors.parties,
            party_name_refusals=party_name_refusals,
        )
        diagnostics: tuple[CalculationSourceDiagnostic, ...] = ()
        if party_name_refusals is not None and perceptors is not None:
            diagnostics = perceptor_name_refusal_diagnostics(
                party_name_refusals.refusals,
                perceptors,
                context=context,
                resolver_id=self.resolver_id,
            )
        if not observations:
            legal_refs, source_refs = withholding_binding_grounding(context.revision)
            diagnostics = (
                *diagnostics,
                CalculationSourceDiagnostic(
                    reason="withholding_detail_absent",
                    source_kind=_WITHHOLDING_SOURCE,
                    resolver_id=self.resolver_id,
                    message=(
                        f"Modelo {context.modelo} declares a withholding percepción binding but no "
                        f"per-perceptor-clave observations are persisted for "
                        f"{context.period.registry_token} {context.filing_year}; the distinct "
                        "percepciones count is materialised as zero. Supply the per-perceptor records "
                        "through the modelo aggregate surface before filing."
                    ),
                    remedy=(
                        "Register the practised withholding through the modelo aggregate surface, or attest "
                        "every periodic window of the year as carrying no retención, before verifying."
                    ),
                    legal_refs=legal_refs,
                    source_refs=source_refs,
                ),
            )
        phase_provenance: tuple[CalculationSourceProvenance, ...] = ()
        if detail.phase_source_modelo is not None:
            phase_provenance = _phase_contributor_provenance(
                detail.phase_rows,
                source_modelo=detail.phase_source_modelo,
            )
        return CalculationSourceResolution(
            resolver_id=self.resolver_id,
            owned_sources=self.owned_sources,
            binding_values=binding_values,
            row_binding_values=row_binding_values,
            diagnostics=(
                *diagnostics,
                *annual_invoice_diagnostics(
                    detail.invoices, resolver_id=self.resolver_id, source_kind=_WITHHOLDING_SOURCE.value
                ),
                *_settled_amount_authority_diagnostics(detail.phase_rows),
            ),
            provenance=(
                *_provenance(observations),
                *_invoice_contributor_provenance(detail.invoices, source_modelo=detail.periodic_modelo),
                *phase_provenance,
            ),
        )


__all__ = [
    "AnnualWithholdingDetail",
    "WithholdingSourceResolver",
    "annual_withholding_periodic_source",
    "withholding_binding_grounding",
]
