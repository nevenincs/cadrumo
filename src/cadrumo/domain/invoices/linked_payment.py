"""How far the movements linked to an invoice pay it, and the payment status that supports.

A link names a movement as the invoice's payment evidence. This module reads
the links and says what they cover, and the status that coverage supports where
the stored one says less. :func:`supported_payment_status` is the status an
invoice has: a link records it on the invoice it links, and a read serves it, so
an invoice whose links or movements changed without a link being made is not
shown unpaid. Nothing here lowers a stored status.

A linked movement counts toward the coverage when it flows the way the invoice
is settled and still carries its own amount; a split parent passed its amount
to its parts. Each uncounted movement says why.

One movement may pay several invoices, and one invoice may be paid by several
movements. The invoices and movements joined by links form one payment group,
and the group's cash is shared among its invoices, oldest invoice first, each up
to what it leaves to be paid; whatever is left over lands on the newest. Cash
that settles the whole group within the link tolerance of each invoice settles
each invoice whole, so cent rounding across a shared payment is no overpayment.

Figures meet in the invoice's own currency when every movement and invoice of
the group is stated in it. Otherwise they meet in EUR: each movement at its own
EUR value and each invoice at the rate stamped on it. Those are two conversions
of one payment at two dates, so what separates them is an exchange difference,
never a part payment or an overpayment (LIVA art. 79.Once fixes the base of an
operation stated in foreign currency at the rate of its devengo). EUR cash that
falls short of the invoice reads as a part payment unless the person stated the
invoice paid, in which case the shortfall is the exchange loss. A movement with
no EUR value has nothing to add across currencies and is named uncounted.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Literal, override

from ...core.external_constants import DEFAULT_CURRENCY
from ..transactions.enums import TransactionLifecycleState
from ..transactions.models import Transaction
from .enums import PaymentStatus, advance_payment_received_role
from .models import Invoice
from .service import INVOICE_MATCH_TOLERANCE, invoice_settlement, invoice_settlement_eur, invoice_settling_direction

if TYPE_CHECKING:
    from ..calculations.registry.governed_fact_scope import GovernedFactSource

type PaymentCoverage = Literal["none", "partial", "whole", "exceeds"]
"""What the counted movements pay: nothing, part, all within the link tolerance, or more."""

type UncountedCause = Literal["direction", "currency", "split"]
"""Why a linked movement adds nothing to the coverage."""

#: The stored statuses a coverage may offer to replace. A cancelled invoice is
#: never offered a payment status, and a status the person already set to the
#: one the coverage supports is not offered again.
_PARTIAL_REPLACES = frozenset({PaymentStatus.PENDING, PaymentStatus.OVERDUE})
_WHOLE_REPLACES = frozenset({PaymentStatus.PENDING, PaymentStatus.OVERDUE, PaymentStatus.PARTIALLY_PAID})


@dataclass(frozen=True, slots=True)
class LinkedMovement:
    """One movement linked to the invoice, and whether its amount counts toward the coverage."""

    transaction: Transaction
    uncounted: UncountedCause | None


@dataclass(frozen=True, slots=True)
class LinkedPayment:
    """What the linked movements pay of one invoice."""

    #: What the invoice leaves to be paid: its total less any retención withheld,
    #: in the invoice's currency, or in EUR when :attr:`in_eur`.
    settlement: Decimal
    #: The invoice's share of its payment group's counted cash, stated as :attr:`settlement` is.
    covered: Decimal
    coverage: PaymentCoverage
    #: The payment status the coverage supports and the stored status does not state.
    offer: PaymentStatus | None
    #: Every linked movement found, oldest first.
    movements: tuple[LinkedMovement, ...]
    #: Linked ids no stored movement carries.
    missing: tuple[str, ...]
    #: Whether the figures meet in EUR because a movement is in another currency than its invoice.
    in_eur: bool = False
    #: The movements' EUR value less the invoice's at its stamped rate, when the
    #: coverage is whole across currencies: a gain when positive, a loss when negative.
    exchange_difference_eur: Decimal | None = None
    #: The other invoices sharing a movement with this one, by id.
    shared_with: tuple[str, ...] = ()


class LinkedMovements(Mapping[str, Transaction]):
    """Movements by id, with the ids of those naming each invoice read in one pass.

    A reader judging many invoices against one set of movements wraps it once,
    so finding the movements that name an invoice does not walk every movement
    again for each invoice. Iteration keeps the order of the wrapped mapping.
    """

    __slots__ = ("_naming", "_rows")

    def __init__(self, rows: Mapping[str, Transaction]) -> None:
        """Index ``rows`` by the invoice each names, in their own order."""
        self._rows = rows
        naming: dict[str, list[str]] = {}
        for transaction_id, transaction in rows.items():
            if transaction.invoice_id is not None:
                naming.setdefault(transaction.invoice_id, []).append(transaction_id)
        self._naming = {invoice_id: tuple(ids) for invoice_id, ids in naming.items()}

    @override
    def __getitem__(self, transaction_id: str) -> Transaction:
        """Return the movement with this id."""
        return self._rows[transaction_id]

    @override
    def __iter__(self) -> Iterator[str]:
        """Iterate the movement ids in the wrapped mapping's order."""
        return iter(self._rows)

    @override
    def __len__(self) -> int:
        """Return how many movements are held."""
        return len(self._rows)

    def naming(self, invoice_id: str) -> tuple[str, ...]:
        """Return the ids of the movements whose own ``invoice_id`` is ``invoice_id``, in order."""
        return self._naming.get(invoice_id, ())


