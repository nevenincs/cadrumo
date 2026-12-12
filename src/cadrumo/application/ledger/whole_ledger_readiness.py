"""How many ledger movements the readiness check finds something to fix, over every year the ledger holds.

The ledger page checks one period at a time and marks a movement "to fix"
when the period's readiness check lists an issue on it other than a missing
classification, which the page counts apart as "to classify". A summary of
the whole ledger asks the same question of every year the ledger holds
movements in, through the same check, and counts each movement once however
many issues or years name it. It does not decide readiness itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from ...core.identity.transaction_ids import PERIOD_ISSUE_ANCHOR
from ...core.period import Period
from ...domain.transactions.dates import transaction_filing_date
from ...domain.transactions.enums import TransactionLifecycleState
from .preflight import LedgerPreflightIssueReason, preflight_ledger_tax_readiness

if TYPE_CHECKING:
    from ...domain.invoices.catalogue import InvoiceCatalogue
    from ...domain.transactions.models import TransactionCatalogue
    from .action_ports import LedgerActionPorts

_ANNUAL_CODE: Final = "0A"


@dataclass(frozen=True, slots=True)
class _HeldInvoices:
    """The invoice catalogue the caller already decoded, served to every year's check."""

    catalogue: InvoiceCatalogue

    def load(self) -> InvoiceCatalogue:
        return self.catalogue


def ledger_movements_to_fix(
    *,
    bucket_id: str,
    ports: LedgerActionPorts,
    catalogue: TransactionCatalogue,
    invoices: InvoiceCatalogue,
) -> int:
    """Count the active movements the readiness check finds something to fix in, over every year held.

    ``catalogue`` and ``invoices`` are the whole bucket's
    :class:`~cadrumo.domain.transactions.models.TransactionCatalogue` and
    :class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`, the snapshot
    the caller projects beside the count; every year's check reads that one
    snapshot rather than decoding the invoice store again. A missing
    classification is not counted here: the ledger counts those movements as
    still to classify. A check that cannot run raises; it is never read as
    nothing to fix.
    """
    invoice_reader = _HeldInvoices(invoices)
    years = sorted(
        {
            transaction_filing_date(transaction).year
            for transaction in catalogue.values()
            if transaction.lifecycle_state is TransactionLifecycleState.ACTIVE
        }
    )
    to_fix: set[str] = set()
    for year in years:
        report = preflight_ledger_tax_readiness(
            bucket_id=bucket_id,
            period=Period.from_year_and_code(year, _ANNUAL_CODE),
            usage_ratio_profile_loader=ports.usage_ratio_profile_loader,
            invoice_reader=invoice_reader,
            operation=ports.operation,
            transaction_repository=ports.transaction_repository,
            catalogue=catalogue,
        )
        to_fix.update(
            issue.transaction_id
            for issue in report.issues
            if issue.reason is not LedgerPreflightIssueReason.MISSING_BUSINESS_CLASSIFICATION
            and issue.transaction_id != PERIOD_ISSUE_ANCHOR
        )
    return len(to_fix)


__all__ = ["ledger_movements_to_fix"]
