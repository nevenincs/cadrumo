"""A period's ledger readiness report, kept from its last check and served while nothing it read has moved.

The readiness check of a period reads every invoice, the profile record, the
usage ratios and the period's movements. Its report is kept per period by the
store: the report itself encrypted, and the codes of its issues and what it
was computed from in plain columns. This module decides when a kept report is
current and otherwise runs the same canonical check, storing what it found.

A kept report is current only while all of these hold:

- its inputs digest equals the one for the state now: the authority's logical
  generation, the invoice and usage-ratio store revisions, a digest of the
  profile record and the language the report is served in;
- every write of the transaction store since it was computed is recorded, and
  none of them touched a filing month of the period or a movement that names
  an invoice or is named by one.

Anything else serves the canonical check instead, and the read logs why. A
report is never stored over state newer than the state it was computed from.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Protocol

from ...core.hashing import content_hash_hex
from ...core.identity.transaction_ids import PERIOD_ISSUE_ANCHOR
from ...core.logging import get_logger
from ...core.period import Period
from .preflight import LedgerPreflightReport, bucket_profile_record, served_preflight_language

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.user_profile.values import UserProfileRecord

_LOGGER = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class StoredReadiness:
    """What a period's stored outcome was computed from, and how many movements it checked."""

    inputs: str
    ledger_generation: int
    checked_count: int


@dataclass(frozen=True, slots=True)
class LedgerChanges:
    """The ledger writes since a counter value: whether they explain every step, and the months they touched.

    ``months`` is ``None`` when some write may reach any period.
    """

    explained: bool
    months: frozenset[str] | None


@dataclass(frozen=True, slots=True)
class IssueCode:
    """One stored issue's plain codes: what it is attached to, its reason and its invoice."""

    anchor: str
    reason: str
    invoice_id: str | None


class ReadinessOutcomeStore(Protocol):
    """Where a bucket's per-period readiness outcomes are kept."""

    def ledger_generation(self) -> int:
        """Return the transaction store's change counter now."""
        ...

    def input_revisions(self) -> tuple[tuple[str, str], ...]:
        """Return each other store the check reads, paired with its revision now."""
        ...

    def sources_revision(self, generation: int, revisions: Iterable[tuple[str, str]]) -> tuple[str, str]:
        """Return the ledger and invoice store revisions at counter ``generation`` and ``revisions``.

        The pair is the one a caller holding a decoded ledger and invoice
        snapshot names it by.
        """
        ...

    def stored(self, periods: Iterable[str]) -> dict[str, StoredReadiness]:
        """Return what each of ``periods`` with a stored outcome was computed from."""
        ...

    def stored_periods(self) -> tuple[str, ...]:
        """Return every period with a stored outcome."""
        ...

    def changes_since(self, generation: int, current: int) -> LedgerChanges:
        """Return the recorded ledger writes after ``generation`` up to ``current``."""
        ...

    def issue_codes(self, period: str) -> tuple[IssueCode, ...]:
        """Return the codes of ``period``'s stored issues in report order."""
        ...

    def report_payload(self, period: str) -> bytes | None:
        """Return ``period``'s stored report bytes, or ``None``."""
        ...

    def store(
        self,
        period: str,
        *,
        stored: StoredReadiness,
        issues: Sequence[IssueCode],
        report: bytes,
        revisions: Iterable[tuple[str, str]],
    ) -> bool:
        """Store ``period``'s outcome unless what it was computed from moved; return whether it was stored."""
        ...


def period_token(period: Period) -> str:
    """Return the token a period's outcome is stored under."""
    return f"{period.filing_year}-{period.code}"


