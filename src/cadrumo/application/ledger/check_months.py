"""A check of every period answered from what each month's rows were last found to hold.

A check of the whole ledger decodes and re-validates every stored row, which
takes seconds on a large ledger although most months have not changed since
the last check. What a month's rows were found to hold is therefore kept per
calendar month of filing dates: how many active rows it files, the issues
found on each, and which rows carry their own IVA figures or cite an invoice.
A month is checked again only when one of its rows is written, the authority
generation moves, the profile record changes or the report is served in
another language.

What is kept for a row is what the check finds on it when no invoice is
involved, which depends on nothing but the row, its year, the authority and
the profile. The rows an invoice names, the rows that cite one and, when the
profile has invoices, the rows carrying their own IVA figures are read at
every check, and the invoice side of each year is computed from them with the
invoices as they are now. Those are the only rows the invoice side reads. Of
them, the rows that cite an invoice, are named by one or are paid by one are
checked again with the invoices; any other row finds nothing an invoice
changes, so its kept month answers for it, and the verdict is the one
:func:`read_ledger_check` gives. A month checked again in the same call hands
the year step the rows it decoded, so no row is decoded twice.

A ledger whose month records do not hold every stored row is checked by
:func:`read_ledger_check` itself.

It works with :class:`TransactionCatalogue` and :class:`UserProfileRecord`.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import TYPE_CHECKING

from pydantic import BaseModel, NonNegativeInt, ValidationError

from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.transactions.dates import transaction_filing_date
from ...domain.transactions.loaded_catalogue import catalogue_from_loaded_transactions
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ..aggregation.invoice_iva_source import cash_accounting_enrolled, period_invoice_iva_side
from ..aggregation.iva_one_stop_shop_gate import one_stop_shop_unregistered_on
from ..invoices.catalogue_reads import verify_invoice_repository_links
from ..invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts
from ..invoices.linked_movements import read_movements_linked_to
from .check_query import LedgerCheckV1, ledger_check_years, read_ledger_check
from .month_results import MonthResultStore, MonthStamp, current_month_results, month_span
from .preflight import (
    LedgerPreflightIssue,
    invoice_side_preflight_issues,
    period_row_issues,
    served_preflight_language,
)
from .readiness_outcomes import readiness_inputs

if TYPE_CHECKING:
    from ...domain.invoices.models import Invoice
    from ...domain.user_profile.values import UserProfileRecord
    from ..aggregation.iva_one_stop_shop_gate import OneStopShopUnregisteredOn
    from .state_counts import TransactionStateTallyReader

#: The AEAT period code covering a whole filing year; a row is checked over the year it is filed in.
_ANNUAL_PERIOD_CODE = "0A"
#: The kind the month checks are kept as.
_KIND = "check"
#: Names what a kept month holds, so a change to it reads every kept month as stale.
_KEPT_FORM = "1"


class _KeptRow(BaseModel):
    """The issues found on one row, with the date and id the report orders it by."""

    model_config = STRICT_FROZEN_CONFIG

    filed: date
    transaction_id: str
    issues: tuple[LedgerPreflightIssue, ...]


class _KeptMonth(BaseModel):
    """What one month's rows were found to hold, and the state it was found in."""

    model_config = STRICT_FROZEN_CONFIG

    checked: NonNegativeInt
    rows: tuple[_KeptRow, ...]
    #: The rows carrying a taxable base or an IVA amount of their own, which an invoice may duplicate.
    figured: tuple[str, ...]
    #: The rows citing an invoice, stored or not.
    citing: tuple[str, ...]


def _kept_month(payload: bytes) -> _KeptMonth | None:
    """Return the month ``payload`` holds, or ``None`` when this code cannot read it."""
    try:
        return _KeptMonth.model_validate_json(payload)
    except ValidationError:
        return None


