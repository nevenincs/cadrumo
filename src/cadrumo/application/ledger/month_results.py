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
from typing import Protocol

from ...core.hashing import content_hash_hex
from ...core.package_version import PACKAGE_VERSION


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
) -> dict[str, bytes]:
    """Return every month's result of ``kind``, deriving again each month whose kept one is not current.

    ``inputs`` names everything but the month's rows and this product build
    the result is derived from. ``derive`` reads one month's rows and returns
    its result, which is kept for the next read. A result another build kept
    is derived again: its words and its shape are that build's.
    """
    kept = store.kept_results(kind, stamps)
    results: dict[str, bytes] = {}
    for month, stamp in sorted(stamps.items()):
        state = content_hash_hex(
            {
                "product": PACKAGE_VERSION,
                "inputs": inputs,
                "month": month,
                "rows": stamp.row_count,
                "revision": stamp.revision,
            }
        ).encode("ascii")
        held = kept.get(month)
        if held is not None and held.startswith(state + b"\n"):
            results[month] = held[len(state) + 1 :]
            continue
        results[month] = derive(month)
        store.keep_result(kind, month, state + b"\n" + results[month])
    return results


__all__ = ["MonthResultStore", "MonthStamp", "current_month_results", "month_span"]
