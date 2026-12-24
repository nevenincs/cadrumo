"""The annual per-perceptor rows that received invoices stating a retención give a resumen anual.

The periodic modelo counts, beside its stored rows, the retención a received
invoice states (:mod:`.received_invoice_withholding`). Its resumen anual declares
the same retenciones (RIRPF art. 108.2), so each quarter is read here through the
periodic modelo's own reading, with the same stored rows excluding the same
captured invoices, and never through a second rule about what an invoice declares.

An annual row also needs the clave and subclave de percepción of the Modelo 190
record design (Orden EHA/3127/2009, positions 78 to 80):

- clave G holds the fees of a professional activity (LIRPF art. 101.5.a) and
  clave H the agricultural, livestock, forestry and estimación objetiva
  activities of RIRPF arts. 95.4 to 95.6, which are the two schemes a received
  invoice's rate settles;
- each subclave of clave H names the rate that applies, and subclave 01 of
  clave G the general rate. Where the stated rate belongs to several subclaves
  (clave G 02, 03 and 04; most of clave H) the rate cannot choose between them:
  the amounts are declared, the subclave stays unstated and the invoice is named.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Final, override

from ...core.aggregation import RetencionScheme
from ...core.decimal.constants import ZERO
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.retencion_clave_catalogue import resolve_retencion_clave
from ...domain.calculations.registry.withholding_bindings import WithholdingObservation
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.models import Invoice
from ...domain.modelos.calculation_revision_sources import CalculationNoteFact, CalculationNoteSentence
from ...domain.transactions.retencion_facts import load_retencion_actividades_rates
from ..invoices.catalogue_reads_ports import InvoiceCatalogueReader, InvoiceCatalogueReadPorts
from .modelo_bindings_retenciones import (
    MovementsReadOnce,
    RetencionesAggregationSourceResolver,
    received_invoice_finding_diagnostic,
)
from .received_invoice_withholding import (
    ReceivedInvoiceWithholding,
    ReceivedInvoiceWithholdingFinding,
    ReceivedInvoiceWithholdingFindingKind,
)
from .retencion_observations_repository import RetencionObservationPorts
from .retencion_rate_advisory import conforms_to_fixed_rate
from .retenciones import RetencionObservation
from .source_mesh import CalculationSourceDiagnostic
from .withholding_filing_cadence import QUARTERLY_WITHHOLDING_PERIODS

_PROFESSIONAL_SCHEME: Final = "actividades_profesionales"
_OTHER_ACTIVITY_SCHEME: Final = "actividades_economicas"
_PROFESSIONAL_CLAVE: Final = "G"
_OTHER_ACTIVITY_CLAVE: Final = "H"


@dataclass(frozen=True, slots=True)
class UnstatedInvoiceSubclave:
    """One received invoice whose annual row lacks the subclave its rate does not settle."""

    invoice_id: str
    invoice_number: str
    counterparty_name: str
    retencion: Decimal


@dataclass(frozen=True, slots=True)
class AnnualInvoicePercepciones:
    """The year's invoice-stated annual rows and what the periodic windows report beside them."""

    observations: tuple[WithholdingObservation, ...] = ()
    findings: tuple[ReceivedInvoiceWithholdingFinding, ...] = ()
    unstated_subclaves: tuple[UnstatedInvoiceSubclave, ...] = ()


class _InvoicesReadOnce(InvoiceCatalogueReader):
    """One read of the invoice catalogue, shared by the four quarters."""

    def __init__(self, reader: InvoiceCatalogueReader) -> None:
        self._reader = reader
        self._catalogue: InvoiceCatalogue | None = None

    @override
    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        if self._catalogue is None:
            self._catalogue = self._reader.load(operation=operation)
        return self._catalogue


