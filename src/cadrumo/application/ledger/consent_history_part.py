"""Which half of the off-host consent history a page lists."""

from __future__ import annotations

from enum import StrEnum


class ConsentHistoryPart(StrEnum):
    """Which half of the consent history a page lists.

    ``DISPATCHES`` are the documents sent off this computer to be read;
    ``ARTEFACTS`` are the stored readings an off-host read made, or whose
    reader cannot be established.
    """

    DISPATCHES = "dispatches"
    ARTEFACTS = "artefacts"


__all__ = ["ConsentHistoryPart"]
