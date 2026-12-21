"""Which movement settles which invoice, as the ledger proposes a link.

A proposal is not a link: the person links, and a link is permanent, so each movement is offered
one best invoice and each invoice one movement. A candidate pairs an invoice no movement is linked
to with a movement linked to no invoice, in the flow the invoice is settled in, in the invoice's
currency, whose amount settles the invoice's total less its retención within the link tolerance.
Candidates rank by the invoice number found in the description, then the shortest issue-to-payment
gap, then the counterparty, then the amount. Equal candidates are ambiguous and the person chooses.

The flow, the settlement, the tolerance, the counterparty overlap and the movements a link can
take are the ones the link suggestion and the link writer use; this module adds the ranking.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Final, Literal

from ...core.parsing.codes import IsoCurrencyCode
from ..transactions.classification_effects import takes_changes, takes_invoice
from ..transactions.models import Transaction
from .models import Invoice
from .service import (
    INVOICE_MATCH_TOLERANCE,
    counterparties_overlap,
    invoice_settlement,
    invoice_settling_direction,
)

if TYPE_CHECKING:
    from ..calculations.registry.governed_fact_scope import GovernedFactSource
    from ..transactions.enums import TransactionDirection

#: Paid up to this many days before the invoice's date still ranks by the gap; earlier ranks after
#: every payment made on or after issue.
EARLY_RANK_GAP_DAYS: Final = 3
_LATE_RANK: Final = 1000
#: How far from an invoice's issue day the by-hand movement choice looks.
PICK_HORIZON_DAYS: Final = 10
#: A number shorter than this is not told apart from other digits in a description.
_SHORTEST_REFERENCE_DIGITS: Final = 4

_NOT_COMPARED: Final = re.compile(r"[^A-Z0-9]+")

type Rank = tuple[int, int, int, Decimal]


def payment_date(transaction: Transaction) -> date:
    """Return the day a movement counts for: its value date, else the day it was booked."""
    return transaction.raw.value_date or transaction.raw.booked_date


def can_take_invoice(transaction: Transaction) -> bool:
    """Return whether a movement can be linked to an invoice at all; the link writer asks the same."""
    return takes_changes(transaction.lifecycle_state) and takes_invoice(transaction.direction)


def settles(transaction: Transaction, invoice: Invoice, *, authority: GovernedFactSource) -> bool:
    """Return whether ``transaction`` settles ``invoice`` by flow, currency and amount."""
    return (
        transaction.direction is invoice_settling_direction(invoice.kind)
        and transaction.raw.currency == invoice.currency
        and _settles_amount(transaction, invoice_settlement(invoice, authority=authority))
    )


def _settles_amount(transaction: Transaction, settlement: Decimal) -> bool:
    return abs(transaction.raw.amount - settlement) <= INVOICE_MATCH_TOLERANCE


def _reference(text: str) -> str:
    return _NOT_COMPARED.sub("", text.upper())


def names_invoice_number(transaction: Transaction, invoice: Invoice) -> bool:
    """Return whether the description names the invoice's number, a too short one never counting."""
    number = _reference(invoice.invoice_number)
    return len(number) >= _SHORTEST_REFERENCE_DIGITS and number in _reference(transaction.raw.description)


def days_after_issue(transaction: Transaction, invoice: Invoice) -> int:
    """Return the whole days from the invoice's date to the movement's, negative when paid first."""
    return (payment_date(transaction) - invoice.issued_at).days


@dataclass(frozen=True, slots=True)
class PaymentPair:
    """One movement and one invoice that settle each other, and the evidence it stands on."""

    transaction: Transaction
    invoice: Invoice
    number: bool
    gap: int
    counterparty: bool
    rank: Rank


@dataclass(frozen=True, slots=True)
class PaymentSuggestion:
    """A movement's best invoice with what competes with it."""

    pair: PaymentPair
    #: Another candidate ranks exactly as well: the person chooses.
    ambiguous: bool
    #: Pairs ranking exactly as well that share this movement or this invoice.
    ties: tuple[PaymentPair, ...] = field(default=())
    #: The movement's other candidates.
    others: tuple[PaymentPair, ...] = field(default=())


