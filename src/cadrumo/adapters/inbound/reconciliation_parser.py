"""Inbound PDF parser composition for modelo reconciliation.

Core types:
:class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, override

from ...application.modelo.reconciliation_parsing import (
    FiledFicheroObservation,
    ReconciliationDeclaracionObservation,
    ReconciliationEvidenceParserPort,
)
from ...domain.filing.reconciliation.errors import ReconciliationDeclaracionParseError
from .declaracion.errors import DeclaracionParseError

if TYPE_CHECKING:
    from pathlib import Path

    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.calculations.registry.schema import RegistrySnapshot
    from ...domain.justificante.schema import Justificante


#: The declaration step a parse refusal stopped at, named in the receipt's field vocabulary.
_REFUSAL_FIELDS: dict[str, str] = {
    "adapters.inbound.declaracion.errors.tax_id_unresolved": "tax_id",
    "adapters.inbound.declaracion.errors.period_unresolved": "period",
    "adapters.inbound.declaracion.errors.template_not_detected": "modelo",
    "adapters.inbound.declaracion.errors.modelo_conflict": "modelo",
    "adapters.inbound.declaracion.errors.snapshot_modelo_conflict": "modelo",
    "adapters.inbound.declaracion.errors.year_conflict": "ejercicio",
    "adapters.inbound.declaracion.errors.registry_snapshot_required": "form_edition",
    "adapters.inbound.declaracion.errors.profile_unavailable": "form_edition",
    "adapters.inbound.declaracion.errors.profile_count_invalid": "form_edition",
}


def _unreadable_context(error: DeclaracionParseError) -> dict[str, str]:
    """Name what a declaration parse could not read, by printed box number or header field.

    An extraction failure names the boxes by the numbers the form prints; any
    other refusal names the header field it stopped at. Nothing read from the
    document is carried.
    """
    context = error.context or {}
    boxes = context.get("unreadable_boxes")
    key = error.translated_message
    field = _REFUSAL_FIELDS.get(key) if isinstance(key, str) else None
    return {
        "unreadable_fields": "" if field is None else field,
        "unreadable_boxes": boxes if isinstance(boxes, str) else "",
    }


class InboundReconciliationEvidenceParser(ReconciliationEvidenceParserPort):
    """Compose the shipped declaración and justificante PDF parsers.

    The PDF parser trees load on first parse, not when the host binds this port.
    """

    @override
    def parse_justificante(self, source: Path, *, operation: PinnedAuthorityOperation) -> Justificante:
        from .justificante.parser import parse_justificante

        return parse_justificante(source, authority=operation)

    @override
    def parse_justificante_bytes(self, source: bytes, *, operation: PinnedAuthorityOperation) -> Justificante:
        from .justificante.parser import parse_justificante_bytes

        return parse_justificante_bytes(source, authority=operation)

    @override
    def parse_declaracion(
        self, source: Path, *, modelo: str, filing_year: int, period: str, operation: PinnedAuthorityOperation
    ) -> ReconciliationDeclaracionObservation:
        from .declaracion.parser import parse_declaracion

        try:
            return parse_declaracion(
                source, modelo_override=modelo, año_override=filing_year, period_override=period, operation=operation
            )
        except DeclaracionParseError as error:
            raise ReconciliationDeclaracionParseError(
                "filed declaración evidence could not be parsed",
                context=_unreadable_context(error),
            ) from error

    @override
    def parse_declaracion_bytes(
        self,
        source: bytes,
        *,
        modelo: str,
        filing_year: int,
        period: str,
        registry_snapshot: RegistrySnapshot | None,
        operation: PinnedAuthorityOperation,
    ) -> ReconciliationDeclaracionObservation:
        from .declaracion.parser import parse_declaracion_bytes

        try:
            return parse_declaracion_bytes(
                source,
                source_label="secure declaration PDF",
                modelo_override=modelo,
                año_override=filing_year,
                period_override=period,
                registry_snapshot=registry_snapshot,
                operation=operation,
            )
        except DeclaracionParseError as error:
            raise ReconciliationDeclaracionParseError(
                "filed declaración evidence could not be parsed",
                context=_unreadable_context(error),
            ) from error

    @override
    def read_filed_fichero_bytes(
        self,
        source: bytes,
        *,
        registry_snapshot: RegistrySnapshot,
        operation: PinnedAuthorityOperation,
    ) -> FiledFicheroObservation:
        from .declaracion.filed_fichero import read_filed_fichero

        return read_filed_fichero(snapshot=registry_snapshot, body=source, operation=operation)


__all__ = ["InboundReconciliationEvidenceParser"]
