"""Ledger counts by row state, answered by the store's plain tally without decrypting a row.

``ledger.status`` and Home count stored movements by lifecycle and review
state. The store keeps those states as plain tokens beside each encrypted
row, so a count is one grouped SQL read. A store whose tally does not yet hold
every row answers ``None``: the caller counts decoded rows instead, and this
module logs that it did, so a short tally is never served as a count.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from ...core.identity.transaction_ids import PERIOD_ISSUE_ANCHOR
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.transactions.enums import TransactionLifecycleState
from ...domain.transactions.state_tally import TransactionStateTally, tallied_count
from ..review.filter import LedgerReviewStatus
from .readiness_outcomes import ReadinessOutcomeStore, ReadinessState, kept_outcome_is_current, period_token

_LOG = logging.getLogger(__name__)


class TransactionStateTallyReader(Protocol):
    """A store that counts its rows by plain state."""

    def state_tally(
        self, start: date | None = None, end: date | None = None, *, operation: PinnedAuthorityOperation
    ) -> TransactionStateTally | None:
        """Return the rows filed in ``[start, end]`` counted by state; ``None`` when the tally is incomplete."""
        ...

    def tallied_filing_years(
        self, lifecycle_state: TransactionLifecycleState, *, operation: PinnedAuthorityOperation
    ) -> tuple[int, ...] | None:
        """Return the filing years of the rows in ``lifecycle_state``, ascending.

        ``None`` when the tally is incomplete.
        """
        ...


@dataclass(frozen=True, slots=True)
class LedgerEntryCounts:
    """How many movements a ledger holds, and how many active ones the review still has pending."""

    entries: int
    to_classify: int


def ledger_state_tally(
    reader: TransactionStateTallyReader, period: Period | None, *, operation: PinnedAuthorityOperation
) -> TransactionStateTally | None:
    """Return the rows of ``period`` (filed in it) or of the whole ledger counted by state, decrypting none.

    ``None`` when the store's tally does not hold every row yet; the caller
    then counts decoded rows.
    """
    if period is not None and not period.has_date_span():
        raise ValueError(f"period {period} has no calendar date span to count rows by")
    tally = (
        reader.state_tally(operation=operation)
        if period is None
        else reader.state_tally(period.start_date, period.end_date, operation=operation)
    )
    if tally is None:
        _LOG.info("ledger counts read from decoded rows: the store's state tally is not complete yet")
    return tally


def read_ledger_entry_counts(
    reader: TransactionStateTallyReader, *, operation: PinnedAuthorityOperation
) -> LedgerEntryCounts | None:
    """Return the whole ledger's entry and to-classify counts from the plain tally; ``None`` when it is incomplete.

    Entries are every stored movement; to classify are the active ones the
    review still has pending, as the Ledger workspace counts them.
    """
    tally = ledger_state_tally(reader, None, operation=operation)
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


@dataclass(frozen=True, slots=True)
class LedgerReadinessCounts:
    """What the kept readiness checks of some periods found, counted without running them.

    ``to_fix`` counts each movement once that an issue other than a missing
    classification names, as the ledger counts movements "to fix"; a missing
    classification is counted as "to classify" instead.
    """

    checked: int
    issues: int
    to_fix: int


def read_ledger_readiness_counts(
    reader: ReadinessOutcomeStore, periods: Sequence[Period], *, state: ReadinessState
) -> LedgerReadinessCounts | None:
    """Return the readiness counts of ``periods`` from their kept outcomes, running no check.

    ``None``, logged, when any period's kept outcome is missing or not current
    for ``state``; the caller then runs the check, so a stale count is never
    served.
    """
    from .preflight import LedgerPreflightIssueReason

    tokens = {period_token(period): period for period in periods}
    stored = reader.stored(tokens)
    for token, period in tokens.items():
        if not kept_outcome_is_current(reader, period, stored.get(token), state=state):
            _LOG.info("ledger readiness counts checked live: a kept outcome is not current period=%s", token)
            return None
    issues = 0
    to_fix: set[str] = set()
    for token in tokens:
        codes = reader.issue_codes(token)
        issues += len(codes)
        to_fix.update(
            code.anchor
            for code in codes
            if code.reason != LedgerPreflightIssueReason.MISSING_BUSINESS_CLASSIFICATION.value
            and code.anchor != PERIOD_ISSUE_ANCHOR
        )
    return LedgerReadinessCounts(
        checked=sum(stored[token].checked_count for token in tokens), issues=issues, to_fix=len(to_fix)
    )


__all__ = [
    "LedgerEntryCounts",
    "LedgerReadinessCounts",
    "TransactionStateTallyReader",
    "ledger_entry_counts",
    "ledger_state_tally",
    "read_ledger_entry_counts",
    "read_ledger_readiness_counts",
]
