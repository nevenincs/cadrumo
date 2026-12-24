"""What each row of a period yields on its own, kept per calendar month of filing dates.

A period's calculation and its readiness check decode every row the period
files and work out, row by row, what the row yields: the issues found on it,
the IVA it bears, the expense it deducts. Most of that depends on nothing but
the row, the period and the authority, so it is kept for the month the row is
filed in and served until a row of that month is written or anything else it
was derived from changes. A read then decodes only the months that moved and
the few rows whose outcome depends on something outside the row: the rows an
invoice concerns, and whatever else the kind reading them names.

What is kept is derived and can be derived again at any time: a kept month
that is missing, not current, unreadable or short of a row is derived again
and replaced, and a bucket whose months cannot say whether their rows moved
keeps nothing, so its reader reads every row as it would have. Every such
case is logged by kind and month. Nothing kept is ever served unless the
state it names is the state the read finds.

Each kind names its own derivation. The name moves whenever the kind would
derive something else from the same rows and inputs, which is what lets a
later build serve what an earlier one kept.

It works with :class:`Transaction`, :class:`TransactionCatalogue`, :class:`Invoice`.
"""

from __future__ import annotations

import zlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from pydantic import BaseModel, TypeAdapter, ValidationError

from ...core.errors.hierarchy import CadrumoError
from ...core.logging import get_logger
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import reading_derivations_of, validating_governed_facts
from ...domain.invoices.payment_matching import can_take_invoice
from ...domain.invoices.service import INVOICE_MATCH_TOLERANCE, invoice_settlement, invoice_settling_direction
from ...domain.transactions.dates import transaction_filing_date
from ...domain.transactions.enums import TransactionDirection
from ...domain.transactions.models import Transaction, TransactionCatalogue
from .month_results import (
    MonthResultStore,
    MonthStamp,
    current_month_results,
    keep_month_result,
    month_results_of,
    month_span,
)

if TYPE_CHECKING:
    from ...domain.invoices.models import Invoice
    from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol

_log = get_logger(__name__)


class KeptRowFacts(BaseModel):
    """What tells, without the row, whether a read of its period must decode it."""

    model_config = STRICT_FROZEN_CONFIG

    transaction_id: str
    filed: date
    #: The date and amount a note about the movement names it by.
    booked: date
    amount: Decimal
    #: The row cites an invoice, stored or not.
    citing: bool
    #: The direction, currency and amount of an open movement carrying its own IVA figures, which an
    #: invoice no movement is linked to may already declare.
    open_direction: TransactionDirection | None = None
    open_currency: str | None = None
    open_amount: Decimal | None = None

    @classmethod
    def of(cls, transaction: Transaction) -> KeptRowFacts:
        """Read the facts of ``transaction``."""
        citing = transaction.invoice_id is not None
        open_figured = (
            not citing
            and (transaction.taxable_base is not None or transaction.iva_amount is not None)
            and can_take_invoice(transaction)
        )
        return cls(
            transaction_id=transaction.transaction_id,
            filed=transaction_filing_date(transaction),
            booked=transaction.raw.booked_date,
            amount=transaction.raw.amount,
            citing=citing,
            open_direction=transaction.direction if open_figured else None,
            open_currency=transaction.raw.currency if open_figured else None,
            open_amount=transaction.raw.amount if open_figured else None,
        )


class KeptRow(Protocol):
    """One row of a kept month, of any kind."""

    @property
    def facts(self) -> KeptRowFacts:
        """What tells whether a read must decode the row."""
        ...


@dataclass(frozen=True, slots=True)
class PeriodKeptRows[RowT: KeptRow]:
    """A period's kept rows, with the rows of its window no kept month answers for."""

    #: Every row filed in a month of the period, by id.
    rows: Mapping[str, RowT]
    #: The ids a partition of the period puts in its window: a superset of the rows the period files.
    window_ids: frozenset[str]

    @property
    def strays(self) -> frozenset[str]:
        """The window's rows filed in no month of the period, which only a decode answers for."""
        return self.window_ids.difference(self.rows)

    def read_with_invoices(self, invoices: Sequence[Invoice], *, operation: PinnedAuthorityOperation) -> frozenset[str]:
        """Return the window's rows the period's invoice side reads, with the rows no kept month answers for.

        The invoice side reads the rows an invoice names, the rows citing one,
        and the open movements carrying their own IVA figures that an invoice
        no movement is linked to could settle for: it pairs such an invoice
        only with a movement of its flow and currency whose amount lies within
        the match tolerance of what the invoice settles for, so it finds
        nothing on any other movement. The answer depends on nothing a kind
        adds to its rows, so two kinds reading one period name the same rows.
        """
        named = {transaction_id for invoice in invoices for transaction_id in invoice.linked_transaction_ids}
        settlements: dict[tuple[TransactionDirection, str], list[Decimal]] = {}
        for invoice in invoices:
            if not invoice.linked_transaction_ids:
                settlements.setdefault((invoice_settling_direction(invoice.kind), invoice.currency), []).append(
                    invoice_settlement(invoice, authority=operation)
                )
        read = set(self.strays)
        for transaction_id in self.window_ids.intersection(self.rows):
            facts = self.rows[transaction_id].facts
            if facts.citing or transaction_id in named or _may_settle_an_unlinked_invoice(facts, settlements):
                read.add(transaction_id)
        return frozenset(read)


