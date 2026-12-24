"""The use a revision is selected for, which decides how a year outside the support envelope is keyed."""

from __future__ import annotations

from enum import StrEnum

__all__ = ("RevisionSelectionUse",)


class RevisionSelectionUse(StrEnum):
    """What a selected revision is selected for."""

    #: Calculate, preview, verify or file. A year outside the support envelope
    #: is keyed to the nearest bound before an edition is chosen.
    OPERATION = "operation"
    #: Read a document already filed. It was written in the design of its own
    #: year and period, so an edition authored for exactly that coordinate is
    #: chosen even outside the envelope. Without one the choice is that of an
    #: operation.
    FILED_DOCUMENT = "filed_document"
