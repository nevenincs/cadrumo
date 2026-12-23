"""The payments whose own figures contradict the invoice they pay, and the notes that name both records.

A movement may state its own base and cuota beside the invoice it pays. When the
two disagree neither record says which is right, so a declaration takes neither:
the movement and its invoice are left out together and each is named, as any other
record the person still has to put right. The ledger keeps both as they are, and
nothing is withheld.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Protocol, Self

from pydantic import BaseModel, Field

from ...core.external_constants import DEFAULT_CURRENCY
from ...core.identity.hex_ids import InvoiceId
from ...core.identity.transaction_ids import TransactionId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.money.rounding import round_to_cents
from ...domain.invoices.linked_payment import payment_groups
from ...domain.invoices.models import Invoice
from ...domain.invoices.service import INVOICE_MATCH_TOLERANCE, recipient_self_assesses
from ...domain.iva.schema import InvoiceKind
from ...domain.modelos.calculation_revision_sources import CalculationNoteFact, CalculationNoteSentence
from ...domain.transactions.models import Transaction, TransactionCatalogue
from .currency_predicates import effective_eur_iva_amount, effective_eur_taxable_base, is_non_eur_without_conversion
from .movements_left_out import MovementGap, left_out_movement_diagnostic
from .named_movement import NamedMovement
from .renta_income_evidence import row_settles_invoice
from .source_mesh import CalculationSourceDiagnostic

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource


class MovementsByIdReader(Protocol):
    """Read named movements of one bucket by id."""

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the stored movements among ``transaction_ids``."""
        ...


class ContradictedInvoice(BaseModel):
    """An invoice left out beside the movement that contradicts it, in the words a person knows it by."""

    model_config = STRICT_FROZEN_CONFIG

    invoice_id: InvoiceId
    number: str = Field(min_length=1)
    counterparty: str = Field(min_length=1)
    on: date
    total: Decimal
    currency: str = Field(min_length=1, max_length=16)

    @classmethod
    def of(cls, invoice: Invoice) -> Self:
        """Name ``invoice`` by its number, counterparty, issue date and total."""
        return cls(
            invoice_id=invoice.invoice_id,
            number=invoice.invoice_number,
            counterparty=invoice.counterparty_name,
            on=invoice.issued_at,
            total=invoice.grand_total,
            currency=str(invoice.currency),
        )


class ContradictedPayment(BaseModel):
    """The invoices and movements of one payment whose figures disagree."""

    model_config = STRICT_FROZEN_CONFIG

    kind: InvoiceKind
    invoices: tuple[ContradictedInvoice, ...] = Field(min_length=1)
    movements: tuple[tuple[TransactionId, NamedMovement], ...] = Field(min_length=1)

    @classmethod
    def of(cls, invoices: Sequence[Invoice], movements: Sequence[Transaction]) -> Self:
        """Name every record of one payment group."""
        return cls(
            kind=invoices[0].kind,
            invoices=tuple(ContradictedInvoice.of(invoice) for invoice in invoices),
            movements=tuple((movement.transaction_id, NamedMovement.of(movement)) for movement in movements),
        )


@dataclass(frozen=True, slots=True)
class LeftOutRecords:
    """The ids a declaration skips because their payment is contradicted."""

    invoice_ids: frozenset[str]
    transaction_ids: frozenset[str]

    @classmethod
    def of(cls, payments: Iterable[ContradictedPayment]) -> LeftOutRecords:
        """Collect the ids of every record in ``payments``."""
        held = tuple(payments)
        return cls(
            invoice_ids=frozenset(invoice.invoice_id for payment in held for invoice in payment.invoices),
            transaction_ids=frozenset(
                transaction_id for payment in held for transaction_id, _movement in payment.movements
            ),
        )


def _stated_sum(
    invoice: Invoice, movements: Sequence[Transaction], stated: Callable[[Transaction], Decimal | None]
) -> Decimal | None:
    """Sum the figure each movement states, a refund taking off what a payment adds; ``None`` if one states none."""
    total = Decimal(0)
    for movement in movements:
        figure = stated(movement)
        if figure is None:
            return None
        total += figure if row_settles_invoice(invoice, movement) else -figure
    return total


def _invoice_figure_eur(invoice: Invoice, native: Decimal, eur: Decimal | None) -> Decimal | None:
    return native if invoice.currency == DEFAULT_CURRENCY else eur


def _group_figures(
    invoices: Sequence[Invoice], movements: Sequence[Transaction]
) -> tuple[tuple[Callable[[Transaction], Decimal | None], Decimal], ...] | None:
    """Return, for the base and the cuota, how a movement states it and the invoices' sum, in one currency.

    Figures meet as stated when the group holds one currency, otherwise in EUR:
    each movement at its own EUR figure and each invoice at its stamped rate. A
    side with no EUR value leaves nothing to compare.
    """
    currencies = {movement.raw.currency for movement in movements} | {invoice.currency for invoice in invoices}
    if len(currencies) == 1:
        return (
            (lambda movement: movement.taxable_base, sum((each.base_total for each in invoices), Decimal(0))),
            (lambda movement: movement.iva_amount, sum((each.iva_total for each in invoices), Decimal(0))),
        )
    if any(is_non_eur_without_conversion(movement) for movement in movements):
        return None
    bases = [_invoice_figure_eur(each, each.base_total, each.base_total_eur) for each in invoices]
    cuotas = [_invoice_figure_eur(each, each.iva_total, each.iva_total_eur) for each in invoices]
    if any(value is None for value in (*bases, *cuotas)):
        return None
    return (
        (effective_eur_taxable_base, sum((value for value in bases if value is not None), Decimal(0))),
        (effective_eur_iva_amount, sum((value for value in cuotas if value is not None), Decimal(0))),
    )