class _ReadAgain:
    """The rows this check reads with the invoices, held from the month checks that decoded them.

    A month checked again decodes every row it files; the year step then reads
    the rows an invoice involves or could duplicate, and takes these instead of
    decoding them a second time. They live only for this one check.
    """

    def __init__(self, linked: TransactionCatalogue, *, with_invoices: bool) -> None:
        self._linked = linked
        self._with_invoices = with_invoices
        self.rows: dict[str, Transaction] = {}

    def hold(self, rows: TransactionCatalogue) -> None:
        """Keep the rows of ``rows`` the year step reads."""
        self.rows.update(
            (transaction_id, transaction)
            for transaction_id, transaction in rows.transactions.items()
            if transaction_id in self._linked.transactions
            or transaction.invoice_id is not None
            or (self._with_invoices and (transaction.taxable_base is not None or transaction.iva_amount is not None))
        )

    def window(
        self, transaction_ids: set[str], *, reader: InvoiceCatalogueReadPorts, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the rows ``transaction_ids`` name, decoding only those no month check decoded."""
        loaded = reader.transaction_reader.load_fully_validated_by_ids(
            (transaction_id for transaction_id in transaction_ids if transaction_id not in self.rows),
            operation=operation,
        ).transactions
        return catalogue_from_loaded_transactions(
            row
            for row in (
                self.rows.get(transaction_id) or loaded.get(transaction_id)
                for transaction_id in sorted(transaction_ids)
            )
            if row is not None
        )


def _check_month(
    month: str,
    *,
    store: MonthResultStore,
    ports: InvoiceCatalogueReadPorts,
    unregistered_on: OneStopShopUnregisteredOn,
    operation: PinnedAuthorityOperation,
    read_again: _ReadAgain,
) -> _KeptMonth:
    """Re-validate the rows filed in ``month`` and find what each holds when no invoice is involved."""
    start, end = month_span(month)
    rows = ports.transaction_reader.load_fully_validated_by_ids(
        store.transaction_ids_filed_in(start, end), operation=operation
    )
    read_again.hold(rows)
    found = period_row_issues(
        rows,
        period=Period.from_year_and_code(start.year, _ANNUAL_PERIOD_CODE),
        operation=operation,
        linked_invoices=dict[str, "Invoice"](),
        paid_transaction_ids=(),
        one_stop_shop_unregistered_on=unregistered_on,
    )
    return _KeptMonth(
        checked=len(found),
        rows=tuple(
            _KeptRow(
                filed=transaction_filing_date(transaction), transaction_id=transaction.transaction_id, issues=issues
            )
            for transaction, issues in found
            if issues
        ),
        figured=tuple(
            sorted(
                transaction.transaction_id
                for transaction in rows.values()
                if transaction.taxable_base is not None or transaction.iva_amount is not None
            )
        ),
        citing=tuple(
            sorted(transaction.transaction_id for transaction in rows.values() if transaction.invoice_id is not None)
        ),
    )


def _current_months(
    stamps: Mapping[str, MonthStamp],
    *,
    inputs: str,
    store: MonthResultStore,
    ports: InvoiceCatalogueReadPorts,
    unregistered_on: OneStopShopUnregisteredOn,
    operation: PinnedAuthorityOperation,
    read_again: _ReadAgain,
) -> dict[str, _KeptMonth]:
    """Return every month's check, running it again for each month whose kept one is not current."""
    checked: dict[str, _KeptMonth] = {}

    def check(month: str) -> bytes:
        checked[month] = _check_month(
            month, store=store, ports=ports, unregistered_on=unregistered_on, operation=operation, read_again=read_again
        )
        return checked[month].model_dump_json().encode("utf-8")

    months: dict[str, _KeptMonth] = {}
    for month, payload in current_month_results(stamps, kind=_KIND, inputs=inputs, store=store, derive=check).items():
        kept = checked.get(month) or _kept_month(payload)
        if kept is None:
            # What is kept is derived; a record this code cannot read is checked again and replaced.
            kept = _check_month(
                month,
                store=store,
                ports=ports,
                unregistered_on=unregistered_on,
                operation=operation,
                read_again=read_again,
            )
        months[month] = kept
    return months


def read_whole_ledger_check(
    *,
    bucket_id: str,
    ports: InvoiceCatalogueReadPorts,
    store: MonthResultStore | None,
    profile_record: UserProfileRecord | None,
    operation: PinnedAuthorityOperation,
    state_tally_reader: TransactionStateTallyReader | None,
) -> LedgerCheckV1:
    """Assess one ledger's readiness over every year it holds rows in, checking again only the months that moved.

    Args:
        bucket_id: The owning profile bucket.
        ports: The invoice catalogue and the transaction reader the check reads through.
        store: Where the month checks are kept; without one, or while its months
            do not hold every stored row, every row is checked.
        profile_record: The bucket's decrypted profile, or ``None`` when it has none.
        operation: Caller-owned generation-pinned authority for preflight facts.
        state_tally_reader: The plain tally the checked years come from.

    Returns:
        The verdict :func:`read_ledger_check` gives for every period.

    Core types:
    :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    """
    stamps = None if store is None else store.month_stamps()
    if store is None or stamps is None:
        return read_ledger_check(
            bucket_id=bucket_id,
            ports=ports,
            profile_record=profile_record,
            operation=operation,
            state_tally_reader=state_tally_reader,
        )
    years = ledger_check_years(state_tally_reader, operation=operation)
    repository = ports.transaction_reader
    invoice_catalogue = ports.invoice_reader.load(operation=operation)
    invoices = tuple(invoice_catalogue.values())
    linked = read_movements_linked_to(repository, invoices, operation=operation)
    unregistered_on = one_stop_shop_unregistered_on(profile_record)
    read_again = _ReadAgain(linked, with_invoices=bool(invoices))
    months = _current_months(
        stamps,
        inputs=readiness_inputs(
            logical_generation=operation.generation.logical_generation,
            revisions=((_KIND, _KEPT_FORM),),
            record=profile_record,
            language=served_preflight_language().value,
        ),
        store=store,
        ports=ports,
        unregistered_on=unregistered_on,
        operation=operation,
        read_again=read_again,
    )
    # The rows read at every check: an invoice's own, and the ones an invoice could duplicate.
    with_invoices = {*linked.transactions}
    for kept in months.values():
        with_invoices.update(kept.citing)
        if invoices:
            with_invoices.update(kept.figured)

    checked = 0
    issues: list[LedgerPreflightIssue] = []
    links = dict.fromkeys(
        verify_invoice_repository_links(
            ports=ports, transactions=linked, invoices=invoice_catalogue, operation=operation
        )
    )
    linked_invoices = {invoice.invoice_id: invoice for invoice in invoices}
    for year in years:
        period = Period.from_year_and_code(year, _ANNUAL_PERIOD_CODE)
        window = read_again.window(
            with_invoices.intersection(
                repository.transaction_ids_in_window(period.start_date, period.end_date, operation=operation)
            ),
            reader=ports,
            operation=operation,
        )
        invoice_side = period_invoice_iva_side(
            invoices, bucket_id=bucket_id, period=period, window=window, repository=repository, operation=operation
        )
        # ``linked`` holds every row an invoice names, and so every row one pays, and every row that
        # cites one; any other row finds what its kept month holds.
        involved = catalogue_from_loaded_transactions(
            transaction
            for transaction_id, transaction in window.transactions.items()
            if transaction_id in linked.transactions
        )
        found = [
            (transaction_filing_date(transaction), transaction.transaction_id, row_issues)
            for transaction, row_issues in period_row_issues(
                involved,
                period=period,
                operation=operation,
                linked_invoices=linked_invoices,
                paid_transaction_ids=invoice_side.payments.paid_transaction_ids,
                one_stop_shop_unregistered_on=unregistered_on,
            )
        ]
        for month, kept in months.items():
            if not period.contains(month_span(month)[0]):
                continue
            checked += kept.checked
            found.extend(
                (row.filed, row.transaction_id, row.issues)
                for row in kept.rows
                if row.transaction_id not in involved.transactions
            )
        found.sort(key=lambda row: (row[0], row[1]))
        issues.extend(issue for _filed, _transaction_id, row_issues in found for issue in row_issues)
        issues.extend(
            invoice_side_preflight_issues(
                invoice_side,
                cash_accounting_enrolled=cash_accounting_enrolled(profile_record, as_of=period.end_date),
            )
        )
        held = TransactionCatalogue.from_transactions(
            {**linked.transactions, **window.transactions}.values(), authority=operation
        )
        links.update(
            dict.fromkeys(
                verify_invoice_repository_links(
                    ports=ports, transactions=held, invoices=invoice_catalogue, operation=operation
                )
            )
        )
    link_inconsistencies = tuple(sorted(links, key=lambda item: (item.invoice_id, item.transaction_id)))
    return LedgerCheckV1(
        bucket_id=bucket_id,
        periods=tuple(str(year) for year in years),
        checked_transaction_count=checked,
        issues=tuple(issues),
        link_inconsistencies=link_inconsistencies,
        ready=not issues and not link_inconsistencies,
    )


__all__ = ["read_whole_ledger_check"]
