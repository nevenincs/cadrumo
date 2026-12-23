"""Index rows of the ledger: which transactions a bucket holds, their routing dates and provider ids.

The encrypted transaction rows cannot be searched, so every ledger write also
writes, in the same SQL transaction, one ``ledger_transaction_index`` row (the
bucket's membership, the row's routing dates and a keyed digest of its
provider id) and keeps the bucket's per-day row counts. Membership, date
windows, totals, pages and the idempotency probe are then index reads whose
cost does not depend on how many transactions the ledger holds.

It works with :class:`Transaction`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from datetime import date
from typing import TYPE_CHECKING

from sqlalchemy import and_, delete, func, insert, or_, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ....core.hashing import sha256_hex
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.transactions.dates import TransactionDateKind, transaction_dated_facts
from ....domain.transactions.facets import TransactionFacet, transaction_facets
from ....domain.transactions.models import Transaction
from ....domain.transactions.state_tally import TransactionStateKey, transaction_state_key
from ..storage.crypto.encrypted_columns import HashedLookup
from ..storage.sql.secure_object_writes import OBJECT_KEY_SELECT_CHUNK
from ..storage.sql.tables import (
    ledger_transaction_dated_fact_table,
    ledger_transaction_day_count_table,
    ledger_transaction_facet_table,
    ledger_transaction_index_table,
    ledger_transaction_lineage_table,
    ledger_transaction_tally_table,
)
from .transaction_date_projection import IndexedTransactionDates

if TYPE_CHECKING:  # pragma: no cover — import-cycle guard
    from sqlalchemy import ColumnElement, Connection

_INDEX = ledger_transaction_index_table
_DAYS = ledger_transaction_day_count_table
_LINEAGE = ledger_transaction_lineage_table
#: The lineage row recording that a bucket's earlier rows have been read into the lineage table.
_LINEAGE_BUILT = ""
_FACETS = ledger_transaction_facet_table
#: The facet row recording that a bucket's earlier rows have been read into the facet table.
_FACETS_BUILT = ""
_TALLY = ledger_transaction_tally_table
#: The tally row recording that a bucket's earlier rows have been read into the tally table.
_TALLY_BUILT = ""
_DATED = ledger_transaction_dated_fact_table
#: The dated-fact row recording that a bucket's earlier rows have been read into the dated-fact table.
_DATED_BUILT = ""


def _dated_fact_rows(bucket_id: str, transactions: Iterable[Transaction]) -> list[dict[str, object]]:
    """The dated-fact rows of ``transactions``: one per date a period read finds a row by besides its filing date."""
    return [
        {"bucket_id": bucket_id, "transaction_id": transaction.transaction_id, "date_kind": kind.value, "on_date": day}
        for transaction in transactions
        for kind, day in transaction_dated_facts(transaction).items()
    ]


def _dated_facts_built_row(bucket_id: str) -> dict[str, object]:
    return {"bucket_id": bucket_id, "transaction_id": _DATED_BUILT, "date_kind": "", "on_date": date.min}


def _insert_dated_fact_rows(session: Connection, rows: list[dict[str, object]]) -> None:
    if rows:
        session.execute(sqlite_insert(_DATED).on_conflict_do_nothing(), rows)


def dated_fact_index_built(session: Connection, bucket_id: str) -> bool:
    """Return whether the bucket's rows written before the dated-fact table existed have been read into it."""
    built = select(_DATED.c.id).where(_DATED.c.bucket_id == bucket_id, _DATED.c.transaction_id == _DATED_BUILT)
    return session.execute(built.limit(1)).first() is not None


def build_dated_fact_index(session: Connection, bucket_id: str, transactions: Iterable[Transaction]) -> None:
    """Record the dated facts of those of ``transactions`` the bucket still holds, and that they have been built.

    The rows were read before this transaction began, so one removed since is
    left out, and one written since already recorded its own dates.
    """
    held = indexed_transaction_ids(session, bucket_id)
    _insert_dated_fact_rows(
        session,
        [
            *_dated_fact_rows(bucket_id, (row for row in transactions if row.transaction_id in held)),
            _dated_facts_built_row(bucket_id),
        ],
    )


def mark_dated_facts_built_while_unindexed(session: Connection, bucket_id: str) -> None:
    """Record the dated facts as built when the bucket holds no rows yet: every row to come records its own."""
    if not bucket_holds_transactions(session, bucket_id):
        _insert_dated_fact_rows(session, [_dated_facts_built_row(bucket_id)])


