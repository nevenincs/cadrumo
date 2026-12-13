"""Adapter that reads a fetched notification document in memory."""

from __future__ import annotations

from ....application.live.notification_ports import NotificationDocumentProtocol, NotificationParseRefusal
from ....core.time.clock import today_madrid
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.notifications.sancion import SancionLiquidacion
from ..pdf.page_text_extraction import extract_pages_text_from_bytes
from .errors import NotificacionParseError, SancionArithmeticError, SancionParseError
from .sancion import parse_sancion_document


def _sancion_refusal(exc: SancionParseError) -> NotificationParseRefusal:
    """Name the failing step of a sanción reading without repeating its text.

    The parser's message can quote printed tokens, so only the exception's
    class and its field-name inventory decide the code.
    """
    if isinstance(exc, SancionArithmeticError):
        return NotificationParseRefusal.FIGURES_INCONSISTENT
    if exc.missing:
        return NotificationParseRefusal.FIGURES_MISSING
    if exc.malformed:
        return NotificationParseRefusal.FIGURES_MALFORMED
    if exc.ambiguous:
        return NotificationParseRefusal.FIGURES_AMBIGUOUS
    return NotificationParseRefusal.REDUCTION_RULES_UNAVAILABLE


class NotificationDocumentReader:
    """Extract and parse one fetched notification document without storage."""

    def read(
        self, document: NotificationDocumentProtocol, *, operation: PinnedAuthorityOperation
    ) -> tuple[SancionLiquidacion | None, NotificationParseRefusal | None]:
        """Return the complete reading, or the coded reason there is none."""
        try:
            pages = extract_pages_text_from_bytes(
                document.pdf_bytes,
                error_class=NotificacionParseError,
                pdf_label="an AEAT notification document",
                source_label="the fetched notification PDF",
            )
        except NotificacionParseError:
            return None, NotificationParseRefusal.DOCUMENT_UNREADABLE

        try:
            return (
                parse_sancion_document(
                    "\n".join(pages),
                    certificado_id=str(document.certificado_id),
                    document_sha256=document.pdf_sha256,
                    effective_date=today_madrid(),
                    authority=operation,
                ),
                None,
            )
        except SancionParseError as exc:
            return None, _sancion_refusal(exc)


__all__ = ["NotificationDocumentReader"]