def _pair(transaction: Transaction, invoice: Invoice, settlement: Decimal) -> PaymentPair | None:
    """Pair a movement already of the invoice's flow and currency, given what the invoice settles for."""
    if not _settles_amount(transaction, settlement):
        return None
    gap = days_after_issue(transaction, invoice)
    number = names_invoice_number(transaction, invoice)
    counterparty = counterparties_overlap(invoice.counterparty_name, transaction.raw.counterparty)
    return PaymentPair(
        transaction=transaction,
        invoice=invoice,
        number=number,
        gap=gap,
        counterparty=counterparty,
        rank=(
            0 if number else 1,
            abs(gap) if gap >= -EARLY_RANK_GAP_DAYS else _LATE_RANK - gap,
            0 if counterparty else 1,
            abs(transaction.raw.amount - settlement),
        ),
    )


def _movement_id(pair: PaymentPair) -> str:
    return pair.transaction.transaction_id


def _movement_amount(transaction: Transaction) -> Decimal:
    return transaction.raw.amount


def _invoice_id(pair: PaymentPair) -> str:
    return pair.invoice.invoice_id


def _open_movements(transactions: Iterable[Transaction], taken: Mapping[str, str]) -> list[Transaction]:
    return [
        transaction
        for transaction in transactions
        if can_take_invoice(transaction) and transaction.invoice_id is None and transaction.transaction_id not in taken
    ]


def _unmatched_invoices(invoices: Iterable[Invoice], taken: Mapping[str, str]) -> list[Invoice]:
    taken_invoices = set(taken.values())
    return [
        invoice
        for invoice in invoices
        if not invoice.linked_transaction_ids and invoice.invoice_id not in taken_invoices
    ]


def _candidate_pairs(
    transactions: Iterable[Transaction],
    invoices: Iterable[Invoice],
    taken: Mapping[str, str],
    *,
    authority: GovernedFactSource,
) -> list[PaymentPair]:
    """Return every settling pair of an open movement and an unmatched invoice, best rank first.

    Each invoice is weighed only against the open movements of its flow and currency whose amount
    lies within the match tolerance of what it settles for, found by amount in the flow's movements
    sorted by amount, and what it settles for is read once, when it has any such movement.
    """
    by_flow: dict[tuple[TransactionDirection, str], list[Transaction]] = {}
    for transaction in _open_movements(transactions, taken):
        by_flow.setdefault((transaction.direction, transaction.raw.currency), []).append(transaction)
    for movements in by_flow.values():
        movements.sort(key=_movement_amount)
    pairs: list[PaymentPair] = []
    for invoice in _unmatched_invoices(invoices, taken):
        movements = by_flow.get((invoice_settling_direction(invoice.kind), invoice.currency))
        if movements is None:
            continue
        settlement = invoice_settlement(invoice, authority=authority)
        within = movements[
            bisect_left(movements, settlement - INVOICE_MATCH_TOLERANCE, key=_movement_amount) : bisect_right(
                movements, settlement + INVOICE_MATCH_TOLERANCE, key=_movement_amount
            )
        ]
        pairs.extend(pair for transaction in within if (pair := _pair(transaction, invoice, settlement)) is not None)
    pairs.sort(key=lambda pair: (pair.rank, _invoice_id(pair), _movement_id(pair)))
    return pairs


@dataclass(frozen=True, slots=True)
class _PairIndex:
    """The ranked pairs grouped by movement and by invoice, each group in rank order.

    A pair is one movement and one invoice, so the two groups a pair belongs to
    share only that pair; looking a pair's rivals up here instead of scanning
    every pair keeps a period with thousands of movements linear.
    """

    position: Mapping[int, int]
    by_movement: Mapping[str, tuple[PaymentPair, ...]]
    by_invoice: Mapping[str, tuple[PaymentPair, ...]]

    @classmethod
    def of(cls, pairs: list[PaymentPair]) -> _PairIndex:
        by_movement: dict[str, list[PaymentPair]] = {}
        by_invoice: dict[str, list[PaymentPair]] = {}
        for pair in pairs:
            by_movement.setdefault(_movement_id(pair), []).append(pair)
            by_invoice.setdefault(_invoice_id(pair), []).append(pair)
        return cls(
            position={id(pair): index for index, pair in enumerate(pairs)},
            by_movement={key: tuple(group) for key, group in by_movement.items()},
            by_invoice={key: tuple(group) for key, group in by_invoice.items()},
        )