def _may_settle_an_unlinked_invoice(
    facts: KeptRowFacts, settlements: Mapping[tuple[TransactionDirection, str], list[Decimal]]
) -> bool:
    if facts.open_direction is None or facts.open_currency is None or facts.open_amount is None:
        return False
    amounts = settlements.get((facts.open_direction, facts.open_currency), [])
    amount = facts.open_amount
    return any(abs(amount - settlement) <= INVOICE_MATCH_TOLERANCE for settlement in amounts)


class KeptRowSubjects:
    """The date and amount of the kept rows one operation's reads were served, for the notes that name them.

    A note about a movement names it by its date and amount. A read served a
    month's kept rows holds both without the movement, so the operation that
    names its notes afterwards decodes only the movements no kept month told
    it of. They are held for the operation's reads alone and dropped with them.
    """

    __slots__ = ("_named",)

    def __init__(self) -> None:
        """Start with no row known."""
        self._named: dict[str, tuple[date, Decimal]] = {}

    def note(self, facts: KeptRowFacts) -> None:
        """Hold what ``facts`` names its row by."""
        self._named[facts.transaction_id] = (facts.booked, facts.amount)

    def of(self, transaction_id: str) -> tuple[date, Decimal] | None:
        """Return the booked date and amount of the row, or ``None`` when no kept month told of it."""
        return self._named.get(transaction_id)

    def forget(self) -> None:
        """Drop every row held."""
        self._named.clear()


@runtime_checkable
class KeepsRowSubjects(Protocol):
    """A movement reader serving one operation that holds what its kept rows are named by."""

    @property
    def row_subjects(self) -> KeptRowSubjects:
        """What the kept rows this reader's operation was served are named by."""
        ...


def row_subjects_of(reader: object) -> KeptRowSubjects | None:
    """Return what ``reader`` holds of its operation's kept rows, or ``None`` when it holds none."""
    return reader.row_subjects if isinstance(reader, KeepsRowSubjects) else None


class _ForgivingStore:
    """A bucket's kept month results, read and written so that neither can fail the read they serve.

    What is kept is derived. A kept result that cannot be read is derived
    again, and one that cannot be written is simply not kept; each is logged.
    """

    def __init__(self, store: MonthResultStore) -> None:
        self._store = store

    def month_stamps(self) -> Mapping[str, MonthStamp] | None:
        """Delegate the stamps, which the reader took before wrapping the store."""
        return self._store.month_stamps()

    def transaction_ids_filed_in(self, start: date, end: date) -> tuple[str, ...]:
        """Delegate the plain index read."""
        return self._store.transaction_ids_filed_in(start, end)

    def rows_filed_in(self, start: date, end: date) -> int:
        """Delegate the plain count."""
        return self._store.rows_filed_in(start, end)

    def filing_date_page(
        self, start: date, end: date, *, descending: bool, after: tuple[date, str] | None, limit: int
    ) -> tuple[list[tuple[str, date]], int]:
        """Delegate the plain page read."""
        return self._store.filing_date_page(start, end, descending=descending, after=after, limit=limit)

    def kept_results(self, kind: str, months: Iterable[str]) -> Mapping[str, bytes]:
        """Return what is kept of ``kind``, or nothing when the kept results cannot be read."""
        try:
            return self._store.kept_results(kind, months)
        except CadrumoError as exc:
            _log.warning(
                "kept ledger month results could not be read and are derived again kind=%s error=%s",
                kind,
                type(exc).__name__,
            )
            nothing: dict[str, bytes] = {}
            return nothing

    def keep_result(self, kind: str, month: str, payload: bytes) -> None:
        """Keep ``payload``, or log that it could not be kept."""
        try:
            self._store.keep_result(kind, month, payload)
        except CadrumoError as exc:
            _log.warning(
                "a derived ledger month result could not be kept kind=%s month=%s error=%s",
                kind,
                month,
                type(exc).__name__,
            )


def _month_stamps(store: MonthResultStore, *, kind: str) -> Mapping[str, MonthStamp] | None:
    try:
        return store.month_stamps()
    except CadrumoError as exc:
        _log.warning(
            "ledger month stamps could not be read, so every row is read kind=%s error=%s", kind, type(exc).__name__
        )
        return None


