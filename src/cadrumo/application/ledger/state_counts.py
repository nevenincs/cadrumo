"""Ledger counts by row state, answered by the store's plain tally without decrypting a row.

``ledger.status`` and Home count stored movements by lifecycle and review
state. The store keeps those states as plain tokens beside each encrypted
row, so a count is one grouped SQL read. A store whose tally does not yet hold
every row answers ``None``: the caller counts decoded rows instead, and this
module logs that it did, so a short tally is never served as a count.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from ...core.period import Period
from ...domain.transactions.enums import TransactionLifecycleState
from ...domain.transactions.state_tally import TransactionStateTally, tallied_count
from ..review.filter import LedgerReviewStatus

_LOG = logging.getLogger(__name__)


class TransactionStateTallyReader(Protocol):
    """A store that counts its rows by plain state."""

    def state_tally(self, start: date | None = None, end: date | None = None) -> TransactionStateTally | None:
        """Return the rows filed in ``[start, end]`` counted by state; ``None`` when the tally is incomplete."""
        ...


@dataclass(frozen=True, slots=True)
class LedgerEntryCounts:
    """How many movements a ledger holds, and how many active ones the review still has pending."""

    entries: int
    to_classify: int


def ledger_state_tally(reader: TransactionStateTallyReader, period: Period | None) -> TransactionStateTally | None:
    """Return the rows of ``period`` (filed in it) or of the whole ledger counted by state, decrypting none.

    ``None`` when the store's tally does not hold every row yet; the caller
    then counts decoded rows.
    """
    if period is not None and not period.has_date_span():
        raise ValueError(f"period {period} has no calendar date span to count rows by")
    tally = reader.state_tally() if period is None else reader.state_tally(period.start_date, period.end_date)
    if tally is None:
        _LOG.info("ledger counts read from decoded rows: the store's state tally is not complete yet")
    return tally


def read_ledger_entry_counts(reader: TransactionStateTallyReader) -> LedgerEntryCounts | None:
    """Return the whole ledger's entry and to-classify counts from the plain tally; ``None`` when it is incomplete.

    Entries are every stored movement; to classify are the active ones the
    review still has pending, as the Ledger workspace counts them.
    """
    tally = ledger_state_tally(reader, None)
    return None if tally is None else ledger_entry_counts(tally)


def ledger_entry_counts(tally: TransactionStateTally) -> LedgerEntryCounts:
    """Return the entry and to-classify counts of ``tally``, a store's or one taken over decoded rows.

    Entries are every tallied movement; to classify are the active ones the
    review still has pending, as the Ledger workspace counts them.
    """
    return LedgerEntryCounts(
        entries=tallied_count(tally),
        to_classify=tallied_count(
            tally,
            lifecycle_state=TransactionLifecycleState.ACTIVE,
            review_status=LedgerReviewStatus.PENDING.value,
        ),
    )


__all__ = [
    "LedgerEntryCounts",
    "TransactionStateTallyReader",
    "ledger_entry_counts",
    "ledger_state_tally",
    "read_ledger_entry_counts",
]