def _movement_alternatives(index: _PairIndex, pair: PaymentPair) -> tuple[PaymentPair, ...]:
    return tuple(other for other in index.by_movement[_movement_id(pair)] if other is not pair)


def _equal_rivals(
    index: _PairIndex, pair: PaymentPair, used_movements: set[str], used_invoices: set[str]
) -> tuple[PaymentPair, ...]:
    sharing = sorted(
        (*index.by_movement[_movement_id(pair)], *index.by_invoice[_invoice_id(pair)]),
        key=lambda other: index.position[id(other)],
    )
    return tuple(
        other
        for other in sharing
        if other is not pair
        and _movement_id(other) not in used_movements
        and _invoice_id(other) not in used_invoices
        and other.rank == pair.rank
    )


def _best_per_movement(pairs: list[PaymentPair], index: _PairIndex) -> dict[str, PaymentSuggestion]:
    """Take pairs best first, each movement and each invoice once, noting equally ranked rivals."""
    used_movements: set[str] = set()
    used_invoices: set[str] = set()
    best: dict[str, PaymentSuggestion] = {}
    for pair in pairs:
        movement_id, invoice_id = _movement_id(pair), _invoice_id(pair)
        if movement_id in used_movements or invoice_id in used_invoices:
            continue
        ties = _equal_rivals(index, pair, used_movements, used_invoices)
        used_movements.add(movement_id)
        used_invoices.add(invoice_id)
        best[movement_id] = PaymentSuggestion(
            pair=pair,
            ambiguous=bool(ties),
            ties=ties,
            others=_movement_alternatives(index, pair),
        )
    return best


def _add_tied_movements(best: dict[str, PaymentSuggestion], index: _PairIndex) -> None:
    """Point a movement that ties for another's invoice at the same choice."""
    for suggestion in tuple(best.values()):
        for tie in suggestion.ties:
            tied_id = _movement_id(tie)
            if tied_id in best:
                continue
            best[tied_id] = PaymentSuggestion(
                pair=tie,
                ambiguous=True,
                ties=(suggestion.pair,),
                others=_movement_alternatives(index, tie),
            )


def suggest_payments(
    transactions: Iterable[Transaction],
    invoices: Iterable[Invoice],
    *,
    staged: Mapping[str, str] | None = None,
    authority: GovernedFactSource,
) -> tuple[PaymentSuggestion, ...]:
    """Return one suggestion per movement that has one, newest movement first.

    ``staged`` maps a movement id to the invoice id a staged link already gives it: neither is
    offered to anything else.
    """
    pairs = _candidate_pairs(transactions, invoices, staged or {}, authority=authority)
    index = _PairIndex.of(pairs)
    best = _best_per_movement(pairs, index)
    _add_tied_movements(best, index)
    newest_first = sorted(best.values(), key=lambda found: _movement_id(found.pair))
    newest_first.sort(key=lambda found: payment_date(found.pair.transaction), reverse=True)
    return tuple(newest_first)


@dataclass(frozen=True, slots=True)
class InvoiceChoice:
    """One invoice a movement may be linked to by hand."""

    invoice: Invoice
    settles: bool
    #: The movement a staged link already gives this invoice to, when not this one.
    staged_for: str | None
    #: How many other movements are already linked to it; partial payments make several.
    linked: int


def invoice_choices(
    transaction: Transaction,
    invoices: Iterable[Invoice],
    *,
    staged: Mapping[str, str] | None = None,
    authority: GovernedFactSource,
) -> tuple[InvoiceChoice, ...]:
    """Return the invoices of the movement's flow, newest first, with whether each settles it.

    ``staged`` maps a movement id to the invoice id a staged link gives it.
    """
    holders = {invoice_id: movement_id for movement_id, invoice_id in (staged or {}).items()}
    own = transaction.transaction_id
    chosen = [invoice for invoice in invoices if transaction.direction is invoice_settling_direction(invoice.kind)]
    chosen.sort(key=lambda invoice: invoice.invoice_id)
    chosen.sort(key=lambda invoice: invoice.issued_at, reverse=True)
    return tuple(
        InvoiceChoice(
            invoice=invoice,
            settles=settles(transaction, invoice, authority=authority),
            staged_for=None if holders.get(invoice.invoice_id) in (None, own) else holders[invoice.invoice_id],
            linked=sum(1 for linked in invoice.linked_transaction_ids if linked != own),
        )
        for invoice in chosen
    )


