"""The justificante a filed-record import brings from a local PDF, and the custody that keeps it.

AEAT issues the *justificante de presentación* as a PDF that states the receipt
itself (CSV, taxpayer, modelo, ejercicio and period) on its first page and the
filed declaration on the pages after it. A person who holds that PDF holds both
the filed figures and the receipt, so the import reads the figures from it and
keeps the receipt in encrypted custody beside the filing record it binds.

The receipt's CSV is printed in the PDF the person brought, so importing it asks
for no separately supplied code: the import's own request, which is retained
only in secure custody, names the CSV as the evidence reference, and the
reference must equal the CSV the receipt prints.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.justificante.schema import Justificante

__all__ = ["HeldJustificante", "HeldJustificanteCustody", "HeldJustificanteCustodyFactory"]


@dataclass(frozen=True, slots=True)
class HeldJustificante:
    """One receipt read from a local PDF: its parsed metadata and the exact bytes it was read from."""

    justificante: Justificante
    pdf_bytes: bytes = field(repr=False)


class HeldJustificanteCustody(Protocol):
    """Keep a held receipt's bytes and metadata in the profile's encrypted custody."""

    def keep(self, receipt: HeldJustificante, /) -> bool:
        """Store ``receipt``; return whether anything was written that was not already kept."""
        ...


type HeldJustificanteCustodyFactory = Callable[[str, PinnedAuthorityOperation], HeldJustificanteCustody]
