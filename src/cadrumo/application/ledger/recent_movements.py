"""The newest ledger rows, read as one bounded window.

A question that names no period and no row (what was typed lately, does this
text match anything, which purchases could be an asset) is answered from the
newest rows the ledger files. The window is a fixed size, so the answer costs
the same however long the ledger has grown; an older row is reached by naming
its period. The window is returned as a :class:`TransactionCatalogue`.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from ...core.errors.hierarchy import InternalInvariantError
from ...domain.transactions.models import TransactionCatalogue
from .read_ports import DatedMovementPageReader

if TYPE_CHECKING:
    from ...core.period import Period
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol

#: How many of the newest rows a period-less question reads.
RECENT_MOVEMENT_WINDOW = 2000


def read_recent_movements(
    repository: TransactionCatalogueRepositoryProtocol, *, operation: PinnedAuthorityOperation
) -> TransactionCatalogue:
    """Read the newest :data:`RECENT_MOVEMENT_WINDOW` rows by filing date, in any lifecycle state.

    Raises:
        InternalInvariantError: The ledger offers no date-ordered page, or its
            date index names a row the store holds elsewhere.
    """
    if not isinstance(repository, DatedMovementPageReader):
        raise InternalInvariantError("the newest ledger rows need the ledger's date index")
    page = repository.load_date_page(
        date.min, date.max, descending=True, after=None, limit=RECENT_MOVEMENT_WINDOW, operation=operation
    )
    if page is None:
        raise InternalInvariantError("the ledger's date index names a row the store holds elsewhere")
    rows, _total = page
    return TransactionCatalogue.from_transactions(rows, authority=operation)


def read_period_or_recent_movements(
    repository: TransactionCatalogueRepositoryProtocol,
    period: Period | None,
    *,
    operation: PinnedAuthorityOperation,
) -> TransactionCatalogue:
    """Read the rows a dated ``period`` can concern, or the newest window when none is named.

    A period's rows are its date partition, a superset chosen by each row's
    eligible date span; the caller's own period predicate narrows it. A period
    without a calendar span files no row, so nothing is read for it.
    """
    if period is None:
        return read_recent_movements(repository, operation=operation)
    if not period.has_date_span():
        return TransactionCatalogue()
    return repository.partition_by_date_range(period.start_date, period.end_date, operation=operation).in_window
