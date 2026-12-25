"""Which window an activity's invoice accrues in, and what a zero in a ledger box rests on.

Activity income and expense follow accrual (LIRPF art. 14.1.b) unless the
taxpayer elected cash (RIRPF art. 7.2). A box that sums bank rows can read zero
while an invoice accrued inside its window was collected outside it, so a zero
is proven only when neither a row nor an accruing invoice exists;
:class:`TransactionCatalogue`, the profile's transaction catalogue;
:class:`ModeloRevision`, the registry revision a modelo is calculated against;
:class:`InvoiceCatalogue`, the profile's invoice catalogue;
:class:`UserProfileRecord`, the stored taxpayer profile record.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol

from ...core.aggregation import BindingSourceKind, BindingValueOutcome, CalculationSourceLineageRole
from ...core.casilla_id import CasillaId
from ...core.parsing.dates import parse_iso8601_date
from ...core.parsing.utils import parse_bool
from ...core.period import Period, PeriodKind
from ...domain.calculations.registry.cash_election_minimum_years import cash_election_minimum_years
from ...domain.calculations.registry.errors import GovernedFactNotApplicableError
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.invoice_legal_classification import advance_payment_received_role
from ...domain.calculations.registry.iva_category_catalogue import require_iva_category
from ...domain.categories.spending_category import SpendingCategory
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.models import Invoice
from ...domain.iva.schema import InvoiceKind
from ...domain.modelos.calculation_revision_sources import (
    IMPUTATION_DEFAULT_SOURCE_REF_PREFIX,
    CalculationNoteFact,
    CalculationNoteSentence,
)
from ...domain.transactions.date_partition import OutOfWindowTransactionSummary
from ...domain.transactions.dates import TransactionDateKind, transaction_operation_date
from ...domain.transactions.enums import TransactionDirection, TransactionLifecycleState
from ...domain.transactions.loaded_catalogue import catalogue_from_loaded_transactions
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ...domain.user_profile.values import UserProfileFact, UserProfileRecord
from ..modelo.printed_boxes import first_printed_box_from
from ..user_profile.profile_read_recorder import note_profile_path_read, profile_facts_at
from .named_movement import NamedMovement
from .renta_income_evidence import settlement_comparison
from .source_mesh import DIAGNOSTIC_MESSAGE_MAX_LENGTH, CalculationSourceDiagnostic, CalculationSourceProvenance
from .source_resolution_operations import unresolved_binding_diagnostics

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.calculations.registry.bindings import RegistryModeloObservation
    from ...domain.calculations.registry.ids import BindingId, LegalRefId
    from ...domain.calculations.registry.schema import ModeloRevision
    from ...domain.modelos.filing_record import ModeloRecordCatalogue


def invoice_accrual_date(invoice: Invoice, *, authority: GovernedFactSource) -> date | None:
    """Return the date ``invoice`` accrues on, or ``None`` when its document does not state one.

    RD 1619/2012 art. 6.1.i records an operation date only when it differs from
    expedition, so an invoice stating none documents an operation on its issue
    date. An advance-payment date is when money arrived, not when the income
    accrued, so it answers nothing here.
    """
    if invoice.operation_date is None:
        return invoice.issued_at
    if invoice.operation_date_role == advance_payment_received_role(authority=authority):
        return None
    return invoice.operation_date


def accruing_invoices(
    invoices: Iterable[Invoice],
    *,
    kind: InvoiceKind,
    bucket_id: str,
    start: date,
    end: date,
    criteria: ImputationCriteria,
    authority: GovernedFactSource,
) -> tuple[Invoice, ...]:
    """Return the bucket's invoices of ``kind`` accruing in the window, or carried into it by a change of criterion.

    An unknown accrual is read at its issue date. An invoice issued before the activity started is
    none of its income, so it is not returned.
    """

    def reaches_window(invoice: Invoice, *, authority: GovernedFactSource) -> bool:
        accrual = invoice_accrual_date(invoice, authority=authority) or invoice.issued_at
        if kind is InvoiceKind.ISSUED and criteria.precedes_activity(accrual, as_of=end):
            return False
        entry = accrual_entry_date(accrual, criteria, through_year=end.year, authority=authority)
        return start <= accrual <= end or (entry is not None and start <= entry <= end)

    return tuple(
        invoice
        for invoice in invoices
        if invoice.kind is kind and invoice.bucket_id == bucket_id and reaches_window(invoice, authority=authority)
    )


def ledger_sum_outcome(value: Decimal, *, rows_present: bool, accruing_invoice_present: bool) -> BindingValueOutcome:
    """State what one ledger-summed activity box rests on: a proven zero needs no row and no accruing invoice."""
    if value != 0 or rows_present or accruing_invoice_present:
        return BindingValueOutcome.FROM_BEARING_ROWS
    return BindingValueOutcome.PROVEN_ZERO


class ActivityImputationCriterion(StrEnum):
    """The two criteria RIRPF art. 7 admits for activity income and expense."""

    DEVENGO = "devengo"
    COBROS_Y_PAGOS = "cobros_y_pagos"


class ImputationUnresolved(StrEnum):
    """Why one row cannot be placed in an ejercicio."""

    CRITERION_UNSETTLED = "criterion_unsettled"
    """A year the row touches has no criterion to apply: its statements conflict, or the one it states is shut."""

    ACCRUAL_UNKNOWN = "accrual_unknown"
    """Under accrual, the row has no document stating when it accrued."""

    ELECTION_NOT_OPEN = "election_not_open"
    """The declared criterion conflicts with RIRPF art. 7.2's eligibility or three-year minimum."""

    UNCOMPUTED_ACROSS_CHANGE = "uncomputed_across_change"
    """A change of criterion would leave the row computed in no year, which art. 7.4 forbids."""

    OVERPAID_INVOICE = "overpaid_invoice"
    """The receipts linked to one invoice exceed what it leaves to be paid, so no share of it is known."""

    ACCRUAL_CONFLICT = "accrual_conflict"
    """The accrual date stated on the row disagrees with the one its invoice documents."""

    CAPITAL_SUBSIDY_SCHEDULE_UNKNOWN = "capital_subsidy_schedule_unknown"
    """A capital subsidy follows its asset's amortization under either criterion, and no schedule links one."""

    EUR_VALUE_UNKNOWN = "eur_value_unknown"
    """A foreign invoice accrues with no rate stamped on it, so what it adds to the box is not known."""

    RECTIFICATIVA_ACROSS_YEARS = "rectificativa_across_years"
    """A correction accrues outside the year of its invoice, and no source says which year it reduces."""

    RECTIFICATIVA_TARGET_UNKNOWN = "rectificativa_target_unknown"
    """The invoice a correction names is not recorded, so the year it corrects is not known."""

    RECTIFICATIVA_TARGET_AMBIGUOUS = "rectificativa_target_ambiguous"
    """More than one invoice carries the number a correction names, and it records no more than the number."""

    RECTIFICATIVA_OF_RETENCION = "rectificativa_of_retencion"
    """A correction lowers an invoice with a retencion, and no bundled source says what is left of the credit."""

    RECTIFICATIVA_ABOVE_INVOICE = "rectificativa_above_invoice"
    """Corrections exceed the base they correct, so they state a result or a replacement rather than a reduction."""

    RECTIFICATIVA_RETENCION_STATED = "rectificativa_retencion_stated"
    """A correction states a retencion, and what that does to the credit already taken is not settled."""

    RECTIFICATIVA_WITH_RECEIPT = "rectificativa_with_receipt"
    """Money moved towards a correction, which contradicts reading it as a reduction of the accrued figure."""

    RECTIFICATIVA_REFUND_UNDER_CASH = "rectificativa_refund_under_cash"
    """Under cash, money returned on a correction: art. 7.2 places cobros and pagos, not which year a refund nets."""