@dataclass(frozen=True, slots=True)
class MovementChoice:
    """One movement an invoice may be linked to by hand."""

    transaction: Transaction
    settles: bool


def movement_choices(
    invoice: Invoice,
    transactions: Iterable[Transaction],
    *,
    staged: Collection[str] = (),
    authority: GovernedFactSource,
) -> tuple[MovementChoice, ...]:
    """Return the open movements of the invoice's flow and currency paid near its issue day.

    Those that settle it come first, then by how near the amount is, then by how near the day.
    A movement a staged link already takes is not offered; ``staged`` holds those movement ids.
    """
    settlement = invoice_settlement(invoice, authority=authority)
    found = [
        transaction
        for transaction in transactions
        if can_take_invoice(transaction)
        and transaction.invoice_id is None
        and transaction.transaction_id not in staged
        and transaction.direction is invoice_settling_direction(invoice.kind)
        and transaction.raw.currency == invoice.currency
        and abs(days_after_issue(transaction, invoice)) <= PICK_HORIZON_DAYS
    ]
    found.sort(
        key=lambda transaction: (
            not _settles_amount(transaction, settlement),
            abs(transaction.raw.amount - settlement),
            abs(days_after_issue(transaction, invoice)),
            transaction.transaction_id,
        )
    )
    return tuple(
        MovementChoice(transaction=transaction, settles=_settles_amount(transaction, settlement))
        for transaction in found
    )


type LinkDifferenceKind = Literal["amount", "currency", "counterparty", "linked_elsewhere"]


@dataclass(frozen=True, slots=True)
class LinkDifference:
    """One way a movement and an invoice a person means to link permanently do not agree."""

    kind: LinkDifferenceKind
    #: The magnitude of the movement's amount less what the invoice settles for; set for ``amount``.
    difference: Decimal | None = None
    #: The movement's currency; set for ``currency``.
    movement_currency: IsoCurrencyCode | None = None
    #: The invoice's currency; set for ``currency``.
    invoice_currency: IsoCurrencyCode | None = None
    #: How many other movements already hold the invoice; set for ``linked_elsewhere``.
    count: int | None = None


def link_differences(
    transaction: Transaction, invoice: Invoice, *, authority: GovernedFactSource
) -> tuple[LinkDifference, ...]:
    """Return where a movement does not agree with the invoice it is to be linked to.

    The amount is read against what the invoice settles for, within the link tolerance, and only
    in a shared currency, as two currencies have no difference to state. The counterparty is the
    movement's own and is judged by the one overlap reading; a movement that names none, or an
    invoice that does not, says nothing to differ from. Another movement already holding the invoice
    is stated with its count.
    """
    found: list[LinkDifference] = []
    if transaction.raw.currency != invoice.currency:
        found.append(
            LinkDifference(
                kind="currency",
                movement_currency=transaction.raw.currency,
                invoice_currency=invoice.currency,
            )
        )
    else:
        difference = abs(transaction.raw.amount - invoice_settlement(invoice, authority=authority))
        if difference > INVOICE_MATCH_TOLERANCE:
            found.append(LinkDifference(kind="amount", difference=difference))
    named = transaction.raw.counterparty
    if (
        named is not None
        and named.strip()
        and invoice.counterparty_name.strip()
        and not counterparties_overlap(invoice.counterparty_name, named)
    ):
        found.append(LinkDifference(kind="counterparty"))
    elsewhere = sum(1 for linked in invoice.linked_transaction_ids if linked != transaction.transaction_id)
    if elsewhere:
        found.append(LinkDifference(kind="linked_elsewhere", count=elsewhere))
    return tuple(found)


__all__ = [
    "EARLY_RANK_GAP_DAYS",
    "PICK_HORIZON_DAYS",
    "InvoiceChoice",
    "LinkDifference",
    "LinkDifferenceKind",
    "MovementChoice",
    "PaymentPair",
    "PaymentSuggestion",
    "can_take_invoice",
    "days_after_issue",
    "invoice_choices",
    "link_differences",
    "movement_choices",
    "names_invoice_number",
    "payment_date",
    "settles",
    "suggest_payments",
]
