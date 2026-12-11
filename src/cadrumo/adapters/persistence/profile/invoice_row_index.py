"""Index rows of the invoice catalogue: which invoices a profile's store holds, and when each was issued.

The encrypted invoice rows cannot be searched, so every write that adds or
removes an invoice also writes, in the same SQL transaction, one
``invoice_index`` row. Membership, the id lookup and a page by issue date are
then index reads whose cost does not depend on how many invoices are stored.

It works with :class:`Invoice`.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date
from typing import TYPE_CHECKING

from sqlalchemy import delete, func, insert, select

from ....core.hashing import sha256_hex
from ....domain.invoices.models import Invoice
from ..storage.sql.tables import invoice_index_table

if TYPE_CHECKING:  # pragma: no cover — import-cycle guard
    from sqlalchemy import Connection

#: Ids per ``IN (...)`` slice, well under SQLite's bound-variable ceiling.
_ID_CHUNK = 500

_INDEX = invoice_index_table


def store_holds_invoices(session: Connection) -> bool:
    """Return whether the store holds any indexed invoice."""
    return session.execute(select(_INDEX.c.id).limit(1)).first() is not None


def indexed_invoice_ids(session: Connection) -> tuple[str, ...]:
    """Return every stored invoice id, in the order the invoices were added."""
    statement = select(_INDEX.c.invoice_id).order_by(_INDEX.c.id)
    return tuple(str(invoice_id) for invoice_id in session.execute(statement).scalars())


def indexed_invoice_count(session: Connection) -> int:
    """Return how many invoices the store holds."""
    return int(session.execute(select(func.count()).select_from(_INDEX)).scalar_one())


def indexed_invoice_ids_with_prefix(session: Connection, prefix: str) -> tuple[str, ...]:
    """Return, in order, the stored invoice ids that start with the lowercase-hex ``prefix``.

    The ids are lowercase hex, so the ids sharing a prefix are one contiguous
    range of the id index: from the prefix itself up to, and not including,
    the prefix followed by the first character after ``f``.
    """
    statement = select(_INDEX.c.invoice_id).order_by(_INDEX.c.invoice_id)
    if prefix:
        statement = statement.where(_INDEX.c.invoice_id >= prefix, _INDEX.c.invoice_id < f"{prefix}g")
    # The range is an index seek; the test keeps a prefix that is not lowercase hex from matching beyond itself.
    return tuple(
        invoice_id
        for invoice_id in (str(value) for value in session.execute(statement).scalars())
        if invoice_id.startswith(prefix)
    )


def invoice_id_page(
    session: Connection,
    *,
    limit: int,
    after: tuple[date, str] | None = None,
    issued_from: date | None = None,
    issued_to: date | None = None,
) -> tuple[tuple[date, str], ...]:
    """Return up to ``limit`` ``(issue date, invoice id)`` pairs, newest first, after the ``after`` pair.

    The order is the issue date descending and then the id descending, which
    is total, so the last pair of one page is the ``after`` of the next.
    ``issued_from`` and ``issued_to`` bound the issue dates, both included.
    """
    statement = select(_INDEX.c.issued_at, _INDEX.c.invoice_id)
    if issued_from is not None:
        statement = statement.where(_INDEX.c.issued_at >= issued_from)
    if issued_to is not None:
        statement = statement.where(_INDEX.c.issued_at <= issued_to)
    if after is not None:
        issued_at, invoice_id = after
        statement = statement.where(
            (_INDEX.c.issued_at < issued_at) | ((_INDEX.c.issued_at == issued_at) & (_INDEX.c.invoice_id < invoice_id))
        )
    statement = statement.order_by(_INDEX.c.issued_at.desc(), _INDEX.c.invoice_id.desc()).limit(limit)
    page: list[tuple[date, str]] = []
    for issued_at, invoice_id in session.execute(statement):
        if not isinstance(issued_at, date):
            raise TypeError("an invoice index row carries no issue date")
        page.append((issued_at, str(invoice_id)))
    return tuple(page)


def insert_invoice_index_rows(session: Connection, invoices: Iterable[Invoice]) -> None:
    """Index ``invoices``; an id the store already holds violates the index identity."""
    rows = [{"invoice_id": invoice.invoice_id, "issued_at": invoice.issued_at} for invoice in invoices]
    if rows:
        session.execute(insert(_INDEX), rows)


def delete_invoice_index_rows(session: Connection, invoice_ids: Sequence[str]) -> int:
    """Remove the index rows of ``invoice_ids`` and return how many there were."""
    removed = 0
    for start in range(0, len(invoice_ids), _ID_CHUNK):
        chunk = invoice_ids[start : start + _ID_CHUNK]
        removed += session.execute(delete(_INDEX).where(_INDEX.c.invoice_id.in_(chunk))).rowcount
    return removed


def invoice_membership_digest(invoice_ids: Iterable[str]) -> str:
    """Return the digest of a set of invoice ids, independent of their order."""
    return sha256_hex("\n".join(sorted(invoice_ids)).encode("ascii"))
