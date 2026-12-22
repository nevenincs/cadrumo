"""Manual ledger transaction services and read projections.

The services build :class:`~cadrumo.domain.transactions.models.Transaction` records from
:class:`~cadrumo.application.ledger.models.ManualLedgerTransactionCommand`, persist them
in a loaded :class:`TransactionCatalogue`, append bucket events, and return
:class:`~cadrumo.application.ledger.models.ManualLedgerTransactionResult` values.
Evidence paths validate purchase-invoice, attachment, and
:class:`~cadrumo.domain.usage_ratios.model.UsageRatioProfile` references before
persistence.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from functools import partial
from typing import TYPE_CHECKING

from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ..invoices.catalogue_reads_ports import InvoiceCatalogueReader

from ...core.errors.hierarchy import CadrumoError, InternalInvariantError
from ...core.period import Period
from ...domain.iva.schema import EUMemberState, IvaCategory
from ...domain.transactions.amount_consistency import amount_inconsistency
from ...domain.transactions.classification_origin import classification_decided_by, figures_derived
from ...domain.transactions.dates import transaction_filing_date
from ...domain.transactions.enums import TransactionLifecycleState
from ...domain.transactions.models import BucketTransactionRef, Transaction, TransactionCatalogue
from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ...domain.transactions.state_tally import TransactionStateTally, tallied_count, tally_transaction_states
from ...domain.transactions.withheld_figures import withhold_figures_without_business
from ..review.filter import LedgerReviewStatus
from .action_ports import LedgerActionPorts
from .actions_common import (
    build_manual_ledger_result,
    display_decimal,
    require_transaction,
    resolve_transaction_repository,
)
from .business_money import MonthTotals, business_money_contribution, read_month_totals
from .models import (
    LedgerAmountInconsistencyPayload,
    LedgerReviewQuery,
    LedgerReviewQueryResult,
    LedgerStatusReport,
    LedgerTransactionPayload,
    LedgerTransactionResultPayload,
    LedgerTransactionReviewPayload,
    LedgerTransactionTrackingPayload,
    ManualLedgerTransactionResult,
)
from .preflight import LedgerPreflightReport, load_period_preflight_catalogue, preflight_ledger_tax_readiness
from .protocols import (
    TransactionCatalogueCoCommitWriterProtocol,
)
from .read_ports import LedgerReadPorts
from .review_projection import ledger_transaction_review_status, project_ledger_review_query
from .state_counts import ledger_state_tally
from .usage_ratio_repository import UsageRatioProfileLoader


def get_manual_transaction(
    *,
    bucket_id: str,
    transaction_id: str,
    ports: LedgerActionPorts,
    catalogue: TransactionCatalogue | None = None,
    operation: PinnedAuthorityOperation,
) -> ManualLedgerTransactionResult:
    """Return one :class:`~cadrumo.application.ledger.models.ManualLedgerTransactionResult` from a bucket catalogue.

    ``catalogue`` is a :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`
    the caller already read that holds the row,
    such as the one its id was resolved against; otherwise the bucket's
    catalogue is loaded here. A row the catalogue does not hold is refused as
    not found either way.
    """
    if catalogue is None:
        repository = resolve_transaction_repository(bucket_id=bucket_id, repository=ports.transaction_repository)
        catalogue = repository.load_by_ids((transaction_id,), operation=operation)
    transaction = require_transaction(catalogue, transaction_id)
    return build_manual_ledger_result(bucket_id, transaction, ())


def list_manual_transactions(
    *,
    bucket_id: str,
    catalogue: TransactionCatalogue,
) -> tuple[ManualLedgerTransactionResult, ...]:
    """Return the rows of ``catalogue``, sorted by effective date and id.

    Each element is a
    :class:`~cadrumo.application.ledger.models.ManualLedgerTransactionResult` for one
    stored transaction. ``catalogue`` holds the rows the caller selected, a
    period's rows or the rows a keyed read named; the ledger is never read
    whole to list it.

    Core types:
    :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`.
    """
    transactions = sorted(
        catalogue.values(),
        key=lambda transaction: (
            transaction.raw.value_date or transaction.raw.booked_date,
            transaction.transaction_id,
        ),
    )
    return tuple(catalogue_member_result(bucket_id, transaction) for transaction in transactions)


def catalogue_member_result(bucket_id: str, transaction: Transaction) -> ManualLedgerTransactionResult:
    """Wrap one catalogue member as a listing result without validating it again.

    Pydantic re-runs every ``Transaction`` model validator, including the
    derived-id hash and the registry-backed tax couplings, whenever an
    existing instance is assigned to a model field. A catalogue member is a
    frozen instance that already passed those validators when it was decoded
    or constructed, so repeating them here only multiplied the listing cost.
    The reference is still validated, and the result carries exactly the
    values the validated constructor would.
    """
    return ManualLedgerTransactionResult.model_construct(
        ref=BucketTransactionRef(bucket_id=bucket_id, transaction_id=transaction.transaction_id),
        transaction=transaction,
        bucket_event_ids=(),
    )


def query_ledger_review_rows(
    query: LedgerReviewQuery,
    *,
    ports: LedgerReadPorts,
    catalogue: TransactionCatalogue,
    operation: PinnedAuthorityOperation,
) -> LedgerReviewQueryResult:
    """Return review rows for bucket-local ledger transactions.

    Returns a :class:`~cadrumo.application.ledger.models.LedgerReviewQueryResult`.
    ``catalogue`` holds the rows the caller selected: a period's rows, or the
    one row a handle resolved to.

    Core types:
    :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`.
    """
    return project_ledger_review_query(
        query=query,
        catalogue=catalogue,
        bucket_event_repository=ports.bucket_event_repository,
        transaction_payload_builder=partial(ledger_transaction_payload, authority=operation),
    )


def _display_optional_decimal(value: Decimal | None) -> str | None:
    """Render an optional Decimal exactly as a ledger read projection expects."""
    if value is None:
        return None
    return display_decimal(value)


def _optional_iso_date(value: date | None) -> str | None:
    """Render an optional ledger date as an ISO calendar date."""
    if value is None:
        return None
    return value.isoformat()


def _optional_iso_datetime(value: datetime | None) -> str | None:
    """Render an optional ledger timestamp as an ISO-8601 string."""
    if value is None:
        return None
    return value.isoformat()


def _optional_ledger_enum_value(value: IvaCategory | EUMemberState | None) -> str | None:
    """Project a nullable string-valued ledger enum without changing its token."""
    if value is None:
        return None
    return value.value


def _amount_inconsistency_payload(
    transaction: Transaction, *, authority: GovernedFactSource
) -> LedgerAmountInconsistencyPayload | None:
    """Return the mark of a row whose own amounts disagree, or ``None`` when they agree."""
    found = amount_inconsistency(transaction, authority=authority)
    if found is None:
        return None
    return LedgerAmountInconsistencyPayload(
        field=found.field,
        locale_key=found.locale_key,
        context={name: str(value) for name, value in found.context.items()},
    )


def ledger_transaction_payload(transaction: Transaction, *, authority: GovernedFactSource) -> LedgerTransactionPayload:
    """Return the :class:`~cadrumo.application.ledger.models.LedgerTransactionPayload` for one ledger transaction.

    A personal row is served without the business figures its classification
    refuses, whichever path produced the row.
    """
    return LedgerTransactionPayload.model_validate(ledger_transaction_payload_fields(transaction, authority=authority))


def ledger_transaction_payload_fields(transaction: Transaction, *, authority: GovernedFactSource) -> dict[str, object]:
    """Return the fields of one transaction's read projection, named as the payload names them.

    The one mapping from a stored row to what a read serves of it. A listing
    builds its rows from these fields and validates the page once; a single
    read validates them as a
    :class:`~cadrumo.application.ledger.models.LedgerTransactionPayload`.
    """
    transaction = withhold_figures_without_business(transaction, authority=authority)
    raw = transaction.raw
    return {
        "transaction_id": transaction.transaction_id,
        "date": (raw.value_date or raw.booked_date).isoformat(),
        "booked_date": raw.booked_date.isoformat(),
        "value_date": _optional_iso_date(raw.value_date),
        "operation_date": _optional_iso_date(transaction.operation_date),
        "accrual_date": _optional_iso_date(transaction.accrual_date),
        "amount": display_decimal(raw.amount),
        "currency": raw.currency,
        "direction": transaction.direction.value,
        "counterparty": raw.display_counterparty,
        "description": raw.description,
        "statement_reference": raw.statement_reference,
        "business_classification": transaction.business_classification.value,
        "business_pct": _display_optional_decimal(transaction.business_pct),
        "category_id": transaction.category_id,
        "taxable_base": _display_optional_decimal(transaction.taxable_base),
        "iva_rate": _display_optional_decimal(transaction.iva_rate),
        "iva_amount": _display_optional_decimal(transaction.iva_amount),
        "recargo_amount": _display_optional_decimal(transaction.recargo_amount),
        "iva_category": _optional_ledger_enum_value(transaction.iva_category),
        "deduction_fact_kind": (
            transaction.deduction_fact_kind.value if transaction.deduction_fact_kind is not None else None
        ),
        "investment_asset_id": transaction.investment_asset_id,
        "regularized_year": None if transaction.regularized_year is None else str(transaction.regularized_year),
        "counterparty_country": transaction.counterparty_country,
        "counterparty_identification_state": _optional_ledger_enum_value(
            transaction.counterparty_identification_state,
        ),
        "irpf_category": transaction.irpf_category,
        "m210_income_classification": transaction.m210_income_classification,
        "usage_ratio_id": transaction.usage_ratio_id,
        "prorrata_reference": transaction.prorrata_reference,
        "arrendamiento_ref": transaction.arrendamiento_ref,
        "inmueble_ref": transaction.inmueble_ref,
        "gasto_capital_inmobiliario": (
            None if transaction.gasto_capital_inmobiliario is None else str(transaction.gasto_capital_inmobiliario)
        ),
        "purchase_invoice_evidence_id": transaction.purchase_invoice_evidence_id,
        "invoice_id": transaction.invoice_id,
        "attachment_ids": transaction.attachment_ids,
        "notes": transaction.notes,
        "lifecycle_state": transaction.lifecycle_state.value,
        "classified_by": transaction.classified_by,
        "classification_decided_by": classification_decided_by(transaction),
        "figures_derived": figures_derived(transaction),
        "classified_at": _optional_iso_datetime(transaction.classified_at),
        "classification_reason": transaction.classification_reason,
        "classification_confidence": _display_optional_decimal(transaction.classification_confidence),
        "source_jurisdiction": transaction.source_jurisdiction,
        "value_in_eur": _display_optional_decimal(transaction.value_in_eur),
        "fx_rate": _display_optional_decimal(transaction.fx_rate),
        **_eur_figures_payload(transaction),
        "amount_inconsistency": _amount_inconsistency_payload(transaction, authority=authority),
        "created_at": transaction.created_at.isoformat(),
        "modified_at": transaction.modified_at.isoformat(),
    }


def _eur_figures_payload(transaction: Transaction) -> dict[str, str | None]:
    figures = transaction.eur_tax_substrate
    if figures is None:
        return {}
    return {
        "taxable_base_eur": _display_optional_decimal(figures.taxable_base_eur),
        "iva_amount_eur": _display_optional_decimal(figures.iva_amount_eur),
        "recargo_amount_eur": _display_optional_decimal(figures.recargo_amount_eur),
        "eur_figures_origin": figures.origin.value,
        "eur_figures_rate": _display_optional_decimal(figures.rate),
        "eur_figures_rate_date": None if figures.rate_date is None else figures.rate_date.isoformat(),
        "eur_figures_rate_source": figures.rate_source,
    }


def ledger_transaction_review_payload(
    transaction: Transaction, *, authority: GovernedFactSource
) -> LedgerTransactionReviewPayload:
    """Return one ledger transaction projection plus derived operator review status.

    Returns a
    :class:`~cadrumo.application.ledger.models.LedgerTransactionReviewPayload` with all
    operator-facing fields populated from the transaction record.
    """
    base = ledger_transaction_payload(transaction, authority=authority)
    return LedgerTransactionReviewPayload(
        **base.model_dump(),
        review_status=ledger_transaction_review_status(transaction),
    )


def ledger_transaction_result_payload(
    result: ManualLedgerTransactionResult, *, authority: GovernedFactSource
) -> LedgerTransactionResultPayload:
    """Return the canonical result payload for one ledger mutation/read result.

    Returns a :class:`~cadrumo.application.ledger.models.LedgerTransactionResultPayload`.
    """
    return LedgerTransactionResultPayload(
        bucket_id=result.ref.bucket_id,
        transaction_id=result.ref.transaction_id,
        review_status=ledger_transaction_review_status(result.transaction),
        transaction=ledger_transaction_payload(result.transaction, authority=authority),
    )


def ledger_transaction_tracking_payload(transaction: Transaction) -> LedgerTransactionTrackingPayload:
    """Return durable event lineage fields for one ledger transaction.

    Returns a
    :class:`~cadrumo.application.ledger.models.LedgerTransactionTrackingPayload`.
    """
    return LedgerTransactionTrackingPayload(
        transaction_id=transaction.transaction_id,
        created_event_id=transaction.created_event_id,
        evidence_provenance=transaction.evidence_provenance,
        edit_lineage=transaction.edit_lineage,
        lifecycle_state=transaction.lifecycle_state.value,
        lifecycle_lineage=transaction.lifecycle_lineage,
    )


def _summary_rows(
    *,
    bucket_id: str,
    period: Period | None,
    transaction_repository: TransactionCatalogueCoCommitWriterProtocol | None,
    catalogue: TransactionCatalogue | None,
    operation: PinnedAuthorityOperation,
) -> TransactionCatalogue:
    """Return the rows a summary still has to read: the caller's, or the period's own.

    A summary of the whole ledger is answered by the store's plain tally and
    month totals; without them there is nothing bounded to count, so it is
    refused instead of reading every row.
    """
    if catalogue is not None:
        return catalogue
    if period is None:
        raise InternalInvariantError("a summary of the whole ledger needs the ledger's plain tally and month totals")
    repository = resolve_transaction_repository(bucket_id=bucket_id, repository=transaction_repository)
    return load_period_preflight_catalogue(repository, period, operation=operation)


class LedgerSelectionNeedsPeriodError(CadrumoError):
    """A ledger selection the indexes cannot answer was asked for without a period.

    A text search, an order other than by date, a group partition and a hidden
    model rejection are answered from the rows themselves. Tax is settled by
    period, so those rows are a period's, never the whole ledger's.
    """

    def __init__(self) -> None:
        """Carry no context: the refusal names no stored value."""
        super().__init__(translated_message="errors.refused.ledger_selection_needs_period")


def read_period_selection(
    repository: TransactionCatalogueRepositoryProtocol, period: Period | None, *, operation: PinnedAuthorityOperation
) -> TransactionCatalogue:
    """Read the rows a selection over ``period`` can keep, refusing a selection without a dated period.

    The rows are the period's date partition, a superset chosen by each row's
    eligible date span; the caller's period predicate still narrows it to the
    filing date.
    """
    if period is None or not period.has_date_span():
        raise LedgerSelectionNeedsPeriodError
    return repository.partition_by_date_range(period.start_date, period.end_date, operation=operation).in_window


def _readiness_summary(
    *,
    bucket_id: str,
    period: Period | None,
    transaction_repository: TransactionCatalogueCoCommitWriterProtocol | None,
    usage_ratio_profile_loader: UsageRatioProfileLoader,
    invoice_reader: InvoiceCatalogueReader,
    operation: PinnedAuthorityOperation,
    catalogue: TransactionCatalogue,
    preflight: LedgerPreflightReport | None,
) -> tuple[int, int, bool | None]:
    """Return readiness counts for ``period`` from the summarised snapshot.

    A caller that already ran the period's preflight on this snapshot passes
    its report; otherwise the preflight inspects the snapshot itself rather
    than reading the bucket a second time.
    """
    if period is None:
        if preflight is not None:
            raise InternalInvariantError("a ledger summary without a period received a preflight report")
        return 0, 0, None
    if preflight is None:
        preflight = preflight_ledger_tax_readiness(
            bucket_id=bucket_id,
            period=period,
            transaction_repository=resolve_transaction_repository(
                bucket_id=bucket_id,
                repository=transaction_repository,
            ),
            usage_ratio_profile_loader=usage_ratio_profile_loader,
            invoice_reader=invoice_reader,
            operation=operation,
            catalogue=catalogue,
        )
    elif preflight.bucket_id != bucket_id or preflight.period != period:
        raise InternalInvariantError("a ledger summary received the preflight report of another bucket or period")
    return preflight.checked_transaction_count, len(preflight.issues), preflight.ready


def _business_money_contribution(
    transaction: Transaction,
    *,
    period: Period | None,
) -> tuple[Decimal, Decimal, int]:
    """Return income, expense, and unconverted counts for one eligible row."""
    if period is not None and not period.contains(transaction_filing_date(transaction)):
        return Decimal("0"), Decimal("0"), 0
    contribution = business_money_contribution(transaction)
    return contribution.income, contribution.expense, int(contribution.unconverted)


def _business_money_summary(
    transactions: tuple[Transaction, ...],
    *,
    period: Period | None,
) -> tuple[Decimal, Decimal, int]:
    """Aggregate active business/mixed rows into gross EUR totals."""
    income_total = Decimal("0")
    expense_total = Decimal("0")
    unconverted_count = 0
    for transaction in transactions:
        income, expense, unconverted = _business_money_contribution(transaction, period=period)
        income_total += income
        expense_total += expense
        unconverted_count += unconverted
    return income_total, expense_total, unconverted_count


class LedgerSummaryPeriodWithoutSpanError(CadrumoError):
    """A ledger summary was asked to scope its money totals to a period without dates.

    Instalment claves (``1P``-``4P``) and extended union members are filing or
    payment events, not calendar spans, so no transaction falls inside them and
    a total for one would read as a proven zero.
    """

    def __init__(self, period: Period) -> None:
        """Keep the refused period for the structured error context."""
        super().__init__(
            translated_message="errors.refused.ledger_summary_period_without_span",
            context={"period": str(period)},
        )


def require_summary_period_span(period: Period | None) -> None:
    """Refuse a summary period that cannot select transactions by their filing date."""
    if period is not None and not period.has_date_span():
        raise LedgerSummaryPeriodWithoutSpanError(period)


def summarize_manual_transactions(
    *,
    bucket_id: str,
    period: Period | None = None,
    ports: LedgerActionPorts,
    catalogue: TransactionCatalogue | None = None,
    preflight: LedgerPreflightReport | None = None,
    tally: TransactionStateTally | None = None,
    money: MonthTotals | None = None,
) -> LedgerStatusReport:
    """Return a read-only :class:`~cadrumo.application.ledger.models.LedgerStatusReport` for one bucket.

    ``catalogue`` lets a caller that has already loaded this bucket's
    transactions summarise that exact snapshot. Reloading would cost a second
    decrypted read and, if a write interleaved, would describe a different
    instant from the rows the caller is projecting beside it. The period's
    readiness preflight inspects the same snapshot, and ``preflight`` lets a
    caller that already ran it on that snapshot reuse its report. ``tally``
    is the store's plain count of the same rows by state; without it the
    counts are taken from the decoded snapshot, by the same rule. ``money`` is
    the store's encrypted month totals of the same rows; without it the totals
    are taken from the decoded snapshot. A whole-ledger summary given both
    decrypts no row.

    A period without a calendar date span is refused with
    :class:`LedgerSummaryPeriodWithoutSpanError` before anything is read.

    Core types:
    :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`.
    """
    require_summary_period_span(period)
    if tally is None and catalogue is None and ports.state_tally_reader is not None:
        tally = ledger_state_tally(ports.state_tally_reader, period, operation=ports.operation)
    if money is None and catalogue is None:
        money = read_month_totals(ports.month_totals_reader, period, operation=ports.operation)
    rows_needed = tally is None or money is None or (period is not None and preflight is None)
    snapshot = (
        _summary_rows(
            bucket_id=bucket_id,
            period=period,
            transaction_repository=ports.transaction_repository,
            catalogue=catalogue,
            operation=ports.operation,
        )
        if rows_needed
        else TransactionCatalogue()
    )
    # The period's rows are a superset chosen by eligible span; a summary counts the rows filed in it.
    transactions = tuple(
        transaction
        for transaction in snapshot.values()
        if catalogue is not None or period is None or period.contains(transaction_filing_date(transaction))
    )
    counted = tally_transaction_states(transactions) if tally is None else tally
    checked, issue_count, ready = _readiness_summary(
        bucket_id=bucket_id,
        period=period,
        transaction_repository=ports.transaction_repository,
        usage_ratio_profile_loader=ports.usage_ratio_profile_loader,
        invoice_reader=ports.invoice_repository,
        operation=ports.operation,
        catalogue=snapshot,
        preflight=preflight,
    )
    # Money roll-up over active business/mixed rows (period-filtered when given):
    # the year-end / readiness money picture the personas asked for. Gross EUR
    # (value_in_eur for foreign rows), not a registry calculation.
    if money is None:
        income_total, expense_total, unconverted_count = _business_money_summary(transactions, period=period)
    else:
        income_total, expense_total, unconverted_count = money.income, money.expense, money.unconverted_count

    def active_in(review: LedgerReviewStatus) -> int:
        return tallied_count(counted, lifecycle_state=TransactionLifecycleState.ACTIVE, review_status=review.value)

    def in_state(state: TransactionLifecycleState) -> int:
        return tallied_count(counted, lifecycle_state=state)

    return LedgerStatusReport(
        bucket_id=bucket_id,
        business_income_total=display_decimal(income_total),
        business_expense_total=display_decimal(expense_total),
        business_net_total=display_decimal(income_total - expense_total),
        total_count=tallied_count(counted),
        active_count=in_state(TransactionLifecycleState.ACTIVE),
        archived_count=in_state(TransactionLifecycleState.ARCHIVED),
        stashed_count=in_state(TransactionLifecycleState.STASHED),
        split_count=in_state(TransactionLifecycleState.SPLIT),
        pending_review_count=active_in(LedgerReviewStatus.PENDING),
        reviewed_count=active_in(LedgerReviewStatus.REVIEWED),
        skipped_count=active_in(LedgerReviewStatus.SKIPPED),
        period=period,
        checked_transaction_count=checked,
        readiness_issue_count=issue_count,
        unconverted_currency_count=unconverted_count,
        ready=ready,
    )
