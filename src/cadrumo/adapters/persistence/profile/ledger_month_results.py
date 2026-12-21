"""Kept per-month results of a bucket's ledger reads, and what tells that a month's rows have been written since.

What a read derived from the rows filed in one calendar month is kept encrypted
under the profile's key, beside the period readiness reports. Whether a month's
rows moved is read from the month's totals object: the transaction repository
rewrites it in the same SQL transaction as any row filed in that month, and
every rewrite gives it a new revision. A bucket whose month objects do not
hold every stored row has no stamps, and its rows are checked themselves.

The objects are read and written through the profile's
:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import TYPE_CHECKING, Final

from sqlalchemy import select

from ....application.ledger.month_results import MonthStamp
from ....core.secure_object_write import SecureObjectWrite
from ....core.time.clock import now
from ....domain.transactions.errors import LedgerStorageError
from ..storage.secure_object_namespaces import LEDGER_MONTH_TOTALS_NAMESPACE, LEDGER_READINESS_REPORT_NAMESPACE
from ..storage.sql.tables import ledger_transaction_index_table
from .ledger_month_totals import LedgerMonthTotalsStore, month_object_key, month_of
from .transaction_row_index import filed_day_counts, filing_date_page

if TYPE_CHECKING:
    from ..storage.sql.secure_objects import SecureObjectRepository

_KEPT: Final = LEDGER_READINESS_REPORT_NAMESPACE.namespace
_INDEX = ledger_transaction_index_table


def month_result_object_key(bucket_id: str, kind: str, month: str) -> str:
    """Return the storage key of one month's kept result of ``kind``."""
    return f"ledger-month-{kind}:{bucket_id}:{month}"


class LedgerMonthResultStore:
    """The kept month results of one bucket, over its secure-object repository."""

    def __init__(self, objects: SecureObjectRepository, bucket_id: str) -> None:
        """Bind the store to ``bucket_id``'s kept results in ``objects``."""
        self._objects = objects
        self._bucket_id = bucket_id
        self._totals = LedgerMonthTotalsStore(objects, bucket_id)

    def month_stamps(self) -> dict[str, MonthStamp] | None:
        """Return each filing month's row count and totals revision, or ``None`` when a month has no totals object.

        The counts are read before the revisions, so a row written between
        the two leaves a stamp that no longer matches once the write is seen.
        """
        if not self._totals.is_held():
            return None
        with self._objects.guarded_session_scope() as session:
            days = filed_day_counts(session, self._bucket_id, None, None)
        counts: dict[str, int] = {}
        for day, count in days.items():
            counts[month_of(day)] = counts.get(month_of(day), 0) + count
        keys = {month_object_key(self._bucket_id, month): month for month in counts}
        revisions = self._objects.peek_many_revision_ids(LEDGER_MONTH_TOTALS_NAMESPACE.namespace, tuple(keys))
        stamps: dict[str, MonthStamp] = {}
        for object_key, month in keys.items():
            revision = revisions.get(object_key)
            if revision is None:
                return None
            stamps[month] = MonthStamp(row_count=counts[month], revision=revision)
        return stamps

    def transaction_ids_filed_in(self, start: date, end: date) -> tuple[str, ...]:
        """Return, from the plain index, the ids of the rows whose filing date falls in ``[start, end]``."""
        with self._objects.guarded_session_scope() as session:
            return tuple(
                str(transaction_id)
                for transaction_id in session.execute(
                    select(_INDEX.c.transaction_id)
                    .where(
                        _INDEX.c.bucket_id == self._bucket_id,
                        _INDEX.c.filing_date >= start,
                        _INDEX.c.filing_date <= end,
                    )
                    .order_by(_INDEX.c.transaction_id)
                ).scalars()
            )

    def rows_filed_in(self, start: date, end: date) -> int:
        """Return, from the plain per-day counts, how many rows have a filing date in ``[start, end]``."""
        with self._objects.guarded_session_scope() as session:
            return sum(filed_day_counts(session, self._bucket_id, start, end).values())

    def filing_date_page(
        self, start: date, end: date, *, descending: bool, after: tuple[date, str] | None, limit: int
    ) -> tuple[list[tuple[str, date]], int]:
        """Return, from the plain index, a page of a filing-date window after ``after`` and the window's row count."""
        with self._objects.guarded_session_scope() as session:
            return filing_date_page(
                session, self._bucket_id, start, end, descending=descending, after=after, limit=limit
            )

    def kept_results(self, kind: str, months: Iterable[str]) -> dict[str, bytes]:
        """Return the kept result of ``kind`` of each of ``months`` that has one, as the bytes it was kept as."""
        from ..storage.crypto.encrypted_columns import secure_object_key_digest

        by_digest = {
            secure_object_key_digest(month_result_object_key(self._bucket_id, kind, month)): month for month in months
        }
        if not by_digest:
            return {}
        return {
            by_digest[bytes(record.object_key)]: bytes(record.payload)
            for record in self._objects.load_many_current(
                _KEPT,
                tuple(month_result_object_key(self._bucket_id, kind, month) for month in by_digest.values()),
                expected_class=LEDGER_READINESS_REPORT_NAMESPACE.sensitivity,
                current_version=LEDGER_READINESS_REPORT_NAMESPACE.schema_version,
                refuse_legacy=_refuse_legacy,
            )
        }

    def keep_result(self, kind: str, month: str, payload: bytes) -> None:
        """Keep ``payload`` as ``month``'s result of ``kind``, replacing what was kept."""
        self._objects.apply_batch(
            (
                SecureObjectWrite(
                    namespace=_KEPT,
                    object_key=month_result_object_key(self._bucket_id, kind, month),
                    classification=LEDGER_READINESS_REPORT_NAMESPACE.sensitivity,
                    schema_version=LEDGER_READINESS_REPORT_NAMESPACE.schema_version,
                    written_at=now(),
                    payload=payload,
                ),
            ),
        )


def _refuse_legacy(_object_keys: tuple[str, ...]) -> None:
    raise LedgerStorageError(
        "a kept ledger month result cannot be read",
        context={"repository": "ledger_month_results", "operation": "decode"},
    )


__all__ = ["LedgerMonthResultStore", "month_result_object_key"]
