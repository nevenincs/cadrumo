"""A date-ordered ledger page served from what each month's rows were last listed as.

A page of the unfiltered listing decodes each of its rows to say the same
facts about it every time. Each row's listed facts are kept per calendar month
of filing dates, in the language asked for, and read again only for a month
one of whose rows was written. A movement that names an invoice, or that an
invoice names, is listed from the invoices; those rows of the page are read
and listed at every page with the invoices as they are now. The page is the
one the listing gives from the rows themselves.

A selection the filing-date index alone cannot place, a ledger whose month
records do not hold every stored row and a page whose kept rows differ from
the index are not served here; the listing then reads the rows. Nor is a page
that takes a small share of its months: what is kept is read a whole month at
a time, so such a page costs less read from its own rows, and a write to its
month would otherwise have the next small page list the whole month again.

It works with :class:`LedgerTransactionReviewProjection`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from typing import TYPE_CHECKING, Final

from pydantic import TypeAdapter, ValidationError

from ...core.external_constants import OutputLanguage
from ...core.hashing import content_hash_hex
from ...domain.transactions.dates import transaction_filing_date
from ...domain.transactions.models import Transaction
from ..operations.page_contract import PageSortKey
from .actions_common import resolve_transaction_repository
from .list_query import LedgerTransactionListQuery, plain_date_window
from .month_results import MonthResultStore, current_month_results, month_span
from .transaction_projection import LedgerTransactionReviewProjection

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from .read_ports import LedgerReadPorts

#: Names what a kept month holds, so a change to it reads every kept month as stale.
_KEPT_FORM = "1"
#: A page is served from kept months when it takes at least one row in this many of the months it touches.
_LEAST_SHARE: Final = 4
_ROWS: Final = TypeAdapter(tuple[LedgerTransactionReviewProjection, ...])

#: Lists movements: with the invoices that concern them read when the flag is set, as concerned by none otherwise.
type ListedRows = Callable[[Sequence[Transaction], bool], tuple[LedgerTransactionReviewProjection, ...]]

#: One kept row: its filing date, whether it names an invoice, and its listed facts as served JSON.
type _KeptRow = tuple[date, bool, bytes]


def _month_of(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def _kept_rows(payload: bytes) -> dict[str, _KeptRow] | None:
    """Return the rows ``payload`` holds by id, or ``None`` when this code cannot read it."""
    rows: dict[str, _KeptRow] = {}
    try:
        for line in payload.split(b"\n") if payload else ():
            transaction_id, filed, linked, facts = line.split(b"\t", 3)
            rows[transaction_id.decode("ascii")] = (date.fromisoformat(filed.decode("ascii")), linked == b"1", facts)
    except ValueError:
        return None
    return rows


def listed_page_from_months(
    query: LedgerTransactionListQuery,
    *,
    bucket_id: str,
    ports: LedgerReadPorts,
    store: MonthResultStore | None,
    language: OutputLanguage,
    list_rows: ListedRows,
    operation: PinnedAuthorityOperation,
) -> tuple[tuple[LedgerTransactionReviewProjection, ...], int, PageSortKey | None] | None:
    """Return a plain date-ordered page's rows, the selection's size and where the next page starts.

    ``list_rows`` lists movements in ``language``: as movements no invoice
    concerns when told so, and otherwise with the invoices read for them.

    ``None`` when the selection is not one the filing-date index alone places,
    when no store is bound or its months do not hold every stored row, when the
    page takes a small share of its months, or when what is kept disagrees with
    the index; the caller then lists the rows.
    """
    window = plain_date_window(query)
    if store is None or window is None:
        return None
    start, end, descending, after = window
    selected, total = store.filing_date_page(start, end, descending=descending, after=after, limit=query.limit + 1)
    page = selected[: query.limit]
    wanted = {_month_of(filed) for _, filed in page}
    if wanted and len(page) * _LEAST_SHARE < store.rows_filed_in(
        month_span(min(wanted))[0], month_span(max(wanted))[1]
    ):
        return None
    stamps = store.month_stamps()
    if stamps is None or not wanted <= stamps.keys():
        return None
    repository = resolve_transaction_repository(bucket_id=bucket_id, repository=ports.transaction_repository)

    def derive(month: str) -> bytes:
        first, last = month_span(month)
        rows = tuple(repository.load_for_date_range(first, last, operation=operation).values())
        listed = list_rows(rows, False)
        # Served JSON escapes every control character, so a tab or a line end never falls inside the facts.
        return b"\n".join(
            b"\t".join(
                (
                    row.transaction_id.encode("ascii"),
                    transaction_filing_date(row).isoformat().encode("ascii"),
                    b"1" if row.invoice_id is not None else b"0",
                    facts.model_dump_json().encode("utf-8"),
                )
            )
            for row, facts in zip(rows, listed, strict=True)
        )

    months: dict[str, Mapping[str, _KeptRow]] = {}
    for month, payload in current_month_results(
        {month: stamps[month] for month in wanted},
        kind=f"list-{language.value}",
        inputs=content_hash_hex({"form": _KEPT_FORM, "authority": operation.generation.logical_generation}),
        store=store,
        derive=derive,
    ).items():
        rows = _kept_rows(payload)
        if rows is None:
            return None
        months[month] = rows
    kept: list[_KeptRow] = []
    for transaction_id, filed in page:
        row = months[_month_of(filed)].get(transaction_id)
        if row is None or row[0] != filed:
            return None
        kept.append(row)
    identities = tuple(transaction_id for transaction_id, _ in page)
    cited = (
        ports.invoice_repository.invoice_ids_citing_transactions(identities)
        if identities
        else dict[str, tuple[str, ...]]()
    )
    with_invoices = {
        transaction_id
        for transaction_id, row in zip(identities, kept, strict=True)
        if row[1] or len(cited.get(transaction_id, ())) > 0
    }
    as_now: dict[str, LedgerTransactionReviewProjection] = {}
    if with_invoices:
        movements = tuple(repository.load_by_ids(sorted(with_invoices), operation=operation).values())
        if {movement.transaction_id for movement in movements} != with_invoices:
            return None
        listed = list_rows(movements, True)
        as_now = {movement.transaction_id: facts for movement, facts in zip(movements, listed, strict=True)}
    try:
        unlinked = iter(
            _ROWS.validate_json(
                b"["
                + b",".join(
                    row[2] for transaction_id, row in zip(identities, kept, strict=True) if transaction_id not in as_now
                )
                + b"]"
            )
        )
    except ValidationError:
        return None
    items = tuple(as_now.get(transaction_id) or next(unlinked) for transaction_id in identities)
    next_after: PageSortKey | None = (
        (page[-1][1].isoformat(), page[-1][0]) if len(selected) > query.limit and page else None
    )
    return items, total, next_after


__all__ = ["ListedRows", "listed_page_from_months"]
