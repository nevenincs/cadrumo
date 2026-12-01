"""Read the economic activities the taxpayer profile declares, for an element's activity."""

from __future__ import annotations

from collections.abc import Mapping

from ...core.tipos_actividad import TipoActividad
from ..user_profile.completeness import profile_section_rows

_ACTIVITY_SECTION = "activities"
_ACTIVITY_TIPO_FIELD = "tipo_actividad"
_TIPOS = frozenset(TipoActividad)


def declared_activities(path_values: Mapping[str, str] | None) -> tuple[TipoActividad, ...]:
    """List the tipo de actividad of each activity row the profile declares, in row order, once each.

    An element's activity can only be one the taxpayer carries on, so these are the
    activities an element may be stated under. A row that names no tipo, or one outside
    the Modelo 036 table, offers nothing; a profile with no activity offers none.
    """
    if path_values is None:
        return ()
    prefix = f"{_ACTIVITY_SECTION}."
    present = [path for path, value in path_values.items() if path.startswith(prefix) and value.strip()]
    found: list[TipoActividad] = []
    for row in profile_section_rows(_ACTIVITY_SECTION, present):
        path = ".".join(part for part in (_ACTIVITY_SECTION, row, _ACTIVITY_TIPO_FIELD) if part)
        token = path_values.get(path, "").strip()
        if token in _TIPOS and (tipo := TipoActividad(token)) not in found:
            found.append(tipo)
    return tuple(found)


__all__ = ["declared_activities"]