#: The binding sources whose resolvers place activity income and expense in an ejercicio by the
#: taxpayer's dated criterion. A revision that declares a binding on one of them reads the election,
#: so the registry alone says which declarations ask for it.
IMPUTATION_CRITERION_SOURCES: Final[frozenset[BindingSourceKind]] = frozenset(
    {
        BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION,
        BindingSourceKind.LEDGER_RENTA_GASTOS_ESTIMACION_DIRECTA_AGGREGATION,
        BindingSourceKind.LEDGER_RENTA_GASTOS_PAGO_FRACCIONADO_AGGREGATION,
    }
)

ACCRUAL_DEFAULT_SOURCE_KIND: Final[str] = "irpf_accrual_legal_default"
"""The contributor kind of a provenance node saying accrual was applied because no election is recorded."""

ACCRUAL_DEFAULT_LEGAL_REFS: Final[tuple[LegalRefId, ...]] = ("ley-35-2006:art-14", "rd-439-2007:art-7")
"""LIRPF art. 14.1.b and RIRPF art. 7: activity income and expense follow accrual unless cash is elected."""

_ACTIVITY_START_PATH: Final[str] = "censo.activity_start_date"
_CRITERION_PATH: Final[str] = "irpf.activity_income_imputation_criterion"
_COMMERCIAL_ACCOUNTING_PATH: Final[str] = "irpf.codigo_comercio_accounting"
_ESTIMATION_REGIME_PATH: Final[str] = "irpf.estimation_regime"


def revision_reads_imputation_criterion(revision: ModeloRevision) -> bool:
    """Whether ``revision`` declares a binding whose resolver reads the income imputation criterion.

    The answer follows the revision's own bindings, never the modelo's number, so a revision
    that stops reading the election stops asking for it.

    ``revision`` is the :class:`ModeloRevision`, the registry revision a modelo is calculated against.
    """
    return any(binding.source in IMPUTATION_CRITERION_SOURCES for binding in revision.bindings)


def _dated_values(facts: Iterable[UserProfileFact], year: int) -> frozenset[object]:
    """Return the values the facts of one path state in force during ``year``; an undated fact states no year."""
    first, last = date(year, 1, 1), date(year, 12, 31)
    return frozenset(
        fact.value
        for fact in facts
        if fact.valid_from is not None and fact.valid_from <= last and (fact.valid_to is None or fact.valid_to >= first)
    )


@dataclass(frozen=True, slots=True)
class ImputationFilingHistory:
    """What the taxpayer's annual returns state: the criterion captured from each, and when each was filed."""

    stated: Mapping[int, ActivityImputationCriterion] = field(default_factory=dict[int, ActivityImputationCriterion])
    filed_on: Mapping[int, date] = field(default_factory=dict[int, date])


