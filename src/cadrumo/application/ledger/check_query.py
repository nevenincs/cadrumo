"""Whether a ledger is ready, and what is standing in the way.

Readiness draws on two independent sources: the preflight issues that block
modelo calculation, and the one-sided invoice links that mean the two
catalogues disagree with each other. A ledger is ready only when both are
clean, and that conjunction is the decision this module owns.

It had been made three times in the CLI verb -- once per branch, spelled
differently each time (``report.ready and not links``, ``not issues and not
links``, ``not links``). The three agree today only because the preflight's
``ready`` happens to be ``not issues``; nothing held them together, and a
second frontend asking "is my ledger ready" would have had to pick one of the
three spellings to copy.

Choosing the periods to check is the other decision here. A check names one
period, or asks for every period; then the sweep covers every year the
ledger's plain tally files a row in, each checked over its annual period and
read one year at a time.

The one-sided links are found between the :class:`InvoiceCatalogue` and the
movements, held as a :class:`TransactionCatalogue`, that the checked invoices
name or that cite them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, NonNegativeInt

from ...core.errors.hierarchy import InternalInvariantError
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.invoices.service import LinkInconsistency
from ...domain.transactions.enums import TransactionLifecycleState
from ...domain.transactions.models import TransactionCatalogue
from ..aggregation.invoice_iva_source import cash_accounting_enrolled
from ..aggregation.iva_one_stop_shop_gate import one_stop_shop_unregistered_on
from ..invoices.catalogue_reads import verify_invoice_repository_links
from ..invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts
from ..invoices.linked_movements import read_movements_linked_to
from .preflight import LedgerPreflightIssue, LedgerPreflightReport, preflight_transaction_catalogue

if TYPE_CHECKING:
    from ...domain.invoices.catalogue import InvoiceCatalogue
    from ...domain.invoices.models import Invoice
    from ...domain.user_profile.values import UserProfileRecord
    from ..aggregation.iva_one_stop_shop_gate import OneStopShopUnregisteredOn
    from .state_counts import TransactionStateTallyReader

#: The AEAT period code covering a whole filing year, used by the sweep.
_ANNUAL_PERIOD_CODE = "0A"


class LedgerCheckV1(BaseModel):
    """One readiness verdict with the findings that produced it."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: str
    periods: tuple[str, ...]
    checked_transaction_count: NonNegativeInt
    issues: tuple[LedgerPreflightIssue, ...]
    link_inconsistencies: tuple[LinkInconsistency, ...]
    ready: bool


def ledger_check_years(
    reader: TransactionStateTallyReader | None, *, operation: PinnedAuthorityOperation
) -> tuple[int, ...]:
    """Return every filing year a stored row falls in, whatever its lifecycle, from the plain tally.

    Taken from the store rather than assumed from a calendar, so a sweep never
    reports on a year the operator has no ledger for, and never misses one
    they do; no row is decrypted to find them.

    Raises:
        InternalInvariantError: When no tally reader is bound or its tally is incomplete.
    """
    if reader is None:
        raise InternalInvariantError("a check of every period needs the ledger's plain tally")
    years: set[int] = set()
    for state in TransactionLifecycleState:
        tallied = reader.tallied_filing_years(state, operation=operation)
        if tallied is None:
            raise InternalInvariantError("a check of every period needs the ledger's plain tally")
        years.update(tallied)
    return tuple(sorted(years))