def _indexed(transactions: Mapping[str, Transaction]) -> LinkedMovements:
    return transactions if isinstance(transactions, LinkedMovements) else LinkedMovements(transactions)


def _linked_ids(invoice: Invoice, transactions: LinkedMovements) -> list[str]:
    """Return the ids linked to ``invoice`` by either record: its own list, then the movements naming it."""
    linked = dict.fromkeys(invoice.linked_transaction_ids)
    for transaction_id in transactions.naming(invoice.invoice_id):
        linked.setdefault(transaction_id)
    return list(linked)


def _direction_or_split(transaction: Transaction, invoice: Invoice) -> UncountedCause | None:
    if transaction.direction is not invoice_settling_direction(invoice.kind):
        return "direction"
    if transaction.lifecycle_state is TransactionLifecycleState.SPLIT:
        return "split"
    return None


def _eur_value(transaction: Transaction) -> Decimal | None:
    if transaction.raw.currency == DEFAULT_CURRENCY:
        return transaction.raw.amount
    return transaction.value_in_eur


def _coverage(covered: Decimal, settlement: Decimal) -> PaymentCoverage:
    if covered <= 0:
        return "none"
    if covered < settlement - INVOICE_MATCH_TOLERANCE:
        return "partial"
    if covered > settlement + INVOICE_MATCH_TOLERANCE:
        return "exceeds"
    return "whole"


def _offer(coverage: PaymentCoverage, stored: PaymentStatus) -> PaymentStatus | None:
    if coverage == "partial" and stored in _PARTIAL_REPLACES:
        return PaymentStatus.PARTIALLY_PAID
    if coverage in ("whole", "exceeds") and stored in _WHOLE_REPLACES:
        return PaymentStatus.PAID
    return None


@dataclass(frozen=True, slots=True)
class _Group:
    """The invoices joined by links to one invoice, and the movements they count."""

    invoices: tuple[Invoice, ...]
    counted: dict[str, Transaction]


def _payment_group(invoice: Invoice, transactions: LinkedMovements, sharing: Mapping[str, Invoice]) -> _Group:
    """Follow links from ``invoice`` through its movements to every invoice ``sharing`` holds that cites one."""
    # ``invoice`` is seen from the start, so ``sharing`` is scanned as it stands rather than copied per invoice.
    candidates = sharing
    seen = {invoice.invoice_id: invoice}
    counted: dict[str, Transaction] = {}
    pending = [invoice]
    while pending:
        current = pending.pop()
        for transaction_id in _linked_ids(current, transactions):
            movement = transactions.get(transaction_id)
            if movement is None or _direction_or_split(movement, current) is not None:
                continue
            counted[transaction_id] = movement
            for other in candidates.values():
                if other.invoice_id in seen:
                    continue
                if transaction_id in other.linked_transaction_ids or movement.invoice_id == other.invoice_id:
                    seen[other.invoice_id] = other
                    pending.append(other)
    ordered = tuple(sorted(seen.values(), key=lambda each: (each.issued_at, each.invoice_id)))
    return _Group(invoices=ordered, counted=counted)