@dataclass(frozen=True, slots=True)
class ImputationCriteria:
    """The dated election as the profile declares it, read one ejercicio at a time.

    A year that records no election is imputed by accrual, because LIRPF art. 14.1.b and
    RIRPF art. 7.1 impute by accrual and cash applies only to who elects it (RIRPF art.
    7.2). :meth:`declared` is what the profile states and never reads that default as a
    statement; :meth:`applied` is the criterion the year runs under.

    ``filings`` is what the taxpayer's own returns say about those years. A filed
    statement never fills an undeclared year: it can only contradict the one it runs under.
    """

    facts: tuple[UserProfileFact, ...] = ()
    filings: ImputationFilingHistory = field(default_factory=lambda: ImputationFilingHistory())
    # Every row of a ledger asks its year's criterion, so the facts at a path and the values a year
    # states there are found once and held; each ask still notes the path it read.
    _at_path: dict[str, tuple[UserProfileFact, ...]] = field(
        default_factory=dict[str, tuple[UserProfileFact, ...]], init=False, repr=False, compare=False
    )
    _in_year: dict[tuple[str, int], frozenset[object]] = field(
        default_factory=dict[tuple[str, int], frozenset[object]], init=False, repr=False, compare=False
    )

    def _facts_at(self, path: str) -> tuple[UserProfileFact, ...]:
        """Return the facts at ``path``, noting the read as a walk of the record does."""
        held = self._at_path.get(path)
        if held is None:
            held = self._at_path[path] = profile_facts_at(self.facts, path)
        else:
            note_profile_path_read(path)
        return held

    def _dated(self, path: str, year: int) -> frozenset[object]:
        """Return the values of ``path`` in force during ``year``, noting the read."""
        held = self._in_year.get((path, year))
        if held is None:
            held = self._in_year[(path, year)] = _dated_values(self._facts_at(path), year)
        else:
            note_profile_path_read(path)
        return held

    def declared(self, year: int) -> ActivityImputationCriterion | None:
        """Return the single criterion stated for ``year``, or ``None`` when absent or contradictory."""
        values = self._dated(_CRITERION_PATH, year)
        if len(values) != 1:
            return None
        return ActivityImputationCriterion(str(next(iter(values))))

    def precedes_activity(self, day: date, *, as_of: date) -> bool:
        """Say whether income of ``day`` is earlier than the activity start date in force on ``as_of``.

        The pago fraccionado and the annual return declare the yield of the activity, which has
        none before it starts. The start date in force on the window's last day is read, so an
        activity resumed later does not move the start of the one a past year declares. With no
        start date, or two that disagree, nothing is known to precede it.
        """
        starts = {
            started
            for fact in self._facts_at(_ACTIVITY_START_PATH)
            if (fact.valid_from is None or fact.valid_from <= as_of)
            and (fact.valid_to is None or fact.valid_to >= as_of)
            and (started := parse_iso8601_date(str(fact.value))) is not None
        }
        return len(starts) == 1 and day < next(iter(starts))

    def unsettled(self, year: int, *, authority: GovernedFactSource) -> str | None:
        """Say why ``year`` states no single criterion and the legal default cannot stand for it, or ``None``.

        The default answers for a year in which nothing was elected. It cannot answer for a
        year stated two ways, for a cash election recorded without its ejercicio, nor for one
        a filed return states as cash or an earlier cash election still binds (RIRPF art. 7.2.1).
        """
        stated = {str(value) for value in self._dated(_CRITERION_PATH, year)}
        if len(stated) > 1:
            return f"the profile states {' and '.join(sorted(stated))} for {year}"
        if stated:
            return None
        cash = ActivityImputationCriterion.COBROS_Y_PAGOS
        if any(fact.valid_from is None and str(fact.value) == cash.value for fact in self._facts_at(_CRITERION_PATH)):
            return f"the profile states {cash.value} without the ejercicio it is for, and none for {year}"
        if self.filings.stated.get(year) is cash:
            return f"the filed return of {year} states {cash.value} but the profile records no election for it"
        if self._commercial_accounting(year) is True:
            return None
        bound = self._binding_cash_run(year, authority=authority)
        if bound is None:
            return None
        first, last = bound
        return (
            f"the {cash.value} criterion first applied in {first} binds through {last} (RIRPF art. 7.2.1), "
            f"but the profile records no election for {year}"
        )

    def legal_default_applies(self, year: int, *, authority: GovernedFactSource) -> bool:
        """Whether ``year`` is imputed by accrual because the law says so and no election says otherwise."""
        return self.declared(year) is None and self.unsettled(year, authority=authority) is None

    def applied(self, year: int, *, authority: GovernedFactSource) -> ActivityImputationCriterion | None:
        """Return the criterion ``year`` runs under: the declared one, else the legal default where it can stand."""
        if self.legal_default_applies(year, authority=authority):
            return ActivityImputationCriterion.DEVENGO
        return self.declared(year)

    def _regime_declared(self, year: int) -> bool:
        """Whether a regime is stated for ``year``; setup writes the regime in force undated, which answers it."""
        dated = self._dated(_ESTIMATION_REGIME_PATH, year)
        if dated:
            return len(dated) == 1
        return any(fact.valid_from is None for fact in self._facts_at(_ESTIMATION_REGIME_PATH))

    def _commercial_accounting(self, year: int) -> bool | None:
        values = self._dated(_COMMERCIAL_ACCOUNTING_PATH, year)
        only = next(iter(values)) if len(values) == 1 else None
        return only if isinstance(only, bool) else None

    def election_open(self, year: int, *, authority: GovernedFactSource) -> bool:
        """Whether ``year``'s declared criterion is admissible under RIRPF art. 7.2."""
        return self.refusal(year, authority=authority) is None

    def refusal(self, year: int, *, authority: GovernedFactSource) -> str | None:
        """Name the provision that shuts ``year``'s declared criterion, or ``None`` when it is open.

        Cash needs a declared regime and a declared absence of Codigo de Comercio
        accounting (art. 7.2.3). Returning to accrual inside the three-year
        minimum (art. 7.2.1) conflicts unless the election lost effect (art. 7.2.2).
        A year that declares nothing has nothing to refuse; :meth:`unsettled` says when
        the legal default cannot stand for it.
        """
        declared = self.declared(year)
        if declared is None:
            return None
        filed = self.filed_conflict(year, authority=authority)
        if filed is not None:
            return filed
        if declared is ActivityImputationCriterion.COBROS_Y_PAGOS:
            return self._cash_refusal(year)
        return self._return_to_accrual_refusal(year, authority=authority)

    def _cash_refusal(self, year: int) -> str | None:
        if not self._regime_declared(year):
            return f"cobros_y_pagos for {year} needs a declared estimation regime (RIRPF art. 7.2.1)"
        accounting = self._commercial_accounting(year)
        if accounting is True:
            return (
                f"cobros_y_pagos is closed for {year} because Codigo de Comercio accounting is kept (RIRPF art. 7.2.3)"
            )
        if accounting is None:
            return (
                f"cobros_y_pagos for {year} needs irpf.codigo_comercio_accounting declared false for that year "
                "(RIRPF art. 7.2.3)"
            )
        return None

    def _return_to_accrual_refusal(self, year: int, *, authority: GovernedFactSource) -> str | None:
        if self._commercial_accounting(year) is True:
            return None
        bound = self._binding_cash_run(year, authority=authority)
        if bound is None:
            return None
        first_cash_year, last_bound_year = bound
        return (
            f"the cobros_y_pagos criterion first applied in {first_cash_year} binds through "
            f"{last_bound_year} (RIRPF art. 7.2.1), but the profile declares devengo for {year}"
        )

    def _in_force(self, year: int) -> ActivityImputationCriterion | None:
        """Return the criterion a year ran under: its filed return's when captured, else the declared one."""
        return self.filings.stated.get(year) or self.declared(year)

    def _first_binding_cash_year(self, year: int, *, authority: GovernedFactSource) -> int | None:
        """Return the first year of the cash run reaching into the two years before ``year``, if any."""
        cash = ActivityImputationCriterion.COBROS_Y_PAGOS
        try:
            minimum_years = cash_election_minimum_years(filing_year=year, authority=authority)
        except GovernedFactNotApplicableError:
            return None
        for back in range(1, minimum_years):
            first = year - back
            if self._in_force(first) is cash:
                while self._in_force(first - 1) is cash:
                    first -= 1
                return first
        return None

    def _binding_cash_run(self, year: int, *, authority: GovernedFactSource) -> tuple[int, int] | None:
        """Return the first year of a cash run still binding ``year`` and the last year it binds, if one does."""
        first_cash_year = self._first_binding_cash_year(year, authority=authority)
        if first_cash_year is None:
            return None
        last_bound_year = first_cash_year + cash_election_minimum_years(filing_year=year, authority=authority) - 1
        return (first_cash_year, last_bound_year) if year <= last_bound_year else None

    def filed_conflict(self, year: int, *, authority: GovernedFactSource) -> str | None:
        """Name the filed return that contradicts ``year``'s declaration, or the election it still binds.

        RIRPF art. 7.2.1 makes the statement in the return the election itself, so a
        profile disagreeing with that return is wrong about one of them and picks no year.
        """
        declared = self.declared(year)
        if declared is None:
            return None
        stated = self.filings.stated.get(year)
        if stated is not None and stated is not declared:
            return f"the filed return of {year} states {stated.value} but the profile declares {declared.value}"
        return self._binding_cash_conflict(year, declared, authority=authority)

    def _binding_cash_conflict(
        self, year: int, declared: ActivityImputationCriterion, *, authority: GovernedFactSource
    ) -> str | None:
        """Name the filed cash return whose three-year election still binds a declared accrual ``year``."""
        if declared is not ActivityImputationCriterion.DEVENGO or self._commercial_accounting(year) is True:
            return None
        bound = self._binding_cash_run(year, authority=authority)
        if bound is None:
            return None
        first_cash_year, last_bound_year = bound
        filed = sorted(
            on_file
            for on_file, criterion in self.filings.stated.items()
            if criterion is ActivityImputationCriterion.COBROS_Y_PAGOS and first_cash_year <= on_file < year
        )
        if not filed:
            return None
        return (
            f"the filed return of {filed[0]} states cobros_y_pagos, which binds through "
            f"{last_bound_year} (RIRPF art. 7.2.1), but the profile declares {declared.value} for {year}"
        )

    def usable(self, year: int, *, authority: GovernedFactSource) -> ActivityImputationCriterion | None:
        """Return the criterion ``year`` runs under, or ``None`` when it is shut or cannot be told."""
        return self.applied(year, authority=authority) if self.election_open(year, authority=authority) else None


