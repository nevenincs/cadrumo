"""Name the ledger row or invoice a per-row calculation diagnostic is about.

A resolver that raises one diagnostic per row knows the row only by its id,
which never names a row to a person. The calculation names each row once,
here, by what a person recognises: an invoice by its number, a movement by
its date and amount. A movement a kept month already told the calculation of
is named from that month, and only the others are read. A frontend can then
show several diagnostics that say the same about different rows as one
advisory listing those rows.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ..aggregation.source_mesh import CalculationSourceDiagnostic, CalculationSourceRow
from ..ledger.kept_row_months import row_subjects_of

if TYPE_CHECKING:
    from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
    from ..invoices.catalogue_reads_ports import InvoiceCatalogueReader

#: The source-reference prefixes that name one ledger movement.
_TRANSACTION_PREFIXES: Final[tuple[str, ...]] = ("transaction:", "ledger_transaction:")
#: The source-reference prefix that names one catalogue invoice.
_INVOICE_PREFIX: Final[str] = "invoice:"


def _referenced_id(source_ref: str | None, prefixes: tuple[str, ...]) -> str | None:
    if source_ref is None:
        return None
    for prefix in prefixes:
        if source_ref.startswith(prefix) and len(source_ref) > len(prefix):
            return source_ref[len(prefix) :]
    return None


def with_row_subjects(
    diagnostics: tuple[CalculationSourceDiagnostic, ...],
    *,
    transactions: TransactionCatalogueRepositoryProtocol,
    invoices: InvoiceCatalogueReader,
    operation: PinnedAuthorityOperation,
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Give each diagnostic about one movement or invoice the row it names, read once per calculation."""
    unnamed = [diagnostic for diagnostic in diagnostics if diagnostic.row is None]
    transaction_ids = {
        ref
        for diagnostic in unnamed
        if (ref := _referenced_id(diagnostic.source_ref, _TRANSACTION_PREFIXES)) is not None
    }
    invoice_ids = {
        ref for diagnostic in unnamed if (ref := _referenced_id(diagnostic.source_ref, (_INVOICE_PREFIX,))) is not None
    }
    if not transaction_ids and not invoice_ids:
        return diagnostics
    rows: dict[str, CalculationSourceRow] = {}
    if transaction_ids:
        kept = row_subjects_of(transactions)
        unread: set[str] = set()
        for transaction_id in transaction_ids:
            subject = None if kept is None else kept.of(transaction_id)
            if subject is None:
                unread.add(transaction_id)
            else:
                rows[f"t:{transaction_id}"] = CalculationSourceRow.movement(*subject)
        if unread:
            for transaction_id, transaction in transactions.load_by_ids(
                unread, operation=operation
            ).transactions.items():
                rows[f"t:{transaction_id}"] = CalculationSourceRow.movement(
                    transaction.raw.booked_date, transaction.raw.amount
                )
    if invoice_ids:
        catalogue = invoices.load(operation=operation)
        for invoice_id in invoice_ids:
            invoice = catalogue.invoices.get(invoice_id)
            if invoice is not None:
                rows[f"i:{invoice_id}"] = CalculationSourceRow(number=invoice.invoice_number)

    def row_of(diagnostic: CalculationSourceDiagnostic) -> CalculationSourceRow | None:
        transaction_id = _referenced_id(diagnostic.source_ref, _TRANSACTION_PREFIXES)
        if transaction_id is not None:
            return rows.get(f"t:{transaction_id}")
        invoice_id = _referenced_id(diagnostic.source_ref, (_INVOICE_PREFIX,))
        return None if invoice_id is None else rows.get(f"i:{invoice_id}")

    return tuple(
        diagnostic
        if diagnostic.row is not None or (row := row_of(diagnostic)) is None
        else diagnostic.model_copy(update={"row": row})
        for diagnostic in diagnostics
    )


__all__ = ["with_row_subjects"]
