"""The ledger a Renta source reads once contradicted payments are set aside.

The IVA source partitions its own invoices and drops a contradicted payment
there. The Renta sources read the movement and the invoice at many points, so the
two are set aside once, in the readers every one of them is given.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, override

from ...core.aggregation import BindingSourceKind
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.iva.schema import InvoiceKind
from ...domain.transactions.date_partition import LedgerDatePartition
from ...domain.transactions.delegated_reads import DelegatedTransactionReads, KeyedTransactionReads
from ...domain.transactions.loaded_catalogue import catalogue_from_loaded_transactions
from ...domain.transactions.models import TransactionCatalogue
from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ..invoices.catalogue_reads_ports import (
    InvoiceCatalogueReader,
    InvoiceCatalogueReadPersistenceError,
    InvoiceCatalogueReadPorts,
)
from .contradicted_payments import (
    ContradictedPayment,
    LeftOutRecords,
    contradicted_payment_diagnostics,
    contradicted_payments,
)
from .grouping import cumulative_year_to_date_window
from .invoice_iva_source import partition_invoice_payments, with_movement_side_links
from .modelo_bindings import aggregation_period_for_modelo
from .modelo_bindings_support import STORAGE_DEGRADATION_ERRORS

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from .source_mesh import CalculationSourceContext, CalculationSourceResolution

_SOURCES_READING_THE_TWO_RECORDS = frozenset(
    {
        BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION,
        BindingSourceKind.LEDGER_RENTA_GASTOS_ESTIMACION_DIRECTA_AGGREGATION,
        BindingSourceKind.LEDGER_RENTA_GASTOS_PAGO_FRACCIONADO_AGGREGATION,
    }
)


class _InvoicesWithout:
    """The invoice catalogue short of the invoices set aside."""

    def __init__(self, catalogue: InvoiceCatalogue, *, bucket_id: str, left_out: frozenset[str]) -> None:
        self._bucket_id = bucket_id
        self._catalogue = InvoiceCatalogue(
            invoices={
                invoice.invoice_id: invoice for invoice in catalogue.values() if invoice.invoice_id not in left_out
            }
        )

    @property
    def bucket_id(self) -> str:
        """The bucket the calculation reads."""
        return self._bucket_id

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        """Return the catalogue read when the payments were compared, without the invoices set aside."""
        del operation
        return self._catalogue


class _MovementsWithout(DelegatedTransactionReads):
    """The ledger reads short of the movements set aside."""

    def __init__(self, inner: TransactionCatalogueRepositoryProtocol, *, left_out: frozenset[str]) -> None:
        self._inner = inner
        self._left_out = left_out

    def _kept(self, catalogue: TransactionCatalogue) -> TransactionCatalogue:
        if self._left_out.isdisjoint(catalogue.transactions):
            return catalogue
        return catalogue_from_loaded_transactions(
            row for transaction_id, row in catalogue.transactions.items() if transaction_id not in self._left_out
        )

    @property
    def bucket_id(self) -> str:
        return self._inner.bucket_id

    @property
    @override
    def _keyed_reads(self) -> KeyedTransactionReads:
        return self._inner

    def exists(self, *, operation: PinnedAuthorityOperation) -> bool:
        return self._inner.exists(operation=operation)

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        return self._kept(self._inner.load_by_ids(transaction_ids, operation=operation))

    def load_for_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        return self._kept(self._inner.load_for_date_range(start, end, operation=operation))

    @override
    def load_dated_in_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        return self._kept(self._inner.load_dated_in_range(start, end, operation=operation))

    @override
    def load_fully_validated_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        return self._kept(self._inner.load_fully_validated_by_ids(transaction_ids, operation=operation))

    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        partition = self._inner.partition_by_date_range(start, end, operation=operation)
        return partition.model_copy(update={"in_window": self._kept(partition.in_window)})

    def save(self, catalogue: TransactionCatalogue, *, operation: PinnedAuthorityOperation) -> None:
        raise PermissionError("a calculation source only reads transactions")


@dataclass(frozen=True, slots=True)
class LedgerWithoutContradictions:
    """The ledger readers of one calculation, and the payments they no longer show."""

    invoice_reader: InvoiceCatalogueReader
    transactions: TransactionCatalogueRepositoryProtocol
    left_out: tuple[ContradictedPayment, ...] = ()
    declared: frozenset[BindingSourceKind] = frozenset()
    """The ledger sources the declaration itself uses."""

    @property
    def read_ports(self) -> InvoiceCatalogueReadPorts:
        """The two readers as the ports a source resolver takes."""
        return InvoiceCatalogueReadPorts(invoice_reader=self.invoice_reader, transaction_reader=self.transactions)

    def naming(self, resolution: CalculationSourceResolution, *, kind: InvoiceKind) -> CalculationSourceResolution:
        """Add to ``resolution`` the note of each payment of ``kind`` it was not shown.

        A resolver whose ledger source the declaration does not use names nothing:
        the one whose source it does use names the payment, once.
        """
        read = [source for source in resolution.owned_sources if source in self.declared]
        if not read:
            return resolution
        notes = contradicted_payment_diagnostics(
            self.left_out,
            source_kind=str(read[0]),
            resolver_id=resolution.resolver_id,
            kinds=(kind,),
        )
        if not notes:
            return resolution
        return resolution.model_copy(update={"diagnostics": (*resolution.diagnostics, *notes)})


def ledger_without_contradictions(
    context: CalculationSourceContext,
    *,
    invoice_reader: InvoiceCatalogueReader,
    transactions: TransactionCatalogueRepositoryProtocol,
) -> LedgerWithoutContradictions:
    """Set aside the payments of the declaration's window whose movement and invoice state different figures.

    A Modelo 130 accumulates from 1 January, so its window is the year to date. A
    storage failure is left to the source that reads the same records next and
    answers it as its own.

    Core types: :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`.
    """
    untouched = LedgerWithoutContradictions(invoice_reader=invoice_reader, transactions=transactions)
    declared = _SOURCES_READING_THE_TWO_RECORDS.intersection(binding.source for binding in context.revision.bindings)
    if not declared:
        return untouched
    period = aggregation_period_for_modelo(filing_year=context.filing_year, code=context.period.registry_token)
    start, end = period.start_date, period.end_date
    if context.modelo == form_for_role("renta.direct_instalment", authority=context.operation):
        _period, start, end = cumulative_year_to_date_window(period)
    try:
        catalogue = invoice_reader.load(operation=context.operation)
        window = transactions.load_dated_in_range(start, end, operation=context.operation)
        invoices = [
            invoice
            for invoice in with_movement_side_links(tuple(catalogue.values()), window=window)
            if start <= invoice.issued_at <= end
            or any(transaction_id in window.transactions for transaction_id in invoice.linked_transaction_ids)
        ]
        outside = {
            transaction_id
            for invoice in invoices
            for transaction_id in invoice.linked_transaction_ids
            if transaction_id not in window.transactions
        }
        linked = dict(window.transactions)
        if outside:
            linked.update(transactions.load_by_ids(sorted(outside), operation=context.operation).transactions)
        payments = partition_invoice_payments(
            invoices,
            bucket_id=context.bucket_id,
            linked_movements=catalogue_from_loaded_transactions(linked.values()),
            operation=context.operation,
        )
        left_out = contradicted_payments(
            payments.source_invoices,
            payments.linked_movements,
            repository=transactions,
            operation=context.operation,
        )
    except (InvoiceCatalogueReadPersistenceError, *STORAGE_DEGRADATION_ERRORS):
        return untouched
    if not left_out:
        return untouched
    records = LeftOutRecords.of(left_out)
    return LedgerWithoutContradictions(
        invoice_reader=_InvoicesWithout(catalogue, bucket_id=context.bucket_id, left_out=records.invoice_ids),
        transactions=_MovementsWithout(transactions, left_out=records.transaction_ids),
        left_out=left_out,
        declared=declared,
    )


__all__ = ["LedgerWithoutContradictions", "ledger_without_contradictions"]
