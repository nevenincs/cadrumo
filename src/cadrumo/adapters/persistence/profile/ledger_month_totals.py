"""Encrypted per-month business money totals and filing fingerprints of a bucket's ledger rows.

A ledger summary shows the business income and expense of a period, and which
filed periods' rows have changed since filing. Both are read from these objects
instead of decrypting every row: one object per calendar month of filing dates
holds, by transaction id, what each row adds to the money totals and the row's
filing fingerprint. The objects are written by the transaction repository in the
same SQL transaction as the rows they describe, under the profile's key like the
rows themselves; no amount is ever stored outside the encrypted payload.

A marker object records that every stored row of the bucket is held, and under
which fingerprint field set. A reader trusts a month only when the marker is
current and the month holds exactly as many rows as the plain index files in
it; otherwise it reads the rows themselves.

The objects are read and written through the profile's
:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Final

from ....application.aggregation.ledger_filing_snapshot import CURRENT_FINGERPRINT_FIELD_SET_VERSION, row_fingerprint
from ....application.ledger.business_money import MonthTotals, business_money_contribution
from ....core.decimal.constants import ZERO
from ....core.secure_object_write import ABSENT_SECURE_OBJECT_REVISION_ID, SecureObjectWrite
from ....domain.transactions.dates import transaction_filing_date
from ....domain.transactions.errors import LedgerStorageError
from ..storage.secure_object_namespaces import LEDGER_MONTH_TOTALS_NAMESPACE

if TYPE_CHECKING:
    from ....domain.transactions.models import Transaction
    from ..storage.sql.secure_objects import SecureObjectRepository

_NAMESPACE: Final = LEDGER_MONTH_TOTALS_NAMESPACE.namespace


def month_of(day: date) -> str:
    """Return the month key a filing date falls in."""
    return f"{day.year:04d}-{day.month:02d}"


def month_object_key(bucket_id: str, month: str) -> str:
    """Return the storage key of one month's object."""
    return f"ledger-month:{bucket_id}:{month}"


def held_object_key(bucket_id: str) -> str:
    """Return the storage key of the marker that every stored row is held."""
    return f"ledger-months-held:{bucket_id}"


@dataclass(frozen=True, slots=True)
class MonthEntry:
    """What one row adds to its month: gross EUR income and expense, an unconverted flag, its fingerprint.

    ``linked`` records that the row names an invoice, so a write replacing it
    knows the invoice side of other periods may move with it.
    """

    income: Decimal
    expense: Decimal
    unconverted: bool
    fingerprint: str
    linked: bool


def month_entry(transaction: Transaction) -> MonthEntry:
    """Return the entry ``transaction`` contributes to the month of its filing date."""
    contribution = business_money_contribution(transaction)
    return MonthEntry(
        income=contribution.income,
        expense=contribution.expense,
        unconverted=contribution.unconverted,
        fingerprint=row_fingerprint(transaction, field_set_version=CURRENT_FINGERPRINT_FIELD_SET_VERSION),
        linked=transaction.invoice_id is not None,
    )


@dataclass(frozen=True, slots=True)
class MonthDelta:
    """The month writes of one batch, the filing months it touches, and whether a row it replaces named an invoice."""

    writes: tuple[SecureObjectWrite, ...]
    months: frozenset[str]
    linked: bool


@dataclass(slots=True)
class _MonthRows:
    """One month's rows by transaction id: each row's stored cell and its income and expense.

    A row read from the stored month keeps the cell it was stored with, so
    rewriting a month to add or drop some rows writes every other row back as
    it was read rather than rebuilding it from its amounts.
    """

    cells: dict[str, list[str | int]] = field(default_factory=dict)
    amounts: dict[str, tuple[Decimal, Decimal]] = field(default_factory=dict)

    def put(self, transaction_id: str, entry: MonthEntry) -> None:
        """Hold ``entry`` as the row ``transaction_id``."""
        self.cells[transaction_id] = [
            str(entry.income),
            str(entry.expense),
            int(entry.unconverted),
            entry.fingerprint,
            int(entry.linked),
        ]
        self.amounts[transaction_id] = (entry.income, entry.expense)

    def pop(self, transaction_id: str) -> bool | None:
        """Drop the row ``transaction_id``, returning whether it named an invoice, or ``None`` when not held."""
        cell = self.cells.pop(transaction_id, None)
        if cell is None:
            return None
        del self.amounts[transaction_id]
        return bool(cell[4])