def declared_imputation_criteria(
    record: UserProfileRecord | None, filings: ImputationFilingHistory | None = None
) -> ImputationCriteria:
    """Read the dated imputation facts of the bucket's profile; no record states no year.

    ``record`` is the :class:`UserProfileRecord`, the stored taxpayer profile record.
    """
    return ImputationCriteria(
        facts=() if record is None else tuple(record.facts),
        filings=filings if filings is not None else ImputationFilingHistory(),
    )


_CASH_ELECTION_ROLES: Final[frozenset[str]] = frozenset(
    {"irpf_ed_cobros_pagos_flag", "irpf_eo_cobros_pagos_flag", "irpf_eo_agr_cobros_pagos_flag"}
)
"""The semantic roles of the cash-election boxes: estimacion directa, objetiva and its agricultural block.

A box is named by its role in the revision that edition declares, never by its number."""

_RECORD_DESIGN_FLAG_MARK: Final[str] = "X"
"""The mark a record design prints in a checked box; any other affirmative is a yes/no word."""


def _marked(value: Decimal | str) -> bool:
    if isinstance(value, Decimal):
        return value != 0
    token = value.strip()
    return token.upper() == _RECORD_DESIGN_FLAG_MARK or parse_bool(token) is True


def imputation_filing_history(
    *,
    bucket_id: str,
    year: int,
    annual_form: str,
    annual_period_code: str,
    load_observation: Callable[[str, Period], RegistryModeloObservation | None],
    filing_records: ModeloRecordCatalogue,
    authority: PinnedAuthorityOperation,
) -> ImputationFilingHistory:
    """Read what the annual returns reaching ``year`` state about the criterion and when each was filed.

    A captured box that is marked states the election. An unmarked box states accrual
    only where the capture carries it: a capture without the box says nothing either way.
    The boxes are the ones the pinned authority's revision for each past year gives the
    cash-election roles.
    """
    stated: dict[int, ActivityImputationCriterion] = {}
    filed_on: dict[int, date] = {}
    lookback_years = cash_election_minimum_years(filing_year=year, authority=authority)
    for past in range(year - lookback_years, year + 1):
        period = Period.from_year_and_code(past, annual_period_code)
        record = filing_records.current_for(bucket_id=bucket_id, modelo=annual_form, filing_year=past, period=period)
        if record is not None:
            filed_on[past] = record.filed_at.date()
        observation = load_observation(annual_form, period)
        if observation is not None:
            criterion = _criterion_stated_by(observation, annual_form, past, annual_period_code, authority)
            if criterion is not None:
                stated[past] = criterion
    return ImputationFilingHistory(stated=stated, filed_on=filed_on)


def _criterion_stated_by(
    observation: RegistryModeloObservation,
    annual_form: str,
    past: int,
    annual_period_code: str,
    authority: PinnedAuthorityOperation,
) -> ActivityImputationCriterion | None:
    """Return the criterion a captured return states through its cash-election boxes, or ``None`` when it has none."""
    revision = authority.revision_for_context(annual_form, filing_year=past, period=annual_period_code)
    boxes = {str(box.id) for box in revision.casillas if str(box.semantic_role) in _CASH_ELECTION_ROLES}
    flags = tuple(row.value for row in observation.observations if str(row.casilla_id) in boxes)
    if not flags:
        return None
    if any(_marked(flag) for flag in flags):
        return ActivityImputationCriterion.COBROS_Y_PAGOS
    return ActivityImputationCriterion.DEVENGO


def accrual_entry_date(
    accrual: date, criteria: ImputationCriteria, *, through_year: int, authority: GovernedFactSource
) -> date | None:
    """Return when income accrued on ``accrual`` enters computation under accrual, looking up to ``through_year``.

    Under accrual that is the accrual date. Accrued under cash and still uncollected when
    accrual begins, RIRPF art. 7.4 forbids leaving it uncomputed, so it enters the first
    accrual year on its first day: :func:`impute_row` places a banked row the same way. A
    year with no usable criterion, or a cash run reaching ``through_year``, gives
    ``None``.
    """
    at_accrual = criteria.usable(accrual.year, authority=authority)
    if at_accrual is ActivityImputationCriterion.DEVENGO:
        return accrual
    if at_accrual is None:
        return None
    for year in range(accrual.year + 1, through_year + 1):
        between = criteria.usable(year, authority=authority)
        if between is None:
            return None
        if between is ActivityImputationCriterion.DEVENGO:
            return date(year, 1, 1)
    return None


