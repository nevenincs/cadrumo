"""Inspect and disturb the ledger index of a real encrypted repository in owning fixtures."""

from __future__ import annotations

from sqlalchemy import delete, func, select

from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.sql.tables import ledger_transaction_day_count_table, ledger_transaction_index_table
from ..transaction_date_projection import IndexedTransactionDates
from ..transactions import TransactionCatalogueRepository


def all_date_index_rows(self: TransactionCatalogueRepository) -> dict[str, IndexedTransactionDates]:
    """Return every ``{transaction_id: routing dates}`` this bucket's ledger index records."""
    with self._objects.guarded_session_scope() as session:
        rows = session.execute(
            select(
                ledger_transaction_index_table.c.transaction_id,
                ledger_transaction_index_table.c.filing_date,
                ledger_transaction_index_table.c.eligible_from,
                ledger_transaction_index_table.c.eligible_to,
            ).where(ledger_transaction_index_table.c.bucket_id == self._bucket_id)
        ).all()
        return {
            str(transaction_id): IndexedTransactionDates(
                filing_date=filing_date, eligible_from=eligible_from, eligible_to=eligible_to
            )
            for transaction_id, filing_date, eligible_from, eligible_to in rows
        }


def day_counted_rows(objects: SecureObjectRepository, bucket_id: str) -> int:
    """Return how many transactions the bucket's per-day counts add up to."""
    counts = ledger_transaction_day_count_table
    with objects.guarded_session_scope() as session:
        return int(
            session.execute(select(func.sum(counts.c.row_count)).where(counts.c.bucket_id == bucket_id)).scalar_one()
            or 0
        )


def lose_ledger_index(objects: SecureObjectRepository, bucket_id: str) -> None:
    """Leave the bucket's encrypted rows stored with no index, as a store copied without it arrives."""
    with objects.guarded_session_scope() as session:
        for table in (ledger_transaction_index_table, ledger_transaction_day_count_table):
            session.execute(delete(table).where(table.c.bucket_id == bucket_id))
