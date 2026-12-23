"""Renta ledger invoice evidence validation."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Final, NamedTuple

from pydantic import BaseModel

from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.models import Invoice
from ...domain.iva.schema import InvoiceKind
from ...domain.transactions.enums import TransactionDirection
from ...domain.transactions.models import Transaction
from ..invoices.source_observations import is_rectificativa
from .currency_predicates import (
    effective_eur_iva_amount,
    effective_eur_recargo_amount,
    effective_eur_taxable_base,
)
from .renta_business_eligibility import is_supplier_refund
from .renta_imputation import received_invoice_reference
from .renta_income_evidence import settlement_comparison
from .renta_ledger_models import RentaLedgerAggregationIssue, RentaLedgerAggregationIssueReason


class _PurchaseInvoiceEvidencePayload(BaseModel):
    """Typed enrichment fields copied from a reconciled linked invoice."""

    model_config = STRICT_FROZEN_CONFIG

    invoice_issue_date: date | None = None
    taxable_base: Decimal | None = None
    iva_amount: Decimal | None = None
    recargo_amount: Decimal | None = None


_OWN_FIGURES_STAND: Final[frozenset[RentaLedgerAggregationIssueReason]] = frozenset(
    {
        RentaLedgerAggregationIssueReason.MISSING_PURCHASE_INVOICE_EVIDENCE,
        RentaLedgerAggregationIssueReason.PARTIAL_OR_MULTI_TRANSACTION_PURCHASE_INVOICE_EVIDENCE,
        RentaLedgerAggregationIssueReason.AMOUNT_MISMATCH,
    }
)
"""The refusals that say the invoice cannot tell what this row takes of it, not that the link is wrong."""


class PurchaseFigures(NamedTuple):
    """What one payment puts into the expense, in EUR, before its business share."""

    taxable_base: Decimal | None
    iva_amount: Decimal | None
    recargo_amount: Decimal | None
    invoice_issue_date: date | None


def purchase_figures(
    *,
    invoices: InvoiceCatalogue,
    bucket_id: str,
    transaction: Transaction,
    authority: GovernedFactSource,
) -> PurchaseFigures | RentaLedgerAggregationIssue:
    """Read the figures of one expense row, for the annual return and the quarterly payment alike.

    The Modelo 130 computes the payment on the rendimiento neto the annual return determines
    (RIRPF art. 110.1.a), so both read a row here. The supplier states the base imponible, the
    IVA and the recargo on its invoice (RD 1619/2012 art. 6), so an invoice this row alone
    settles is authoritative. When the invoice cannot say what this row takes of it, because
    several rows pay it or its total is another one, the base the row itself states stands; a
    row that states none has no figure and the refusal is returned. Records whose figures
    contradict each other are left out before a row reaches this reading.

    ``invoices`` is the :class:`InvoiceCatalogue`, the profile's invoice catalogue.
    """
    payload = purchase_invoice_evidence_payload(
        invoices=invoices, bucket_id=bucket_id, transaction=transaction, authority=authority
    )
    if isinstance(payload, RentaLedgerAggregationIssue):
        states_own_base = (
            payload.reason in _OWN_FIGURES_STAND
            and effective_eur_taxable_base(transaction) is not None
            and transaction.direction is TransactionDirection.OUTGOING
        )
        if not states_own_base:
            return payload
        invoice = invoices.get(received_invoice_reference(transaction) or "")
        return _own_figures(transaction, invoice_issue_date=None if invoice is None else invoice.issued_at)
    if payload.invoice_issue_date is None:
        return _own_figures(transaction, invoice_issue_date=None)
    return PurchaseFigures(
        taxable_base=payload.taxable_base,
        iva_amount=payload.iva_amount,
        recargo_amount=payload.recargo_amount,
        invoice_issue_date=payload.invoice_issue_date,
    )


def _own_figures(transaction: Transaction, *, invoice_issue_date: date | None) -> PurchaseFigures:
    """Read the figures the row itself states, through the EUR accessors because they are in its own currency."""
    return PurchaseFigures(
        taxable_base=effective_eur_taxable_base(transaction),
        iva_amount=effective_eur_iva_amount(transaction),
        recargo_amount=effective_eur_recargo_amount(transaction),
        invoice_issue_date=invoice_issue_date,
    )


def refund_left_to_correction_netting(
    transaction: Transaction, invoices: InvoiceCatalogue, *, authority: GovernedFactSource
) -> bool:
    """Return whether the row is a supplier's refund on a correction, which the correction netting answers for.

    ``invoices`` is the :class:`InvoiceCatalogue`, the profile's invoice catalogue.
    """
    invoice_id = received_invoice_reference(transaction)
    if not is_supplier_refund(transaction, invoices) or invoice_id is None:
        return False
    invoice = invoices.get(invoice_id)
    return invoice is not None and is_rectificativa(invoice, authority=authority)


def purchase_invoice_evidence_payload(
    *,
    invoices: InvoiceCatalogue,
    bucket_id: str,
    transaction: Transaction,
    authority: GovernedFactSource,
) -> _PurchaseInvoiceEvidencePayload | RentaLedgerAggregationIssue:
    """Validate a linked purchase invoice and extract its EUR totals.

    Takes ``invoices`` as a :class:`InvoiceCatalogue`.
    """
    transaction_id = transaction.transaction_id
    purchase_invoice_evidence_id = received_invoice_reference(transaction)
    category_id = transaction.category_id
    if purchase_invoice_evidence_id is None:
        return _PurchaseInvoiceEvidencePayload()
    invoice = invoices.get(purchase_invoice_evidence_id)
    if invoice is None:
        return _missing_purchase_invoice_issue(
            transaction_id=transaction_id,
            purchase_invoice_evidence_id=purchase_invoice_evidence_id,
            category_id=category_id,
        )
    reference_issue = _purchase_invoice_reference_issue(
        invoice,
        bucket_id=bucket_id,
        transaction_id=transaction_id,
        purchase_invoice_evidence_id=purchase_invoice_evidence_id,
        category_id=category_id,
    )
    if reference_issue is not None:
        return reference_issue
    return _purchase_invoice_payload_for_totals(
        invoice,
        transaction=transaction,
        purchase_invoice_evidence_id=purchase_invoice_evidence_id,
        authority=authority,
    )


def _missing_purchase_invoice_issue(
    *,
    transaction_id: str,
    purchase_invoice_evidence_id: str,
    category_id: str | None,
) -> RentaLedgerAggregationIssue:
    """Describe an evidence reference absent from the confirmed invoice catalogue."""
    # The evidence reference addresses two id spaces and only the invoice
    # catalogue carries the fiscal totals this fold-in needs, so a miss here is
    # NOT proof the reference is broken: it is also what a legitimately
    # registered, not-yet-confirmed evidence record looks like from this side.
    # Naming both cases keeps the operator from hunting a phantom missing record.
    return RentaLedgerAggregationIssue(
        transaction_id=transaction_id,
        purchase_invoice_evidence_id=purchase_invoice_evidence_id,
        category_id=category_id,
        reason=RentaLedgerAggregationIssueReason.MISSING_PURCHASE_INVOICE_EVIDENCE,
        detail=(
            "transaction references no confirmed invoice in the catalogue, so this expense carries no "
            "invoice totals to fold in; if the reference names a registered evidence record, confirming "
            "it into an invoice does NOT repoint this transaction, and no verb currently replaces an "
            "already-set purchase-invoice-evidence reference -- so record the expense against the "
            "confirmed invoice on a transaction that has no evidence reference yet"
        ),
    )


def _purchase_invoice_reference_issue(
    invoice: Invoice,
    *,
    bucket_id: str,
    transaction_id: str,
    purchase_invoice_evidence_id: str,
    category_id: str | None,
) -> RentaLedgerAggregationIssue | None:
    """Validate bucket, kind, and reciprocal-link constraints for one invoice."""
    if invoice.bucket_id != bucket_id:
        return RentaLedgerAggregationIssue(
            transaction_id=transaction_id,
            purchase_invoice_evidence_id=purchase_invoice_evidence_id,
            category_id=category_id,
            reason=RentaLedgerAggregationIssueReason.PURCHASE_INVOICE_EVIDENCE_BUCKET_MISMATCH,
            detail="transaction references purchase invoice evidence outside the active bucket",
        )
    if invoice.kind is not InvoiceKind.RECEIVED:
        return RentaLedgerAggregationIssue(
            transaction_id=transaction_id,
            purchase_invoice_evidence_id=purchase_invoice_evidence_id,
            category_id=category_id,
            reason=RentaLedgerAggregationIssueReason.UNSUPPORTED_PURCHASE_INVOICE_EVIDENCE_KIND,
            detail=f"purchase invoice evidence kind {invoice.kind.value!r} is not RECEIVED",
        )
    if transaction_id not in invoice.linked_transaction_ids:
        return RentaLedgerAggregationIssue(
            transaction_id=transaction_id,
            purchase_invoice_evidence_id=purchase_invoice_evidence_id,
            category_id=category_id,
            reason=RentaLedgerAggregationIssueReason.PURCHASE_INVOICE_EVIDENCE_LINK_MISMATCH,
            detail="transaction and purchase invoice evidence links are not reciprocal",
        )
    if len(invoice.linked_transaction_ids) != 1:
        return RentaLedgerAggregationIssue(
            transaction_id=transaction_id,
            purchase_invoice_evidence_id=purchase_invoice_evidence_id,
            category_id=category_id,
            reason=RentaLedgerAggregationIssueReason.PARTIAL_OR_MULTI_TRANSACTION_PURCHASE_INVOICE_EVIDENCE,
            detail="first-slice aggregation only accepts one transaction per purchase invoice evidence record",
        )
    return None


def _purchase_invoice_payload_for_totals(
    invoice: Invoice,
    *,
    transaction: Transaction,
    purchase_invoice_evidence_id: str,
    authority: GovernedFactSource,
) -> _PurchaseInvoiceEvidencePayload | RentaLedgerAggregationIssue:
    """Reconcile the payment with the invoice and project the invoice's EUR totals.

    The comparison is the one every linked invoice reads, tolerance included: what the
    invoice leaves to be paid, against the movement in the one currency that needs no
    rate or else in EUR. An invoice with no EUR value has no figure to fold in, so it is
    refused however its own-currency figures compare.
    """
    comparison = settlement_comparison(invoice, (transaction,), authority=authority)
    base_total_eur = invoice.base_total_eur
    iva_total_eur = invoice.iva_total_eur
    if comparison is None or base_total_eur is None or iva_total_eur is None:
        return RentaLedgerAggregationIssue(
            transaction_id=transaction.transaction_id,
            purchase_invoice_evidence_id=purchase_invoice_evidence_id,
            category_id=transaction.category_id,
            reason=RentaLedgerAggregationIssueReason.AMOUNT_MISMATCH,
            detail="linked invoice or transaction has no EUR value to compare or fold in",
        )
    # A refund on a correction has no reading of its own here: the correction netting owns it.
    if not comparison.settled and (is_rectificativa(invoice, authority=authority) or not comparison.reversed):
        return RentaLedgerAggregationIssue(
            transaction_id=transaction.transaction_id,
            purchase_invoice_evidence_id=purchase_invoice_evidence_id,
            category_id=transaction.category_id,
            reason=RentaLedgerAggregationIssueReason.AMOUNT_MISMATCH,
            detail="linked transaction amount does not match invoice grand total",
        )
    return _PurchaseInvoiceEvidencePayload(
        invoice_issue_date=invoice.issued_at,
        taxable_base=base_total_eur,
        iva_amount=iva_total_eur,
        recargo_amount=invoice.recargo_amount_eur,
    )