def _group_contradicts(
    invoices: Sequence[Invoice], movements: Sequence[Transaction], *, authority: GovernedFactSource
) -> bool:
    """Whether every movement of a payment group states figures summing to another base or cuota.

    The group's invoices and movements are compared together, since one movement
    may pay several invoices and several movements one invoice; each invoice adds
    the link tolerance, for the cent each was rounded to.

    Under inversión del sujeto pasivo the supplier is paid the base alone and the
    recipient self-assesses the cuota (LIVA art. 84.Uno.2.º). Either record may
    hold that cuota and the other none, so a cuota only one side states there is
    no disagreement; two different ones still are.
    """
    figures = _group_figures(invoices, movements) if movements else None
    if figures is None:
        return False
    tolerance = INVOICE_MATCH_TOLERANCE * len(invoices)
    sums = [_stated_sum(invoices[0], movements, stated) for stated, _ in figures]
    if any(cash is None for cash in sums):
        return False
    (base_paid, cuota_paid), (base_owed, cuota_owed) = sums, (owed for _, owed in figures)
    if (cuota_paid == 0 or cuota_owed == 0) and all(
        recipient_self_assesses(invoice, authority=authority) for invoice in invoices
    ):
        cuota_paid = cuota_owed = Decimal(0)
    return any(
        paid is not None and abs(round_to_cents(paid) - owed) > tolerance
        for paid, owed in ((base_paid, base_owed), (cuota_paid, cuota_owed))
    )


def contradicted_payments(
    invoices: Sequence[Invoice],
    movements: Mapping[str, Transaction],
    *,
    repository: MovementsByIdReader,
    operation: PinnedAuthorityOperation,
) -> tuple[ContradictedPayment, ...]:
    """Return the payments whose movements state a base or cuota other than their invoices'.

    A movement may carry its own figures; when every movement of a payment group
    (the invoices and movements joined by links) does, their sum must equal the
    group's invoices' totals within the link tolerance of each invoice. A partial
    set of figures is payment evidence only and is not compared.

    ``movements`` is what the period already read. An instalment paid outside it
    is read before a group is judged, so half a payment never counts as a
    disagreement with the whole invoice.
    """
    suspected = [
        group_invoices
        for group_invoices, group_movements in payment_groups(invoices, movements)
        if _group_contradicts(group_invoices, group_movements, authority=operation)
    ]
    if not suspected:
        return ()
    held = dict(movements)
    unread = {
        transaction_id
        for group in suspected
        for invoice in group
        for transaction_id in invoice.linked_transaction_ids
        if transaction_id not in held
    }
    if unread:
        held.update(repository.load_by_ids(sorted(unread), operation=operation).transactions)
    return tuple(
        ContradictedPayment.of(group_invoices, group_movements)
        for group_invoices, group_movements in payment_groups([each for group in suspected for each in group], held)
        if _group_contradicts(group_invoices, group_movements, authority=operation)
    )


def contradicted_payment_diagnostics(
    payments: Iterable[ContradictedPayment],
    *,
    source_kind: str,
    resolver_id: str,
    kinds: Collection[InvoiceKind] = frozenset(InvoiceKind),
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Name each movement and each invoice left out because the two state different figures."""
    notes: list[CalculationSourceDiagnostic] = []
    for payment in payments:
        if payment.kind not in kinds:
            continue
        notes.extend(
            left_out_movement_diagnostic(
                transaction_id,
                movement,
                MovementGap.CONTRADICTS_INVOICE,
                reason="ledger_movement_incomplete",
                source_kind=source_kind,
                resolver_id=resolver_id,
            )
            for transaction_id, movement in payment.movements
        )
        notes.extend(
            CalculationSourceDiagnostic(
                reason="ledger_movement_incomplete",
                source_kind=source_kind,
                resolver_id=resolver_id,
                source_ref=f"invoice:{invoice.invoice_id}",
                message="invoice left out with the movement that contradicts it",
                fact=CalculationNoteFact.of(
                    CalculationNoteSentence.LEDGER_INVOICE_LEFT_OUT,
                    rows=(invoice.invoice_id,),
                    row_date=invoice.on.isoformat(),
                    invoice_number=invoice.number,
                    counterparty=invoice.counterparty,
                    row_amount=invoice.total,
                    row_currency=invoice.currency,
                ),
            )
            for invoice in payment.invoices
        )
    return tuple(notes)


__all__ = [
    "ContradictedInvoice",
    "ContradictedPayment",
    "LeftOutRecords",
    "contradicted_payment_diagnostics",
    "contradicted_payments",
]
