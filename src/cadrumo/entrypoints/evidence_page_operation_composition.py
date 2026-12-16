"""Concrete evidence catalogue, attachment custody, renderer and e-invoice reader for the page read."""

from __future__ import annotations

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ..adapters.inbound.einvoice.xml import MAX_XML_PAYLOAD_BYTES
from ..application.ledger.evidence_page_contracts import (
    EvidencePageMediaType,
    EvidencePageRenderer,
    LedgerEvidencePagePorts,
    RenderedEvidencePage,
)
from ..application.ledger.structured_invoice_ports import StructuredInvoiceRecord
from ..application.user_profile.access_errors import ProfileAccessRefusedError
from ..core.bucket_pointer import require_active_bucket_id
from ..core.identity.bucket import canonical_bucket_id
from ..domain.attachments.protocols import AttachmentStoreProtocol
from ..domain.calculations.registry.governed_fact_scope import GovernedFactSource
from .adapter_composition_ports import build_attachment_store
from .adapter_composition_work_ports import build_ledger_evidence_ports


class _DeferredPageRenderer:
    """The page renderer, whose image and PDF engines load on the first page drawn.

    Building the operation registry must not load them: only the worker that
    draws a page needs them.
    """

    def __init__(self) -> None:
        self._renderer: EvidencePageRenderer | None = None

    @property
    def max_source_bytes(self) -> int:
        """The largest document, in bytes, the renderer accepts."""
        return MAX_XML_PAYLOAD_BYTES

    def render(
        self,
        source: bytes,
        *,
        media_type: EvidencePageMediaType,
        page: int,
        max_width: int,
        max_image_bytes: int,
    ) -> RenderedEvidencePage:
        """Draw page ``page`` (1-based) of ``source`` with the engines loaded now."""
        if self._renderer is None:
            from ..adapters.inbound.pdf.page_image import PageImageRenderer

            self._renderer = PageImageRenderer()
        return self._renderer.render(
            source, media_type=media_type, page=page, max_width=max_width, max_image_bytes=max_image_bytes
        )


def _read_structured_invoice(data: bytes, *, authority: GovernedFactSource) -> StructuredInvoiceRecord:
    """Read a structured e-invoice's record with the e-invoice reader, loaded on the first one shown.

    Building the operation registry must not load the reader: only the worker
    that shows an e-invoice needs it.
    """
    from .ledger_evidence_extraction_composition import read_structured_invoice_record

    return read_structured_invoice_record(data, authority=authority)


def _attachment_store(bucket_id: str, /) -> AttachmentStoreProtocol:
    normalized_bucket_id = canonical_bucket_id(bucket_id)
    if require_active_bucket_id() != normalized_bucket_id:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    return build_attachment_store(normalized_bucket_id)


def build_ledger_evidence_page_operation_ports(
    *, renderer: EvidencePageRenderer | None = None
) -> LedgerEvidencePagePorts:
    """Provide guarded factories, the in-memory renderer and the e-invoice reader; construction opens no store."""
    return LedgerEvidencePagePorts(
        evidence_ports_factory=build_ledger_evidence_ports,
        attachment_store_factory=_attachment_store,
        renderer=_DeferredPageRenderer() if renderer is None else renderer,
        structured_reader=_read_structured_invoice,
    )


__all__ = ["build_ledger_evidence_page_operation_ports"]
