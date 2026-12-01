"""How many ledger movements the readiness check finds something to fix, over every year the ledger holds.

The ledger page checks one period at a time and marks a movement "to fix"
when the period's readiness check lists an issue on it other than a missing
classification, which the page counts apart as "to classify". A summary of
the whole ledger asks the same question of every year the ledger holds
movements in, through the same check, and counts each movement once however
many issues or years name it. It does not decide readiness itself.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ...core.period import Period
from ...domain.transactions.dates import transaction_filing_date
from ...domain.transactions.models import TransactionLifecycleState
from .preflight import LedgerPreflightIssueReason, preflight_ledger_tax_readiness

if TYPE_CHECKING:
    from ...domain.transactions.models import TransactionCatalogue
    from .action_ports import LedgerActionPorts

_ANNUAL_CODE: Final = "0A"
_PERIOD_ISSUE_ID: Final = "__period__"
"""The id a period-level issue names in place of a movement."""


def ledger_movements_to_fix(
    *,
    bucket_id: str,
    ports: LedgerActionPorts,
    catalogue: TransactionCatalogue,
) -> int:
    """Count the active movements the readiness check finds something to fix in, over every year held.

    ``catalogue`` is the whole bucket's
    :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`, the
    snapshot the caller projects beside the count. A missing classification is
    not counted here: the ledger counts those movements as still to classify.
    A check that cannot run raises; it is never read as nothing to fix.
    """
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
            invoice_reader=ports.invoice_repository,
            operation=ports.operation,
            transaction_repository=ports.transaction_repository,
            catalogue=catalogue,
        )
        to_fix.update(
            issue.transaction_id
            for issue in report.issues
            if issue.reason is not LedgerPreflightIssueReason.MISSING_BUSINESS_CLASSIFICATION
            and issue.transaction_id != _PERIOD_ISSUE_ID
        )
    return len(to_fix)


__all__ = ["ledger_movements_to_fix"]