def read_ledger_check(
    *,
    bucket_id: str,
    ports: InvoiceCatalogueReadPorts,
    profile_record: UserProfileRecord | None,
    operation: PinnedAuthorityOperation,
    period: Period | None = None,
    state_tally_reader: TransactionStateTallyReader | None = None,
) -> LedgerCheckV1:
    """Assess one ledger's readiness over a period, or over every year it holds rows in.

    Each period reads only its own rows. The invoice links are checked against
    the movements every invoice names and those citing one, read by key, and
    against the period's rows, which hold any movement citing an invoice that
    is not stored; no read covers the whole ledger.

    Args:
        bucket_id: The owning profile bucket.
        ports: Required invoice catalogue read capability, read once for both
            the link check and the preflight, and the transaction reader each
            period's rows and the linked movements are read through.
        profile_record: The bucket's decrypted profile, or ``None`` when it has
            none; read for the criterio de caja the invoice side depends on and
            for the one-stop-shop registration an issued not-subject row's box
            turns on.
        operation: Caller-owned generation-pinned authority for preflight facts.
        period: One period to check; when omitted, every year the ledger's
            plain tally files a row in is checked over its annual period.
        state_tally_reader: The plain tally the years of a check of every
            period come from; unused when ``period`` is given.

    Returns:
        The verdict, the periods it covers, and the findings behind it.

    Core types:
    :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    """
    repository = ports.transaction_reader
    invoice_catalogue = ports.invoice_reader.load(operation=operation)
    invoices = tuple(invoice_catalogue.values())
    linked = read_movements_linked_to(repository, invoices, operation=operation)
    unregistered_on = one_stop_shop_unregistered_on(profile_record)
    if period is not None:
        checked_periods: tuple[tuple[str, Period], ...] = ((str(period), period),)
    else:
        checked_periods = tuple(
            (str(year), Period.from_year_and_code(year, _ANNUAL_PERIOD_CODE))
            for year in ledger_check_years(state_tally_reader, operation=operation)
        )

    checked = 0
    issues: list[LedgerPreflightIssue] = []
    # The links the invoices state are checked whatever periods are read, so a ledger with no
    # period to read still reports an invoice naming a movement that is not stored.
    links = dict.fromkeys(
        verify_invoice_repository_links(
            ports=ports, transactions=linked, invoices=invoice_catalogue, operation=operation
        )
    )
    for _label, checked_period in checked_periods:
        # The rows live only inside this call, so one year is released before the next is read.
        report, period_links = _check_period(
            checked_period,
            bucket_id=bucket_id,
            ports=ports,
            invoice_catalogue=invoice_catalogue,
            invoices=invoices,
            linked=linked,
            cash_accounting=checked_period.has_date_span()
            and cash_accounting_enrolled(profile_record, as_of=checked_period.end_date),
            unregistered_on=unregistered_on,
            operation=operation,
        )
        checked += report.checked_transaction_count
        issues.extend(report.issues)
        links.update(dict.fromkeys(period_links))
    link_inconsistencies = tuple(sorted(links, key=lambda item: (item.invoice_id, item.transaction_id)))

    return LedgerCheckV1(
        bucket_id=bucket_id,
        periods=tuple(label for label, _ in checked_periods),
        checked_transaction_count=checked,
        issues=tuple(issues),
        link_inconsistencies=link_inconsistencies,
        # The one place the conjunction is stated. A ledger with no preflight
        # issue but a one-sided invoice link is NOT ready: the catalogues
        # disagree about a fact a filing would rest on.
        ready=not issues and not link_inconsistencies,
    )


def _check_period(
    period: Period,
    *,
    bucket_id: str,
    ports: InvoiceCatalogueReadPorts,
    invoice_catalogue: InvoiceCatalogue,
    invoices: tuple[Invoice, ...],
    linked: TransactionCatalogue,
    cash_accounting: bool,
    unregistered_on: OneStopShopUnregisteredOn,
    operation: PinnedAuthorityOperation,
) -> tuple[LedgerPreflightReport, tuple[LinkInconsistency, ...]]:
    """Preflight one period over its own rows and find the one-sided links among them and the linked movements."""
    repository = ports.transaction_reader
    # A period without a date span files no row; the preflight reports it as unsupported.
    # The check is the explicit re-validation of stored rows: the period's rows are named
    # by the plain date index and decoded once, with every admission check, so a stored
    # row the ordinary read accepts but full validation refuses stops the check.
    rows = (
        repository.load_fully_validated_by_ids(
            repository.transaction_ids_in_window(period.start_date, period.end_date, operation=operation),
            operation=operation,
        )
        if period.has_date_span()
        else TransactionCatalogue()
    )
    report = preflight_transaction_catalogue(
        bucket_id=bucket_id,
        period=period,
        transactions=rows,
        invoices=invoices,
        movement_reader=repository,
        cash_accounting_enrolled=cash_accounting,
        one_stop_shop_unregistered_on=unregistered_on,
        operation=operation,
    )
    held = TransactionCatalogue.from_transactions(
        {**linked.transactions, **rows.transactions}.values(), authority=operation
    )
    return report, verify_invoice_repository_links(
        ports=ports, transactions=held, invoices=invoice_catalogue, operation=operation
    )


__all__ = ["LedgerCheckV1", "ledger_check_years", "read_ledger_check"]
