"""Service-layer helpers over :class:`AttachmentStoreProtocol`.

Thin orchestration on top of :class:`AttachmentStoreProtocol` primitives:
ingest a file from disk, build the corresponding :class:`Attachment`
manifest, persist it, and expose simple read paths for callers that
do not need the full repository API.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ...core.identity.bucket import BucketId
from ...core.logging import get_logger
from ...core.models import STRICT_FROZEN_CONFIG, STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.time.utc import UtcInstant
from .enums import AttachmentKind, AttachmentSource
from .models import Attachment
from .protocols import AttachmentStoreProtocol

_logger = get_logger(__name__)
_BYTES_CONTENT_CONFIG: ConfigDict = {**STRICT_FROZEN_HIDDEN_INPUT_CONFIG, "arbitrary_types_allowed": True}


class AttachmentIngestionRequest(BaseModel):
    """Typed manifest facts for one attachment capture."""

    model_config = STRICT_FROZEN_CONFIG

    kind: AttachmentKind
    source: AttachmentSource
    source_reference: str
    mime_type: str
    captured_at: UtcInstant
    bucket_id: BucketId | None = None
    captured_by: str | None = None
    source_command: str | None = None
    link_transaction_ids: tuple[str, ...] = ()
    link_invoice_ids: tuple[str, ...] = ()
    metadata: Mapping[str, str] = Field(default_factory=dict)
    notes: str = ""


class AttachmentFileContent(BaseModel):
    """One local file supplied to the attachment custody service."""

    model_config = STRICT_FROZEN_CONFIG

    path: Path


class AttachmentBytesContent(BaseModel):
    """One already-fetched byte payload supplied to the custody service."""

    model_config = _BYTES_CONTENT_CONFIG

    data: bytes | bytearray = Field(repr=False)


@dataclass(frozen=True)
class _StoredAttachment:
    """Content-addressed storage result passed to the sole manifest writer."""

    sha256: str
    bytes_size: int


def _store_content(
    store: AttachmentStoreProtocol,
    content: AttachmentFileContent | AttachmentBytesContent,
) -> _StoredAttachment:
    """Store one typed content source and return its address and exact byte count."""
    if isinstance(content, AttachmentFileContent):
        sha256, bytes_size = store.put_file(content.path)
        return _StoredAttachment(sha256=sha256, bytes_size=bytes_size)
    sha256 = store.put_bytes(content.data)
    return _StoredAttachment(sha256=sha256, bytes_size=len(content.data))


def _persist_attachment(
    store: AttachmentStoreProtocol,
    *,
    stored: _StoredAttachment,
    request: AttachmentIngestionRequest,
) -> Attachment:
    """Build and persist the manifest through the sole attachment creation write path."""
    attachment = Attachment.model_validate(
        {
            "attachment_id": stored.sha256,
            "kind": request.kind,
            "source": request.source,
            "source_reference": request.source_reference,
            "sha256": stored.sha256,
            "mime_type": request.mime_type,
            "bytes_size": stored.bytes_size,
            "captured_at": request.captured_at,
            "captured_by": request.captured_by,
            "source_command": request.source_command,
            "linked_transaction_ids": request.link_transaction_ids,
            "linked_invoice_ids": request.link_invoice_ids,
            "bucket_id": request.bucket_id,
            "metadata": request.metadata,
            "notes": request.notes,
        },
    )
    store.write_manifest(attachment)
    return attachment


def add_attachment(
    store: AttachmentStoreProtocol,
    *,
    content: AttachmentFileContent | AttachmentBytesContent,
    request: AttachmentIngestionRequest,
) -> Attachment:
    """Store one typed file or byte payload and persist its attachment manifest."""
    _logger.debug("ingesting attachment kind=%s source=%s", request.kind.value, request.source.value)
    stored = _store_content(store, content)
    attachment = _persist_attachment(
        store,
        stored=stored,
        request=request,
    )
    _logger.info(
        "added attachment kind=%s source=%s bytes=%d",
        request.kind.value,
        request.source.value,
        stored.bytes_size,
    )
    return attachment


def _link_attachment(
    store: AttachmentStoreProtocol,
    *,
    attachment_id: str,
    related_id: str,
    field: Literal["linked_invoice_ids", "linked_transaction_ids"],
    related_kind: Literal["invoice", "transaction"],
) -> Attachment:
    """Append one typed relation to a manifest through the sole update write path."""
    attachment = store.load_manifest(attachment_id)
    related_ids = attachment.linked_invoice_ids if field == "linked_invoice_ids" else attachment.linked_transaction_ids
    if related_id in related_ids:
        return attachment
    updated = attachment.model_copy(update={field: (*related_ids, related_id)})
    store.write_manifest(updated)
    _logger.info("linked attachment to %s", related_kind)
    return updated


def link_attachment_invoice(
    store: AttachmentStoreProtocol,
    *,
    attachment_id: str,
    invoice_id: str,
) -> Attachment:
    """Append ``invoice_id`` to an already-persisted attachment's ``linked_invoice_ids``.

    Closes the provenance loop the other direction from ``add_attachment``'s
    ``link_invoice_ids`` parameter: that parameter can only be populated for an
    invoice that already exists *before* the evidence is captured, but the
    evidence-confirmation flow mints the :class:`~cadrumo.domain.invoices.models.Invoice`
    *after* the attachment is already stored. This helper re-persists the same
    manifest (attachment id and bytes unchanged) through the same
    :meth:`AttachmentStoreProtocol.write_manifest` write path
    (``aeat-architecture-boundaries``), with ``invoice_id`` appended.

    Idempotent by construction: :class:`Attachment`'s
    ``linked_invoice_ids`` validator deduplicates and preserves first-seen
    order, so calling this twice with the same ``invoice_id`` is a no-op --
    the manifest's byte content after the second call is identical to after
    the first (a real re-confirm safely re-links without growing the tuple).

    Args:
        store: Backing :class:`AttachmentStoreProtocol`.
        attachment_id: SHA-256 of the attachment bytes to update.
        invoice_id: Stable :class:`~cadrumo.domain.invoices.models.Invoice` identifier
            to record as evidenced by this attachment.

    Returns:
        The re-persisted :class:`Attachment` manifest carrying ``invoice_id``
        in :attr:`Attachment.linked_invoice_ids`.
    """
    return _link_attachment(
        store,
        attachment_id=attachment_id,
        related_id=invoice_id,
        field="linked_invoice_ids",
        related_kind="invoice",
    )


def link_attachment_transaction(
    store: AttachmentStoreProtocol,
    *,
    attachment_id: str,
    transaction_id: str,
) -> Attachment:
    """Append ``transaction_id`` to a persisted attachment's ``linked_transaction_ids``.

    The transaction-side twin of :func:`link_attachment_invoice`, and for the
    same reason: ``add_attachment``'s ``link_transaction_ids``
    parameter can only be populated for a transaction that already exists
    *before* the evidence is captured, but the ledger evidence flow attaches an
    already-stored attachment to an existing transaction. Without this the link
    was recorded on the transaction only, so
    :meth:`~domain.attachments.protocols.AttachmentStoreProtocol.iter_manifests`
    filtered by ``linked_to=<transaction_id>`` could not
    discover an attachment the transaction itself cites -- even though the
    manifest models the link and the surrounding workflow documents the
    provenance as bidirectional.

    Re-persists the same manifest (attachment id and bytes unchanged) through
    the same :meth:`AttachmentStoreProtocol.write_manifest` write path
    (``aeat-architecture-boundaries``).

    Idempotent by construction: :class:`Attachment`'s
    ``linked_transaction_ids`` validator deduplicates and preserves first-seen
    order, so a repeated attach is a no-op rather than a growing tuple.

    Args:
        store: Backing :class:`AttachmentStoreProtocol`.
        attachment_id: SHA-256 of the attachment bytes to update.
        transaction_id: Stable ledger transaction identifier to record as
            supported by this attachment.

    Returns:
        The re-persisted :class:`Attachment` manifest carrying
        ``transaction_id`` in :attr:`Attachment.linked_transaction_ids`.
    """
    return _link_attachment(
        store,
        attachment_id=attachment_id,
        related_id=transaction_id,
        field="linked_transaction_ids",
        related_kind="transaction",
    )
