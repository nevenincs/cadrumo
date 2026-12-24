"""Results kept per calendar month of filing dates, read again only for a month whose rows were written.

Reading every row of a large ledger takes seconds, although most months have
not changed since they were last read. What a read derives from one month's
rows alone can therefore be kept for that month and served until one of the
month's rows is written or anything else the result was derived from changes.

A kept result states the state it was derived in: the month's row count and a
token that changes whenever a row filed in the month is written, with a digest
of every other input the caller names. A result kept in another state is
derived again. The token is read before the rows are, so a row written in
between leaves a result that is derived again at the next read.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from ...core.hashing import content_hash_hex
from ...core.package_version import PACKAGE_VERSION

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.transactions.date_partition import OutOfWindowTransactionSummary


@dataclass(frozen=True, slots=True)
class MonthStamp:
    """How many rows a month files, and a token that changes whenever one of them is written."""

    row_count: int
    revision: str


class MonthResultStore(Protocol):
    """Where a bucket's kept month results live, beside what tells that a month's rows moved."""

    def month_stamps(self) -> Mapping[str, MonthStamp] | None:
        """Return the stamp of every month filing a row, or ``None`` when the months do not hold every row."""
        ...

    def transaction_ids_filed_in(self, start: date, end: date) -> tuple[str, ...]:
        """Return the ids of the rows whose filing date falls in ``[start, end]``."""
        ...

    def rows_filed_in(self, start: date, end: date) -> int:
        """Return how many rows have a filing date in ``[start, end]``."""
        ...

    def filing_date_page(
        self, start: date, end: date, *, descending: bool, after: tuple[date, str] | None, limit: int
    ) -> tuple[list[tuple[str, date]], int]:
        """Return up to ``limit`` ``(id, filing date)`` of a filing-date window after ``after``, and its row count."""
        ...

    def kept_results(self, kind: str, months: Iterable[str]) -> Mapping[str, bytes]:
        """Return what is kept of ``kind`` for each of ``months`` that has anything kept."""
        ...

    def keep_result(self, kind: str, month: str, payload: bytes) -> None:
        """Keep ``payload`` as ``month``'s result of ``kind``."""
        ...


@runtime_checkable
class KeepsMonthResults(Protocol):
    """A reader of a bucket's rows that can say where the bucket's kept month results live."""

    def kept_month_results(self) -> MonthResultStore | None:
        """Return the bucket's kept month results, or ``None`` when this reader has nowhere to keep any."""
        ...

    def out_of_window_summary(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> OutOfWindowTransactionSummary | None:
        """Return what a partition of ``[start, end]`` says of the rows outside it, decrypting none."""
        ...


def month_results_of(reader: object) -> MonthResultStore | None:
    """Return the kept month results ``reader`` reaches, or ``None`` when it reaches none."""
    return reader.kept_month_results() if isinstance(reader, KeepsMonthResults) else None


def month_span(month: str) -> tuple[date, date]:
    """Return the first and last day of the month ``month`` names as ``YYYY-MM``."""
    year, number = int(month[:4]), int(month[5:7])
    following = date(year + 1, 1, 1) if number == 12 else date(year, number + 1, 1)
    return date(year, number, 1), date.fromordinal(following.toordinal() - 1)


def current_month_results(
    stamps: Mapping[str, MonthStamp],
    *,
    kind: str,
    inputs: str,
    store: MonthResultStore,
    derive: Callable[[str], bytes],
    derivation: str | None = None,
) -> dict[str, bytes]:
    """Return every month's result of ``kind``, deriving again each month whose kept one is not current.

    ``inputs`` names everything but the month's rows and the code the result
    is derived by. ``derive`` reads one month's rows and returns its result,
    which is kept for the next read. Without ``derivation`` a result another
    build kept is derived again: its words and its shape are that build's.
    A kind that names its ``derivation`` instead answers for it: the name
    moves whenever what the kind derives from the same rows and inputs
    changes, so a build that left it alone serves what an earlier one kept.
    """
    kept = store.kept_results(kind, stamps)
    results: dict[str, bytes] = {}
    for month, stamp in sorted(stamps.items()):
        state = _state(month, stamp, inputs=inputs, derivation=derivation)
        held = kept.get(month)
        if held is not None and held.startswith(state + b"\n"):
            results[month] = held[len(state) + 1 :]
            continue
        results[month] = derive(month)
        store.keep_result(kind, month, state + b"\n" + results[month])
    return results


def keep_month_result(
    month: str,
    stamp: MonthStamp,
    payload: bytes,
    *,
    kind: str,
    inputs: str,
    store: MonthResultStore,
    derivation: str | None = None,
) -> None:
    """Keep ``payload`` as the result of ``kind`` derived for ``month`` in the state ``stamp`` and ``inputs`` name.

    For a reader that found what :func:`current_month_results` served unusable and derived the month again.
    """
    store.keep_result(kind, month, _state(month, stamp, inputs=inputs, derivation=derivation) + b"\n" + payload)


def _state(month: str, stamp: MonthStamp, *, inputs: str, derivation: str | None) -> bytes:
    return content_hash_hex(
        {
            "product": PACKAGE_VERSION if derivation is None else f"derivation:{derivation}",
            "inputs": inputs,
            "month": month,
            "rows": stamp.row_count,
            "revision": stamp.revision,
        }
    ).encode("ascii")


__all__ = [
    "KeepsMonthResults",
    "MonthResultStore",
    "MonthStamp",
    "current_month_results",
    "keep_month_result",
    "month_results_of",
    "month_span",
]