@dataclass(frozen=True, slots=True)
class _Figures:
    """A group's cash and each invoice's settlement, stated in one currency."""

    cash: Decimal
    owed: dict[str, Decimal]
    in_eur: bool


def _figures(group: _Group, *, authority: GovernedFactSource) -> _Figures | None:
    """Put the group's cash and settlements in one currency, or ``None`` when no conversion is stated."""
    currencies = {each.currency for each in group.invoices}
    movement_currencies = {movement.raw.currency for movement in group.counted.values()}
    if len(currencies) == 1 and movement_currencies <= currencies:
        return _Figures(
            cash=sum((movement.raw.amount for movement in group.counted.values()), Decimal(0)),
            owed={each.invoice_id: invoice_settlement(each, authority=authority) for each in group.invoices},
            in_eur=False,
        )
    owed: dict[str, Decimal] = {}
    for each in group.invoices:
        settled_eur = (
            invoice_settlement(each, authority=authority)
            if each.currency == DEFAULT_CURRENCY
            else invoice_settlement_eur(each, authority=authority)
        )
        if settled_eur is None:
            return None
        owed[each.invoice_id] = settled_eur
    cash = Decimal(0)
    for movement in group.counted.values():
        value = _eur_value(movement)
        if value is None:
            return None
        cash += value
    return _Figures(cash=cash, owed=owed, in_eur=True)


def _share(invoice_id: str, group: _Group, figures: _Figures) -> Decimal:
    """Return ``invoice_id``'s share of the group's cash: oldest invoice first, the rest on the newest."""
    if len(group.invoices) == 1:
        return figures.cash
    total = sum(figures.owed.values(), Decimal(0))
    if abs(figures.cash - total) <= INVOICE_MATCH_TOLERANCE * len(group.invoices):
        return figures.owed[invoice_id]
    remaining = figures.cash
    for position, each in enumerate(group.invoices):
        last = position == len(group.invoices) - 1
        share = remaining if last else max(min(remaining, figures.owed[each.invoice_id]), Decimal(0))
        if each.invoice_id == invoice_id:
            return share
        remaining -= share
    return Decimal(0)


def _judged(
    invoice: Invoice, covered: Decimal, settlement: Decimal, *, in_eur: bool
) -> tuple[PaymentCoverage, Decimal | None]:
    """Return the coverage and, across currencies, the exchange difference of a whole coverage."""
    if not in_eur:
        return _coverage(covered, settlement), None
    if covered <= 0:
        return "none", None
    if covered >= settlement - INVOICE_MATCH_TOLERANCE or invoice.payment_status is PaymentStatus.PAID:
        return "whole", covered - settlement
    return "partial", None