def _period_months(period: Period) -> frozenset[str]:
    months: set[str] = set()
    year, month = period.start_date.year, period.start_date.month
    while date(year, month, 1) <= period.end_date:
        months.add(f"{year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return frozenset(months)


@dataclass(frozen=True, slots=True)
class ReadinessState:
    """The state a readiness outcome is computed from now: its inputs digest, ledger counter and store revisions."""

    inputs: str
    ledger_generation: int
    revisions: tuple[tuple[str, str], ...]


def readiness_inputs(
    *,
    logical_generation: str,
    revisions: Iterable[tuple[str, str]],
    record: UserProfileRecord | None,
    language: str,
) -> str:
    """Return the digest naming everything but the ledger a readiness outcome is computed from.

    ``record`` is the :class:`~cadrumo.domain.user_profile.values.UserProfileRecord` the check read, or ``None`` when
    the profile has none.
    """
    return content_hash_hex(
        json.dumps(
            {
                "authority": logical_generation,
                "revisions": sorted(revisions),
                "profile": None if record is None else content_hash_hex(record.model_dump(mode="json")),
                "language": language,
            },
            sort_keys=True,
        )
    )


def readiness_state(
    store: ReadinessOutcomeStore, *, bucket_id: str, operation: PinnedAuthorityOperation
) -> ReadinessState:
    """Read the state a readiness outcome computed now would be computed from.

    The ledger counter and store revisions are read before the profile record,
    so an outcome computed after this read is stamped with state no newer than
    what it read.
    """
    generation = store.ledger_generation()
    revisions = store.input_revisions()
    inputs = readiness_inputs(
        logical_generation=operation.generation.logical_generation,
        revisions=revisions,
        record=bucket_profile_record(bucket_id, operation=operation),
        language=served_preflight_language().value,
    )
    return ReadinessState(inputs=inputs, ledger_generation=generation, revisions=revisions)


def _why_not_current(
    store: ReadinessOutcomeStore, period: Period, stored: StoredReadiness | None, state: ReadinessState
) -> str | None:
    if stored is None:
        return "none stored"
    if stored.inputs != state.inputs:
        return "authority, invoices, usage ratios, profile or language changed"
    changes = store.changes_since(stored.ledger_generation, state.ledger_generation)
    if not changes.explained:
        return "a ledger change is not recorded"
    if changes.months is None:
        return "a ledger change may reach every period"
    if changes.months & _period_months(period):
        return "a ledger change touched the period"
    return None


def kept_outcome_is_current(
    store: ReadinessOutcomeStore, period: Period, stored: StoredReadiness | None, *, state: ReadinessState
) -> bool:
    """Whether ``period``'s kept outcome, described by ``stored``, is current for ``state``."""
    return _why_not_current(store, period, stored, state) is None


def stored_readiness_report(
    store: ReadinessOutcomeStore, period: Period, *, state: ReadinessState
) -> LedgerPreflightReport | None:
    """Return ``period``'s kept report when it is current for ``state``; ``None``, logged, otherwise."""
    token = period_token(period)
    why = _why_not_current(store, period, store.stored((token,)).get(token), state)
    payload = None if why is not None else store.report_payload(token)
    if why is None and payload is None:
        why = "report missing"
    if why is not None or payload is None:
        _LOGGER.info(
            "ledger readiness checked live: the kept outcome is not current", extra={"period": token, "why": why}
        )
        return None
    return LedgerPreflightReport.model_validate_json(payload)


def keep_readiness_report(
    store: ReadinessOutcomeStore, report: LedgerPreflightReport, *, state: ReadinessState
) -> bool:
    """Keep ``report``, computed from ``state``, as its period's outcome; whether it was kept."""
    token = period_token(report.period)
    return store.store(
        token,
        stored=StoredReadiness(state.inputs, state.ledger_generation, report.checked_transaction_count),
        issues=tuple(
            IssueCode(anchor=issue.transaction_id, reason=issue.reason.value, invoice_id=issue.invoice_id)
            for issue in report.issues
        ),
        report=report.model_dump_json(exclude={"ready"}).encode("utf-8"),
        revisions=state.revisions,
    )


def readiness_report(
    store: ReadinessOutcomeStore | None,
    period: Period,
    *,
    bucket_id: str,
    operation: PinnedAuthorityOperation,
    check: Callable[[], LedgerPreflightReport],
) -> tuple[LedgerPreflightReport, bool]:
    """Return ``period``'s readiness report, and whether it was kept rather than checked now.

    A current kept report is served as it is. Otherwise ``check`` runs the
    canonical check and its report is kept for the next read.
    """
    if store is None or not period.has_date_span():
        return check(), False
    state = readiness_state(store, bucket_id=bucket_id, operation=operation)
    kept = stored_readiness_report(store, period, state=state)
    if kept is not None:
        return kept, True
    report = check()
    keep_readiness_report(store, report, state=state)
    return report, False


def refresh_kept_readiness(
    store: ReadinessOutcomeStore,
    *,
    bucket_id: str,
    operation: PinnedAuthorityOperation,
    check: Callable[[Period], LedgerPreflightReport],
    going_on: Callable[[], bool] = lambda: True,
    also: Iterable[Period] = (),
) -> tuple[str, ...]:
    """Check again every kept period whose outcome is no longer current, and keep what it finds.

    Run after a write has settled: only the periods the write reached are
    checked, since an outcome a write did not reach stays current. ``also``
    names periods a read will ask for whether or not anything is kept for
    them yet, such as each year the ledger holds movements in at sign-in;
    each is checked unless its kept outcome is current. Returns the tokens
    checked again.
    """
    refreshed: list[str] = []
    for token in dict.fromkeys((*store.stored_periods(), *(period_token(period) for period in also))):
        if not going_on():
            break
        year, _, code = token.partition("-")
        period = Period.from_year_and_code(int(year), code)
        state = readiness_state(store, bucket_id=bucket_id, operation=operation)
        if _why_not_current(store, period, store.stored((token,)).get(token), state) is None:
            continue
        keep_readiness_report(store, check(period), state=state)
        refreshed.append(token)
    return tuple(refreshed)


def flagged_transaction_ids(report: LedgerPreflightReport) -> tuple[str, ...]:
    """Return the movements ``report``'s issues are attached to, without the period anchor."""
    return tuple(
        dict.fromkeys(issue.transaction_id for issue in report.issues if issue.transaction_id != PERIOD_ISSUE_ANCHOR)
    )


__all__ = [
    "IssueCode",
    "LedgerChanges",
    "ReadinessOutcomeStore",
    "ReadinessState",
    "StoredReadiness",
    "flagged_transaction_ids",
    "keep_readiness_report",
    "kept_outcome_is_current",
    "period_token",
    "readiness_inputs",
    "readiness_report",
    "readiness_state",
    "refresh_kept_readiness",
    "stored_readiness_report",
]