def _encode_month(bucket_id: str, month: str, rows: _MonthRows) -> bytes:
    return json.dumps(
        {
            "bucket_id": bucket_id,
            "month": month,
            "field_set_version": CURRENT_FINGERPRINT_FIELD_SET_VERSION,
            # The month's sums, so a summary reads them without one Decimal per row.
            "income": str(sum((income for income, _expense in rows.amounts.values()), ZERO)),
            "expense": str(sum((expense for _income, expense in rows.amounts.values()), ZERO)),
            "unconverted": sum(int(cell[2]) for cell in rows.cells.values()),
            "entries": dict(sorted(rows.cells.items())),
        },
        separators=(",", ":"),
    ).encode("utf-8")


def _malformed() -> LedgerStorageError:
    return LedgerStorageError(
        "a stored ledger month total cannot be read",
        context={"repository": "ledger_month_totals", "operation": "decode"},
    )


def _decode_month(payload: bytes, *, bucket_id: str, month: str) -> _MonthRows:
    try:
        document = json.loads(payload)
    except ValueError as exc:
        raise _malformed() from exc
    if (
        not isinstance(document, dict)
        or document.get("bucket_id") != bucket_id
        or document.get("month") != month
        or not isinstance(document.get("entries"), dict)
    ):
        raise _malformed()
    rows = _MonthRows()
    for transaction_id, raw in document["entries"].items():
        if not isinstance(raw, list) or len(raw) != 5:
            raise _malformed()
        income, expense, unconverted, fingerprint, linked = raw
        if not (isinstance(income, str) and isinstance(expense, str) and unconverted in (0, 1)):
            raise _malformed()
        if not isinstance(fingerprint, str) or linked not in (0, 1):
            raise _malformed()
        try:
            rows.amounts[transaction_id] = (Decimal(income), Decimal(expense))
        except InvalidOperation as exc:
            raise _malformed() from exc
        rows.cells[transaction_id] = raw
    return rows


@dataclass(frozen=True, slots=True)
class _MonthSummary:
    income: Decimal
    expense: Decimal
    unconverted: int
    fingerprints: dict[str, str]


def _month_summary(payload: bytes, *, bucket_id: str, month: str) -> _MonthSummary:
    """Return one month's stored sums and its rows' fingerprints, without decoding each row's amounts."""
    try:
        document = json.loads(payload)
    except ValueError as exc:
        raise _malformed() from exc
    if not isinstance(document, dict) or document.get("bucket_id") != bucket_id or document.get("month") != month:
        raise _malformed()
    entries, income, expense, unconverted = (
        document.get("entries"),
        document.get("income"),
        document.get("expense"),
        document.get("unconverted"),
    )
    if not (isinstance(entries, dict) and isinstance(income, str) and isinstance(expense, str)):
        raise _malformed()
    if not isinstance(unconverted, int) or isinstance(unconverted, bool):
        raise _malformed()
    try:
        fingerprints = {transaction_id: raw[3] for transaction_id, raw in entries.items()}
        return _MonthSummary(Decimal(income), Decimal(expense), unconverted, fingerprints)
    except (InvalidOperation, TypeError, KeyError, IndexError) as exc:
        raise _malformed() from exc


def _refuse_legacy(_object_keys: tuple[str, ...]) -> None:
    raise _malformed()


@dataclass(frozen=True, slots=True)
class _StoredMonth:
    rows: _MonthRows
    revision_id: str


