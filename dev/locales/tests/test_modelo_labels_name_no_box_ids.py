"""A box's label and help say what the box holds in words, never by bracketed box numbers.

A filer reads "Resultado del régimen simplificado ([54] - [57])" as a code to
decode: the bracketed numbers name other boxes by position rather than saying
what is added or taken away. The 390 and 303 labels were rewritten in words;
this holds every modelo's catalogue in every locale to that, so a bracketed box
id cannot come back.

Some modelos still carry them and are listed by name below. The list only
shrinks: a listed modelo that no longer carries any fails until it is taken
off, so a modelo once worded stays held.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import pytest
import yaml

from dev.paths import REPO_ROOT

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]

_LOCALES = ("es", "en", "ca", "hu")
_SCHEMA_ROOT = REPO_ROOT / "src" / "cadrumo" / "locales"
#: A box cited by its number in brackets: ``[48]``, ``[0728]``, ``[ 55 ]``.
_BOX_ID = re.compile(r"\[\s*\d{1,4}\s*\]")
#: The strings a filer reads for a box.
_WORDED_FIELDS = frozenset({"label", "help"})
#: Modelos whose labels still cite boxes by bracketed number, pending their rewrite in words.
_NOT_YET_WORDED = frozenset({"100", "122", "151", "200", "202", "210", "309", "322", "341", "353", "490", "604"})


def _catalogues(locale: str) -> list[Path]:
    return sorted((_SCHEMA_ROOT / locale / "modelo" / "schema").glob("*.yml"))


@cache
def _box_id_strings(path: Path) -> tuple[str, ...]:
    """The dotted keys of the labels and help in ``path`` that cite a box by its bracketed number."""
    found: list[str] = []

    def walk(node: object, keys: tuple[str, ...]) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, (*keys, str(key)))
        elif isinstance(node, str) and keys and keys[-1] in _WORDED_FIELDS and _BOX_ID.search(node):
            found.append(".".join(keys))

    walk(yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.CSafeLoader), ())
    return tuple(found)


@pytest.mark.parametrize("locale", _LOCALES)
def test_no_worded_modelo_cites_a_box_by_bracketed_number(locale: str) -> None:
    catalogues = _catalogues(locale)
    assert catalogues, f"{locale} ships no modelo schema catalogues"
    cited = {
        path.stem: keys for path in catalogues if path.stem not in _NOT_YET_WORDED and (keys := _box_id_strings(path))
    }
    assert not cited, {modelo: keys[:3] for modelo, keys in cited.items()}


@pytest.mark.parametrize("locale", _LOCALES)
def test_the_not_yet_worded_list_only_names_modelos_that_still_cite_boxes(locale: str) -> None:
    present = {path.stem: path for path in _catalogues(locale)}
    worded = sorted(
        modelo for modelo in _NOT_YET_WORDED if modelo not in present or not _box_id_strings(present[modelo])
    )
    assert not worded, f"take these off the not-yet-worded list: {worded}"
