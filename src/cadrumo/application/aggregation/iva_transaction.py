"""Canonical IVA transaction classification and observation projection.

This module owns the per-transaction IVA pipeline. Repository aggregation remains
in :mod:`.iva_ledger`; this module owns the transaction-level admission,
classification, and observation sinks consumed by that orchestrator.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from types import MappingProxyType
from typing import Final, Protocol, runtime_checkable

from ...core.i18n.render import tr
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.calculations.registry.eu_member_state_catalogue import resolve_eu_member_state_catalogue
from ...domain.calculations.registry.facts.resolution import MappingFactQuery, ResolvedMappingFact
from ...domain.calculations.registry.governed_fact_editions import remembered_registry_answer
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.iva_cash_accounting_vocabulary import resolve_iva_cash_accounting_catalogue
from ...domain.calculations.registry.iva_category_catalogue import (
    require_iva_category,
    resolve_iva_category_catalogue,
)
from ...domain.calculations.registry.iva_legal_vocabulary import resolve_iva_exemption_article_catalogue
from ...domain.calculations.registry.iva_rate_kind_catalogue import resolve_iva_rate_kind_catalogue
from ...domain.calculations.registry.ledger_iva_bindings import IvaLedgerObservation
from ...domain.calculations.registry.prorrata_exclusions import resolve_art104_tres_exclusion_catalogue
from ...domain.calculations.registry.prorrata_vocabulary import resolve_input_classification_catalogue
from ...domain.calculations.registry.schema_base import DateAxis
from ...domain.iva.components import (
    category_components,
    registry_category_projection,
    registry_component_catalogue,
    registry_component_presence_token,
    registry_cuota_settlement_token,
    registry_kind_applicability_token,
)
from ...domain.iva.deduction_facts import (
    admits_iva_deduction_classification,
    compensation_rate_kind,
    deduction_evidence_authority_for_row,
    is_rectification_deduction_kind,
    rectification_settlement_flow,
)
from ...domain.iva.flow import (
    IvaFlowDirection,
    derive_flow_for_classification,
    is_deducible_flow,
    is_devengada_flow,
)
from ...domain.iva.lookup import rate_table_covers_any_positive_tier
from ...domain.iva.reagp_compensation import reagp_compensation_activity_for_rate, reagp_compensation_percentages
from ...domain.iva.schema import (
    InvoiceKind,
    IvaCashAccountingTreatment,
    IvaCategory,
    IvaLedgerObservationRole,
    IvaRateKind,
    is_iva_cash_accounting_none,
    spanish_eu_member_state,
)
from ...domain.transactions.amount_consistency import amount_inconsistency, percent_figure
from ...domain.transactions.cash_accounting_validation import validate_cash_accounting_axis
from ...domain.transactions.dates import transaction_operation_date
from ...domain.transactions.enums import TransactionDirection
from ...domain.transactions.errors import TransactionValidationError
from ...domain.transactions.irpf_categories import has_employment_irpf_category
from ...domain.transactions.models import Transaction
from .currency_predicates import (
    effective_eur_iva_amount,
    effective_eur_recargo_amount,
    effective_eur_taxable_base,
    is_non_eur_without_conversion,
    lacks_eur_tax_substrate,
)
from .invoice_kind import invoice_kind_for_direction
from .iva_ledger import (
    IvaLedgerAggregationIssue,
    IvaLedgerAggregationIssueReason,
    IvaLedgerRowDateSource,
    ProrrataLedgerReference,
)
from .iva_ledger_classification import (
    business_proportionality_for,
    is_payment_outside_iva_scope,
    is_purchase_undeclared_on_periodic_return,
    is_uncategorised_iva_candidate,
    iva_category_deductible_proportion,
    iva_mixed_use_treatment_is_undetermined,
    iva_rate_kind_for,
    missing_tax_fact_detail,
    missing_tax_fact_reason,
    received_outside_iva_scope_without_declarable_figures,
    validate_iva_ledger_counterparty_category,
)
from .iva_recargo_screen import charged_recargo_issue
from .iva_transaction_projection import (
    cash_accounting_observations,
    inadmissible_deduction_issue,
    iva_observation,
    resolve_iva_prorrata_attachment,
)
from .shared_issue_reasons import business_state_issue_reason


@remembered_registry_answer
def _resolve_iva_registry_declarations(
    *,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> tuple[object, ...]:
    """Resolve the selected IVA model surfaces and governed fact catalogues."""
    operation.require_modelo("303")
    operation.require_modelo("390")
    fact_ids = (
        "iva-invoice-classification-catalogue",
        "iva-category-component-catalogue",
        "iva-deduction-applicability-catalogue",
        "iva-regime-legend-catalogue",
        "iva-supply-nature-citation-catalogue",
    )
    facts = tuple(
        operation.resolve_governed_fact(
            MappingFactQuery(
                fact_id=fact_id,
                date_axis=DateAxis.FILING_PERIOD,
                effective_date=effective_date,
            ),
        )
        for fact_id in fact_ids
    )
    if not all(isinstance(fact, ResolvedMappingFact) for fact in facts):
        raise TypeError("IVA applicability and catalogue declarations must resolve as mapping facts")
    return facts


@dataclass(frozen=True, slots=True)
class _IvaTransactionOutcome:
    """Per-transaction outcome carrying the typed sinks the orchestrator drains.

    A transaction either fails a pre-observation gate (``gate_issue``
    populated, nothing else) or it survives all pre-gates and produces
    an ``observation``. The observation path may additionally emit a
    ``prorrata_reference`` AND/OR a ``prorrata_issue`` — they are
    independent sinks: an invalid prorrata-reference attaches to the
    issue list, a valid one attaches to the prorrata-references list,
    and either way the observation itself is recorded.
    """

    gate_issue: IvaLedgerAggregationIssue | None = None
    observations: tuple[IvaLedgerObservation, ...] = ()
    prorrata_reference: ProrrataLedgerReference | None = None
    prorrata_issue: IvaLedgerAggregationIssue | None = None
    withheld_deduction: IvaLedgerAggregationIssue | None = None
    """Why a self-assessed row's deduction is left out while its devengo is declared."""


@dataclass(frozen=True, slots=True)
class _IvaTransactionContext:
    transaction_id: str
    operation_date: date
    cash_treatment: IvaCashAccountingTreatment
    invoice_kind: InvoiceKind
    business_share: Decimal
    proportionality: Decimal


@dataclass(frozen=True, slots=True)
class _IvaTransactionAmounts:
    rate_kind: IvaRateKind
    base_amount: Decimal
    iva_amount: Decimal
    recargo_amount: Decimal


@dataclass(frozen=True, slots=True)
class _IvaTransactionClassification:
    category: IvaCategory
    flow_direction: IvaFlowDirection
    withheld_deduction: IvaLedgerAggregationIssue | None = None


@dataclass(frozen=True, slots=True)
class _IvaTransactionAdmission:
    """A row that cleared every pre-observation gate, with what it resolved to."""

    context: _IvaTransactionContext
    amounts: _IvaTransactionAmounts
    classification: _IvaTransactionClassification


