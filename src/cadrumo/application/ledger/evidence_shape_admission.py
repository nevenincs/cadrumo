"""The single refusal for evidence bytes that match no readable document shape.

Evidence is admitted by what its bytes are, never by its file name or declared
MIME label. Both the add path (before any custody write) and the read path (after
custody) ask the same question of the same injected probe and refuse with the
same typed verdict, so a document the reader would refuse can never be stored as
evidence in the first place.

This module imports no persistence and none of the evidence record types, so the
add service and the read-path resolver can both depend on it without a cycle.
"""

from __future__ import annotations

from typing import Literal

from ...core.document_shape import PDF_HEADER_SEARCH_BYTES, DocumentShape, pdf_header_present
from .evidence_errors import PurchaseInvoiceEvidenceInputError
from .evidence_input_ports import EvidenceDocumentShapeProbe
from .preconditions import LedgerPreconditionCondition, ledger_no_recovery_verdict

__all__ = ["require_readable_document_shape"]


def require_readable_document_shape(
    data: bytes | bytearray,
    *,
    mime_type: str,
    probe: EvidenceDocumentShapeProbe,
) -> DocumentShape:
    """Return the shape of ``data``, refusing bytes that match no readable document shape.

    :attr:`DocumentShape.UNKNOWN` is the probe's own "never guessed at, always
    refused" verdict, so refusing on it moves the authority to the bytes. An
    empty payload, a PDF header followed by garbage and an unrecognised
    container are all ``UNKNOWN``.

    ``mime_type`` appears in the message only as the operator-visible breadcrumb
    for the document being judged (the label the producer or the file's extension
    gave it); it decides nothing.
    """
    document_shape = probe(data)
    if document_shape is DocumentShape.UNKNOWN:
        problem = _unreadable_problem(data)
        raise PurchaseInvoiceEvidenceInputError(
            f"evidence bytes (labelled {mime_type!r}) match no readable document shape: {problem}",
            translated_message=_PROBLEM_LOCALE_KEYS[problem],
            context={"header_search_bytes": PDF_HEADER_SEARCH_BYTES},
            precondition_verdict=ledger_no_recovery_verdict(
                LedgerPreconditionCondition.EVIDENCE_BYTES_READABLE,
                facts={"document_shape_recognized": False, "problem": problem},
            ),
        )
    return document_shape


type _UnreadableProblem = Literal["empty", "pdf_unopenable", "format_unrecognised"]

_PROBLEM_LOCALE_KEYS: dict[_UnreadableProblem, str] = {
    "empty": "errors.refused.ledger_evidence_empty",
    "pdf_unopenable": "errors.refused.ledger_evidence_pdf_unopenable",
    "format_unrecognised": "errors.refused.ledger_evidence_format_unrecognised",
}


def _unreadable_problem(data: bytes | bytearray) -> _UnreadableProblem:
    """Name what keeps bytes the probe refused from being read."""
    if not data:
        return "empty"
    if pdf_header_present(data):
        return "pdf_unopenable"
    return "format_unrecognised"
