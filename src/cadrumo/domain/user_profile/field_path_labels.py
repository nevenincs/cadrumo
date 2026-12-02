"""A profile fact named by the label the profile shows it with, from its schema address.

A refusal or finding that holds a fact as its dotted schema path
(``renta_taxpayer.birth_date``) reads it to the filer as the profile reads it
("Fecha de nacimiento"), never as the path. The path stays the structured
coordinate; only the words are derived from it.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

from ...core.i18n.render import lookup_translation
from .labels import profile_field_label_key

PROFILE_FIELD_PATH_LIST_SEPARATOR: Final[str] = ", "
"""How several profile field paths, and the labels they read as, are joined as one list."""

_SOURCE_LOCALE: Final[str] = "es"


def profile_field_path_label(path: str, *, locale: str) -> str:
    """Return the label of the fact at the dotted schema ``path`` in ``locale``, else in Spanish.

    A path no catalogue labels reads as it stands; the profile catalogue parity
    gate keeps every declared field labelled.
    """
    section_key, _, field_key = path.partition(".")
    key = profile_field_label_key(section_key, field_key)
    for candidate in (locale, _SOURCE_LOCALE):
        label = lookup_translation(key, locale=candidate)
        if label is not None and label:
            return label
    return path


def profile_field_paths_label(paths: Iterable[str], *, locale: str) -> str:
    """Return the labels of the facts at ``paths``, in order, joined as one list."""
    return PROFILE_FIELD_PATH_LIST_SEPARATOR.join(profile_field_path_label(path, locale=locale) for path in paths)


__all__ = ["PROFILE_FIELD_PATH_LIST_SEPARATOR", "profile_field_path_label", "profile_field_paths_label"]
