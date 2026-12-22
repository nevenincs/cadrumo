"""One income row per invoice for a receipt that pays several issued invoices.

A movement names one invoice, while a single transfer may pay several. The income
rules place and ground each receipt by the invoice it names, so a shared transfer
is read here as the parts the invoice view shares it into
(:func:`~cadrumo.domain.invoices.linked_payment.shared_payment_parts`): each part
names its own invoice, and each invoice lists its own parts. Nothing is stored,
and what the rules conclude about a part is told of the movement it came from.

A group the domain cannot divide keeps its movements whole, and the receipt that
exceeds the invoice it names holds the box as an overpayment.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from ...core.external_constants import DEFAULT_CURRENCY
from ...core.hashing import content_hash_hex
from ...core.money.rounding import round_to_cents
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.linked_payment import PaymentPart, shared_payment_parts
from ...domain.invoices.models import Invoice
from ...domain.iva.schema import InvoiceKind
from ...domain.transactions.enums import TransactionLifecycleState
from ...domain.transactions.loaded_catalogue import catalogue_from_loaded_transactions
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ..invoices.source_observations import is_rectificativa
from .renta_imputation import WindowRowsReader

_ACTIVE = TransactionLifecycleState.ACTIVE


@dataclass(frozen=True, slots=True)
class DividedReceipts:
    """The rows and invoices the income rules read once shared receipts are divided."""

    transactions: TransactionCatalogue
    invoices: InvoiceCatalogue
    #: The stored movement each part was read from, by the part's id.
    sources: Mapping[str, Transaction] = field(default_factory=dict[str, Transaction])

    def source_id(self, transaction_id: str) -> str:
        """Return the id of the stored movement a row was read from: its own, unless it is a part."""
        source = self.sources.get(transaction_id)
        return transaction_id if source is None else source.transaction_id


def _part_row(movement: Transaction, part: PaymentPart) -> Transaction:
    """Return ``movement`` as it pays one invoice: that invoice named, and every amount cut to the part."""

    def cut(amount: Decimal | None) -> Decimal | None:
        return None if amount is None else amount * part.fraction

    native = part.amount if not part.in_eur or movement.raw.currency == DEFAULT_CURRENCY else None
    value_in_eur = movement.value_in_eur
    if value_in_eur is not None:
        value_in_eur = part.amount if part.in_eur else round_to_cents(value_in_eur * part.fraction)
    return movement.model_copy(
        update={
            "transaction_id": content_hash_hex([movement.transaction_id, part.invoice_id]),
            "invoice_id": part.invoice_id,
            "raw": movement.raw.model_copy(
                update={"amount": round_to_cents(movement.raw.amount * part.fraction) if native is None else native}
            ),
            "value_in_eur": value_in_eur,
            "taxable_base": cut(movement.taxable_base),
            "iva_amount": cut(movement.iva_amount),
            "recargo_amount": cut(movement.recargo_amount),
        }
    )


def _own_issued(invoices: InvoiceCatalogue, *, bucket_id: str) -> list[Invoice]:
    return [each for each in invoices.values() if each.kind is InvoiceKind.ISSUED and each.bucket_id == bucket_id]


def _meets_in_its_own_foreign_currency(invoice: Invoice, rows: Iterable[Transaction]) -> bool:
    """Return whether a foreign invoice is paid in its own currency, where no EUR part says what was paid."""
    return invoice.currency != DEFAULT_CURRENCY and any(row.raw.currency == invoice.currency for row in rows)


def divide_shared_receipts(
    transactions: TransactionCatalogue, invoices: InvoiceCatalogue, *, bucket_id: str, authority: GovernedFactSource
) -> DividedReceipts:
    """Read each receipt paying several of the profile's issued invoices as one row per invoice.

    ``transactions`` is the :class:`TransactionCatalogue` and ``invoices`` the
    :class:`InvoiceCatalogue`, each link already read from either record.
    """
    issued = _own_issued(invoices, bucket_id=bucket_id)
    active = {key: row for key, row in transactions.transactions.items() if row.lifecycle_state is _ACTIVE}
    parts = shared_payment_parts(issued, active, authority=authority)
    by_invoice: dict[str, list[PaymentPart]] = {}
    for part in parts:
        by_invoice.setdefault(part.invoice_id, []).append(part)
    unreadable = {
        part.transaction_id
        for invoice_id, own in by_invoice.items()
        for part in own
        if part.in_eur
        and _meets_in_its_own_foreign_currency(
            invoices.invoices[invoice_id], (transactions.transactions[each.transaction_id] for each in own)
        )
    }
    # A correction takes off income, so a transfer it is linked to is not shared out as if it collected it.
    unreadable.update(
        transaction_id
        for invoice in issued
        if is_rectificativa(invoice, authority=authority)
        for transaction_id in invoice.linked_transaction_ids
    )
    held = _joined_to(unreadable, issued)
    kept = [part for part in parts if part.transaction_id not in held]
    if not kept:
        return DividedReceipts(transactions, invoices)
    divided = {part.transaction_id for part in kept}
    rows = {key: row for key, row in transactions.transactions.items() if key not in divided}
    sources: dict[str, Transaction] = {}
    listed: dict[str, list[str]] = {}
    for part in kept:
        movement = transactions.transactions[part.transaction_id]
        row = _part_row(movement, part)
        rows[row.transaction_id] = row
        sources[row.transaction_id] = movement
        listed.setdefault(part.invoice_id, []).append(row.transaction_id)
    return DividedReceipts(
        transactions=catalogue_from_loaded_transactions(rows.values()),
        invoices=InvoiceCatalogue(
            invoices={
                key: invoice
                if divided.isdisjoint(invoice.linked_transaction_ids)
                else invoice.model_copy(
                    update={
                        "linked_transaction_ids": (
                            *(each for each in invoice.linked_transaction_ids if each not in divided),
                            *listed.get(key, ()),
                        )
                    }
                )
                for key, invoice in invoices.invoices.items()
            }
        ),
        sources=sources,
    )


def _joined_to(transaction_ids: Iterable[str], invoices: Iterable[Invoice]) -> set[str]:
    """Return ``transaction_ids`` and every movement joined to one of them through the invoices they share."""
    joined = set(transaction_ids)
    listing = [invoice.linked_transaction_ids for invoice in invoices if len(invoice.linked_transaction_ids) > 1]
    size = 0
    while len(joined) != size:
        size = len(joined)
        for linked in listing:
            if not joined.isdisjoint(linked):
                joined.update(linked)
    return joined


def with_shared_payment_rows(
    rows: TransactionCatalogue,
    invoices: InvoiceCatalogue,
    reader: WindowRowsReader,
    *,
    bucket_id: str,
    operation: PinnedAuthorityOperation,
) -> TransactionCatalogue:
    """Add the rows a shared receipt of ``rows`` is divided with: every movement of its payment group.

    How a transfer is shared depends on what else paid its invoices, whenever that was
    banked. Rows of invoices that share no receipt are not read.
    """
    listed = {each.invoice_id: set(each.linked_transaction_ids) for each in _own_issued(invoices, bucket_id=bucket_id)}
    citing: dict[str, set[str]] = {}
    for invoice_id, linked in listed.items():
        for transaction_id in linked:
            citing.setdefault(transaction_id, set()).add(invoice_id)

    def paid_by(row: Transaction) -> set[str]:
        paid = set(citing.get(row.transaction_id, ()))
        if row.invoice_id is not None and row.invoice_id in listed:
            paid.add(row.invoice_id)
        return paid

    read = dict(rows.transactions)
    group = {invoice_id for row in rows.values() if len(paid := paid_by(row)) > 1 for invoice_id in paid}
    looked_up: set[str] = set()
    while pending := group.difference(looked_up):
        looked_up.update(pending)
        named = reader.transaction_ids_citing_invoices(sorted(pending), operation=operation)
        wanted = {row for found in named.values() for row in found}
        wanted.update(row for invoice_id in pending for row in listed[invoice_id])
        if unread := sorted(wanted - read.keys()):
            read.update(reader.load_by_ids(unread, operation=operation).transactions)
        for key in wanted & read.keys():
            group.update(paid_by(read[key]))
    if len(read) == len(rows.transactions):
        return rows
    return catalogue_from_loaded_transactions(read[key] for key in sorted(read))


__all__ = ["DividedReceipts", "divide_shared_receipts", "with_shared_payment_rows"]