def linked_payment(
    invoice: Invoice,
    transactions: Mapping[str, Transaction],
    *,
    authority: GovernedFactSource,
    sharing: Mapping[str, Invoice] | None = None,
) -> LinkedPayment:
    """Read what the movements linked to ``invoice`` pay of it.

    A link is one fact held by either record: the invoice's
    ``linked_transaction_ids`` or a movement's own ``invoice_id``. Both are
    read, so a link only one side records still counts. ``sharing`` holds the
    other invoices that may cite the same movements, and ``transactions`` their
    movements too, so a payment shared among invoices is shared out rather than
    counted whole against each. Wrapping ``transactions`` in
    :class:`LinkedMovements` once lets many invoices be read against it.
    """
    transactions = _indexed(transactions)
    linked = _linked_ids(invoice, transactions)
    found = sorted(
        (transactions[transaction_id] for transaction_id in linked if transaction_id in transactions),
        key=lambda transaction: (transaction.raw.booked_date, transaction.transaction_id),
    )
    group = _payment_group(invoice, transactions, sharing or {})
    figures = _figures(group, authority=authority)
    if figures is None:
        # No stated conversion joins the group: the invoice is read alone.
        group = _Group(
            invoices=(invoice,), counted={key: value for key, value in group.counted.items() if key in linked}
        )
        figures = _figures(group, authority=authority)
    if figures is None:
        # Nor alone: only the movements in its own currency count.
        group = _Group(
            invoices=(invoice,),
            counted={key: value for key, value in group.counted.items() if value.raw.currency == invoice.currency},
        )
        figures = _Figures(
            cash=sum((movement.raw.amount for movement in group.counted.values()), Decimal(0)),
            owed={invoice.invoice_id: invoice_settlement(invoice, authority=authority)},
            in_eur=False,
        )
    movements = tuple(
        LinkedMovement(
            transaction=each,
            uncounted=_direction_or_split(each, invoice)
            or (None if each.transaction_id in group.counted else "currency"),
        )
        for each in found
    )
    settlement = figures.owed[invoice.invoice_id]
    covered = _share(invoice.invoice_id, group, figures)
    coverage, exchange = _judged(invoice, covered, settlement, in_eur=figures.in_eur)
    return LinkedPayment(
        settlement=settlement,
        covered=covered,
        coverage=coverage,
        offer=_offer(coverage, invoice.payment_status),
        movements=movements,
        missing=tuple(transaction_id for transaction_id in linked if transaction_id not in transactions),
        in_eur=figures.in_eur,
        exchange_difference_eur=exchange,
        shared_with=tuple(each.invoice_id for each in group.invoices if each.invoice_id != invoice.invoice_id),
    )


def supported_payment_status(invoice: Invoice, found: LinkedPayment, *, authority: GovernedFactSource) -> PaymentStatus:
    """Return the payment status ``invoice`` has once its linked movements are read.

    The status the coverage supports stands where the stored one says less. An
    invoice whose devengo rests on its collection keeps the status the person
    stated: that status decides what the advance made due, so the coverage is
    only offered.
    """
    if found.offer is None or invoice.operation_date_role == advance_payment_received_role(authority=authority):
        return invoice.payment_status
    return found.offer


def payment_groups(
    invoices: Sequence[Invoice], transactions: Mapping[str, Transaction]
) -> tuple[tuple[tuple[Invoice, ...], tuple[Transaction, ...]], ...]:
    """Partition ``invoices`` into payment groups: those joined, through shared movements, by links.

    Each group holds its invoices, oldest first, and the movements linked to any
    of them that ``transactions`` holds, oldest first; an invoice with no linked
    movement found is a group of its own with none.
    """
    transactions = _indexed(transactions)
    by_id = {invoice.invoice_id: invoice for invoice in invoices}
    owner: dict[str, str] = {}
    parent = {invoice_id: invoice_id for invoice_id in by_id}

    def root(invoice_id: str) -> str:
        while parent[invoice_id] != invoice_id:
            parent[invoice_id] = parent[parent[invoice_id]]
            invoice_id = parent[invoice_id]
        return invoice_id

    for invoice in invoices:
        for transaction_id in _linked_ids(invoice, transactions):
            if transaction_id not in transactions:
                continue
            first = owner.setdefault(transaction_id, invoice.invoice_id)
            parent[root(invoice.invoice_id)] = root(first)
    members: dict[str, list[Invoice]] = {}
    for invoice in invoices:
        members.setdefault(root(invoice.invoice_id), []).append(invoice)
    groups: list[tuple[tuple[Invoice, ...], tuple[Transaction, ...]]] = []
    for grouped in members.values():
        ids = {each.invoice_id for each in grouped}
        movements = sorted(
            (transactions[transaction_id] for transaction_id, invoice_id in owner.items() if root(invoice_id) in ids),
            key=lambda transaction: (transaction.raw.booked_date, transaction.transaction_id),
        )
        ordered = tuple(sorted(grouped, key=lambda each: (each.issued_at, each.invoice_id)))
        groups.append((ordered, tuple(movements)))
    return tuple(groups)