def dated_facts(
    session: Connection,
    bucket_id: str,
    kind: TransactionDateKind,
    start: date | None = None,
    end: date | None = None,
) -> dict[str, date]:
    """Return the ``kind`` date of each transaction stating one, within ``[start, end]`` when given.

    One range read of the plain dated-fact rows; nothing is decrypted.
    """
    scope = [_DATED.c.bucket_id == bucket_id, _DATED.c.date_kind == kind.value, _DATED.c.transaction_id != _DATED_BUILT]
    if start is not None:
        scope.append(_DATED.c.on_date >= start)
    if end is not None:
        scope.append(_DATED.c.on_date <= end)
    rows = session.execute(select(_DATED.c.transaction_id, _DATED.c.on_date).where(*scope)).all()
    return {str(transaction_id): on_date for transaction_id, on_date in rows}


def _filed(transactions: Iterable[Transaction], *, authority: GovernedFactSource) -> Iterator[tuple[Transaction, date]]:
    """Pair each transaction with the filing date its index row records."""
    for transaction in transactions:
        yield transaction, IndexedTransactionDates.for_transaction(transaction, authority=authority).filing_date


def _tally_rows(bucket_id: str, filed: Iterable[tuple[Transaction, date]]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for transaction, filing_date in filed:
        rows.append(
            {
                "bucket_id": bucket_id,
                "transaction_id": transaction.transaction_id,
                "filing_date": filing_date,
                **transaction_state_key(transaction)._asdict(),
            }
        )
    return rows


def _tally_built_row(bucket_id: str) -> dict[str, object]:
    return {
        "bucket_id": bucket_id,
        "transaction_id": _TALLY_BUILT,
        "filing_date": date.min,
        "lifecycle_state": "",
        "review_status": "",
        "business_classification": "",
        "direction": "",
    }


def _insert_tally_rows(session: Connection, rows: list[dict[str, object]]) -> None:
    if rows:
        session.execute(sqlite_insert(_TALLY).on_conflict_do_nothing(), rows)


def tally_index_built(session: Connection, bucket_id: str) -> bool:
    """Return whether the bucket's rows written before the tally table existed have been read into it."""
    built = select(_TALLY.c.id).where(_TALLY.c.bucket_id == bucket_id, _TALLY.c.transaction_id == _TALLY_BUILT)
    return session.execute(built.limit(1)).first() is not None


def build_tally_index(
    session: Connection, bucket_id: str, transactions: Iterable[Transaction], *, authority: GovernedFactSource
) -> None:
    """Record the tally rows of those of ``transactions`` the bucket still holds, and that they have been built.

    The rows were read before this transaction began, so one removed since is
    left out, and one written since already recorded its own row.
    """
    held = indexed_transaction_ids(session, bucket_id)
    _insert_tally_rows(
        session,
        [
            *_tally_rows(
                bucket_id, _filed((row for row in transactions if row.transaction_id in held), authority=authority)
            ),
            _tally_built_row(bucket_id),
        ],
    )


def mark_tally_built_while_unindexed(session: Connection, bucket_id: str) -> None:
    """Record the tally as built when the bucket holds no rows yet: every row to come records its own."""
    if not bucket_holds_transactions(session, bucket_id):
        _insert_tally_rows(session, [_tally_built_row(bucket_id)])


def _whole_bucket(bucket_id: str) -> ColumnElement[bool]:
    """Select every tally row of ``bucket_id`` by one pass over the table rather than through the date index.

    Reached through ``(bucket_id, filing_date)`` each row is fetched from the
    table one by one, several times slower than reading the table once, so the
    comparison is on an expression of the column, which no index serves.
    """
    return (_TALLY.c.bucket_id + "") == bucket_id


def tallied_row_count(session: Connection, bucket_id: str) -> int:
    """Return how many tally rows ``bucket_id`` holds, from the identity index alone."""
    counted = select(func.count()).where(_TALLY.c.bucket_id == bucket_id, _TALLY.c.transaction_id != _TALLY_BUILT)
    return int(session.execute(counted).scalar_one())


def tally_counts(
    session: Connection, bucket_id: str, start: date | None = None, end: date | None = None
) -> dict[TransactionStateKey, int]:
    """Return how many stored rows carry each combination of states, filed in ``[start, end]`` when given.

    One grouped count over the plain tally rows; nothing is decrypted. The
    whole ledger is counted in one pass over the table, a range through the
    date index.
    """
    whole = start is None and end is None
    scope = [_whole_bucket(bucket_id) if whole else _TALLY.c.bucket_id == bucket_id]
    scope.append(_TALLY.c.transaction_id != _TALLY_BUILT)
    if start is not None:
        scope.append(_TALLY.c.filing_date >= start)
    if end is not None:
        scope.append(_TALLY.c.filing_date <= end)
    grouped = (
        select(
            _TALLY.c.lifecycle_state,
            _TALLY.c.review_status,
            _TALLY.c.business_classification,
            _TALLY.c.direction,
            func.count(_TALLY.c.id),
        )
        .where(*scope)
        .group_by(
            _TALLY.c.lifecycle_state,
            _TALLY.c.review_status,
            _TALLY.c.business_classification,
            _TALLY.c.direction,
        )
    )
    return {
        TransactionStateKey(str(lifecycle), str(review), str(classification), str(direction)): int(count)
        for lifecycle, review, classification, direction, count in session.execute(grouped)
    }


def facet_lookup_plaintext(bucket_id: str, facet: TransactionFacet, value: str | None) -> str:
    """Return the bucket-qualified text a facet digest is computed over; a row stating no value has its own."""
    stated = "-" if value is None else f"={value}"
    return f"ledger-facet:{bucket_id}:{facet.value}:{stated}"


def _facets_built_row(bucket_id: str) -> dict[str, object]:
    return {
        "bucket_id": bucket_id,
        "transaction_id": _FACETS_BUILT,
        "facet_key": f"ledger-facet-built:{bucket_id}",
        "filing_date": date.min,
    }


def _facet_rows(bucket_id: str, filed: Iterable[tuple[Transaction, date]]) -> list[dict[str, object]]:
    """The facet rows of each filed row: one per fact a listing keeps rows by, each distinct fact digested once."""
    facts = [
        (transaction.transaction_id, facet_lookup_plaintext(bucket_id, facet, value), filing_date)
        for transaction, filing_date in filed
        for facet, value in transaction_facets(transaction).items()
    ]
    digests = HashedLookup.compute_many(lookup for _, lookup, _ in facts)
    return [
        {"bucket_id": bucket_id, "transaction_id": transaction_id, "facet_key": digests[lookup], "filing_date": filed}
        for transaction_id, lookup, filed in facts
    ]


def _insert_facet_rows(session: Connection, rows: list[dict[str, object]]) -> None:
    if rows:
        session.execute(sqlite_insert(_FACETS).on_conflict_do_nothing(), rows)


def facet_index_built(session: Connection, bucket_id: str) -> bool:
    """Return whether the bucket's rows written before the facet table existed have been read into it."""
    built = select(_FACETS.c.id).where(_FACETS.c.bucket_id == bucket_id, _FACETS.c.transaction_id == _FACETS_BUILT)
    return session.execute(built.limit(1)).first() is not None


def build_facet_index(
    session: Connection, bucket_id: str, transactions: Iterable[Transaction], *, authority: GovernedFactSource
) -> None:
    """Record the facets of those of ``transactions`` the bucket still holds, and that they have been built.

    The rows were read before this transaction began, so one removed since is
    left out, and one written since already recorded its own facets.
    """
    held = indexed_transaction_ids(session, bucket_id)
    _insert_facet_rows(
        session,
        [
            *_facet_rows(
                bucket_id, _filed((row for row in transactions if row.transaction_id in held), authority=authority)
            ),
            _facets_built_row(bucket_id),
        ],
    )


def mark_facets_built_while_unindexed(session: Connection, bucket_id: str) -> None:
    """Record the facets as built when the bucket holds no rows yet: every row to come records its own."""
    if not bucket_holds_transactions(session, bucket_id):
        _insert_facet_rows(session, [_facets_built_row(bucket_id)])


def facet_date_page(
    session: Connection,
    bucket_id: str,
    start: date,
    end: date,
    *,
    facets: Sequence[tuple[TransactionFacet, str | None]],
    descending: bool,
    after: tuple[date, str] | None,
    limit: int,
) -> tuple[list[tuple[str, date]], int]:
    """Return up to ``limit`` ``(transaction id, filing date)`` of the rows carrying every one of ``facets``.

    The order, the window and ``after`` are those of :func:`filing_date_page`.
    The page is one range read of the first facet's rows, each kept when the
    transaction also carries the others, and the count is the same selection
    counted in the table: neither reads a transaction.

    Raises:
        ValueError: ``facets`` is empty; an unfiltered page is :func:`filing_date_page`'s.
    """
    if not facets:
        raise ValueError("a facet page names at least one facet")
    (first, *others) = (facet_lookup_plaintext(bucket_id, facet, value) for facet, value in facets)
    scope = [
        _FACETS.c.bucket_id == bucket_id,
        _FACETS.c.facet_key == first,
        _FACETS.c.filing_date >= start,
        _FACETS.c.filing_date <= end,
    ]
    for other in others:
        also = _FACETS.alias()
        scope.append(
            select(also.c.id)
            .where(
                also.c.bucket_id == bucket_id,
                also.c.transaction_id == _FACETS.c.transaction_id,
                also.c.facet_key == other,
            )
            .exists()
        )
    total = session.execute(select(func.count()).select_from(_FACETS).where(*scope)).scalar_one()
    statement = select(_FACETS.c.transaction_id, _FACETS.c.filing_date).where(*scope)
    if after is not None:
        after_date, after_id = after
        later_day = _FACETS.c.filing_date < after_date if descending else _FACETS.c.filing_date > after_date
        statement = statement.where(
            or_(later_day, and_(_FACETS.c.filing_date == after_date, _FACETS.c.transaction_id > after_id))
        )
    rows = session.execute(
        statement.order_by(
            _FACETS.c.filing_date.desc() if descending else _FACETS.c.filing_date.asc(), _FACETS.c.transaction_id.asc()
        ).limit(max(0, limit))
    ).all()
    return [(str(transaction_id), filing_date) for transaction_id, filing_date in rows], int(total)


def identified_date_page(
    session: Connection,
    bucket_id: str,
    start: date,
    end: date,
    *,
    transaction_ids: Iterable[str],
    facets: Sequence[tuple[TransactionFacet, str | None]],
    descending: bool,
    after: tuple[date, str] | None,
    limit: int,
) -> tuple[list[tuple[str, date]], int]:
    """Return up to ``limit`` ``(transaction id, filing date)`` among ``transaction_ids``, and how many there are.

    The order, the window and ``after`` are those of :func:`filing_date_page`,
    and a row is kept only when it also carries every one of ``facets``. The
    ids are looked up in the bucket's identity index a bounded number at a
    time, so the cost follows the ids named and never the rows the bucket
    holds; no transaction is read.
    """
    keys = [facet_lookup_plaintext(bucket_id, facet, value) for facet, value in facets]
    named = sorted(set(transaction_ids))
    found: list[tuple[str, date]] = []
    total = 0
    for offset in range(0, len(named), OBJECT_KEY_SELECT_CHUNK):
        scope = [
            _INDEX.c.bucket_id == bucket_id,
            _INDEX.c.transaction_id.in_(named[offset : offset + OBJECT_KEY_SELECT_CHUNK]),
            _INDEX.c.filing_date >= start,
            _INDEX.c.filing_date <= end,
        ]
        for key in keys:
            also = _FACETS.alias()
            scope.append(
                select(also.c.id)
                .where(
                    also.c.bucket_id == bucket_id,
                    also.c.transaction_id == _INDEX.c.transaction_id,
                    also.c.facet_key == key,
                )
                .exists()
            )
        total += int(session.execute(select(func.count()).select_from(_INDEX).where(*scope)).scalar_one())
        statement = select(_INDEX.c.transaction_id, _INDEX.c.filing_date).where(*scope)
        if after is not None:
            after_date, after_id = after
            later_day = _INDEX.c.filing_date < after_date if descending else _INDEX.c.filing_date > after_date
            statement = statement.where(
                or_(later_day, and_(_INDEX.c.filing_date == after_date, _INDEX.c.transaction_id > after_id))
            )
        # Each part's own first rows are enough: the page is the first rows of them all.
        rows = session.execute(
            statement.order_by(
                _INDEX.c.filing_date.desc() if descending else _INDEX.c.filing_date.asc(),
                _INDEX.c.transaction_id.asc(),
            ).limit(max(0, limit))
        ).all()
        found.extend((str(transaction_id), filing_date) for transaction_id, filing_date in rows)
    found.sort(key=lambda row: row[0])
    found.sort(key=lambda row: row[1], reverse=descending)
    return found[: max(0, limit)], total


def provider_lookup_plaintext(bucket_id: str, provider_transaction_id: str) -> str:
    """Return the bucket-qualified text the provider-id digest is computed over."""
    return f"ledger-provider:{bucket_id}:{provider_transaction_id}"


def indexed_transaction_ids(session: Connection, bucket_id: str) -> set[str]:
    """Return every transaction id ``bucket_id`` holds."""
    return set(session.execute(select(_INDEX.c.transaction_id).where(_INDEX.c.bucket_id == bucket_id)).scalars())


def indexed_among(session: Connection, bucket_id: str, transaction_ids: Sequence[str]) -> set[str]:
    """Return the ones among ``transaction_ids`` that ``bucket_id`` holds, one keyed read per id slice."""
    held: set[str] = set()
    for start in range(0, len(transaction_ids), OBJECT_KEY_SELECT_CHUNK):
        held.update(
            session.execute(
                select(_INDEX.c.transaction_id).where(
                    _INDEX.c.bucket_id == bucket_id,
                    _INDEX.c.transaction_id.in_(transaction_ids[start : start + OBJECT_KEY_SELECT_CHUNK]),
                )
            ).scalars()
        )
    return held


def indexed_ids_with_prefix(session: Connection, bucket_id: str, prefix: str) -> tuple[str, ...]:
    """Return, in order, the ids of ``bucket_id`` that start with the lowercase-hex ``prefix``.

    The ids are lowercase hex, so the ids sharing a prefix are one contiguous
    range of the bucket's id index: from the prefix itself up to, and not
    including, the prefix followed by the first character after ``f``.
    """
    scope = [_INDEX.c.bucket_id == bucket_id]
    if prefix:
        scope += [_INDEX.c.transaction_id >= prefix, _INDEX.c.transaction_id < f"{prefix}g"]
    statement = select(_INDEX.c.transaction_id).where(*scope).order_by(_INDEX.c.transaction_id)
    return tuple(str(transaction_id) for transaction_id in session.execute(statement).scalars())


def _lineage_rows(bucket_id: str, transactions: Iterable[Transaction]) -> list[dict[str, object]]:
    """The lineage rows of ``transactions``: one per id each carried before an edit."""
    return [
        {"bucket_id": bucket_id, "superseded_transaction_id": superseded, "transaction_id": transaction.transaction_id}
        for transaction in transactions
        for superseded in sorted({entry.previous_transaction_id for entry in transaction.edit_lineage})
        if superseded != transaction.transaction_id
    ]


def _insert_lineage_rows(session: Connection, rows: list[dict[str, object]]) -> None:
    if rows:
        session.execute(sqlite_insert(_LINEAGE).on_conflict_do_nothing(), rows)


def lineage_index_built(session: Connection, bucket_id: str) -> bool:
    """Return whether the bucket's rows written before the lineage table existed have been read into it."""
    built = select(_LINEAGE.c.id).where(
        _LINEAGE.c.bucket_id == bucket_id, _LINEAGE.c.superseded_transaction_id == _LINEAGE_BUILT
    )
    return session.execute(built.limit(1)).first() is not None


def build_lineage_index(session: Connection, bucket_id: str, transactions: Iterable[Transaction]) -> None:
    """Record the lineage of those of ``transactions`` the bucket still holds, and that it has been built.

    The rows were read before this transaction began, so one removed since is
    left out, and one written since already recorded its own lineage.
    """
    held = indexed_transaction_ids(session, bucket_id)
    _insert_lineage_rows(
        session,
        [
            *_lineage_rows(bucket_id, (row for row in transactions if row.transaction_id in held)),
            {"bucket_id": bucket_id, "superseded_transaction_id": _LINEAGE_BUILT, "transaction_id": ""},
        ],
    )


def mark_lineage_built_while_unindexed(session: Connection, bucket_id: str) -> None:
    """Record the lineage as built when the bucket holds no rows yet: every row to come records its own."""
    if not bucket_holds_transactions(session, bucket_id):
        _insert_lineage_rows(
            session, [{"bucket_id": bucket_id, "superseded_transaction_id": _LINEAGE_BUILT, "transaction_id": ""}]
        )


def heirs_of_superseded_prefix(session: Connection, bucket_id: str, prefix: str) -> tuple[str, ...]:
    """Return, in order, the stored ids that carry a superseded id starting with the non-empty ``prefix``."""
    statement = (
        select(_LINEAGE.c.transaction_id)
        .where(
            _LINEAGE.c.bucket_id == bucket_id,
            _LINEAGE.c.superseded_transaction_id >= prefix,
            _LINEAGE.c.superseded_transaction_id < f"{prefix}g",
        )
        .distinct()
        .order_by(_LINEAGE.c.transaction_id)
    )
    return tuple(str(transaction_id) for transaction_id in session.execute(statement).scalars())


def indexed_transaction_count(session: Connection, bucket_id: str) -> int:
    """Return how many index rows ``bucket_id`` holds, counted row by row."""
    return int(session.execute(select(func.count(_INDEX.c.id)).where(_INDEX.c.bucket_id == bucket_id)).scalar_one())


def day_counted_transaction_count(session: Connection, bucket_id: str) -> int:
    """Return how many transactions the bucket's per-day counts add up to."""
    total = session.execute(select(func.sum(_DAYS.c.row_count)).where(_DAYS.c.bucket_id == bucket_id)).scalar_one()
    return int(total or 0)


def tallied_filing_years(session: Connection, bucket_id: str, *, lifecycle_state: str) -> tuple[int, ...]:
    """Return the filing years of the bucket's tallied rows in ``lifecycle_state``, ascending; nothing is decrypted."""
    rows = session.execute(
        select(_TALLY.c.filing_date)
        .where(
            _whole_bucket(bucket_id),
            _TALLY.c.transaction_id != _TALLY_BUILT,
            _TALLY.c.lifecycle_state == lifecycle_state,
        )
        .distinct()
    ).all()
    return tuple(sorted({int(filing_date.year) for (filing_date,) in rows}))


def filed_day_counts(session: Connection, bucket_id: str, start: date | None, end: date | None) -> dict[date, int]:
    """Return how many rows are filed on each day of ``[start, end]``, from the per-day counts."""
    scope = [_DAYS.c.bucket_id == bucket_id]
    if start is not None:
        scope.append(_DAYS.c.filing_date >= start)
    if end is not None:
        scope.append(_DAYS.c.filing_date <= end)
    rows = session.execute(select(_DAYS.c.filing_date, _DAYS.c.row_count).where(*scope)).all()
    return {filing_date: int(row_count) for filing_date, row_count in rows if row_count}


def filing_dates_of(session: Connection, bucket_id: str, transaction_ids: Sequence[str]) -> dict[str, date]:
    """Return the indexed filing date of each of ``transaction_ids`` the bucket holds."""
    named = sorted(set(transaction_ids))
    found: dict[str, date] = {}
    for offset in range(0, len(named), OBJECT_KEY_SELECT_CHUNK):
        rows = session.execute(
            select(_INDEX.c.transaction_id, _INDEX.c.filing_date).where(
                _INDEX.c.bucket_id == bucket_id,
                _INDEX.c.transaction_id.in_(named[offset : offset + OBJECT_KEY_SELECT_CHUNK]),
            )
        ).all()
        found.update((str(transaction_id), filing_date) for transaction_id, filing_date in rows)
    return found


def bucket_holds_transactions(session: Connection, bucket_id: str) -> bool:
    """Return whether ``bucket_id`` holds at least one transaction."""
    return session.execute(select(_INDEX.c.id).where(_INDEX.c.bucket_id == bucket_id).limit(1)).first() is not None


def indexed_ids_in_filing_window(session: Connection, bucket_id: str, start: date, end: date) -> set[str]:
    """Return the ids whose filing date lies in ``[start, end]``."""
    return set(
        session.execute(
            select(_INDEX.c.transaction_id).where(
                _INDEX.c.bucket_id == bucket_id,
                _INDEX.c.filing_date >= start,
                _INDEX.c.filing_date <= end,
            )
        ).scalars()
    )


def filing_date_page(
    session: Connection,
    bucket_id: str,
    start: date,
    end: date,
    *,
    descending: bool,
    after: tuple[date, str] | None,
    limit: int,
) -> tuple[list[tuple[str, date]], int]:
    """Return up to ``limit`` ``(transaction id, filing date)`` of a filing-date window, and the window's row count.

    Rows are ordered by filing date (descending when asked) and then by
    transaction id, and start strictly after ``after``, the position of the
    last row a caller already holds. The page is one range read of the index
    and the count one sum of the window's per-day counts, so neither walks
    the rows before the page.
    """
    total = session.execute(
        select(func.coalesce(func.sum(_DAYS.c.row_count), 0)).where(
            _DAYS.c.bucket_id == bucket_id, _DAYS.c.filing_date >= start, _DAYS.c.filing_date <= end
        )
    ).scalar_one()
    statement = select(_INDEX.c.transaction_id, _INDEX.c.filing_date).where(
        _INDEX.c.bucket_id == bucket_id, _INDEX.c.filing_date >= start, _INDEX.c.filing_date <= end
    )
    if after is not None:
        after_date, after_id = after
        later_day = _INDEX.c.filing_date < after_date if descending else _INDEX.c.filing_date > after_date
        statement = statement.where(
            or_(later_day, and_(_INDEX.c.filing_date == after_date, _INDEX.c.transaction_id > after_id))
        )
    rows = session.execute(
        statement.order_by(
            _INDEX.c.filing_date.desc() if descending else _INDEX.c.filing_date.asc(), _INDEX.c.transaction_id.asc()
        ).limit(max(0, limit))
    ).all()
    return [(str(transaction_id), filing_date) for transaction_id, filing_date in rows], int(total)


def transaction_ids_for_provider_id(session: Connection, bucket_id: str, provider_transaction_id: str) -> list[str]:
    """Return the ids of the rows whose provider-id digest matches, by one index probe."""
    return list(
        session.execute(
            select(_INDEX.c.transaction_id).where(
                _INDEX.c.bucket_id == bucket_id,
                _INDEX.c.provider_key == provider_lookup_plaintext(bucket_id, provider_transaction_id),
            )
        ).scalars()
    )


def _adjust_day_counts(session: Connection, bucket_id: str, deltas: Counter[date]) -> None:
    rows = [
        {"bucket_id": bucket_id, "filing_date": filing_date, "row_count": delta}
        for filing_date, delta in sorted(deltas.items())
        if delta
    ]
    if rows:
        # One statement for every day the batch touches: a day already counted is adjusted, a new one starts.
        upsert = sqlite_insert(_DAYS)
        session.execute(
            upsert.on_conflict_do_update(
                index_elements=[_DAYS.c.bucket_id, _DAYS.c.filing_date],
                set_={"row_count": _DAYS.c.row_count + upsert.excluded.row_count},
            ),
            rows,
        )


def delete_index_rows(session: Connection, bucket_id: str, transaction_ids: Sequence[str]) -> int:
    """Remove the index rows of ``transaction_ids`` and return how many members were removed."""
    removed: Counter[date] = Counter()
    for start in range(0, len(transaction_ids), OBJECT_KEY_SELECT_CHUNK):
        scope = (
            _INDEX.c.bucket_id == bucket_id,
            _INDEX.c.transaction_id.in_(transaction_ids[start : start + OBJECT_KEY_SELECT_CHUNK]),
        )
        for filing_date in session.execute(select(_INDEX.c.filing_date).where(*scope)).scalars():
            removed[filing_date] -= 1
        session.execute(delete(_INDEX).where(*scope))
        session.execute(
            delete(_LINEAGE).where(
                _LINEAGE.c.bucket_id == bucket_id,
                _LINEAGE.c.transaction_id.in_(transaction_ids[start : start + OBJECT_KEY_SELECT_CHUNK]),
            )
        )
        session.execute(
            delete(_FACETS).where(
                _FACETS.c.bucket_id == bucket_id,
                _FACETS.c.transaction_id.in_(transaction_ids[start : start + OBJECT_KEY_SELECT_CHUNK]),
            )
        )
        session.execute(
            delete(_TALLY).where(
                _TALLY.c.bucket_id == bucket_id,
                _TALLY.c.transaction_id.in_(transaction_ids[start : start + OBJECT_KEY_SELECT_CHUNK]),
            )
        )
        session.execute(
            delete(_DATED).where(
                _DATED.c.bucket_id == bucket_id,
                _DATED.c.transaction_id.in_(transaction_ids[start : start + OBJECT_KEY_SELECT_CHUNK]),
            )
        )
    _adjust_day_counts(session, bucket_id, removed)
    return -sum(removed.values())


def insert_index_rows(
    session: Connection, bucket_id: str, transactions: Iterable[Transaction], *, authority: GovernedFactSource
) -> None:
    """Add the index rows of ``transactions``; a row already indexed violates the identity constraint."""
    rows: list[dict[str, object]] = []
    added: Counter[date] = Counter()
    indexed = tuple(transactions)
    provider_keys = HashedLookup.compute_many(
        provider_lookup_plaintext(bucket_id, transaction.raw.provider_transaction_id) for transaction in indexed
    )
    filed: list[tuple[Transaction, date]] = []
    for transaction in indexed:
        dates = IndexedTransactionDates.for_transaction(transaction, authority=authority)
        filed.append((transaction, dates.filing_date))
        rows.append(
            {
                "bucket_id": bucket_id,
                "transaction_id": transaction.transaction_id,
                "filing_date": dates.filing_date,
                "eligible_from": dates.eligible_from,
                "eligible_to": dates.eligible_to,
                "provider_key": provider_keys[
                    provider_lookup_plaintext(bucket_id, transaction.raw.provider_transaction_id)
                ],
            }
        )
        added[dates.filing_date] += 1
    if rows:
        session.execute(insert(_INDEX), rows)
        _adjust_day_counts(session, bucket_id, added)
        _insert_lineage_rows(session, _lineage_rows(bucket_id, indexed))
        _insert_facet_rows(session, _facet_rows(bucket_id, filed))
        _insert_tally_rows(session, _tally_rows(bucket_id, filed))
        _insert_dated_fact_rows(session, _dated_fact_rows(bucket_id, indexed))


def replace_index_rows(
    session: Connection,
    bucket_id: str,
    *,
    removed_ids: Iterable[str],
    transactions: Sequence[Transaction],
    authority: GovernedFactSource,
) -> None:
    """Drop the index rows of ``removed_ids`` and write those of ``transactions`` afresh."""
    stale = sorted({*removed_ids, *(transaction.transaction_id for transaction in transactions)})
    delete_index_rows(session, bucket_id, stale)
    insert_index_rows(session, bucket_id, transactions, authority=authority)


def rewrite_bucket_index(
    session: Connection, bucket_id: str, transactions: Sequence[Transaction], *, authority: GovernedFactSource
) -> None:
    """Make the bucket's index and day counts exactly those of ``transactions``, whatever was there."""
    session.execute(delete(_INDEX).where(_INDEX.c.bucket_id == bucket_id))
    session.execute(delete(_DAYS).where(_DAYS.c.bucket_id == bucket_id))
    session.execute(delete(_LINEAGE).where(_LINEAGE.c.bucket_id == bucket_id))
    session.execute(delete(_FACETS).where(_FACETS.c.bucket_id == bucket_id))
    session.execute(delete(_TALLY).where(_TALLY.c.bucket_id == bucket_id))
    session.execute(delete(_DATED).where(_DATED.c.bucket_id == bucket_id))
    insert_index_rows(session, bucket_id, transactions, authority=authority)
    # Every row of the bucket was just indexed, so its lineage, facets, tally and dated facts are complete.
    _insert_lineage_rows(
        session, [{"bucket_id": bucket_id, "superseded_transaction_id": _LINEAGE_BUILT, "transaction_id": ""}]
    )
    _insert_facet_rows(session, [_facets_built_row(bucket_id)])
    _insert_tally_rows(session, [_tally_built_row(bucket_id)])
    _insert_dated_fact_rows(session, [_dated_facts_built_row(bucket_id)])


def index_rows_unchanged(current: Transaction, replacement: Transaction, *, authority: GovernedFactSource) -> bool:
    """Determine whether an edit leaves the row's index entries intact."""
    return (
        current.transaction_id == replacement.transaction_id
        and current.raw.provider_transaction_id == replacement.raw.provider_transaction_id
        and IndexedTransactionDates.for_transaction(current, authority=authority)
        == IndexedTransactionDates.for_transaction(replacement, authority=authority)
        and {entry.previous_transaction_id for entry in current.edit_lineage}
        == {entry.previous_transaction_id for entry in replacement.edit_lineage}
        and transaction_facets(current) == transaction_facets(replacement)
        and transaction_state_key(current) == transaction_state_key(replacement)
        and transaction_dated_facts(current) == transaction_dated_facts(replacement)
    )


def membership_digest(transaction_ids: Iterable[str]) -> str:
    """Return the SHA-256 of the sorted transaction ids, for comparing two memberships."""
    return sha256_hex("\n".join(sorted(transaction_ids)).encode())