def _same_quarter(first: date, second: date) -> bool:
    return (
        Period.containing(first, PeriodKind.QUARTERLY).quarter_ordinal
        == Period.containing(second, PeriodKind.QUARTERLY).quarter_ordinal
    )


def _impute_without_accrual(cash: date, at_cash: ActivityImputationCriterion | None) -> date | ImputationUnresolved:
    if at_cash is ActivityImputationCriterion.COBROS_Y_PAGOS:
        return cash
    if at_cash is ActivityImputationCriterion.DEVENGO:
        return ImputationUnresolved.ACCRUAL_UNKNOWN
    return ImputationUnresolved.CRITERION_UNSETTLED


def _impute_within_year(
    cash: date, accrual: date, at_cash: ActivityImputationCriterion | None
) -> date | ImputationUnresolved:
    if at_cash is ActivityImputationCriterion.COBROS_Y_PAGOS:
        return cash
    if at_cash is ActivityImputationCriterion.DEVENGO:
        return accrual
    return cash if _same_quarter(cash, accrual) else ImputationUnresolved.CRITERION_UNSETTLED


def _impute_accrued_before_cash(
    cash: date,
    accrual: date,
    criteria: ImputationCriteria,
    at_cash: ActivityImputationCriterion,
    at_accrual: ActivityImputationCriterion,
    *,
    authority: GovernedFactSource,
) -> date | ImputationUnresolved:
    if at_accrual is ActivityImputationCriterion.DEVENGO:
        return accrual
    if at_cash is ActivityImputationCriterion.COBROS_Y_PAGOS:
        return cash
    for year in range(accrual.year + 1, cash.year + 1):
        between = criteria.usable(year, authority=authority)
        if between is None:
            return ImputationUnresolved.CRITERION_UNSETTLED
        if between is ActivityImputationCriterion.DEVENGO:
            return date(year, 1, 1)
    return ImputationUnresolved.UNCOMPUTED_ACROSS_CHANGE


def impute_row(
    cash: date, accrual: date | None, criteria: ImputationCriteria, *, authority: GovernedFactSource
) -> date | ImputationUnresolved:
    """Return the one date a banked row is computed on, or why no date can be given.

    One row answers with one date, so a row can land in one ejercicio at most,
    across a change of criterion too (RIRPF art. 7.4). A row accrued under cash
    and collected under accrual enters the first accrual year on its first day:
    DGT V2024-16 and V4636-16 place it in the change year, and the first-quarter
    placement for Modelo 130 is the conservative reading no norm addresses.
    """
    at_cash = criteria.usable(cash.year, authority=authority)
    if not criteria.election_open(cash.year, authority=authority):
        return ImputationUnresolved.ELECTION_NOT_OPEN
    if accrual is None:
        return _impute_without_accrual(cash, at_cash)
    if accrual.year == cash.year:
        return _impute_within_year(cash, accrual, at_cash)
    at_accrual = criteria.usable(accrual.year, authority=authority)
    if at_cash is None or at_accrual is None:
        return ImputationUnresolved.CRITERION_UNSETTLED
    if accrual < cash:
        return _impute_accrued_before_cash(cash, accrual, criteria, at_cash, at_accrual, authority=authority)
    if at_cash is ActivityImputationCriterion.COBROS_Y_PAGOS:
        return cash
    if at_accrual is ActivityImputationCriterion.DEVENGO:
        return accrual
    return ImputationUnresolved.UNCOMPUTED_ACROSS_CHANGE


def touched_imputation_years(
    rows: Iterable[Transaction],
    invoice_of: Callable[[Transaction], Invoice | None],
    *,
    kind: InvoiceKind,
    start: date,
    end: date,
    authority: GovernedFactSource,
) -> tuple[int, ...]:
    """Return the ejercicios whose criterion decides where the rows with a known accrual fall.

    A row is the window's when it is banked or accrues in it. Both its years decide where it
    lands: a payment of an invoice accrued a year earlier stays out of the window because of
    the earlier year's criterion, so that year counts as much as the window's.
    """
    years: set[int] = set()
    for row in rows:
        if row.lifecycle_state is not TransactionLifecycleState.ACTIVE:
            continue
        cash = row.raw.value_date or row.raw.booked_date
        accrual = row_accrual_date(row, invoice_of(row), kind=kind, authority=authority)
        if isinstance(accrual, date) and (start <= cash <= end or start <= accrual <= end):
            years |= {cash.year, accrual.year}
    return tuple(sorted(years))


def accrual_default_provenance(
    years: Iterable[int],
    criteria: ImputationCriteria,
    *,
    resolver_id: str,
    source: BindingSourceKind,
    authority: GovernedFactSource,
) -> tuple[CalculationSourceProvenance, ...]:
    """State, one node per ejercicio, that accrual was applied as the legal default because no election is recorded.

    The node names the rule that placed the rows rather than a fact behind a figure, so it
    carries no terminal origin.
    """
    return tuple(
        CalculationSourceProvenance(
            resolver_id=resolver_id,
            resolved_binding_source=source,
            contributor_source_kind=ACCRUAL_DEFAULT_SOURCE_KIND,
            contributor_binding_source=None,
            lineage_role=CalculationSourceLineageRole.PRIMARY,
            source_ref=f"{IMPUTATION_DEFAULT_SOURCE_REF_PREFIX}{source.value}:{year}",
            parent_source_ref=None,
            source_filing_year=year,
            legal_refs=ACCRUAL_DEFAULT_LEGAL_REFS,
        )
        for year in sorted(set(years))
        if criteria.legal_default_applies(year, authority=authority)
    )


def received_invoice_reference(row: Transaction) -> str | None:
    """Return the catalogue invoice a deductible-expense row is linked to, or ``None`` when it names none.

    The ledger link stamps ``invoice_id``, the catalogue key; ``purchase_invoice_evidence_id``
    addresses the evidence record's own id space and is read only for a row no link names.
    """
    return row.invoice_id if row.invoice_id is not None else row.purchase_invoice_evidence_id


