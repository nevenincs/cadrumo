"""Effective-dated profile and filing-year records for overview applicability.

The calendar decides each obligation at its own filing period:

* the profile answers, because effective-dated sections such as the filing
  obligation thresholds may answer differently for different years. They are
  read through :func:`~cadrumo.application.user_profile.projections.projection_for_taxpayer`
  as of the end of the period. For an annual declaration this is the last day
  of the year, the "año natural correspondiente" RGAT arts. 32.c and 33.1 judge
  the Modelo 347 threshold over;
* what the taxpayer's own records show about a payer fact. The payer-fact
  catalogue in force for the year declares, per fact, the modelo filing whose
  declared-record count answers it; that filing's own resolver computes the
  count, so the signal is built from the same invoice observations and the
  same threshold function the declaration itself is built from, never from a
  second reader. A fact no ledger holds is declared instead as answered by
  the records the taxpayer states, and is derived from those statements.

The composition root binds both to its stores once per read. Profile projections
are reused by date, and record derivations are reused by filing year.

Core types: :class:`~cadrumo.domain.deadlines.models.TaxpayerProfile`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Final

from ...core.diagnostic_log import diagnostic_phase
from ...core.logging import get_logger
from ...core.period import Period
from ...domain.calculations.registry.applicability_models import (
    NO_RECORDS_DERIVATION_NOTES,
    LedgerPayerFactDerivation,
)
from ...domain.calculations.registry.applicability_payer_facts import (
    PayerFactLedgerSource,
    PayerFactProjection,
    PayerFactRecordsSource,
    resolve_payer_fact_catalogue,
)
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.ids import BindingId
from ...domain.deadlines.errors import ProfileError
from ...domain.deadlines.models import TaxpayerProfile
from ..aggregation.m232_related_party_obligation import StatedRecordsDerivation, stated_records_derivation
from ..aggregation.m232_related_party_repository import Modelo232RelatedPartyReader
from ..aggregation.source_mesh import CalculationSourceContext, CalculationSourceResolution
from ..invoices.source_resolver import InvoiceCatalogueSourceResolver
from ..invoices.source_resolver_ports import (
    InvoiceSourceCatalogueReader,
    InvoiceSourcePersistenceError,
    InvoiceSourceResolverPorts,
)
from ..modelo.work_profile import ModeloWorkProfile
from ..user_profile.projections import projection_for_taxpayer
from .modelo202_instalment import Modelo202InstalmentFactsReader

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.invoices.catalogue import InvoiceCatalogue
    from ...domain.user_profile.schema import ProfileSchemaDefinition
    from ...domain.user_profile.values import UserProfileRecord

_LOGGER = get_logger(__name__)
_APPLICABILITY_PHASE_EVENT: Final = "overview_applicability_phase"


@dataclass(frozen=True, slots=True)
class FilingYearApplicabilityEvidence:
    """The per-filing-year inputs one overview read decides applicability on.

    Attributes:
        profile_for_year: The taxpayer profile projected as of the last day of
            a filing year.
        ledger_payer_facts_for_year: The ledger derivations of payer facts for
            a filing year, keyed by payer fact token; a fact with no
            derivation is absent.
        records_derivation_notes_for_year: The detail behind each derivation
            read from the taxpayer's stated records for a filing year, keyed by
            payer fact token: the turnover considered, where it came from and
            the operations left out. Absent for a fact the records do not decide.
        modelo_202_instalment_facts: What the read's stores know about one
            Modelo 202 instalment's ingreso; ``None`` when the read is bound to
            no such stores, so the instalment stays undecided.
        profile_for_period: The taxpayer profile in force at a calendar
            period's end, when the profile has effective-dated answers.
    """

    profile_for_year: Callable[[int], TaxpayerProfile]
    ledger_payer_facts_for_year: Callable[[int], Mapping[str, LedgerPayerFactDerivation]]
    modelo_202_instalment_facts: Modelo202InstalmentFactsReader | None = None
    records_derivation_notes_for_year: Callable[[int], Mapping[str, str]] = lambda _year: NO_RECORDS_DERIVATION_NOTES
    profile_for_period: Callable[[Period], TaxpayerProfile] | None = None


class _CatalogueReadOnce:
    """Read the invoice catalogue once per overview read, failure included.

    Every filing year the read evaluates is resolved against the same catalogue
    snapshot, and a degraded store is reported the same way for each of them.
    """

    def __init__(self, reader: InvoiceSourceCatalogueReader) -> None:
        self._reader = reader
        self._catalogue: InvoiceCatalogue | None = None
        self._error: InvoiceSourcePersistenceError | None = None

    def load(self) -> InvoiceCatalogue:
        if self._error is not None:
            raise self._error
        if self._catalogue is None:
            try:
                self._catalogue = self._reader.load()
            except InvoiceSourcePersistenceError as exc:
                self._error = exc
                raise
        return self._catalogue


class _CatalogueAlreadyRead:
    """Serve a catalogue the caller already loaded, or report that none can be read."""

    def __init__(self, catalogue: InvoiceCatalogue | None) -> None:
        self._catalogue = catalogue

    def load(self) -> InvoiceCatalogue:
        if self._catalogue is None:
            raise InvoiceSourcePersistenceError("invoice_catalogue_unbound")
        return self._catalogue


def loaded_invoice_source_ports(catalogue: InvoiceCatalogue | None) -> InvoiceSourceResolverPorts:
    """Return invoice source ports over a catalogue the composition root already loaded.

    ``None`` means the host bound no invoice store. The resolver then reports
    the catalogue as unreadable, so every ledger derivation is unknown rather
    than an empty ledger read as a ledger without operations.

    Parameter types: ``catalogue`` (:class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`).
    """
    return InvoiceSourceResolverPorts(catalogue_reader=_CatalogueAlreadyRead(catalogue))


def _memoized[K, T](derive: Callable[[K], T]) -> Callable[[K], T]:
    derived: dict[K, T] = {}

    def lookup(key: K) -> T:
        if key not in derived:
            derived[key] = derive(key)
        return derived[key]

    return lookup


def bind_filing_year_applicability_evidence(
    *,
    record: UserProfileRecord,
    schema: ProfileSchemaDefinition,
    bucket_id: str,
    invoice_source_ports: InvoiceSourceResolverPorts,
    operation: PinnedAuthorityOperation,
    today: date,
    modelo_202_instalment_facts: Modelo202InstalmentFactsReader | None = None,
    related_party_records: Modelo232RelatedPartyReader | None = None,
) -> FilingYearApplicabilityEvidence:
    """Bind effective-dated profile projections and per-year ledger derivations to one read's stores.

    Args:
        record: The active profile record.
        schema: The profile schema pinned to ``operation``.
        bucket_id: The profile bucket whose invoices are read.
        invoice_source_ports: The invoice read capability the filing resolver
            itself is composed with.
        operation: The read's generation-pinned authority operation.
        today: The read's reference date; a year not yet ended is never
            complete.
        modelo_202_instalment_facts: The Modelo 202 instalment reader bound to
            the same read's stores, if any.
        related_party_records: The reader of the Modelo 232 operations the
            taxpayer states, if the read is bound to that store. Without it the
            facts those statements answer stay undeclared.

    Returns:
        Evidence that derives each year on first use.

    Parameter types: ``record`` (:class:`~cadrumo.domain.user_profile.values.UserProfileRecord`).
    """
    ports = InvoiceSourceResolverPorts(catalogue_reader=_CatalogueReadOnce(invoice_source_ports.catalogue_reader))
    source_profile = ModeloWorkProfile(record=record, profile_decode_context=operation.profile_decode_context())

    def project_profile(as_of: date) -> TaxpayerProfile:
        return projection_for_taxpayer(record, schema=schema, as_of=as_of, withhold_unanswered_iva_block=True)

    profile_at = _memoized(project_profile)

    def profile_for_period(period: Period) -> TaxpayerProfile:
        return profile_at(period.end_date if period.has_date_span() else date(period.filing_year, 12, 31))

    def ledger_for_year(filing_year: int) -> tuple[Mapping[str, LedgerPayerFactDerivation], Mapping[str, str]]:
        records_notes: dict[str, str] = {}
        with diagnostic_phase(_LOGGER, _APPLICABILITY_PHASE_EVENT, "ledger_payer_facts") as measured:
            derived = derive_ledger_payer_facts(
                filing_year,
                bucket_id=bucket_id,
                invoice_source_ports=ports,
                operation=operation,
                today=today,
                profile=source_profile,
                related_party_records=related_party_records,
                records_notes=records_notes,
            )
            measured["item_count"] = len(derived)
        return derived, records_notes

    derivations_for_year = _memoized(ledger_for_year)
    has_dated_facts = any(fact.valid_from is not None or fact.valid_to is not None for fact in record.facts)
    return FilingYearApplicabilityEvidence(
        profile_for_year=lambda year: profile_at(date(year, 12, 31)),
        ledger_payer_facts_for_year=lambda filing_year: derivations_for_year(filing_year)[0],
        modelo_202_instalment_facts=modelo_202_instalment_facts,
        records_derivation_notes_for_year=lambda filing_year: derivations_for_year(filing_year)[1],
        profile_for_period=profile_for_period if has_dated_facts else None,
    )


def derive_ledger_payer_facts(
    filing_year: int,
    *,
    bucket_id: str,
    invoice_source_ports: InvoiceSourceResolverPorts,
    operation: PinnedAuthorityOperation,
    today: date,
    profile: ModeloWorkProfile | None = None,
    related_party_records: Modelo232RelatedPartyReader | None = None,
    records_notes: dict[str, str] | None = None,
) -> dict[str, LedgerPayerFactDerivation]:
    """Derive what the invoice ledger shows about payer facts for one filing year.

    Every payer fact whose catalogue entry for the year declares a
    :class:`~cadrumo.domain.calculations.registry.applicability_payer_facts.PayerFactLedgerSource`
    is answered from its source modelo, resolved exactly as that modelo's
    calculation resolves it, through :class:`InvoiceCatalogueSourceResolver`.
    A year outside the registry's or the source modelo's supported filing
    years yields no derivation.

    Args:
        filing_year: The filing year whose operations are read.
        bucket_id: The profile bucket whose invoices are read.
        invoice_source_ports: The invoice read capability.
        operation: The generation-pinned authority operation.
        today: The reference date deciding whether the year has ended.
        profile: The exact record already authenticated for this read, if available.
        related_party_records: The reader of the stated Modelo 232 operations;
            a fact declared as answered by them is derived from it, and absent
            without one.
        records_notes: When given, receives the detail of each fact derived
            from the stated records, keyed by payer fact token, for a caller
            that shows the operator what the derivation rested on.

    Returns:
        The derivation per payer fact token.

    Raises:
        RegistryValidationError: The source modelo's revision for the year does
            not declare the source's record-count binding.
    """
    if profile is not None and (
        profile.record.profile_id != bucket_id or profile.profile_decode_context.generation != operation.generation
    ):
        raise ValueError("payer fact profile must serve the read's bucket and authority generation")
    resolver = InvoiceCatalogueSourceResolver(ports=invoice_source_ports)
    derived: dict[str, LedgerPayerFactDerivation] = {}
    if not operation.supported_filing_years().admits_filing_year(filing_year):
        return derived
    year_ended = filing_year < today.year
    with validating_governed_facts(operation):
        for fact in resolve_payer_fact_catalogue(effective_date=date(filing_year, 12, 31)):
            records = fact.records_source
            if records is not None:
                if related_party_records is not None:
                    _derive_from_stated_records(
                        derived,
                        records_notes,
                        fact,
                        records,
                        related_party_records,
                        filing_year=filing_year,
                        operation=operation,
                        year_ended=year_ended,
                    )
                continue
            source = fact.ledger_source
            if source is None:
                continue
            derivation = _ledger_source_derivation(
                fact,
                source,
                resolver,
                bucket_id=bucket_id,
                filing_year=filing_year,
                operation=operation,
                profile=profile,
                year_ended=year_ended,
            )
            if derivation is not None:
                derived[fact.token] = derivation
    return derived


def _derive_from_stated_records(
    derived: dict[str, LedgerPayerFactDerivation],
    records_notes: dict[str, str] | None,
    fact: PayerFactProjection,
    records: PayerFactRecordsSource,
    reader: Modelo232RelatedPartyReader,
    *,
    filing_year: int,
    operation: PinnedAuthorityOperation,
    year_ended: bool,
) -> None:
    """Record the derivation of a fact answered by the stated records, and its note, when the year is supported."""
    stated = _stated_records_derivation(
        records,
        reader,
        filing_year=filing_year,
        operation=operation,
        year_ended=year_ended,
    )
    if stated is None:
        return
    derived[fact.token] = stated.derivation
    if records_notes is not None and stated.note is not None:
        records_notes[fact.token] = stated.note


def _ledger_source_derivation(
    fact: PayerFactProjection,
    source: PayerFactLedgerSource,
    resolver: InvoiceCatalogueSourceResolver,
    *,
    bucket_id: str,
    filing_year: int,
    operation: PinnedAuthorityOperation,
    profile: ModeloWorkProfile | None,
    year_ended: bool,
) -> LedgerPayerFactDerivation | None:
    """Derive a fact from its source modelo's resolved record count; ``None`` outside that modelo's supported years."""
    support = operation.modelo_directory(source.modelo).supported_filing_years
    if support is not None and not support.admits_filing_year(filing_year):
        return None
    revision = operation.revision_for_context(source.modelo, filing_year=filing_year, period=source.period)
    if all(binding.id != source.record_count_binding for binding in revision.bindings):
        raise RegistryValidationError(
            f"payer fact {fact.token!r} ledger source names binding {source.record_count_binding!r}, which "
            f"modelo {source.modelo.value!r} revision {revision.id!r} does not declare",
        )
    try:
        resolution = resolver.resolve(
            CalculationSourceContext(
                bucket_id=bucket_id,
                modelo=source.modelo.value,
                filing_year=filing_year,
                period=Period.from_year_and_code(filing_year, source.period),
                revision=revision,
                profile=profile,
                operation=operation,
            ),
        )
    except ProfileError:
        # The source modelo's own calculation will not read a profile that leaves
        # a question it depends on unanswered, so the ledger shows nothing yet; the
        # profile answer still decides the fact, and the read names the question.
        _LOGGER.info(
            "ledger payer fact left unknown: its source modelo refuses the profile",
            extra={"payer_fact": fact.token, "modelo": source.modelo.value, "filing_year": filing_year},
        )
        return LedgerPayerFactDerivation.UNKNOWN
    return declared_record_count_derivation(
        resolution,
        record_count_binding=source.record_count_binding,
        year_ended=year_ended,
    )


def _stated_records_derivation(
    source: PayerFactRecordsSource,
    reader: Modelo232RelatedPartyReader,
    *,
    filing_year: int,
    operation: PinnedAuthorityOperation,
    year_ended: bool,
) -> StatedRecordsDerivation | None:
    """Derive a fact from the records the taxpayer states; ``None`` outside the source modelo's supported years.

    A threshold already passed cannot be undone by later operations, so a derived
    yes stands. A derived no, a stated "none" included, only describes the
    operations so far, so it is unknown until the ejercicio has ended. The end is
    the ledger path's own convention, the calendar year; a taxpayer whose tax
    period is not the calendar year is judged at that date too, because no
    fiscal-year-end field exists to read.
    """
    support = operation.modelo_directory(source.modelo).supported_filing_years
    if support is not None and not support.admits_filing_year(filing_year):
        return None
    # One store kind exists today; a new kind adds its own branch on ``source.kind`` here.
    stated = stated_records_derivation(
        reader, filing_year, operation=operation, modelo=source.modelo, period=source.period
    )
    if stated.derivation is LedgerPayerFactDerivation.DERIVED_NO and not year_ended:
        return StatedRecordsDerivation(LedgerPayerFactDerivation.UNKNOWN)
    return stated


def declared_record_count_derivation(
    resolution: CalculationSourceResolution,
    *,
    record_count_binding: BindingId,
    year_ended: bool,
) -> LedgerPayerFactDerivation:
    """Read a payer fact off the declared-record count of one source resolution.

    A count above zero is a derived yes on the observed operations alone: a
    record the resolver had to withhold cannot remove an observed record
    except through a rectifying invoice, and a mistaken yes surfaces as a
    visible disagreement rather than a silent suppression. A zero count is a
    derived no only when the ledger is complete for the year: the year has
    ended, the resolver observed at least one operation and reported no
    diagnostic, since a diagnostic means an operation was withheld or could
    not be classified. Anything else is unknown.

    Args:
        resolution: The resolver's result for the modelo and filing year.
        record_count_binding: The binding carrying the declared-record count.
        year_ended: Whether the filing year has ended.

    Returns:
        The three-state derivation.
    """
    count = resolution.binding_values.get(record_count_binding)
    if count is None:
        return LedgerPayerFactDerivation.UNKNOWN
    if count > 0:
        return LedgerPayerFactDerivation.DERIVED_YES
    if not year_ended or resolution.diagnostics or not resolution.provenance:
        return LedgerPayerFactDerivation.UNKNOWN
    return LedgerPayerFactDerivation.DERIVED_NO


__all__ = [
    "FilingYearApplicabilityEvidence",
    "bind_filing_year_applicability_evidence",
    "declared_record_count_derivation",
    "derive_ledger_payer_facts",
    "loaded_invoice_source_ports",
]