@dataclass(slots=True)
class _YearFindings:
    """The quarters' findings, each invoice stated once and a partly paid one as the year leaves it."""

    held_back: dict[tuple[str, ReceivedInvoiceWithholdingFindingKind], ReceivedInvoiceWithholdingFinding] = field(
        default_factory=dict
    )
    partly_paid: dict[str, ReceivedInvoiceWithholdingFinding] = field(default_factory=dict)
    declared: dict[str, Decimal] = field(default_factory=dict)

    def add(self, quarter: ReceivedInvoiceWithholding) -> None:
        for observation in quarter.observations:
            invoice_id = observation.source_object_id
            self.declared[invoice_id] = self.declared.get(invoice_id, ZERO) + observation.retencion_amount
            # A later payment restates what is outstanding, or settles it.
            self.partly_paid.pop(invoice_id, None)
        for finding in quarter.findings:
            if finding.kind is ReceivedInvoiceWithholdingFindingKind.PARTLY_PAID:
                self.partly_paid[finding.invoice_id] = replace(
                    finding, recognised_retencion=self.declared.get(finding.invoice_id, ZERO)
                )
            else:
                self.held_back.setdefault((finding.invoice_id, finding.kind), finding)

    def stated(self) -> tuple[ReceivedInvoiceWithholdingFinding, ...]:
        return (*self.held_back.values(), *self.partly_paid.values())


def read_annual_invoice_percepciones(
    *,
    bucket_id: str,
    periodic_modelo: str,
    filing_year: int,
    stored_percepciones: tuple[WithholdingObservation, ...],
    retencion_ports: RetencionObservationPorts,
    invoice_catalogue: InvoiceCatalogueReadPorts,
    operation: PinnedAuthorityOperation,
) -> AnnualInvoicePercepciones:
    """Return the annual rows of the invoices ``periodic_modelo`` counts in each quarter of ``filing_year``.

    ``stored_percepciones`` are the year's stored annual rows. An invoice one of
    them already declares in a quarter is not read again for that quarter.
    """
    invoices = _InvoicesReadOnce(invoice_catalogue.invoice_reader)
    periodic = RetencionesAggregationSourceResolver(
        ports=retencion_ports,
        invoice_catalogue=InvoiceCatalogueReadPorts(
            invoice_reader=invoices, transaction_reader=invoice_catalogue.transaction_reader
        ),
    )
    movements = MovementsReadOnce(invoice_catalogue.transaction_reader)
    observations: list[WithholdingObservation] = []
    findings = _YearFindings()
    unstated: dict[str, UnstatedInvoiceSubclave] = {}
    for token in QUARTERLY_WITHHOLDING_PERIODS:
        quarter = Period.from_year_and_code(filing_year, token)
        read = periodic.invoice_stated_withholding(
            bucket_id=bucket_id,
            modelo=periodic_modelo,
            period=quarter,
            stored=retencion_ports.repository.load_observations(periodic_modelo, quarter),
            authority=operation,
            movements=movements,
        )
        findings.add(read)
        declared = _declared_in(stored_percepciones, quarter)
        for index, row in enumerate(read.observations):
            if row.source_object_id in declared:
                continue
            invoice = invoices.load(operation=operation).invoices[row.source_object_id]
            percepcion = _percepcion(row, invoice, index=index, authority=operation)
            observations.append(percepcion)
            if not percepcion.subclave:
                unstated[invoice.invoice_id] = UnstatedInvoiceSubclave(
                    invoice_id=invoice.invoice_id,
                    invoice_number=invoice.invoice_number,
                    counterparty_name=invoice.counterparty_name,
                    retencion=invoice.retention_amount or ZERO,
                )
    return AnnualInvoicePercepciones(
        observations=tuple(observations),
        findings=findings.stated(),
        unstated_subclaves=tuple(unstated.values()),
    )


def _declared_in(stored: Iterable[WithholdingObservation], quarter: Period) -> frozenset[str]:
    return frozenset(
        observation.source_id
        for observation in stored
        if quarter.start_date <= observation.transaction_date <= quarter.end_date
    )


