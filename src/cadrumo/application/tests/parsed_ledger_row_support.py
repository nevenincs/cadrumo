"""Application-owned doubles for the import classification seam: a parsed row and the stored keys."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from ...domain.transactions.enums import TransactionDirection
from ...domain.transactions.import_fingerprints import (
    StoredImportKeys,
    derive_movement_day_key,
    existing_transaction_import_fingerprints,
)
from ...domain.transactions.models import Transaction
from ...domain.transactions.raw_transaction import RawTransaction


@dataclass(frozen=True, slots=True)
class ParsedLedgerRowFake:
    raw: RawTransaction
    direction: TransactionDirection
    own_account_id: str | None = None
    operation_date: date | None = None


def stored_import_keys_holding(stored: Iterable[Transaction]) -> StoredImportKeys:
    """The keys a ledger holding exactly ``stored`` answers for any batch: every id, fingerprint and day key."""
    rows = tuple(stored)
    return StoredImportKeys(
        transaction_ids=frozenset(row.transaction_id for row in rows),
        fingerprints=frozenset(
            fingerprint for row in rows for fingerprint in existing_transaction_import_fingerprints(row)
        ),
        day_keys={
            derive_movement_day_key(row.raw): row.transaction_id
            for row in sorted(rows, key=lambda row: row.transaction_id, reverse=True)
        },
    )
