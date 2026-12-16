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

Choosing the periods to check is the other decision here. With no period given
the sweep covers every year the ledger actually spans, derived from the
transactions themselves rather than a calendar assumption, and each year is
checked over its annual period.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, NonNegativeInt

from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.invoices.service import LinkInconsistency
from ..aggregation.invoice_iva_source import cash_accounting_enrolled
from ..aggregation.iva_one_stop_shop_gate import one_stop_shop_unregistered_on
from ..invoices.catalogue_reads import verify_invoice_repository_links
from ..invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts
from .preflight import HeldTransactionCatalogue, LedgerPreflightIssue, preflight_transaction_catalogue

if TYPE_CHECKING:
    from ...domain.transactions.models import TransactionCatalogue
    from ...domain.user_profile.values import UserProfileRecord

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


def ledger_check_years(transactions: TransactionCatalogue) -> tuple[int, ...]:
    """Return every filing year the stored transactions actually fall in.

    Derived from the rows rather than assumed from a calendar, so a sweep never
    reports on a year the operator has no ledger for, and never misses one they
    do. ``booked_date`` is required, so the fallback always yields a date.

    Core types:
    :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`.
    """
    return tuple(
        sorted(
            {(transaction.raw.value_date or transaction.raw.booked_date).year for transaction in transactions.values()}
        )
    )


def read_ledger_check(
    *,
    bucket_id: str,
    transactions: TransactionCatalogue,
    ports: InvoiceCatalogueReadPorts,
    profile_record: UserProfileRecord | None,
    operation: PinnedAuthorityOperation,
    period: Period | None = None,
) -> LedgerCheckV1:
    """Assess one ledger's readiness over a period, or over everything it spans.

    Args:
        bucket_id: The owning profile bucket.
        transactions: The live ledger to assess, the whole catalogue: the
            link check spans every row whatever the period.
        ports: Required invoice catalogue read capability, read once for both
            the link check and the preflight; the transaction reader is not
            read again because ``transactions`` is the catalogue.
        profile_record: The bucket's decrypted profile, or ``None`` when it has
            none; read for the criterio de caja the invoice side depends on and
            for the one-stop-shop registration an issued not-subject row's box
            turns on.
        operation: Caller-owned generation-pinned authority for preflight facts.
        period: One period to check; when omitted, every year the ledger spans
            is swept over its annual period.

    Returns:
        The verdict, the periods it covers, and the findings behind it.

    Core types:
    :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`,
    :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    """
    invoice_catalogue = ports.invoice_reader.load()
    link_inconsistencies = tuple(
        verify_invoice_repository_links(
            ports=ports, transactions=transactions, invoices=invoice_catalogue, operation=operation
        )
    )
    invoices = tuple(invoice_catalogue.values())
    movements = HeldTransactionCatalogue(transactions)

    def enrolled(checked: Period) -> bool:
        return checked.has_date_span() and cash_accounting_enrolled(profile_record, as_of=checked.end_date)

    unregistered_on = one_stop_shop_unregistered_on(profile_record)

    if period is not None:
        report = preflight_transaction_catalogue(
            bucket_id=bucket_id,
            period=period,
            transactions=transactions,
            invoices=invoices,
            movement_reader=movements,
            cash_accounting_enrolled=enrolled(period),
            one_stop_shop_unregistered_on=unregistered_on,
            operation=operation,
        )
        periods = (str(period),)
        checked = report.checked_transaction_count
        issues = tuple(report.issues)
    else:
        years = ledger_check_years(transactions)
        periods = tuple(str(year) for year in years)
        checked = 0
        collected: list[LedgerPreflightIssue] = []
        for year in years:
            annual = Period.from_year_and_code(year, _ANNUAL_PERIOD_CODE)
            report = preflight_transaction_catalogue(
                bucket_id=bucket_id,
                period=annual,
                transactions=transactions,
                invoices=invoices,
                movement_reader=movements,
                cash_accounting_enrolled=enrolled(annual),
                one_stop_shop_unregistered_on=unregistered_on,
                operation=operation,
            )
            checked += report.checked_transaction_count
            collected.extend(report.issues)
        issues = tuple(collected)

    return LedgerCheckV1(
        bucket_id=bucket_id,
        periods=periods,
        checked_transaction_count=checked,
        issues=issues,
        link_inconsistencies=link_inconsistencies,
        # The one place the conjunction is stated. A ledger with no preflight
        # issue but a one-sided invoice link is NOT ready: the catalogues
        # disagree about a fact a filing would rest on.
        ready=not issues and not link_inconsistencies,
    )


__all__ = ["LedgerCheckV1", "ledger_check_years", "read_ledger_check"]