def _period_admission_issue(
    transaction: Transaction,
    *,
    resolved_period: Period,
    operation_date: date,
    cash_treatment: IvaCashAccountingTreatment,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregationIssue | None:
    """Preserve the filing-window refusal before any source-ownership diagnosis."""
    transaction_id = transaction.transaction_id
    if is_iva_cash_accounting_none(
        cash_treatment, operation_date, authority=operation
    ) and not resolved_period.contains(operation_date):
        return IvaLedgerAggregationIssue(
            transaction_id=transaction_id,
            reason=IvaLedgerAggregationIssueReason.OUTSIDE_PERIOD,
            detail=f"transaction date {operation_date.isoformat()} is outside {resolved_period}",
        )
    return None


def substrate_admission_issue(transaction: Transaction) -> IvaLedgerAggregationIssue | None:
    """Read tax substrate only after the row's business/flow ownership is known."""
    transaction_id = transaction.transaction_id
    if is_non_eur_without_conversion(transaction):
        return IvaLedgerAggregationIssue(
            transaction_id=transaction_id,
            reason=IvaLedgerAggregationIssueReason.UNSUPPORTED_CURRENCY,
            detail=f"transaction currency {transaction.raw.currency!r} is not supported for IVA aggregation",
        )
    if lacks_eur_tax_substrate(transaction):
        return IvaLedgerAggregationIssue(
            transaction_id=transaction_id,
            reason=IvaLedgerAggregationIssueReason.MISSING_EUR_TAX_SUBSTRATE,
            detail=(
                f"transaction currency {transaction.raw.currency!r} has a converted gross value_in_eur "
                "but taxable_base/iva_amount remain native-currency facts and it holds no euro base and "
                "cuota of its own; IVA aggregation requires explicit EUR tax substrate"
            ),
        )
    return None


def _uncategorised_movement_issue(transaction_id: str) -> IvaLedgerAggregationIssue:
    return IvaLedgerAggregationIssue(
        transaction_id=transaction_id,
        reason=IvaLedgerAggregationIssueReason.UNCATEGORISED_MOVEMENT,
        detail="the movement states no IVA category, so it is left out of the IVA return until it is categorised",
    )


def _unaccepted_registry_value_issue(
    transaction_id: str,
    *,
    field: str,
    value: str,
    effective_date: date,
) -> IvaLedgerAggregationIssue:
    return IvaLedgerAggregationIssue(
        transaction_id=transaction_id,
        reason=IvaLedgerAggregationIssueReason.UNACCEPTED_REGISTRY_VALUE,
        detail=tr(
            "aggregation.iva_ledger.errors.unaccepted_registry_value",
            field=field,
            value=value,
            effective_date=effective_date.isoformat(),
        ),
    )


def _unaccepted_cash_accounting_treatment_issue(
    transaction: Transaction,
    *,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregationIssue | None:
    """Refuse a treatment the pinned vocabulary does not declare.

    Read on the date every other treatment comparison in this pipeline reads
    it, so a treatment this check admits is one those comparisons can answer.
    """
    effective_date = transaction_operation_date(transaction)
    catalogue = resolve_iva_cash_accounting_catalogue(effective_date=effective_date, authority=operation)
    try:
        catalogue.require(transaction.cash_accounting_treatment)
    except RegistryValidationError:
        return _unaccepted_registry_value_issue(
            transaction.transaction_id,
            field="cash_accounting_treatment",
            value=str(transaction.cash_accounting_treatment),
            effective_date=effective_date,
        )
    return None


def _cash_accounting_evidence_issue(
    transaction: Transaction,
    *,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregationIssue | None:
    """Re-check the criterio-de-caja coupling the settlement split depends on.

    The split reads the operation date, the payment evidence and the substrate
    that caps them. The write path's own rule judges them here, scoped to this
    operation's pinned facts, so admission and use cannot disagree.
    """
    try:
        with validating_governed_facts(operation):
            validate_cash_accounting_axis(
                treatment=transaction.cash_accounting_treatment,
                operation_date=transaction.operation_date,
                effective_date=transaction_operation_date(transaction),
                payment_evidence=transaction.cash_accounting_payment_evidence,
                taxable_base=transaction.taxable_base,
                iva_amount=transaction.iva_amount,
                recargo_amount=transaction.recargo_amount,
                direction=transaction.direction,
                authority=operation,
            )
    except TransactionValidationError as exc:
        return IvaLedgerAggregationIssue(
            transaction_id=transaction.transaction_id,
            reason=IvaLedgerAggregationIssueReason.CASH_ACCOUNTING_EVIDENCE_INCOHERENT,
            detail=tr(
                "aggregation.iva_ledger.errors.cash_accounting_evidence_incoherent",
                refusal=str(exc),
            ),
        )
    return None


def _unaccepted_row_value_issue(
    transaction: Transaction,
    *,
    transaction_id: str,
    effective_category: IvaCategory,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregationIssue | None:
    """Refuse a declared registry value this operation's authority does not accept.

    Each value is judged against the pinned authority on the date its write
    admission judged it, so a value admitted under the same authority is never
    refused here. The identification state is judged only where it is used: the
    intra-community gate reads it for a declared intra-community supply alone.
    """
    exemption_issue = _unaccepted_exemption_article_issue(
        transaction,
        transaction_id=transaction_id,
        effective_category=effective_category,
        operation=operation,
    )
    if exemption_issue is not None:
        return exemption_issue
    ledger_date = transaction.raw.value_date or transaction.raw.booked_date
    input_classification = transaction.input_classification
    if input_classification is not None:
        input_catalogue = resolve_input_classification_catalogue(effective_date=ledger_date, authority=operation)
        try:
            input_catalogue.require(input_classification)
        except RegistryValidationError:
            return _unaccepted_registry_value_issue(
                transaction_id,
                field="input_classification",
                value=str(input_classification),
                effective_date=ledger_date,
            )
    exclusion_issue = _unaccepted_art_104_tres_exclusion_issue(
        transaction,
        transaction_id=transaction_id,
        operation=operation,
    )
    if exclusion_issue is not None:
        return exclusion_issue
    identification_state = transaction.counterparty_identification_state
    if identification_state is not None and transaction.iva_category == require_iva_category(
        "intra_community_supply",
        effective_date=ledger_date,
        authority=operation,
    ):
        member_states = resolve_eu_member_state_catalogue(effective_date=ledger_date, authority=operation)
        try:
            member_states.require(identification_state)
        except RegistryValidationError:
            return _unaccepted_registry_value_issue(
                transaction_id,
                field="counterparty_identification_state",
                value=str(identification_state),
                effective_date=ledger_date,
            )
    return None


def _unaccepted_exemption_article_issue(
    transaction: Transaction,
    *,
    transaction_id: str,
    effective_category: IvaCategory,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregationIssue | None:
    exemption_article = transaction.exemption_article
    if exemption_article is None:
        return None
    effective_date = transaction_operation_date(transaction)
    catalogue = resolve_iva_exemption_article_catalogue(effective_date=effective_date, authority=operation)
    try:
        catalogue.require(exemption_article)
    except RegistryValidationError:
        return _unaccepted_registry_value_issue(
            transaction_id,
            field="exemption_article",
            value=str(exemption_article),
            effective_date=effective_date,
        )
    if effective_category != require_iva_category(
        "domestic_exempt", effective_date=effective_date, authority=operation
    ):
        return IvaLedgerAggregationIssue(
            transaction_id=transaction_id,
            reason=IvaLedgerAggregationIssueReason.UNACCEPTED_REGISTRY_VALUE,
            detail=tr(
                "aggregation.iva_ledger.errors.exemption_article_outside_domestic_exempt",
                value=str(exemption_article),
                category=effective_category.value,
            ),
        )
    return None


def _unaccepted_art_104_tres_exclusion_issue(
    transaction: Transaction,
    *,
    transaction_id: str,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregationIssue | None:
    exclusion = transaction.art_104_tres_exclusion
    if exclusion is None:
        return None
    effective_date = transaction_operation_date(transaction)
    catalogue = resolve_art104_tres_exclusion_catalogue(effective_date=effective_date, authority=operation)
    try:
        declared = catalogue.require(exclusion)
    except RegistryValidationError:
        return _unaccepted_registry_value_issue(
            transaction_id,
            field="art_104_tres_exclusion",
            value=str(exclusion),
            effective_date=effective_date,
        )
    if declared not in catalogue.operator_declared:
        return IvaLedgerAggregationIssue(
            transaction_id=transaction_id,
            reason=IvaLedgerAggregationIssueReason.UNACCEPTED_REGISTRY_VALUE,
            detail=tr(
                "aggregation.iva_ledger.errors.art_104_tres_exclusion_not_operator_declared",
                value=str(declared),
            ),
        )
    return None


def _resolve_iva_transaction_context(
    transaction: Transaction,
    *,
    resolved_period: Period,
    operation: PinnedAuthorityOperation,
) -> _IvaTransactionContext | _IvaTransactionOutcome:
    transaction_id = transaction.transaction_id
    ledger_date = transaction.raw.value_date or transaction.raw.booked_date
    operation_date = transaction.operation_date or ledger_date
    cash_treatment = transaction.cash_accounting_treatment
    # The filing window depends on the treatment, so an undeclared one cannot
    # be placed in or out of the period. Its refusal is held until the
    # candidate filters below have had their say: a personal row or one with no
    # IVA flow does not feed this calculation, whatever its treatment says.
    unaccepted_treatment = _unaccepted_cash_accounting_treatment_issue(transaction, operation=operation)
    if unaccepted_treatment is None:
        period_issue = _period_admission_issue(
            transaction,
            resolved_period=resolved_period,
            operation_date=operation_date,
            cash_treatment=cash_treatment,
            operation=operation,
        )
        if period_issue is not None:
            return _IvaTransactionOutcome(gate_issue=period_issue)
    ownership = _resolve_iva_transaction_ownership(
        transaction,
        operation_date=operation_date,
        resolved_period=resolved_period,
        operation=operation,
    )
    if isinstance(ownership, _IvaTransactionOutcome):
        return ownership
    invoice_kind, business_share, proportionality = ownership
    # Establish the source's business/flow ownership before diagnosing missing
    # tax substrate. A personal foreign-currency row is not held-back IVA.
    substrate_issue = substrate_admission_issue(transaction)
    if substrate_issue is not None and substrate_issue.reason is IvaLedgerAggregationIssueReason.UNSUPPORTED_CURRENCY:
        return _IvaTransactionOutcome(gate_issue=substrate_issue)
    # An in-period business row that states no IVA treatment is not part of the return: nothing is
    # guessed for it, so it reaches no box, withholds nothing and is named until it is categorised.
    if is_uncategorised_iva_candidate(transaction):
        return _IvaTransactionOutcome(gate_issue=_uncategorised_movement_issue(transaction_id))
    if substrate_issue is not None:
        return _IvaTransactionOutcome(gate_issue=substrate_issue)
    if unaccepted_treatment is not None:
        return _IvaTransactionOutcome(gate_issue=unaccepted_treatment)
    incoherent_cash_accounting = _cash_accounting_evidence_issue(transaction, operation=operation)
    if incoherent_cash_accounting is not None:
        return _IvaTransactionOutcome(gate_issue=incoherent_cash_accounting)
    return _IvaTransactionContext(
        transaction_id=transaction_id,
        operation_date=operation_date,
        cash_treatment=cash_treatment,
        invoice_kind=invoice_kind,
        business_share=business_share,
        proportionality=proportionality,
    )


def _resolve_iva_transaction_ownership(
    transaction: Transaction,
    *,
    operation_date: date,
    resolved_period: Period,
    operation: PinnedAuthorityOperation,
) -> tuple[InvoiceKind, Decimal, Decimal] | _IvaTransactionOutcome:
    """Return the row's side, its business share and the share of its cuota that share lets it deduct.

    LIVA art. 95 limits the deduction of a cuota, so it decides nothing for an
    exempt or 0 % purchase, which bears none: the annual summary declares the
    amount of that purchase by the row's own business share.
    """
    transaction_id = transaction.transaction_id
    invoice_kind = invoice_kind_for_direction(transaction.direction)
    if invoice_kind is None:
        return _IvaTransactionOutcome(
            gate_issue=IvaLedgerAggregationIssue(
                transaction_id=transaction_id,
                reason=IvaLedgerAggregationIssueReason.UNSUPPORTED_DIRECTION,
                detail=f"transaction direction {transaction.direction.value!r} is not an IVA settlement flow",
            ),
        )
    business_share = business_proportionality_for(transaction)
    if business_share is None:
        reason = IvaLedgerAggregationIssueReason(business_state_issue_reason(transaction.business_classification))
        business_classification = transaction.business_classification.value
        return _IvaTransactionOutcome(
            gate_issue=IvaLedgerAggregationIssue(
                transaction_id=transaction_id,
                reason=reason,
                detail=f"business classification {business_classification!r} cannot feed IVA aggregation",
            ),
        )
    proportionality = business_share
    if invoice_kind is InvoiceKind.RECEIVED and not is_purchase_undeclared_on_periodic_return(
        transaction, operation=operation
    ):
        if iva_mixed_use_treatment_is_undetermined(
            transaction,
            year=resolved_period.filing_year,
            operation=operation,
        ):
            return _IvaTransactionOutcome(
                gate_issue=IvaLedgerAggregationIssue(
                    transaction_id=transaction_id,
                    reason=IvaLedgerAggregationIssueReason.UNDETERMINED_MIXED_USE_TREATMENT,
                    detail=(
                        f"category {transaction.category_id!r} states no IVA treatment for simultaneous business "
                        "and private use; assign the row's spending category so its deduction can be decided"
                    ),
                ),
            )
        category_proportion = iva_category_deductible_proportion(
            transaction,
            proportionality,
            operation_date=operation_date,
            year=resolved_period.filing_year,
            operation=operation,
        )
        if category_proportion is None:
            return _IvaTransactionOutcome(
                gate_issue=IvaLedgerAggregationIssue(
                    transaction_id=transaction_id,
                    reason=IvaLedgerAggregationIssueReason.NON_DEDUCTIBLE_MIXED_USE,
                    detail=(
                        f"category {transaction.category_id!r} grants no IVA deduction for simultaneous "
                        "business and private use"
                    ),
                ),
            )
        proportionality = category_proportion
    return invoice_kind, business_share, proportionality


def _resolve_iva_transaction_amounts(
    transaction: Transaction,
    *,
    operation_date: date,
    invoice_kind: InvoiceKind,
    proportionality: Decimal,
    operation: PinnedAuthorityOperation,
) -> _IvaTransactionAmounts | _IvaTransactionOutcome:
    return _resolved_iva_transaction_amounts(
        transaction,
        operation_date=operation_date,
        invoice_kind=invoice_kind,
        proportionality=proportionality,
        operation=operation,
    )


def _resolved_iva_transaction_amounts(
    transaction: Transaction,
    *,
    operation_date: date,
    invoice_kind: InvoiceKind,
    proportionality: Decimal,
    operation: PinnedAuthorityOperation,
) -> _IvaTransactionAmounts | _IvaTransactionOutcome:
    """Validate measured tax facts, then scale them for the business share."""
    transaction_id = transaction.transaction_id
    missing_reason = missing_tax_fact_reason(transaction, operation=operation)
    if missing_reason is not None:
        return _IvaTransactionOutcome(
            gate_issue=IvaLedgerAggregationIssue(
                transaction_id=transaction_id,
                reason=missing_reason,
                detail=missing_tax_fact_detail(missing_reason),
            ),
        )
    # A foreign-currency row reaches here only holding its own euro figures
    # (substrate_admission_issue), and those are what the declaration takes.
    taxable_base = effective_eur_taxable_base(transaction)
    iva_amount = effective_eur_iva_amount(transaction)
    iva_rate = transaction.iva_rate
    if taxable_base is None or iva_amount is None or iva_rate is None:
        msg = (
            f"transaction {transaction_id} cleared the IVA missing-fact screen while base, cuota or "
            "tipo is still unmeasured; the screen and the required tax facts disagree"
        )
        raise ValueError(msg)
    if iva_rate == Decimal("0") and iva_amount != Decimal("0"):
        return _IvaTransactionOutcome(
            gate_issue=IvaLedgerAggregationIssue(
                transaction_id=transaction_id,
                reason=IvaLedgerAggregationIssueReason.CUOTA_ON_ZERO_RATED_ROW,
                detail=(
                    f"row declares iva_rate 0 with iva_amount {iva_amount}; a zero tipo "
                    "admits only a zero cuota, so one of the two facts is wrong"
                ),
            ),
        )
    compensation_kind = _compensation_rate_kind(
        transaction,
        iva_rate=iva_rate,
        invoice_kind=invoice_kind,
        operation_date=operation_date,
        operation=operation,
    )
    rate_kind = (
        compensation_kind
        if compensation_kind is not None
        else _canonical_iva_rate_kind(
            transaction,
            iva_rate=iva_rate,
            operation_date=operation_date,
            operation=operation,
        )
    )
    if isinstance(rate_kind, _IvaTransactionOutcome):
        return rate_kind
    # Only the cuota follows the business share. The Modelo 303 instructions
    # declare the deductible bases "sin prorratear" (IVA Deducible), and for
    # bienes de inversion state that the base goes unreduced even where the
    # deduction percentage for partial affectation (LIVA art. 95.Tres) applies.
    sign = _rectification_substrate_sign(transaction, operation_date=operation_date, operation=operation)
    return _IvaTransactionAmounts(
        rate_kind=rate_kind,
        base_amount=taxable_base * sign,
        iva_amount=iva_amount * proportionality * sign,
        recargo_amount=(effective_eur_recargo_amount(transaction) or Decimal("0")) * proportionality * sign,
    )


def _rectification_substrate_sign(
    transaction: Transaction,
    *,
    operation_date: date,
    operation: PinnedAuthorityOperation,
) -> Decimal:
    """Return the sign a declared rectificacion de deducciones gives this row's substrate.

    A rectification row settles on the input side whatever way the money moved
    (:func:`rectification_settlement_flow`), so its cash direction is what says
    which way the earlier deduction goes. Money reaching the taxpayer -- the
    supplier's refund of a cuota already deducted -- is the reduction LIVA
    art. 114.Uno makes obligatory, and the Modelo 303 instructions for casillas
    40 and 41 state how it is declared: "Si el resultado de la rectificacion
    implica una minoracion de las deducciones, se consignara con signo
    negativo." Money leaving it is art. 114.Dos.1.o's increment and stays
    positive.

    The ledger keeps every stored substrate a magnitude and the economic
    direction in ``direction``, so the sign is applied here, on the projection,
    which is also the only place the registry admits it: an observation may
    carry signed negative IVA evidence for a rectification and for nothing else.
    """
    kind = transaction.deduction_fact_kind
    if kind is None or not is_rectification_deduction_kind(kind, effective_date=operation_date, authority=operation):
        return Decimal("1")
    return Decimal("-1") if transaction.direction is TransactionDirection.INCOMING else Decimal("1")


def _operation_date_source(transaction: Transaction) -> IvaLedgerRowDateSource:
    """Name the date :func:`_resolve_iva_transaction_context` takes as the row's devengo date."""
    if transaction.operation_date is not None:
        return IvaLedgerRowDateSource.OPERATION_DATE
    if transaction.raw.value_date is not None:
        return IvaLedgerRowDateSource.VALUE_DATE
    return IvaLedgerRowDateSource.BOOKED_DATE


def _compensation_rate_kind(
    transaction: Transaction,
    *,
    iva_rate: Decimal,
    invoice_kind: InvoiceKind,
    operation_date: date,
    operation: PinnedAuthorityOperation,
) -> IvaRateKind | _IvaTransactionOutcome | None:
    """Judge the rate of a row whose cuota is a REAGP compensation, or answer ``None`` for any other row.

    Fact 0084 names the side of a category whose cuota is the compensación a tanto
    alzado (LIVA art. 130.Tres): the buyer's purchase from a farmer, forester or
    fisher under the special regime. That cuota is the sale price times "el
    porcentaje que proceda" of art. 130.Cinco, "el vigente en el momento en que
    nazca el derecho a percibir la compensación", so the stated rate is admitted
    only when it is one of the percentages the registry dates to the operation.
    The percentage it matches is the activity's own, so no activity is assumed.
    The observation then carries the single rate tier fact 0085 pins for the
    compensation family; the percentage stays on the row as its applied rate.
    """
    category = transaction.iva_category
    if category is None:
        return None
    components = category_components(
        category,
        invoice_kind,
        effective_date=operation_date,
        authority=operation,
        component_catalogue=registry_component_catalogue(effective_date=operation_date, authority=operation),
    )
    compensation = registry_cuota_settlement_token(
        "compensacion_tanto_alzado", effective_date=operation_date, authority=operation
    )
    if components.cuota_settlement != compensation:
        return None
    matched = reagp_compensation_activity_for_rate(iva_rate, effective_date=operation_date, authority=operation)
    rate_kind = compensation_rate_kind(category, effective_date=operation_date, authority=operation)
    if matched is not None and rate_kind is not None:
        return rate_kind
    percentages = reagp_compensation_percentages(effective_date=operation_date, authority=operation)
    return _IvaTransactionOutcome(
        gate_issue=IvaLedgerAggregationIssue(
            transaction_id=transaction.transaction_id,
            reason=IvaLedgerAggregationIssueReason.UNSUPPORTED_IVA_RATE,
            detail=tr(
                "aggregation.iva_ledger.errors.reagp_compensation_rate_not_dated_percentage",
                rate=percent_figure(iva_rate),
                date=operation_date.isoformat(),
                percentages=", ".join(percent_figure(percentage.rate) for percentage in percentages),
            ),
            operation_date_source=_operation_date_source(transaction),
        ),
    )


def _canonical_iva_rate_kind(
    transaction: Transaction,
    *,
    iva_rate: Decimal,
    operation_date: date,
    operation: PinnedAuthorityOperation,
) -> IvaRateKind | _IvaTransactionOutcome:
    """Resolve a declared rate against the legal table available on its date.

    When the row records no operation date, the date judged is its bank
    movement's, so each refusal says so: the fact to correct may then be the
    missing operation date (LIVA arts. 75.Uno and 90.Dos) rather than the rate
    or the year.
    """
    rate_kind = iva_rate_kind_for(iva_rate, on_date=operation_date, operation=operation)
    if rate_kind is None:
        date_source = _operation_date_source(transaction)
        movement_dated = date_source is not IvaLedgerRowDateSource.OPERATION_DATE
        member_state = spanish_eu_member_state(effective_date=operation_date, authority=operation)
        if rate_table_covers_any_positive_tier(member_state, operation_date, operation=operation):
            return _IvaTransactionOutcome(
                gate_issue=IvaLedgerAggregationIssue(
                    transaction_id=transaction.transaction_id,
                    reason=IvaLedgerAggregationIssueReason.UNSUPPORTED_IVA_RATE,
                    detail=(
                        tr(
                            "aggregation.iva_ledger.errors.unsupported_iva_rate_on_movement_date",
                            rate=str(iva_rate),
                            date=operation_date.isoformat(),
                        )
                        if movement_dated
                        else (
                            f"IVA rate {iva_rate} is not a canonical substrate IVA rate for "
                            f"{operation_date.isoformat()}"
                        )
                    ),
                    operation_date_source=date_source,
                ),
            )
        return _IvaTransactionOutcome(
            gate_issue=IvaLedgerAggregationIssue(
                transaction_id=transaction.transaction_id,
                reason=IvaLedgerAggregationIssueReason.IVA_RATE_DATE_OUTSIDE_TABLE_COVERAGE,
                detail=(
                    tr(
                        "aggregation.iva_ledger.errors.iva_rate_date_outside_table_coverage_on_movement_date",
                        date=operation_date.isoformat(),
                    )
                    if movement_dated
                    else (
                        f"no IVA rate is on record for {operation_date.isoformat()}: the rate table "
                        "reaches no tier bearing a positive rate on that date, so a transaction dated "
                        f"there cannot be classified whatever rate it carries. The rate {iva_rate} is "
                        "not what needs correcting -- the filing year is outside the supported window"
                    )
                ),
                operation_date_source=date_source,
            ),
        )
    return rate_kind


def _declared_category_issue(
    transaction: Transaction,
    *,
    transaction_id: str,
    explicit_category: IvaCategory,
    invoice_kind: InvoiceKind,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregationIssue | None:
    """Return why an OPERATOR-DECLARED category contradicts the row, or ``None``.

    Every screen here is scoped to the declared category deliberately. The
    derived branch reads its category off the rate, so it cannot contradict the
    rate; a screen written across both would be vacuous on half its population
    while reading as though it covered it.
    """
    effective_date = transaction.operation_date or transaction.raw.value_date or transaction.raw.booked_date
    if explicit_category in registry_category_projection(
        "m303_base_out_of_scope",
        effective_date=effective_date,
        authority=operation,
    ):
        return IvaLedgerAggregationIssue(
            transaction_id=transaction_id,
            reason=IvaLedgerAggregationIssueReason.UNSUPPORTED_IVA_CATEGORY,
            detail=(
                f"iva_category {explicit_category.value!r} does not produce a declarable ledger IVA "
                "observation; the registry places its base outside the Modelo 303 ledger scope"
            ),
        )
    counterparty_issue = validate_iva_ledger_counterparty_category(transaction, operation=operation)
    if counterparty_issue is not None:
        return counterparty_issue
    catalogue = registry_component_catalogue(effective_date=effective_date, authority=operation)
    components = category_components(
        explicit_category,
        invoice_kind,
        effective_date=effective_date,
        authority=operation,
        component_catalogue=catalogue,
    )
    does_not_arise = registry_kind_applicability_token(
        "does_not_arise",
        effective_date=effective_date,
        authority=operation,
    )
    if components.applicability == does_not_arise:
        # The row's own note names the category that IS this side's
        # counterpart, so the refusal can say what the operator probably meant.
        return IvaLedgerAggregationIssue(
            transaction_id=transaction_id,
            reason=IvaLedgerAggregationIssueReason.NON_ARISING_CATEGORY_FOR_INVOICE_SIDE,
            detail=(
                f"row declares iva_category {explicit_category.value!r} on a "
                f"{invoice_kind.value!r} invoice, a combination that describes no operation. "
                f"{components.retencion_note}"
            ),
        )
    zero_by_law = registry_component_presence_token("zero_by_law", effective_date=effective_date, authority=operation)
    if components.cuota == zero_by_law and transaction.iva_rate != Decimal("0"):
        return IvaLedgerAggregationIssue(
            transaction_id=transaction_id,
            reason=IvaLedgerAggregationIssueReason.NON_ZERO_RATE_ON_ZERO_CUOTA_CATEGORY,
            detail=(
                f"row declares iva_category {explicit_category.value!r} on a "
                f"{invoice_kind.value!r} invoice, whose cuota is zero by law, with "
                f"iva_rate {transaction.iva_rate}; a category that admits no cuota admits "
                "no tipo either, so one of the two facts is wrong"
            ),
        )
    return None


def _effective_iva_category_for(
    transaction: Transaction,
    *,
    rate_kind: IvaRateKind,
    operation: PinnedAuthorityOperation,
) -> IvaCategory:
    """Return the dated IVA category a ledger row settles under.

    A declared category is resolved against the catalogue effective on the row's
    own date, so the caller holds the effective member rather than the persisted
    token; an undeclared one is read off the tier its rate resolved to, which is
    the registry's own category for that tier.
    """
    effective_date = transaction.operation_date or transaction.raw.value_date or transaction.raw.booked_date
    explicit_category = transaction.iva_category
    if explicit_category is not None:
        return resolve_iva_category_catalogue(
            effective_date=effective_date,
            authority=operation,
        ).require(explicit_category)
    catalogue = resolve_iva_rate_kind_catalogue(effective_date=effective_date, authority=operation)
    definition = next((item for item in catalogue.definitions if item.token == rate_kind), None)
    if definition is None:
        raise ValueError(f"IVA rate kind {rate_kind!s} is not declared by the pinned rate catalogue")
    return IvaCategory(definition.category)


def _declared_rectification_flow(
    transaction: Transaction,
    *,
    category: IvaCategory,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> IvaFlowDirection | None:
    """Return the side fact 0085 settles this row's declared rectification on, else ``None``.

    LIVA art. 114 rectifies deductions already taken, so a row declaring that
    kind settles on the side the registry names for its category rather than on
    the side its cash direction would imply: a supplier's refund of a cuota
    already deducted is still an input-side fact.

    ``None`` on every row that declares no rectification, and on one whose
    category the registry declares no rectification flow for -- the caller then
    keeps the ordinary derivation and the admissibility gate reports the pairing
    with the row named, rather than raising through the run.
    """
    kind = transaction.deduction_fact_kind
    if kind is None or not is_rectification_deduction_kind(kind, effective_date=effective_date, authority=operation):
        return None
    return rectification_settlement_flow(category=category, effective_date=effective_date, authority=operation)


def _resolve_iva_transaction_classification(
    transaction: Transaction,
    *,
    transaction_id: str,
    invoice_kind: InvoiceKind,
    amounts: _IvaTransactionAmounts,
    operation: PinnedAuthorityOperation,
) -> _IvaTransactionClassification | _IvaTransactionOutcome:
    rate_kind = amounts.rate_kind
    effective_category = _effective_iva_category_for(transaction, rate_kind=rate_kind, operation=operation)
    unaccepted_value = _unaccepted_row_value_issue(
        transaction,
        transaction_id=transaction_id,
        effective_category=effective_category,
        operation=operation,
    )
    if unaccepted_value is not None:
        return _IvaTransactionOutcome(gate_issue=unaccepted_value)
    operation_date = transaction_operation_date(transaction)
    rectification_flow = _declared_rectification_flow(
        transaction,
        category=effective_category,
        effective_date=operation_date,
        operation=operation,
    )
    flow_direction = rectification_flow or derive_flow_for_classification(
        category=effective_category,
        invoice_direction=invoice_kind,
        effective_date=operation_date,
        authority=operation,
    )
    # The category gate asks which SIDE the row settles on. A declared
    # rectification settles on the registry's side, so judging it by the cash
    # direction read a supplier's refund as an output operation and refused the
    # reverse-charge rectification for carrying a tipo on a category whose
    # repercutida cuota is zero by law. Every other row keeps the side its
    # direction gives it, so no ordinary refusal moves.
    settlement_kind = (
        InvoiceKind.RECEIVED
        if rectification_flow is not None
        and is_deducible_flow(rectification_flow, effective_date=operation_date, authority=operation)
        else invoice_kind
    )
    declared_issue = _declared_transaction_category_issue(
        transaction,
        transaction_id=transaction_id,
        effective_category=effective_category,
        invoice_kind=settlement_kind,
        operation=operation,
    )
    if declared_issue is not None:
        return _IvaTransactionOutcome(gate_issue=declared_issue)
    effective_date = transaction.operation_date or transaction.raw.value_date or transaction.raw.booked_date
    cash_accounting_issue = _cash_accounting_category_issue(
        transaction,
        transaction_id=transaction_id,
        effective_category=effective_category,
        effective_date=effective_date,
        operation=operation,
    )
    if cash_accounting_issue is not None:
        return _IvaTransactionOutcome(gate_issue=cash_accounting_issue)
    # Input IVA is deductible only on an exact fact kind with immutable
    # provenance; refusing here reports the row instead of failing the run.
    missing_deduction_issue = _missing_deduction_classification_issue(
        transaction,
        transaction_id=transaction_id,
        category=effective_category,
        flow_direction=flow_direction,
        operation=operation,
    )
    if missing_deduction_issue is not None:
        if is_devengada_flow(flow_direction, effective_date=operation_date, authority=operation):
            # The recipient's self-assessed cuota accrues with the operation
            # (LIVA arts. 75 and 84.Uno.2.º); only its deduction needs the
            # factura (art. 97.Uno). The row declares its devengo and the
            # deduction is withheld and reported, rather than both dropped.
            return _IvaTransactionClassification(
                category=effective_category,
                flow_direction=flow_direction,
                withheld_deduction=missing_deduction_issue,
            )
        return _IvaTransactionOutcome(gate_issue=missing_deduction_issue)
    inadmissible_deduction = inadmissible_deduction_issue(
        transaction,
        transaction_id=transaction_id,
        category=effective_category,
        rate_kind=rate_kind,
        flow_direction=flow_direction,
        base_amount=amounts.base_amount,
        iva_amount=amounts.iva_amount,
        operation=operation,
    )
    if inadmissible_deduction is not None:
        return _IvaTransactionOutcome(gate_issue=inadmissible_deduction)
    return _IvaTransactionClassification(category=effective_category, flow_direction=flow_direction)


def _declared_transaction_category_issue(
    transaction: Transaction,
    *,
    transaction_id: str,
    effective_category: IvaCategory,
    invoice_kind: InvoiceKind,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregationIssue | None:
    if transaction.iva_category is None:
        return None
    return _declared_category_issue(
        transaction,
        transaction_id=transaction_id,
        explicit_category=effective_category,
        invoice_kind=invoice_kind,
        operation=operation,
    )


def _cash_accounting_category_issue(
    transaction: Transaction,
    *,
    transaction_id: str,
    effective_category: IvaCategory,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregationIssue | None:
    if is_iva_cash_accounting_none(transaction.cash_accounting_treatment, effective_date, authority=operation):
        return None
    excluded = registry_category_projection(
        "cash_accounting_excluded",
        effective_date=effective_date,
        authority=operation,
    )
    if effective_category not in excluded:
        return None
    return IvaLedgerAggregationIssue(
        transaction_id=transaction_id,
        reason=IvaLedgerAggregationIssueReason.CASH_ACCOUNTING_EXCLUDED_CATEGORY,
        detail=(
            f"iva_category {effective_category.value!r} is excluded from the cash-accounting regime "
            "under Ley 37/1992 art. 163 duodecies"
        ),
    )


#: The reason a received row is reported under when nothing on it justifies the
#: deduction, by the evidence authority fact 0085 requires of it. LIVA art.
#: 97.Uno names the invoice for most kinds, the import's liquidation document
#: (3.º) and the REAGP receipt (5.º); art. 97.Dos names the rectifying document.
#: Any authority not listed, or none resolved, is the invoice.
_MISSING_DEDUCTION_DOCUMENT_REASONS: Final[Mapping[str, IvaLedgerAggregationIssueReason]] = MappingProxyType(
    {
        "customs_declaration": IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_IMPORT_DOCUMENT,
        "reagp_receipt": IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_REAGP_RECEIPT,
        "rectification_evidence": IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_RECTIFICATION_DOCUMENT,
    }
)


def _missing_deduction_detail(reason: IvaLedgerAggregationIssueReason) -> str:
    if reason is IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_IMPORT_DOCUMENT:
        return tr("aggregation.iva_ledger.errors.missing_deduction_import_document")
    if reason is IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_REAGP_RECEIPT:
        return tr("aggregation.iva_ledger.errors.missing_deduction_reagp_receipt")
    if reason is IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_RECTIFICATION_DOCUMENT:
        return tr("aggregation.iva_ledger.errors.missing_deduction_rectification_document")
    return tr("aggregation.iva_ledger.errors.missing_deduction_invoice")


def _missing_deduction_document_reason(
    transaction: Transaction,
    *,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregationIssueReason:
    authority = deduction_evidence_authority_for_row(
        kind=transaction.deduction_fact_kind,
        category=transaction.iva_category,
        effective_date=effective_date,
        authority=operation,
    )
    if authority is None:
        return IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_INVOICE
    return _MISSING_DEDUCTION_DOCUMENT_REASONS.get(
        authority.value, IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_INVOICE
    )


def _missing_deduction_classification_issue(
    transaction: Transaction,
    *,
    transaction_id: str,
    category: IvaCategory,
    flow_direction: IvaFlowDirection,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregationIssue | None:
    # Input IVA is deductible only on an exact fact kind with immutable
    # provenance; refusing here reports the row instead of failing the run.
    # Asked of fact 0085 rather than of the flow alone. Every RECEIVED row
    # settles as ``soportado``, while LIVA art. 92.Uno grants a deduction only
    # of a cuota that was devengada and repercutida. Exempt, not-subject, or
    # recargo-cost rows therefore have no deduction identity to supply. A 0 %
    # sujeta row remains in the domestic family and still requires its identity.
    effective_date = transaction_operation_date(transaction)
    if not (
        is_deducible_flow(flow_direction, effective_date=effective_date, authority=operation)
        and admits_iva_deduction_classification(
            category=category,
            flow_direction=flow_direction,
            effective_date=effective_date,
            authority=operation,
        )
        and (transaction.deduction_fact_kind is None or transaction.deduction_provenance is None)
    ):
        return None
    if transaction.deduction_provenance is None and transaction.purchase_invoice_evidence_id is None:
        # Nothing on the row can justify the deduction, so the document its kind
        # requires is what is missing, not a classification the person could choose.
        reason = _missing_deduction_document_reason(transaction, effective_date=effective_date, operation=operation)
        return IvaLedgerAggregationIssue(
            transaction_id=transaction_id,
            reason=reason,
            detail=_missing_deduction_detail(reason),
        )
    return IvaLedgerAggregationIssue(
        transaction_id=transaction_id,
        reason=IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_CLASSIFICATION,
        detail=tr("aggregation.iva_ledger.errors.missing_deduction_classification"),
    )


class IvaTransactionAdmissions:
    """The IVA admissions one operation has made, each kept for the very movement it was made from.

    The ledger readiness check and the aggregation of one operation run the
    same gates over the same rows. A row is admitted once: the admission is
    served again only for the same decoded movement, period and authority. A
    store hands out a new decoded movement whenever the stored row has another
    revision, so a changed row is admitted afresh.
    """

    __slots__ = ("_kept",)

    def __init__(self) -> None:
        """Start with no admission kept."""
        self._kept: dict[
            tuple[str, Period],
            tuple[Transaction, PinnedAuthorityOperation, _IvaTransactionAdmission | _IvaTransactionOutcome],
        ] = {}

    def admission(
        self, transaction: Transaction, *, resolved_period: Period, operation: PinnedAuthorityOperation
    ) -> _IvaTransactionAdmission | _IvaTransactionOutcome:
        """Return the admission of ``transaction`` for the period, running the gates at most once."""
        key = (transaction.transaction_id, resolved_period)
        kept = self._kept.get(key)
        if kept is not None and kept[0] is transaction and kept[1] is operation:
            return kept[2]
        admission = _admit_iva_transaction(transaction, resolved_period=resolved_period, operation=operation)
        self._kept[key] = (transaction, operation, admission)
        return admission

    def forget(self) -> None:
        """Drop every kept admission."""
        self._kept.clear()


@runtime_checkable
class KeepsIvaTransactionAdmissions(Protocol):
    """A movement reader serving one operation that keeps the IVA admissions made of the rows it read."""

    @property
    def iva_admissions(self) -> IvaTransactionAdmissions:
        """The admissions kept for the operation this reader serves."""
        ...


def iva_admissions_of(reader: object) -> IvaTransactionAdmissions | None:
    """Return the admissions ``reader`` keeps for its operation, or ``None`` when it keeps none."""
    return reader.iva_admissions if isinstance(reader, KeepsIvaTransactionAdmissions) else None


def _admitted(
    transaction: Transaction,
    *,
    resolved_period: Period,
    operation: PinnedAuthorityOperation,
    admissions: IvaTransactionAdmissions | None,
) -> _IvaTransactionAdmission | _IvaTransactionOutcome:
    if admissions is None:
        return _admit_iva_transaction(transaction, resolved_period=resolved_period, operation=operation)
    return admissions.admission(transaction, resolved_period=resolved_period, operation=operation)


def classify_iva_transaction(
    transaction: Transaction,
    *,
    resolved_period: Period,
    operation: PinnedAuthorityOperation,
    admissions: IvaTransactionAdmissions | None = None,
) -> _IvaTransactionOutcome:
    """Filter + classify one ledger transaction against the IVA aggregation pipeline.

    Returns an :class:`_IvaTransactionOutcome` carrying the typed
    sinks the orchestrator drains. Each pre-observation gate projects
    to ``gate_issue`` with a typed
    :class:`IvaLedgerAggregationIssueReason`. The observation-eligible
    path constructs the observation and (when present) the prorrata
    reference; an invalid prorrata reference is reported as a
    ``prorrata_issue`` alongside the observation. ``admissions`` are the
    operation's kept admissions, when it keeps them.
    """
    admission = _admitted(transaction, resolved_period=resolved_period, operation=operation, admissions=admissions)
    if isinstance(admission, _IvaTransactionOutcome):
        return admission
    return _project_iva_transaction(
        transaction,
        resolved_period=resolved_period,
        context=admission.context,
        amounts=admission.amounts,
        classification=admission.classification,
        operation=operation,
    )


def iva_transaction_gate_issue(
    transaction: Transaction,
    *,
    resolved_period: Period,
    operation: PinnedAuthorityOperation,
    admissions: IvaTransactionAdmissions | None = None,
) -> IvaLedgerAggregationIssue | None:
    """Return the first pre-observation gate issue for one row, or ``None``.

    :func:`classify_iva_transaction` stopped before the projection step. A
    readiness consumer needs to know WHETHER a row will be excluded and why, not
    what it would have contributed, and the projection step is where the
    criterio-de-caja split and the prorrata attachment are computed -- work whose
    result a readiness report has nothing to say about.

    Running the same gates in the same order is the point: a readiness verdict
    derived independently would eventually disagree with the calculation's, and
    an operator cannot act on two answers. ``admissions`` are the operation's
    kept admissions, when it keeps them, so the calculation that follows does
    not run the gates over the row again.
    """
    admission = _admitted(transaction, resolved_period=resolved_period, operation=operation, admissions=admissions)
    if isinstance(admission, _IvaTransactionOutcome):
        return admission.gate_issue
    return admission.classification.withheld_deduction


def _inconsistent_amounts_issue(
    transaction: Transaction, *, operation: PinnedAuthorityOperation
) -> IvaLedgerAggregationIssue | None:
    """Leave out a row whose own amounts disagree, naming the field to look at.

    Runs after category classification, so a category's own refusal (a cuota
    that is zero by law, a combination that describes no operation) names the
    real fault first.
    """
    found = amount_inconsistency(transaction, authority=operation)
    if found is None:
        return None
    return IvaLedgerAggregationIssue(
        transaction_id=transaction.transaction_id,
        reason=IvaLedgerAggregationIssueReason.INCONSISTENT_AMOUNTS,
        detail=tr(found.locale_key, **found.context),
        inconsistent_field=found.field,
    )


def _admit_iva_transaction(
    transaction: Transaction,
    *,
    resolved_period: Period,
    operation: PinnedAuthorityOperation,
) -> _IvaTransactionAdmission | _IvaTransactionOutcome:
    """Run every pre-observation gate, yielding the facts projection needs."""
    _resolve_iva_registry_declarations(effective_date=resolved_period.end_date, operation=operation)
    if is_payment_outside_iva_scope(
        transaction, operation=operation
    ) or received_outside_iva_scope_without_declarable_figures(transaction, operation=operation):
        # No IVA soportado arises and no box takes the payment: nothing to observe or report, and no
        # base, tipo, cuota or euro figure is owed for it.
        return _IvaTransactionOutcome()
    if is_uncategorised_iva_candidate(transaction) and has_employment_irpf_category(
        transaction.irpf_category, direction=transaction.direction, authority=operation
    ):
        # A wage is no supply the taxpayer makes (LIVA art. 7.5), so it owes the return no IVA treatment.
        return _IvaTransactionOutcome()
    context = _resolve_iva_transaction_context(transaction, resolved_period=resolved_period, operation=operation)
    if isinstance(context, _IvaTransactionOutcome):
        return context
    amounts = _resolve_iva_transaction_amounts(
        transaction,
        operation_date=context.operation_date,
        invoice_kind=context.invoice_kind,
        proportionality=context.proportionality,
        operation=operation,
    )
    if isinstance(amounts, _IvaTransactionOutcome):
        return amounts
    classification = _resolve_iva_transaction_classification(
        transaction,
        transaction_id=context.transaction_id,
        invoice_kind=context.invoice_kind,
        amounts=amounts,
        operation=operation,
    )
    if isinstance(classification, _IvaTransactionOutcome):
        return classification
    amounts_issue = _inconsistent_amounts_issue(transaction, operation=operation) or charged_recargo_issue(
        transaction,
        operation_date=context.operation_date,
        flow_direction=classification.flow_direction,
        operation=operation,
    )
    if amounts_issue is not None:
        return _IvaTransactionOutcome(gate_issue=amounts_issue)
    return _IvaTransactionAdmission(context=context, amounts=amounts, classification=classification)


def _project_iva_transaction(
    transaction: Transaction,
    *,
    resolved_period: Period,
    context: _IvaTransactionContext,
    amounts: _IvaTransactionAmounts,
    classification: _IvaTransactionClassification,
    operation: PinnedAuthorityOperation,
) -> _IvaTransactionOutcome:
    withheld = classification.withheld_deduction
    deduction_fact_kind = None if withheld is not None else transaction.deduction_fact_kind
    deduction_provenance = None if withheld is not None else transaction.deduction_provenance
    prorrata_reference, prorrata_issue, linked_prorrata_id = resolve_iva_prorrata_attachment(
        transaction,
        flow_direction=classification.flow_direction,
        operation_date=context.operation_date,
        base_amount=amounts.base_amount,
        iva_amount=amounts.iva_amount,
        operation=operation,
    )
    if not is_iva_cash_accounting_none(context.cash_treatment, context.operation_date, authority=operation):
        observations = cash_accounting_observations(
            transaction,
            resolved_period=resolved_period,
            operation_date=context.operation_date,
            category=classification.category,
            rate_kind=amounts.rate_kind,
            flow_direction=classification.flow_direction,
            proportionality=context.proportionality,
            business_share=context.business_share,
            full_base_amount=amounts.base_amount,
            full_iva_amount=amounts.iva_amount,
            linked_prorrata_id=linked_prorrata_id,
            deduction_fact_kind=deduction_fact_kind,
            deduction_provenance=deduction_provenance,
            operation=operation,
        )
        if isinstance(observations, IvaLedgerAggregationIssue):
            return _IvaTransactionOutcome(gate_issue=observations)
        if not observations:
            return _IvaTransactionOutcome(
                gate_issue=IvaLedgerAggregationIssue(
                    transaction_id=context.transaction_id,
                    reason=IvaLedgerAggregationIssueReason.OUTSIDE_PERIOD,
                    detail=(
                        "cash-accounting operation date, payment evidence dates, and fallback date "
                        f"are outside {resolved_period}"
                    ),
                ),
            )
        return _IvaTransactionOutcome(
            observations=observations,
            prorrata_reference=prorrata_reference,
            prorrata_issue=prorrata_issue,
            withheld_deduction=withheld,
        )
    observation = iva_observation(
        ledger_id=transaction.transaction_id,
        transaction_date=context.operation_date,
        category=classification.category,
        exemption_article=transaction.exemption_article,
        rate_kind=amounts.rate_kind,
        flow_direction=classification.flow_direction,
        base_amount=amounts.base_amount,
        business_share=context.business_share,
        iva_amount=amounts.iva_amount,
        recargo_amount=amounts.recargo_amount,
        prorrata_reference_id=linked_prorrata_id,
        observation_role=IvaLedgerObservationRole.SETTLEMENT,
        input_classification=transaction.input_classification,
        prorrata_sector_id=transaction.prorrata_sector_id,
        # The rate the operator declared on the row, kept beside the tier it
        # resolved to. Read from the transaction rather than re-derived from
        # the tier: the tier-to-rate mapping is date-dependent, so re-deriving
        # would answer "what does this tier mean today" when the question is
        # "what was this line actually charged".
        applied_rate=transaction.iva_rate,
        deduction_fact_kind=deduction_fact_kind,
        deduction_provenance=deduction_provenance,
        investment_asset_id=None if withheld is not None else transaction.investment_asset_id,
        rectifies_ledger_id=transaction.rectifies_ledger_id,
        art_104_tres_exclusion=transaction.art_104_tres_exclusion,
        operation=operation,
    )
    return _IvaTransactionOutcome(
        observations=(observation,),
        prorrata_reference=prorrata_reference,
        prorrata_issue=prorrata_issue,
        withheld_deduction=withheld,
    )
