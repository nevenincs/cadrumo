"""Resolve the fingerprint of the purchase evidence a ledger row holds.

A row's ``purchase_invoice_evidence_id`` names either a registered purchase-invoice
evidence record, whose id is a short metadata digest, or a received catalogue invoice.
:func:`~cadrumo.application.ledger.evidence_reference.classify_evidence_reference`
owns which space an id belongs to; this module only says which digest an asset
acquisition records for each: the stored document's content digest for an evidence
record, and the content-derived invoice id for a catalogue invoice, which carries no
document of its own (see :class:`InvoiceCatalogue`).  An id that resolves to neither has no fingerprint.
"""

from __future__ import annotations

from collections.abc import Iterable

from ...domain.invoices.catalogue import InvoiceCatalogue
from ..ledger.evidence import PurchaseInvoiceEvidence
from ..ledger.evidence_reference import EvidenceReferenceOutcome, classify_evidence_reference


def stored_evidence_fingerprints(
    evidence_ids: Iterable[str],
    *,
    bucket_id: str,
    evidence_records: Iterable[PurchaseInvoiceEvidence],
    invoices: InvoiceCatalogue,
) -> dict[str, str]:
    """Map each evidence id that resolves for the bucket to the digest an acquisition records.

    A catalogue invoice id resolves against the given :class:`InvoiceCatalogue`.

    Returns:
        One entry per resolving id; an id naming nothing usable is omitted, never guessed.
    """
    records = tuple(evidence_records)
    fingerprints: dict[str, str] = {}
    for evidence_id in set(evidence_ids):
        reference = classify_evidence_reference(
            evidence_id,
            bucket_id=bucket_id,
            evidence_records=records,
            invoices=invoices,
        )
        if reference.outcome is EvidenceReferenceOutcome.PURCHASE_INVOICE_EVIDENCE and reference.record is not None:
            fingerprints[evidence_id] = reference.record.source_sha256
        elif reference.outcome is EvidenceReferenceOutcome.CATALOGUE_INVOICE and reference.invoice is not None:
            fingerprints[evidence_id] = reference.invoice.invoice_id
    return fingerprints


__all__ = ["stored_evidence_fingerprints"]
