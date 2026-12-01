"""Inert namespace for evidence-bundle audit services.

The evidence bundle is a bucket-scoped, work-unit-bound
:class:`EvidenceBundle` manifest plus :class:`EvidenceRecordRef` records
used to record the provenance of a modelo calculation, verification, or
filing for offline inspection. Bundles are durable
artifacts stored inside the active bucket; they are not the source of
relational truth.

Bundle manifests can reference :class:`~WorkUnit`,
:class:`~CalculationRevision`, and
:class:`~ModeloRecord` payloads by stable id, with each
record typed by :class:`domain.buckets.event.BucketEventObjectType`. They are
audit packaging records, not purchase-invoice evidence or official AEAT filing
evidence claims.

The persisted manifest is encrypted bucket-local state reached through the
required :class:`EvidenceBundlePorts` capabilities supplied by outer
composition.

Verbs supported by the operator surface (`aeat app modelo audit ...`):
    show     - render the bundle's manifest and referenced records
    check    - re-verify the bundle's integrity (report-only)

The audit surface never contacts AEAT and never performs live submission.

Models are defined in ``models``, required capabilities in ``ports``, and
service operations in ``service``. The package initializer exports no symbols.

See Also:
    :class:`EvidenceBundleService`
        Build and verify service for audit bundles.
    :class:`EvidenceBundlePorts`
        Required application capabilities for one bucket-bound service call.
    :class:`EvidenceBundleVerificationReport`
        Integrity-check summary emitted by the ``check`` flow.
    :class:`BundleVerificationState`
        Closed verification state vocabulary for bundle manifests.
    :class:`application.ledger.evidence.PurchaseInvoiceEvidence`
        Source-document evidence for ledger rows.
    :class:`~ExternalEvidence`
        Official filing evidence stamped on current modelo filing records.
"""

from __future__ import annotations

__all__: tuple[str, ...] = ()