def _percepcion(
    row: RetencionObservation, invoice: Invoice, *, index: int, authority: GovernedFactSource
) -> WithholdingObservation:
    """Project one recognised invoice payment into its annual row.

    The incapacity block belongs to claves A and B and the foral block to clave
    E; the record design fills both with zeros in every other row. The
    province stays absent because no invoice states it.
    """
    recognised_on = date.fromisoformat(row.accrued_on)
    clave, subclave = _clave_and_subclave(row.scheme, invoice, authority=authority)
    return WithholdingObservation(
        source_id=row.source_object_id,
        source_allocation_id=f"{row.accrued_on}:{index}",
        perceptor_tax_id=row.perceptor_nif,
        perceptor_legal_name=row.perceptor_name,
        country_code=invoice.counterparty_country,
        transaction_date=recognised_on,
        clave=resolve_retencion_clave(clave, recognised_on, authority=authority),
        subclave=subclave,
        percibido_dinerario=row.taxable_base,
        retencion_practicada=row.retencion_amount,
        base_retenciones=row.taxable_base,
        incapacity_cash_perception=ZERO,
        incapacity_cash_withholding=ZERO,
        incapacity_kind_value=ZERO,
        incapacity_kind_ingreso_a_cuenta=ZERO,
        incapacity_kind_repercutido=ZERO,
        foral_retention_estatal=ZERO,
        foral_retention_navarra=ZERO,
        foral_retention_araba=ZERO,
        foral_retention_gipuzkoa=ZERO,
        foral_retention_bizkaia=ZERO,
    )


def _clave_and_subclave(scheme: RetencionScheme, invoice: Invoice, *, authority: GovernedFactSource) -> tuple[str, str]:
    """Return the record design's clave for ``scheme``, and the subclave where the stated rate settles one."""
    rates = load_retencion_actividades_rates(effective_date=invoice.issued_at, authority=authority)
    if scheme == _PROFESSIONAL_SCHEME:
        # The reduced rate is shared by subclaves 02, 03 and 04, so it settles none.
        clave, by_subclave = _PROFESSIONAL_CLAVE, {"01": rates.general_rate}
    elif scheme == _OTHER_ACTIVITY_SCHEME:
        clave, by_subclave = (
            _OTHER_ACTIVITY_CLAVE,
            {
                "01": rates.agricola_ganadera_rate,
                "02": rates.ganadera_engorde_rate,
                "03": rates.forestal_rate,
                "04": rates.estimacion_objetiva_rate,
            },
        )
    else:
        raise AssertionError(f"a received invoice's activity retención has no other scheme: {scheme!r}")
    base, retencion = invoice.base_total, invoice.retention_amount or ZERO
    settled = [subclave for subclave, rate in by_subclave.items() if conforms_to_fixed_rate(base, retencion, rate)]
    return clave, settled[0] if len(settled) == 1 else ""


def annual_invoice_diagnostics(
    invoices: AnnualInvoicePercepciones, *, resolver_id: str, source_kind: str
) -> tuple[CalculationSourceDiagnostic, ...]:
    """State what the invoices leave open: the periodic windows' findings, then each unstated subclave.

    A partly paid invoice is declared in proportion and only named. Everything
    else holds the summary back until it is put right.
    """
    return (
        *(
            received_invoice_finding_diagnostic(finding, resolver_id=resolver_id, source_kind=source_kind)
            for finding in invoices.findings
        ),
        *(
            CalculationSourceDiagnostic(
                reason="source_domain_not_ready",
                source_kind=source_kind,
                resolver_id=resolver_id,
                source_ref=f"invoice:{unstated.invoice_id}",
                message=(
                    f"received invoice {unstated.invoice_id} states a retención at a rate several subclaves de "
                    "percepción share; its annual row carries no subclave"
                ),
                fact=CalculationNoteFact.of(
                    CalculationNoteSentence.WITHHOLDING_INVOICE_SUBCLAVE_UNSTATED,
                    invoice=unstated.invoice_number,
                    counterparty=unstated.counterparty_name,
                    amount=unstated.retencion,
                ),
            )
            for unstated in invoices.unstated_subclaves
        ),
    )


__all__ = [
    "AnnualInvoicePercepciones",
    "UnstatedInvoiceSubclave",
    "annual_invoice_diagnostics",
    "read_annual_invoice_percepciones",
]
