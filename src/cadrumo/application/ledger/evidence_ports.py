"""Application-owned capabilities for purchase-invoice evidence.

The evidence service coordinates a bucket catalogue, secure attachment custody,
and bucket-event history.  The concrete encrypted repositories and attachment
manifest service are composed by an executable root and translated into these
narrow application contracts before they reach the service.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from ...core.identity.digest import ContentDigest
from ...core.secure_object_write import SecureObjectWrite
from ...domain.attachments.protocols import AttachmentStoreProtocol
from ...domain.buckets.protocols import BucketEventHistoryRepositoryProtocol
from .evidence_input_ports import EvidenceDocumentShapeProbe

if TYPE_CHECKING:
    from .evidence import PurchaseInvoiceEvidence


class PurchaseInvoiceEvidenceRepositoryProtocol(Protocol):
    """Bucket-scoped evidence catalogue capability: one stored row per record."""

    def load(self, *, bucket_id: str) -> tuple[PurchaseInvoiceEvidence, ...]:
        """Return every record persisted for ``bucket_id``, oldest first."""
        ...

    def page(
        self, *, bucket_id: str, before_row_id: int | None, limit: int
    ) -> tuple[tuple[int, PurchaseInvoiceEvidence], ...]:
        """Return at most ``limit`` records stored before ``before_row_id``, newest first, each with its row id.

        Only the rows returned are read.
        """
        ...

    def get(self, *, bucket_id: str, evidence_id: str) -> PurchaseInvoiceEvidence | None:
        """Return the record with ``evidence_id``, read by its key, or ``None``."""
        ...

    def holding_source(self, *, bucket_id: str, source_sha256: str) -> tuple[PurchaseInvoiceEvidence, ...]:
        """Return the records of one source document, read by a keyed lookup."""
        ...

    def row_count(self, *, bucket_id: str) -> int:
        """Return how many records ``bucket_id`` holds, from a maintained count."""
        ...


@runtime_checkable
class RevisionGuardedPurchaseInvoiceEvidenceRepositoryProtocol(
    PurchaseInvoiceEvidenceRepositoryProtocol,
    Protocol,
):
    """Optional mutation capability for atomic evidence-and-event writes.

    Read callers need only the ordinary catalogue port. Evidence add,
    update, and remove require this stronger capability: they read the
    catalogue's mutation revision, then commit their rows with their bucket
    event in one secure-object batch only if no other mutation came between.
    """

    def mutation_revision(self, *, bucket_id: str) -> str:
        """Return the revision the next mutation of ``bucket_id``'s catalogue is guarded on."""
        ...

    def commit_if_revision(
        self,
        *,
        bucket_id: str,
        inserted: Sequence[PurchaseInvoiceEvidence] = (),
        replaced: Sequence[PurchaseInvoiceEvidence] = (),
        removed: Sequence[str] = (),
        expected_revision_id: str,
        extra_writes: tuple[SecureObjectWrite, ...],
    ) -> None:
        """Commit new, changed and removed rows with sibling writes iff the catalogue is still at the revision."""
        ...


@dataclass(frozen=True, slots=True)
class EvidenceAttachmentIngestRequest:
    """Application facts needed to place one evidence file in secure custody."""

    bucket_id: str
    source_path: Path
    media_kind: str
    mime_type: str
    captured_at: datetime
    actor: str
    expected_content_digest: ContentDigest | None = None
    source_bytes: bytes | bytearray | None = field(default=None, repr=False)


class EvidenceAttachmentIngestorProtocol(Protocol):
    """Capability that stores evidence bytes and returns their content address."""

    def ingest(self, request: EvidenceAttachmentIngestRequest) -> ContentDigest:
        """Store the admitted file and return its content-addressed identifier."""
        ...


@runtime_checkable
class ProfileBoundEvidenceAttachmentIngestorProtocol(EvidenceAttachmentIngestorProtocol, Protocol):
    """Optional custody identity used by registered exact-profile add workers."""

    @property
    def secure_object_repository(self) -> object | None:
        """Expose the concrete secure repository used by this attachment ingestor."""
        ...


@dataclass(frozen=True, slots=True)
class LedgerEvidencePorts:
    """Required authorities for one purchase-invoice evidence invocation."""

    evidence_repository: PurchaseInvoiceEvidenceRepositoryProtocol
    attachment_ingestor: EvidenceAttachmentIngestorProtocol
    bucket_event_repository: BucketEventHistoryRepositoryProtocol
    document_shape_probe: EvidenceDocumentShapeProbe
    """Classifies the evidence file's own bytes, so an unreadable document is refused before custody."""


class LedgerEvidencePortsFactory(Protocol):
    """Construct the complete evidence bundle for one profile bucket."""

    def __call__(self, *, bucket_id: str) -> LedgerEvidencePorts:
        """Return all evidence capabilities bound to ``bucket_id``."""
        ...


@dataclass(frozen=True, slots=True)
class LedgerEvidenceVerifyPorts:
    """Authorities for checking one evidence record's stored bytes and keeping the finding.

    ``attachment_store`` reads the bytes the record names; ``evidence`` keeps the
    finding. Both are bound to the same profile custody.
    """

    evidence: LedgerEvidencePorts
    attachment_store: AttachmentStoreProtocol


class LedgerEvidenceVerifyPortsFactory(Protocol):
    """Construct the evidence check bundle for one profile bucket."""

    def __call__(self, *, bucket_id: str) -> LedgerEvidenceVerifyPorts:
        """Return the evidence check capabilities bound to ``bucket_id``."""
        ...


__all__ = [
    "EvidenceAttachmentIngestRequest",
    "EvidenceAttachmentIngestorProtocol",
    "LedgerEvidencePorts",
    "LedgerEvidencePortsFactory",
    "LedgerEvidenceVerifyPorts",
    "LedgerEvidenceVerifyPortsFactory",
    "ProfileBoundEvidenceAttachmentIngestorProtocol",
    "PurchaseInvoiceEvidenceRepositoryProtocol",
    "RevisionGuardedPurchaseInvoiceEvidenceRepositoryProtocol",
]
