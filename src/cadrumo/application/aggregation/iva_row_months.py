"""A period's IVA ledger aggregation assembled from what each month's rows were last found to bear.

Classifying a movement for IVA reads nothing but the movement, the period and
the authority, unless the movement is a part of a split payment, whose
surcharges are told apart by the other parts, or an issued row whose box turns
on the profile's one-stop-shop statement. What every other row bears is
therefore kept for the month it is filed in
(:mod:`cadrumo.application.ledger.kept_row_months`), and an aggregation decodes
only the months that moved, those two kinds of row, the rows the period's
invoices concern and the rows of the window filed outside the period's months.

The invoice side, the split groups, the bienes de inversión reciprocity and
the rectification check read the period as a whole and run at every
aggregation, as :func:`aggregate_iva_ledger_observations_from_repositories`
runs them, on the rows named above. That function is what answers whenever
nothing can be kept, and what every result here must equal.

It works with :class:`Transaction`, :class:`TransactionCatalogue`, :class:`Invoice`.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, TypeAdapter

from ...core.hashing import content_hash_hex
from ...core.i18n.render import output_language
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.ledger_iva_bindings import IvaLedgerObservation
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ..ledger.kept_row_months import KeptRowFacts, period_kept_rows, prepare_period_kept_rows
from ..ledger.month_results import KeepsMonthResults
from .exempt_category_purchase import ExemptCategoryPurchase, split_groups_with_an_amount_not_subject
from .invoice_iva_source import period_invoice_iva_side
from .iva_ledger import (
    IvaLedgerAggregation,
    IvaLedgerAggregationIssue,
    IvaLedgerCollection,
    IvaLedgerProrrataApportionment,
    ProrrataLedgerReference,
    collect_iva_transaction,
    is_included_iva_transaction,
    iva_aggregation_of_collected,
    with_invoice_side,
)
from .iva_one_stop_shop_gate import one_stop_shop_statement_decides
from .iva_one_stop_shop_gate import one_stop_shop_unregistered_on as profile_unregistered_on
from .iva_transaction import iva_admissions_of

if TYPE_CHECKING:
    from ...domain.bienes_inversion.register import BienesInversionIvaRegister
    from ...domain.invoices.models import Invoice
    from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
    from .iva_one_stop_shop_gate import OneStopShopUnregisteredOn

#: Names what a kept month of IVA rows is derived as. It moves whenever a month derived from the same
#: rows, period and authority would hold anything else, so every month kept under an earlier name is
#: derived again.
IVA_ROW_MONTHS_DERIVATION: Final = "2"


class KeptIvaRow(BaseModel):
    """What one movement bears for IVA in a period when it is read on its own."""

    model_config = STRICT_FROZEN_CONFIG

    facts: KeptRowFacts
    #: An active row review did not exclude, which is all the aggregation classifies.
    included: bool
    #: A part of a split payment or a row the one-stop-shop statement decides: classified at every read.
    read_again: bool
    observations: tuple[IvaLedgerObservation, ...] = ()
    prorrata_references: tuple[ProrrataLedgerReference, ...] = ()
    issues: tuple[IvaLedgerAggregationIssue, ...] = ()
    art_104_tres_excluded: bool = False
    unclassified_output: bool = False
    movement_dated: bool = False
    operation_after_movement: bool = False
    exempt_category_purchases: tuple[ExemptCategoryPurchase, ...] = ()

    def add_to(self, collected: IvaLedgerCollection) -> None:
        """Add what the row bears to ``collected``, as classifying it would."""
        transaction_id = self.facts.transaction_id
        collected.observations.extend(self.observations)
        collected.prorrata_references.extend(self.prorrata_references)
        collected.issues.extend(self.issues)
        collected.exempt_category_purchases.extend(self.exempt_category_purchases)
        if self.art_104_tres_excluded:
            collected.art_104_tres_excluded_ledger_ids.append(transaction_id)
        if self.unclassified_output:
            collected.unclassified_output_ledger_ids.append(transaction_id)
        if self.movement_dated:
            collected.movement_dated_ledger_ids.append(transaction_id)
        if self.operation_after_movement:
            collected.operation_after_movement_ledger_ids.append(transaction_id)


_ROWS: Final[TypeAdapter[tuple[KeptIvaRow, ...]]] = TypeAdapter(tuple[KeptIvaRow, ...])


def kept_iva_row(transaction: Transaction, *, period: Period, operation: PinnedAuthorityOperation) -> KeptIvaRow:
    """Return what ``transaction`` bears for IVA in ``period`` when no other row and no profile fact is read."""
    facts = KeptRowFacts.of(transaction)
    included = is_included_iva_transaction(transaction)
    read_again = included and (
        transaction.split_lineage is not None or one_stop_shop_statement_decides(transaction, operation=operation)
    )
    if not included or read_again:
        return KeptIvaRow(facts=facts, included=included, read_again=read_again)
    collected = IvaLedgerCollection()
    collect_iva_transaction(
        transaction,
        collected,
        resolved_period=period,
        one_stop_shop_unregistered_on=profile_unregistered_on(None),
        surcharge_split_groups=frozenset(),
        operation=operation,
        admissions=None,
    )
    transaction_id = transaction.transaction_id
    return KeptIvaRow(
        facts=facts,
        included=True,
        read_again=False,
        observations=tuple(collected.observations),
        prorrata_references=tuple(collected.prorrata_references),
        issues=tuple(collected.issues),
        art_104_tres_excluded=transaction_id in collected.art_104_tres_excluded_ledger_ids,
        unclassified_output=transaction_id in collected.unclassified_output_ledger_ids,
        movement_dated=transaction_id in collected.movement_dated_ledger_ids,
        operation_after_movement=transaction_id in collected.operation_after_movement_ledger_ids,
        exempt_category_purchases=tuple(collected.exempt_category_purchases),
    )


def iva_row_months_inputs(operation: PinnedAuthorityOperation) -> str:
    """Return the digest naming everything but its rows and its period a kept month of IVA rows is derived from."""
    return content_hash_hex(
        json.dumps(
            {"authority": operation.generation.logical_generation, "language": output_language()}, sort_keys=True
        )
    )


def prepare_iva_row_months(
    repository: TransactionCatalogueRepositoryProtocol,
    period: Period,
    *,
    operation: PinnedAuthorityOperation,
    going_on: Callable[[], bool],
) -> bool:
    """Keep ahead of its aggregation the months of ``period`` not current, one at a time; whether none was left.

    ``going_on`` is asked before each month. A bucket that keeps no month has nothing to prepare.
    """
    if not isinstance(repository, KeepsMonthResults):
        return True
    return prepare_period_kept_rows(
        repository,
        period,
        kind=f"iva-rows-{period.code}",
        inputs=iva_row_months_inputs(operation),
        derivation=IVA_ROW_MONTHS_DERIVATION,
        rows=_ROWS,
        derive=_deriving(period, operation),
        operation=operation,
        going_on=going_on,
    )


def _deriving(
    period: Period, operation: PinnedAuthorityOperation
) -> Callable[[TransactionCatalogue], tuple[KeptIvaRow, ...]]:
    def derive(rows: TransactionCatalogue) -> tuple[KeptIvaRow, ...]:
        return tuple(kept_iva_row(transaction, period=period, operation=operation) for transaction in rows.values())

    return derive


def kept_iva_ledger_aggregation(
    *,
    bucket_id: str,
    period: Period,
    repository: TransactionCatalogueRepositoryProtocol,
    invoices: Sequence[Invoice],
    prorrata_apportionment: IvaLedgerProrrataApportionment | None,
    investment_asset_register: BienesInversionIvaRegister | None,
    investment_asset_profile_id: str | None,
    one_stop_shop_unregistered_on: OneStopShopUnregisteredOn,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregation | None:
    """Return the period's aggregation from its kept months, or ``None`` when the bucket keeps none.

    Args:
        bucket_id: The profile bucket the repository and the invoices belong to.
        period: The filing period, which has a date span.
        repository: The bucket's rows.
        invoices: The bucket's invoices, as the invoice side reads them.
        prorrata_apportionment: The year's active apportionment, carried on the result.
        investment_asset_register: The bienes de inversión register the reciprocity check reads.
        investment_asset_profile_id: The profile owning that register.
        one_stop_shop_unregistered_on: Whether the profile states, on a date,
            that the taxpayer is registered in no one-stop-shop scheme.
        operation: The pinned authority of the enclosing workflow.

    Returns:
        What :func:`aggregate_iva_ledger_observations_from_repositories` returns
        for the same arguments.
    """
    if not isinstance(repository, KeepsMonthResults):
        return None

    kept = period_kept_rows(
        repository,
        period,
        kind=f"iva-rows-{period.code}",
        inputs=iva_row_months_inputs(operation),
        derivation=IVA_ROW_MONTHS_DERIVATION,
        rows=_ROWS,
        derive=_deriving(period, operation),
        operation=operation,
    )
    if kept is None:
        return None
    window = repository.load_by_ids(kept.read_with_invoices(invoices, operation=operation), operation=operation)
    invoice_side = period_invoice_iva_side(
        invoices, bucket_id=bucket_id, period=period, window=window, repository=repository, operation=operation
    )
    declared_by_invoice = {counted.transaction_id for counted in invoice_side.double_counted}
    unpaid = sorted(
        transaction_id
        for transaction_id in kept.window_ids
        if transaction_id not in invoice_side.payments.paid_transaction_ids
        and transaction_id not in declared_by_invoice
    )
    # The rows classified now, beside the other parts of their split payment: the rows no kept month
    # answers for, and the kept rows whose outcome reads another row or the profile.
    classified_now = {
        transaction_id for transaction_id in unpaid if (row := kept.rows.get(transaction_id)) is None or row.read_again
    }
    decoded = {
        **repository.load_by_ids(classified_now.difference(window.transactions), operation=operation).transactions,
        **{
            transaction_id: transaction
            for transaction_id, transaction in window.transactions.items()
            if transaction_id in classified_now
        },
    }
    surcharge_split_groups = split_groups_with_an_amount_not_subject(
        (
            decoded[transaction_id]
            for transaction_id in sorted(decoded)
            if is_included_iva_transaction(decoded[transaction_id])
        ),
        operation=operation,
    )
    collected = IvaLedgerCollection()
    for transaction_id in unpaid:
        transaction = decoded.get(transaction_id)
        if transaction is None:
            row = kept.rows[transaction_id]
            if row.included:
                row.add_to(collected)
        elif is_included_iva_transaction(transaction):
            collect_iva_transaction(
                transaction,
                collected,
                resolved_period=period,
                one_stop_shop_unregistered_on=one_stop_shop_unregistered_on,
                surcharge_split_groups=surcharge_split_groups,
                operation=operation,
                admissions=iva_admissions_of(repository),
            )
    result = iva_aggregation_of_collected(
        collected,
        period=period,
        ledger_profile_id=bucket_id,
        investment_asset_register=investment_asset_register,
        investment_asset_profile_id=investment_asset_profile_id,
        prorrata_apportionment=prorrata_apportionment,
        acquisition_rows=(
            _register_acquisition_rows(
                unpaid=frozenset(unpaid),
                window_ids=kept.window_ids,
                filing_year=period.filing_year,
                investment_asset_register=investment_asset_register,
                repository=repository,
                operation=operation,
            ),
        ),
        operation=operation,
    )
    return with_invoice_side(
        result,
        invoice_side,
        period=period,
        out_of_window_summary=repository.out_of_window_summary(period.start_date, period.end_date, operation=operation),
        operation=operation,
    )


def _register_acquisition_rows(
    *,
    unpaid: frozenset[str],
    window_ids: frozenset[str],
    filing_year: int,
    investment_asset_register: BienesInversionIvaRegister | None,
    repository: TransactionCatalogueRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> TransactionCatalogue:
    """Read the filing year's register-named acquisition rows the reciprocity check can look up.

    They are the named rows among the window's unpaid movements and the named
    rows the window leaves out: the two catalogues the whole-window aggregation
    hands the check.
    """
    if investment_asset_register is None:
        return TransactionCatalogue.from_transactions((), authority=operation)
    named = {
        record.acquisition_ledger_id
        for record in investment_asset_register.records
        if record.acquisition_year == filing_year
    }
    wanted = {
        transaction_id for transaction_id in named if transaction_id in unpaid or transaction_id not in window_ids
    }
    if not wanted:
        return TransactionCatalogue.from_transactions((), authority=operation)
    return repository.load_by_ids(wanted, operation=operation)


__all__ = [
    "IVA_ROW_MONTHS_DERIVATION",
    "KeptIvaRow",
    "iva_row_months_inputs",
    "kept_iva_ledger_aggregation",
    "kept_iva_row",
    "prepare_iva_row_months",
]
