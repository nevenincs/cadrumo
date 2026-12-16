"""Profile objects whose rows only their own registered operation may write.

Descendants, ascendants and the yearly average workforce are stored as indexed
row facts (``<object>.<n>.<leaf>``), and the household families also keep a
count beside their rows. Each family has one registered operation that admits a
whole row against its own rules -- a disability grade the descendant door
refuses, a cohabitation the ascendant door checks -- so a generic one-field
write at one of these paths would store what that door refuses. This module is
the one declaration of which paths belong to which operation; the generic doors
read it to refuse such a path and name the section that owns it.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from ...domain.user_profile.plantilla_media import PLANTILLA_MEDIA_PATH

PROFILE_PLANTILLA_MEDIA_OPERATION_DEFINITION_ID: Final = "user-profile.plantilla-media"

PROFILE_DESCENDANTS_OPERATION_DEFINITION_ID: Final = "user-profile.descendants"

PROFILE_ASCENDANTS_OPERATION_DEFINITION_ID: Final = "user-profile.ascendants"

DESCENDANT_OBJECT_PATH: Final = "renta_family.descendiente"
DESCENDANT_COUNT_PATH: Final = "renta_family.descendientes_count"

ASCENDANT_OBJECT_PATH: Final = "renta_family.ascendiente"
ASCENDANT_COUNT_PATH: Final = "renta_family.ascendientes_count"


GOVERNED_ROW_OPERATIONS: Final[Mapping[str, str]] = MappingProxyType(
    {
        DESCENDANT_OBJECT_PATH: PROFILE_DESCENDANTS_OPERATION_DEFINITION_ID,
        DESCENDANT_COUNT_PATH: PROFILE_DESCENDANTS_OPERATION_DEFINITION_ID,
        ASCENDANT_OBJECT_PATH: PROFILE_ASCENDANTS_OPERATION_DEFINITION_ID,
        ASCENDANT_COUNT_PATH: PROFILE_ASCENDANTS_OPERATION_DEFINITION_ID,
        PLANTILLA_MEDIA_PATH: PROFILE_PLANTILLA_MEDIA_OPERATION_DEFINITION_ID,
    }
)
"""Each governed path -- a row object or a family's row count -- to the operation that writes it."""

_GOVERNED_ROW_OBJECT_PATHS: Final[Mapping[str, str]] = MappingProxyType(
    {
        PROFILE_DESCENDANTS_OPERATION_DEFINITION_ID: DESCENDANT_OBJECT_PATH,
        PROFILE_ASCENDANTS_OPERATION_DEFINITION_ID: ASCENDANT_OBJECT_PATH,
        PROFILE_PLANTILLA_MEDIA_OPERATION_DEFINITION_ID: PLANTILLA_MEDIA_PATH,
    }
)


def governed_row_object_path(path: str) -> str | None:
    """Return the row object whose own operation alone writes ``path``, or ``None`` for an ordinary field.

    A path is governed when it equals a declared path or lies beneath one
    (``<path>.``); a count path resolves to the row object it counts.
    """
    for governed, operation_id in GOVERNED_ROW_OPERATIONS.items():
        if path == governed or path.startswith(f"{governed}."):
            return _GOVERNED_ROW_OBJECT_PATHS[operation_id]
    return None


__all__ = [
    "ASCENDANT_COUNT_PATH",
    "ASCENDANT_OBJECT_PATH",
    "DESCENDANT_COUNT_PATH",
    "DESCENDANT_OBJECT_PATH",
    "GOVERNED_ROW_OPERATIONS",
    "PROFILE_ASCENDANTS_OPERATION_DEFINITION_ID",
    "PROFILE_DESCENDANTS_OPERATION_DEFINITION_ID",
    "PROFILE_PLANTILLA_MEDIA_OPERATION_DEFINITION_ID",
    "governed_row_object_path",
]
