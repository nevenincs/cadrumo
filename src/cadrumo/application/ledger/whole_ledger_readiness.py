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
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.transactions.dates import transaction_filing_date
from ...domain.transactions.enums import TransactionLifecycleState
from .preflight import LedgerPreflightIssueReason, preflight_ledger_tax_readiness
from .readiness_outcomes import keep_readiness_report, readiness_state
from .state_counts import read_ledger_readiness_counts

if TYPE_CHECKING:
    from ...domain.invoices.catalogue import InvoiceCatalogue
    from ...domain.transactions.models import TransactionCatalogue
    from .action_ports import LedgerActionPorts

_ANNUAL_CODE: Final = "0A"


@dataclass(frozen=True, slots=True)
class _HeldInvoices:
    """The invoice catalogue the caller already decoded, served to every year's check."""

    catalogue: InvoiceCatalogue

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        return self.catalogue


def tallied_readiness_periods(
    ports: LedgerActionPorts, *, operation: PinnedAuthorityOperation
) -> tuple[Period, ...] | None:
    """Return the annual periods whose kept outcomes answer the whole ledger, from the plain tally alone.

    They are the years the store's tally files active movements in. ``None``
    when no tally reader is bound or the tally is incomplete.
    """
    tally = ports.state_tally_reader
    if tally is None:
        return None
    years = tally.tallied_filing_years(TransactionLifecycleState.ACTIVE, operation=operation)
    if years is None:
        return None
    return tuple(Period.from_year_and_code(year, _ANNUAL_CODE) for year in years)


def kept_movements_to_fix(*, bucket_id: str, ports: LedgerActionPorts) -> int | None:
    """Count the movements to fix from the kept readiness outcomes alone, decoding no movement or invoice.

    The years are those the store's plain tally files active movements in,
    the same years :func:`ledger_movements_to_fix` reads from decoded rows.
    ``None`` when no readiness store or tally is bound, the tally is
    incomplete, or a year's kept outcome is not current; the caller then
    counts through :func:`ledger_movements_to_fix`.
    """
    store = ports.readiness_store
    periods = tallied_readiness_periods(ports, operation=ports.operation)
    if store is None or periods is None:
        return None
    state = readiness_state(store, bucket_id=bucket_id, operation=ports.operation)
    counts = read_ledger_readiness_counts(store, periods, state=state)
    return None if counts is None else counts.to_fix


def ledger_movements_to_fix(
    *,
    bucket_id: str,
    ports: LedgerActionPorts,
    catalogue: TransactionCatalogue,
    invoices: InvoiceCatalogue,
    sources_revision: tuple[str, str] | None = None,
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

    Kept outcomes current for every year answer without a check. Otherwise
    each year is checked, and kept when ``sources_revision``, the ledger and
    invoice store revisions the snapshot was decoded at, is the state now.
    """
    invoice_reader = _HeldInvoices(invoices)
    years = sorted(
        {
            transaction_filing_date(transaction).year
            for transaction in catalogue.values()
            if transaction.lifecycle_state is TransactionLifecycleState.ACTIVE
        }
    )
    periods = tuple(Period.from_year_and_code(year, _ANNUAL_CODE) for year in years)
    store = ports.readiness_store
    keeping = None
    if store is not None:
        state = readiness_state(store, bucket_id=bucket_id, operation=ports.operation)
        counts = read_ledger_readiness_counts(store, periods, state=state)
        if counts is not None:
            return counts.to_fix
        # The snapshot's checks are kept only when the snapshot is the state
        # they would be stamped with; one decoded earlier may be older.
        if sources_revision is not None and sources_revision == store.sources_revision(
            state.ledger_generation, state.revisions
        ):
            keeping = (store, state)
    to_fix: set[str] = set()
    for period in periods:
        report = preflight_ledger_tax_readiness(
            bucket_id=bucket_id,
            period=period,
            usage_ratio_profile_loader=ports.usage_ratio_profile_loader,
            invoice_reader=invoice_reader,
            operation=ports.operation,
            transaction_repository=ports.transaction_repository,
            catalogue=catalogue,
        )
        if keeping is not None:
            keep_readiness_report(keeping[0], report, state=keeping[1])
        to_fix.update(
            issue.transaction_id
            for issue in report.issues
            if issue.reason is not LedgerPreflightIssueReason.MISSING_BUSINESS_CLASSIFICATION
            and issue.transaction_id != PERIOD_ISSUE_ANCHOR
        )
    return len(to_fix)


__all__ = ["kept_movements_to_fix", "ledger_movements_to_fix", "tallied_readiness_periods"]