@dataclass(frozen=True, slots=True)
class PaymentPart:
    """The part of one movement that pays one invoice of its payment group."""

    transaction_id: str
    invoice_id: str
    #: The part over the movement's whole value: 1 when the movement pays this invoice alone.
    fraction: Decimal
    #: The part in the currency the group's figures meet in.
    amount: Decimal
    #: Whether :attr:`amount` is the part's EUR value rather than a figure in the movement's own currency.
    in_eur: bool


def _parts_of_group(group: _Group, figures: _Figures) -> tuple[PaymentPart, ...] | None:
    """Divide each movement among the invoices it is linked to so that each invoice receives its share.

    The movements linked to the fewest invoices are placed first, so one that pays
    several takes what they leave. ``None`` when the links cannot carry the shares:
    a movement would have to pay an invoice it is not linked to.
    """
    tolerance = INVOICE_MATCH_TOLERANCE * len(group.invoices)
    unpaid = {each.invoice_id: _share(each.invoice_id, group, figures) for each in group.invoices}
    linked = {
        key: [
            each for each in group.invoices if key in each.linked_transaction_ids or row.invoice_id == each.invoice_id
        ]
        for key, row in group.counted.items()
    }
    placed: dict[tuple[str, str], Decimal] = {}
    values: dict[str, Decimal] = {}
    for key, movement in sorted(
        group.counted.items(), key=lambda item: (len(linked[item[0]]), item[1].raw.booked_date, item[0])
    ):
        value = _eur_value(movement) if figures.in_eur else movement.raw.amount
        if value is None or value <= 0:
            return None
        values[key] = left = value
        for each in linked[key]:
            part = min(left, unpaid[each.invoice_id])
            if part <= 0:
                continue
            placed[key, each.invoice_id] = part
            unpaid[each.invoice_id] -= part
            left -= part
        if left > tolerance:
            return None
    # The cents a payment settled within the tolerance leaves complete the invoice's last part.
    for invoice_id, missing in unpaid.items():
        if missing == 0:
            continue
        carrying = [key for key in placed if key[1] == invoice_id]
        if missing > tolerance or not carrying:
            return None
        placed[carrying[-1]] += missing
    return tuple(
        PaymentPart(
            transaction_id=key,
            invoice_id=invoice_id,
            fraction=min(amount / values[key], Decimal(1)),
            amount=amount,
            in_eur=figures.in_eur,
        )
        for (key, invoice_id), amount in placed.items()
    )


def shared_payment_parts(
    invoices: Sequence[Invoice], transactions: Mapping[str, Transaction], *, authority: GovernedFactSource
) -> tuple[PaymentPart, ...]:
    """Divide the movements of each payment group of several invoices among the invoices they pay.

    Each invoice receives the share :func:`linked_payment` reads for it, so a reader
    that needs one movement per invoice agrees with the invoice's own coverage. A
    group is left out, and its movements stay whole, when no stated conversion joins
    its figures or its links cannot carry the shares.
    """
    parts: list[PaymentPart] = []
    for members, movements in payment_groups(invoices, transactions):
        if len(members) == 1:
            continue
        rows = LinkedMovements({movement.transaction_id: movement for movement in movements})
        sharing = {each.invoice_id: each for each in members}
        read: set[str] = set()
        for invoice in members:
            if invoice.invoice_id in read:
                continue
            group = _payment_group(invoice, rows, sharing)
            read.update(each.invoice_id for each in group.invoices)
            figures = _figures(group, authority=authority) if len(group.invoices) > 1 else None
            parts.extend(() if figures is None else _parts_of_group(group, figures) or ())
    return tuple(parts)


__all__ = [
    "LinkedMovement",
    "LinkedMovements",
    "LinkedPayment",
    "PaymentCoverage",
    "PaymentPart",
    "UncountedCause",
    "linked_payment",
    "payment_groups",
    "shared_payment_parts",
    "supported_payment_status",
]