def period_kept_rows[RowT: KeptRow](
    repository: TransactionCatalogueRepositoryProtocol,
    period: Period,
    *,
    kind: str,
    inputs: str,
    derivation: str,
    rows: TypeAdapter[tuple[RowT, ...]],
    derive: Callable[[TransactionCatalogue], tuple[RowT, ...]],
    operation: PinnedAuthorityOperation,
) -> PeriodKeptRows[RowT] | None:
    """Return what every row filed in a month of ``period`` yields, deriving again only the months not current.

    Args:
        repository: The bucket's rows; a reader that reaches no kept month results keeps nothing.
        period: The period read, which has a date span.
        kind: The kind the months are kept as, naming the period's code beside what is derived.
        inputs: A digest of everything but a month's rows the kind derives from.
        derivation: The kind's derivation name, which moves whenever what it derives changes.
        rows: Reads and writes a month's rows.
        derive: Derives a month's rows from the rows it files.
        operation: The pinned authority the rows are decoded under.

    Returns:
        The period's kept rows, or ``None`` when nothing can be kept for this
        bucket, so the caller reads every row itself.
    """
    reached = month_results_of(repository)
    if reached is None or not period.has_date_span():
        return None
    stamps = _month_stamps(reached, kind=kind)
    if stamps is None:
        return None
    store = _ForgivingStore(reached)
    months = _months_of(period, stamps)
    derived: dict[str, tuple[RowT, ...]] = {}

    def derive_month(month: str) -> tuple[RowT, ...]:
        start, end = month_span(month)
        derived[month] = derive(repository.load_by_ids(store.transaction_ids_filed_in(start, end), operation=operation))
        return derived[month]

    def derive_payload(month: str) -> bytes:
        return zlib.compress(rows.dump_json(derive_month(month)), 1)

    kept: dict[str, RowT] = {}
    payloads = current_month_results(
        months, kind=kind, inputs=inputs, store=store, derive=derive_payload, derivation=derivation
    )
    with validating_governed_facts(operation):
        for month, payload in payloads.items():
            found = derived.get(month)
            if found is None:
                # The month's state names this generation and derivation, so its rows are read as kept.
                with reading_derivations_of(operation):
                    found = _read_month(payload, rows=rows)
                if found is None or len(found) != months[month].row_count:
                    _log.warning(
                        "a kept ledger month result could not be used and is derived again kind=%s month=%s reason=%s",
                        kind,
                        month,
                        "unreadable" if found is None else "row_count",
                    )
                    found = derive_month(month)
                    keep_month_result(
                        month,
                        months[month],
                        zlib.compress(rows.dump_json(found), 1),
                        kind=kind,
                        inputs=inputs,
                        store=store,
                        derivation=derivation,
                    )
            for row in found:
                kept[row.facts.transaction_id] = row
    subjects = row_subjects_of(repository)
    if subjects is not None:
        for row in kept.values():
            subjects.note(row.facts)
    window_ids = frozenset(
        repository.transaction_ids_in_window(period.start_date, period.end_date, operation=operation)
    )
    return PeriodKeptRows(rows=kept, window_ids=window_ids)


def _months_of(period: Period, stamps: Mapping[str, MonthStamp]) -> dict[str, MonthStamp]:
    """Return the stamped months any day of ``period`` falls in."""
    return {
        month: stamp
        for month, stamp in stamps.items()
        if period.start_date <= month_span(month)[1] and month_span(month)[0] <= period.end_date
    }


def prepare_period_kept_rows[RowT: KeptRow](
    repository: TransactionCatalogueRepositoryProtocol,
    period: Period,
    *,
    kind: str,
    inputs: str,
    derivation: str,
    rows: TypeAdapter[tuple[RowT, ...]],
    derive: Callable[[TransactionCatalogue], tuple[RowT, ...]],
    operation: PinnedAuthorityOperation,
    going_on: Callable[[], bool],
) -> bool:
    """Derive and keep, one month at a time, the months of ``period`` not current; whether none was left.

    This is what a session does ahead of the reads, so that the first of them
    after a start or a change of authority derives nothing inside its call.
    ``going_on`` is asked before each month and ends the preparation when it
    answers no. Nothing here is held while a read runs: a read finds the
    months kept so far current and derives the others itself, as
    :func:`period_kept_rows` does, and a month both derive is kept by
    whichever comes first. The arguments are those of :func:`period_kept_rows`.
    """
    reached = month_results_of(repository)
    if reached is None or not period.has_date_span():
        return True
    stamps = _month_stamps(reached, kind=kind)
    if stamps is None:
        return True
    store = _ForgivingStore(reached)

    def derive_payload(month: str) -> bytes:
        start, end = month_span(month)
        filed = repository.load_by_ids(store.transaction_ids_filed_in(start, end), operation=operation)
        return zlib.compress(rows.dump_json(derive(filed)), 1)

    months = _months_of(period, stamps)
    for month in sorted(months):
        if not going_on():
            return False
        current_month_results(
            {month: months[month]}, kind=kind, inputs=inputs, store=store, derive=derive_payload, derivation=derivation
        )
    return True


def _read_month[RowT](payload: bytes, *, rows: TypeAdapter[tuple[RowT, ...]]) -> tuple[RowT, ...] | None:
    """Return the rows ``payload`` holds, or ``None`` when this code cannot read them."""
    try:
        return rows.validate_json(zlib.decompress(payload))
    except (zlib.error, ValidationError, CadrumoError):
        return None


__all__ = [
    "KeepsRowSubjects",
    "KeptRow",
    "KeptRowFacts",
    "KeptRowSubjects",
    "PeriodKeptRows",
    "period_kept_rows",
    "prepare_period_kept_rows",
    "row_subjects_of",
]