def linked_accrual_date(invoice: Invoice | None, *, kind: InvoiceKind, authority: GovernedFactSource) -> date | None:
    """Return the accrual of the invoice a row links to, when it links to one of ``kind``."""
    return invoice_accrual_date(invoice, authority=authority) if invoice is not None and invoice.kind is kind else None


def _accrues_when_charged(row: Transaction, kind: InvoiceKind, *, authority: GovernedFactSource) -> bool:
    """Whether the row accrues on its own date, with no invoice to say otherwise.

    A received expense in a self-employed Seguridad Social cuota covers a calendar month and falls
    due within it (LIRPF art. 14.1.b, RIRPF art. 7); the TGSS receipt, not an invoice, justifies it.
    An issued till settlement of a retailer in the recargo de equivalencia is a cash sale to final
    consumers, who are given tickets or simplified invoices (RD 1619/2012 art. 4), so the sale
    accrues on the day it is made and the settlement carries that day. Both are keyed on the canonical
    category the row states.
    """
    if kind is InvoiceKind.RECEIVED:
        return row.category_id == SpendingCategory.from_registry("cuotas_autonomos_ss").value
    return row.direction is TransactionDirection.INCOMING and row.iva_category == require_iva_category(
        "recargo_equivalencia", effective_date=transaction_operation_date(row), authority=authority
    )


def row_accrual_date(
    row: Transaction, invoice: Invoice | None, *, kind: InvoiceKind, authority: GovernedFactSource
) -> date | ImputationUnresolved | None:
    """Return the date a row accrues on from its invoice or its stated date, ``None`` when neither gives one.

    The stated date is the operator's own statement for a row no document places,
    and it is never read from the row's IVA ``operation_date``: LIVA art. 75 moves
    the IVA at an advance while the income or expense accrues on delivery. When a
    linked invoice documents a different date neither is preferred, because the
    disagreement is the operator's to settle.
    """
    linked = linked_accrual_date(invoice, kind=kind, authority=authority)
    stated = row.accrual_date
    if stated is None:
        if linked is None and _accrues_when_charged(row, kind, authority=authority):
            return row.raw.value_date or row.raw.booked_date
        return linked
    if linked is None or linked == stated:
        return stated
    return ImputationUnresolved.ACCRUAL_CONFLICT


def expense_incurred_date(
    row: Transaction, invoices: InvoiceCatalogue | None, *, authority: GovernedFactSource
) -> date:
    """Return the day an expense row happened: the day its invoice or the operator states, else the payment's.

    A daily limit (LIRPF art. 30.2.5.c, RIRPF art. 9.A.3.a) binds a day of meals, whichever
    day the bank settled them or the imputation criterion places them. A row whose invoice
    and statement disagree never reaches a limit under a criterion, and without one the
    payment is the only date left.

    ``invoices`` is the :class:`InvoiceCatalogue`, the profile's invoice catalogue.
    """
    invoice_id = received_invoice_reference(row)
    invoice = None if invoices is None or invoice_id is None else invoices.get(invoice_id)
    accrual = row_accrual_date(row, invoice, kind=InvoiceKind.RECEIVED, authority=authority)
    if accrual is None or isinstance(accrual, ImputationUnresolved):
        return row.raw.value_date or row.raw.booked_date
    return accrual


def impute_ledger_row(
    row: Transaction,
    invoice: Invoice | None,
    *,
    kind: InvoiceKind,
    criteria: ImputationCriteria,
    authority: GovernedFactSource,
) -> date | ImputationUnresolved:
    """Place one ledger row by what it and its invoice state about its accrual."""
    accrual = row_accrual_date(row, invoice, kind=kind, authority=authority)
    if isinstance(accrual, ImputationUnresolved):
        return accrual
    return impute_row(row.raw.value_date or row.raw.booked_date, accrual, criteria, authority=authority)