class LedgerMonthTotalsStore:
    """Read and derive the month objects of one bucket through its secure-object repository."""

    def __init__(self, objects: SecureObjectRepository, bucket_id: str) -> None:
        """Bind the store to ``bucket_id``'s objects in ``objects``."""
        self._objects = objects
        self._bucket_id = bucket_id

    def is_held(self) -> bool:
        """Whether the marker says every stored row is held under the current fingerprint field set."""
        stored = self._load((held_object_key(self._bucket_id),))
        record = stored.get(held_object_key(self._bucket_id))
        if record is None:
            return False
        try:
            document = json.loads(record[0])
        except ValueError as exc:
            raise _malformed() from exc
        if not isinstance(document, dict):
            raise _malformed()
        return bool(document.get("field_set_version") == CURRENT_FINGERPRINT_FIELD_SET_VERSION)

    def totals(self, months: Iterable[str]) -> tuple[MonthTotals, Mapping[str, int]]:
        """Return the totals of ``months`` and how many rows each month holds."""
        wanted = sorted(set(months))
        keys = {month_object_key(self._bucket_id, month): month for month in wanted}
        income = expense = ZERO
        unconverted = 0
        fingerprints: dict[str, str] = {}
        held = dict.fromkeys(wanted, 0)
        for object_key, (payload, _revision_id) in self._load(tuple(keys)).items():
            month = keys[object_key]
            summary = _month_summary(payload, bucket_id=self._bucket_id, month=month)
            income += summary.income
            expense += summary.expense
            unconverted += summary.unconverted
            fingerprints.update(summary.fingerprints)
            held[month] = len(summary.fingerprints)
        return (
            MonthTotals(
                income=income,
                expense=expense,
                unconverted_count=unconverted,
                row_count=len(fingerprints),
                fingerprints=fingerprints,
            ),
            held,
        )

    def writes_for(
        self,
        *,
        filed_months: Mapping[str, str],
        written: Sequence[Transaction],
        removed: Iterable[str],
        written_at: datetime,
    ) -> MonthDelta:
        """Return the month writes that move ``written`` rows in and ``removed`` ids out.

        ``filed_months`` names the month each already-stored row of ``written``
        or ``removed`` is filed in. Each touched month is rewritten under the
        revision it was read at, so a concurrent change to the same month
        refuses the whole batch instead of losing one of the two.
        """
        removed_ids = set(removed)
        leaving = {transaction.transaction_id for transaction in written} | removed_ids
        arriving: dict[str, dict[str, MonthEntry]] = {}
        for transaction in written:
            arriving.setdefault(month_of(transaction_filing_date(transaction)), {})[transaction.transaction_id] = (
                month_entry(transaction)
            )
        touched = sorted({*(filed_months[i] for i in leaving if i in filed_months), *arriving})
        if not touched:
            return MonthDelta((), frozenset(), linked=False)
        stored = self._months(touched)
        writes: list[SecureObjectWrite] = []
        linked = any(entry.linked for entries in arriving.values() for entry in entries.values())
        for month in touched:
            before = stored.get(month)
            rows = _MonthRows() if before is None else before.rows
            for transaction_id in leaving:
                linked = rows.pop(transaction_id) or linked
            for transaction_id, entry in arriving.get(month, {}).items():
                rows.put(transaction_id, entry)
            writes.append(
                self._month_write(
                    month,
                    rows,
                    written_at=written_at,
                    expected_revision_id=ABSENT_SECURE_OBJECT_REVISION_ID if before is None else before.revision_id,
                )
            )
        return MonthDelta(tuple(writes), frozenset(touched), linked=linked)

    def rebuild_writes(
        self, transactions: Iterable[Transaction], *, written_at: datetime
    ) -> tuple[SecureObjectWrite, ...]:
        """Return the writes that make the month objects hold exactly ``transactions``, marker included.

        Every month object of the bucket already stored is rewritten, emptied
        when no row is filed in it any longer.
        """
        months: dict[str, _MonthRows] = {month: _MonthRows() for month in self._stored_months()}
        for transaction in transactions:
            months.setdefault(month_of(transaction_filing_date(transaction)), _MonthRows()).put(
                transaction.transaction_id, month_entry(transaction)
            )
        # Each object is replaced only as it was read, so a writer that moved
        # one meanwhile refuses this rebuild instead of being overwritten.
        stored = self._months(sorted(months))
        writes = [
            self._month_write(
                month,
                rows,
                written_at=written_at,
                expected_revision_id=stored[month].revision_id if month in stored else ABSENT_SECURE_OBJECT_REVISION_ID,
            )
            for month, rows in sorted(months.items())
        ]
        held = self._load((held_object_key(self._bucket_id),)).get(held_object_key(self._bucket_id))
        writes.append(
            self._write(
                held_object_key(self._bucket_id),
                json.dumps({"field_set_version": CURRENT_FINGERPRINT_FIELD_SET_VERSION}).encode("utf-8"),
                written_at=written_at,
                expected_revision_id=ABSENT_SECURE_OBJECT_REVISION_ID if held is None else held[1],
            )
        )
        return tuple(writes)

    def _month_write(
        self,
        month: str,
        rows: _MonthRows,
        *,
        written_at: datetime,
        expected_revision_id: str | None = None,
    ) -> SecureObjectWrite:
        return self._write(
            month_object_key(self._bucket_id, month),
            _encode_month(self._bucket_id, month, rows),
            written_at=written_at,
            expected_revision_id=expected_revision_id,
        )

    def _write(
        self, object_key: str, payload: bytes, *, written_at: datetime, expected_revision_id: str | None = None
    ) -> SecureObjectWrite:
        return SecureObjectWrite(
            namespace=_NAMESPACE,
            object_key=object_key,
            classification=LEDGER_MONTH_TOTALS_NAMESPACE.sensitivity,
            schema_version=LEDGER_MONTH_TOTALS_NAMESPACE.schema_version,
            written_at=written_at,
            payload=payload,
            expected_revision_id=expected_revision_id,
        )

    def _months(self, months: Sequence[str]) -> dict[str, _StoredMonth]:
        keys = {month_object_key(self._bucket_id, month): month for month in months}
        return {
            keys[object_key]: _StoredMonth(
                _decode_month(payload, bucket_id=self._bucket_id, month=keys[object_key]), revision_id
            )
            for object_key, (payload, revision_id) in self._load(tuple(keys)).items()
        }

    def _load(self, object_keys: tuple[str, ...]) -> dict[str, tuple[bytes, str]]:
        from ..storage.crypto.encrypted_columns import secure_object_key_digest

        by_digest = {secure_object_key_digest(object_key): object_key for object_key in object_keys}
        return {
            by_digest[bytes(record.object_key)]: (record.payload, record.revision_id)
            for record in self._objects.load_many_current(
                _NAMESPACE,
                object_keys,
                expected_class=LEDGER_MONTH_TOTALS_NAMESPACE.sensitivity,
                current_version=LEDGER_MONTH_TOTALS_NAMESPACE.schema_version,
                refuse_legacy=_refuse_legacy,
            )
        }

    def _stored_months(self) -> list[str]:
        """Return every month this bucket has an object for, by reading the namespace's objects."""
        from ..storage.sql.secure_object_records import SecureObjectRecord

        months: list[str] = []
        for item in self._objects.iter_records_with_failures(
            _NAMESPACE,
            expected_class=LEDGER_MONTH_TOTALS_NAMESPACE.sensitivity,
            max_supported_version=LEDGER_MONTH_TOTALS_NAMESPACE.schema_version,
        ):
            if not isinstance(item, SecureObjectRecord):
                raise _malformed()
            try:
                document = json.loads(item.payload)
            except ValueError as exc:
                raise _malformed() from exc
            if isinstance(document, dict) and document.get("bucket_id") == self._bucket_id:
                month = document.get("month")
                if isinstance(month, str):
                    months.append(month)
        return months


__all__ = [
    "LedgerMonthTotalsStore",
    "MonthDelta",
    "MonthEntry",
    "held_object_key",
    "month_entry",
    "month_object_key",
    "month_of",
]