class WindowRowsReader(Protocol):
    """The ledger reads that find the rows a window's computation concerns, without reading the others."""

    def load_for_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the rows banked in ``[start, end]``."""
        ...

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the named rows."""
        ...

    def dated_transaction_ids(
        self,
        kind: TransactionDateKind,
        start: date | None = None,
        end: date | None = None,
        *,
        operation: PinnedAuthorityOperation,
    ) -> Mapping[str, date]:
        """Return the ``kind`` date of each row stating one."""
        ...

    def transaction_ids_citing_invoices(
        self, invoice_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return the rows citing each invoice."""
        ...

    def transaction_ids_holding_evidence(
        self, references: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return the rows holding each reference as evidence."""
        ...

    def filed_day_counts(
        self, start: date | None = None, end: date | None = None, *, operation: PinnedAuthorityOperation
    ) -> Mapping[date, int]:
        """Return how many rows are banked on each day."""
        ...


class InvoiceAndWindowRowsReader(Protocol):
    """The ledger reads that find a window's rows and the rows linked to an invoice."""

    def load_dated_in_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the rows any of whose dates lies in ``[start, end]``."""
        ...

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the named rows."""
        ...

    def transaction_ids_citing_invoices(
        self, invoice_ids: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return the rows citing each invoice."""
        ...

    def transaction_ids_holding_evidence(
        self, references: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return the rows holding each reference as evidence."""
        ...


def read_invoice_and_window_rows(
    reader: InvoiceAndWindowRowsReader,
    invoices: InvoiceCatalogue,
    *,
    start: date,
    end: date,
    operation: PinnedAuthorityOperation,
) -> TransactionCatalogue:
    """Read the rows dated in ``[start, end]`` and the rows linked, from either record, to a catalogue invoice.

    An invoice can place a row banked in another year in the window, and a row
    of the window can settle an invoice together with rows banked outside it.
    No other row of the ledger can concern the window, so no other row is read.

    ``invoices`` is the :class:`InvoiceCatalogue`, the profile's invoice catalogue.
    """
    read = dict(reader.load_dated_in_range(start, end, operation=operation).transactions)
    named = sorted(invoice.invoice_id for invoice in invoices.values())
    linked = {row for invoice in invoices.values() for row in invoice.linked_transaction_ids}
    if named:
        for found in (
            reader.transaction_ids_citing_invoices(named, operation=operation),
            reader.transaction_ids_holding_evidence(named, operation=operation),
        ):
            linked.update(row for rows in found.values() for row in rows)
    unread = sorted(linked - read.keys())
    if unread:
        read.update(reader.load_by_ids(unread, operation=operation).transactions)
    return catalogue_from_loaded_transactions(read[transaction_id] for transaction_id in sorted(read))


def read_rows_touching_window(
    reader: WindowRowsReader,
    invoices: InvoiceCatalogue,
    *,
    kind: InvoiceKind,
    invoice_id_of: Callable[[Transaction], str | None],
    start: date,
    end: date,
    criteria: ImputationCriteria,
    operation: PinnedAuthorityOperation,
) -> tuple[TransactionCatalogue, OutOfWindowTransactionSummary | None]:
    """Read the rows banked in the window or linked to an invoice accruing in it or carried into it.

    A date stated on the row counts as its invoice's does. Only these can land in
    the window, so other years' rows raise no refusal here. Every row of a kept row's
    invoice stays, including one banked in another year, because what the rows settle
    together decides what each of them computes.

    Only those rows are read. The rows banked in the window come from the date index,
    the rows stating an accrual from their dated facts, and the rows of an invoice from
    the lookup of the invoice they cite or hold as evidence. The summary counts the
    rows left out from the per-day counts, so the return still says some were.

    ``invoices`` is the :class:`InvoiceCatalogue`, the profile's invoice catalogue.
    """

    def places(day: date | None) -> bool:
        if day is None:
            return False
        if start <= day <= end:
            return True
        entry = accrual_entry_date(day, criteria, through_year=end.year, authority=operation)
        return entry is not None and start <= entry <= end

    def touches(row: Transaction) -> bool:
        cash = row.raw.value_date or row.raw.booked_date
        if start <= cash <= end or places(row.accrual_date):
            return True
        invoice_id = invoice_id_of(row)
        return places(
            linked_accrual_date(
                None if invoice_id is None else invoices.get(invoice_id), kind=kind, authority=operation
            )
        )

    def rows_of(invoice_ids: Iterable[str]) -> set[str]:
        named = sorted(set(invoice_ids))
        if not named:
            return set()
        citing = reader.transaction_ids_citing_invoices(named, operation=operation)
        holding = reader.transaction_ids_holding_evidence(named, operation=operation)
        return {row for found in (citing, holding) for rows in found.values() for row in rows}

    read: dict[str, Transaction] = dict(reader.load_for_date_range(start, end, operation=operation).transactions)

    def read_also(transaction_ids: Iterable[str]) -> None:
        unread = sorted(set(transaction_ids) - read.keys())
        if unread:
            read.update(reader.load_by_ids(unread, operation=operation).transactions)

    stated = reader.dated_transaction_ids(TransactionDateKind.ACCRUAL, operation=operation)
    placed_invoices = [
        invoice.invoice_id
        for invoice in invoices.values()
        if places(linked_accrual_date(invoice, kind=kind, authority=operation))
    ]
    read_also({row for row, day in stated.items() if places(day)} | rows_of(placed_invoices))
    touching_invoices = {invoice_id_of(row) for row in read.values() if touches(row)} - {None}
    read_also(rows_of(invoice_id for invoice_id in touching_invoices if invoice_id is not None))
    kept = catalogue_from_loaded_transactions(
        read[transaction_id]
        for transaction_id in sorted(read)
        if touches(read[transaction_id]) or invoice_id_of(read[transaction_id]) in touching_invoices
    )
    left_out = Counter(reader.filed_day_counts(operation=operation))
    left_out.subtract(row.raw.value_date or row.raw.booked_date for row in kept.values())
    days = sorted(day for day, count in left_out.items() if count > 0)
    if not days:
        return kept, None
    count: int = sum(left_out[day] for day in days)
    return kept, OutOfWindowTransactionSummary(count=count, min_filing_date=days[0], max_filing_date=days[-1])


def criterion_dependent_invoices(
    invoices: Iterable[Invoice],
    rows_of: Callable[[Invoice], Iterable[Transaction]],
    *,
    kind: InvoiceKind,
    bucket_id: str,
    start: date,
    end: date,
    held_rows: Collection[str] = (),
    authority: GovernedFactSource,
) -> tuple[str, ...]:
    """Describe each invoice of ``kind`` accruing in the window that the rows banked in the window do not settle.

    Accrual computes such an invoice in the window and cash computes it, or the unpaid part of it,
    in another (RIRPF art. 7), so while the year's criterion is unsettled the window's figure depends on
    the election. ``rows_of`` gives the ledger rows linked to an invoice.

    ``held_rows`` are the movements that already hold the window's figure for a reason of their own.
    An invoice they pay above what it leaves to be paid has nothing left for either criterion to place
    elsewhere, so the movement is what to settle and the invoice is not described here.
    """
    found: list[str] = []
    for invoice in invoices:
        if invoice.kind is not kind or invoice.bucket_id != bucket_id:
            continue
        accrual = invoice_accrual_date(invoice, authority=authority)
        if accrual is None or not start <= accrual <= end:
            continue
        banked = [
            row
            for row in rows_of(invoice)
            if row.lifecycle_state is TransactionLifecycleState.ACTIVE
            and start <= (row.raw.value_date or row.raw.booked_date) <= end
        ]
        comparison = settlement_comparison(invoice, banked, authority=authority)
        if comparison is not None and (
            comparison.settled or (comparison.overpaid and any(row.transaction_id in held_rows for row in banked))
        ):
            continue
        found.append(
            f"{ImputationUnresolved.CRITERION_UNSETTLED.value}: {kind.value} invoice {invoice.invoice_number} "
            f"accrues on {accrual} and the window's rows do not match what it leaves to be paid"
        )
    return tuple(found)


def imputation_blocking_diagnostics(
    *,
    source_kind: str,
    resolver_id: str,
    revision: ModeloRevision,
    binding_ids: Iterable[BindingId],
    criteria: ImputationCriteria,
    year: int,
    activity_present: bool,
    unresolved_details: Sequence[str],
    criterion_dependent: Sequence[str] = (),
    routed_casillas: Mapping[BindingId, CasillaId] | None = None,
    unplaced_rows: Sequence[str] = (),
    touched_years: Iterable[int] = (),
    named_movement: NamedMovement | None = None,
    authority: GovernedFactSource,
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Withhold a year's activity boxes while its election is shut or a row cannot be placed.

    A declared criterion that RIRPF art. 7.2 shuts places nothing, so any activity in
    the window withholds the boxes. A year that records no election runs under accrual
    and withholds nothing on that account. A year whose criterion is unsettled withholds
    only what the two criteria would place differently: the rows reported
    ``criterion_unsettled`` and the ``criterion_dependent`` invoices. A row both
    criteria place in the same window is computed there either way, so it raises
    nothing. Such a note names the profile fact that settles it, for the ejercicio
    among the window's and ``touched_years`` that waits on it. A year with no
    activity has nothing to place and raises nothing.

    ``routed_casillas`` names the box a binding no casilla binds is handed to, so its note names that box.

    ``unplaced_rows`` are the ledger movements among ``unresolved_details``, by
    transaction id. When the boxes wait on those alone, every detail being one of
    them, each note states how many movements hold the box and keeps their ids, so
    the box's words name what to open rather than only saying a value is missing. It
    also names ``named_movement``, one of them, by its date,
    description and amount.

    ``revision`` is the :class:`ModeloRevision`, the registry revision a modelo is calculated against.
    """
    refusal = criteria.refusal(year, authority=authority)
    shut = activity_present and refusal is not None
    hinges = (
        *criterion_dependent,
        *(detail for detail in unresolved_details if detail.startswith(ImputationUnresolved.CRITERION_UNSETTLED.value)),
    )
    if not shut and not hinges and not unresolved_details:
        return ()
    waiting = _year_waiting_on_criterion(criteria, year, touched_years, authority=authority)
    message = (
        f"ejercicio {year} cannot be placed: {refusal}; correct the declared facts or rectify that return"
        if shut
        else f"{len(hinges)} item(s) fall in different windows under devengo and under cobros_y_pagos, and no "
        f"income imputation criterion ({_CRITERION_PATH}, RIRPF art. 7) can be applied for {waiting}: "
        f"{criteria.unsettled(waiting, authority=authority) or criteria.refusal(waiting, authority=authority)}; "
        f"declare devengo or cobros_y_pagos dated for {waiting}: " + "; ".join(hinges[:3])
        if hinges
        else f"{len(unresolved_details)} row(s) cannot be placed in an ejercicio under RIRPF art. 7: "
        + "; ".join(unresolved_details[:3])
    )
    diagnostics = tuple(
        _at_routed_casilla(diagnostic, routed_casillas or {})
        for diagnostic in unresolved_binding_diagnostics(
            revision=revision,
            source_kind=source_kind,
            binding_ids=tuple(binding_ids),
            resolver_id=resolver_id,
            message=message[:DIAGNOSTIC_MESSAGE_MAX_LENGTH],
        )
    )
    if shut:
        return diagnostics
    if not hinges:
        if not unplaced_rows or len(unplaced_rows) != len(unresolved_details):
            return diagnostics
        return tuple(_naming_the_items(diagnostic, unplaced_rows, named_movement) for diagnostic in diagnostics)
    return tuple(_naming_the_criterion(diagnostic, revision, waiting) for diagnostic in diagnostics)


def _year_waiting_on_criterion(
    criteria: ImputationCriteria, year: int, touched_years: Iterable[int], *, authority: GovernedFactSource
) -> int:
    """Return the ejercicio whose criterion has to be stated: the window's own first, else the latest touched one."""
    for candidate in (year, *sorted(set(touched_years) - {year}, reverse=True)):
        if criteria.usable(candidate, authority=authority) is None:
            return candidate
    return year


def _naming_the_items(
    diagnostic: CalculationSourceDiagnostic,
    rows: Sequence[str],
    named: NamedMovement | None = None,
) -> CalculationSourceDiagnostic:
    """State the note as the movements the box waits on, how many and which they are."""
    movements = tuple(dict.fromkeys(rows))
    if named is not None:
        fact = CalculationNoteFact.of(
            CalculationNoteSentence.LEDGER_ROWS_UNPLACED_NAMED,
            rows=movements,
            count=len(movements),
            row_date=named.on.isoformat(),
            row_description=named.description,
            row_amount=named.amount,
            row_currency=named.currency,
        )
    else:
        fact = CalculationNoteFact.of(
            CalculationNoteSentence.LEDGER_ROWS_UNPLACED, rows=movements, count=len(movements)
        )
    return diagnostic.model_copy(update={"fact": fact})


def _at_routed_casilla(
    diagnostic: CalculationSourceDiagnostic, routed: Mapping[BindingId, CasillaId]
) -> CalculationSourceDiagnostic:
    """Name the box a binding no casilla binds is handed to, when the calculation hands it to one."""
    binding_id = diagnostic.binding_id
    if diagnostic.casilla_id is not None or binding_id is None or binding_id not in routed:
        return diagnostic
    return diagnostic.model_copy(update={"casilla_id": routed[binding_id]})


def _naming_the_criterion(
    diagnostic: CalculationSourceDiagnostic, revision: ModeloRevision, year: int
) -> CalculationSourceDiagnostic:
    """State the note as the profile fact it waits on, by the box the form prints for it or nearest above it.

    The criterion is stated per ejercicio, so the note names the ejercicio it needs: one stated
    for another year answers nothing here.
    """
    box = None if diagnostic.casilla_id is None else first_printed_box_from(revision, diagnostic.casilla_id)
    if box is None:
        return diagnostic
    return diagnostic.model_copy(
        update={
            "fact": CalculationNoteFact.of(
                CalculationNoteSentence.PROFILE_FACT_UNRECORDED_FOR_EJERCICIO,
                field=_CRITERION_PATH,
                box=box,
                ejercicio=year,
            )
        }
    )


__all__ = [
    "ACCRUAL_DEFAULT_LEGAL_REFS",
    "ACCRUAL_DEFAULT_SOURCE_KIND",
    "IMPUTATION_CRITERION_SOURCES",
    "ActivityImputationCriterion",
    "ImputationCriteria",
    "ImputationFilingHistory",
    "ImputationUnresolved",
    "accrual_default_provenance",
    "accrual_entry_date",
    "accruing_invoices",
    "criterion_dependent_invoices",
    "declared_imputation_criteria",
    "imputation_blocking_diagnostics",
    "imputation_filing_history",
    "impute_ledger_row",
    "impute_row",
    "invoice_accrual_date",
    "ledger_sum_outcome",
    "linked_accrual_date",
    "read_invoice_and_window_rows",
    "read_rows_touching_window",
    "revision_reads_imputation_criterion",
    "row_accrual_date",
    "touched_imputation_years",
]
