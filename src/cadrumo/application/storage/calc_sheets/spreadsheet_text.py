"""Keep record text from being read as a spreadsheet formula.

A description, counterparty or note comes from a person or a statement file,
and a spreadsheet program reads a cell that starts with ``=``, ``+``, ``-``,
``@``, a tab or a carriage return as a formula. One policy decides which text
is formula-like; each carrier applies it the way it can:

- a typed spreadsheet cell keeps the text unchanged and is written as text,
  with the cell's hidden quote prefix where the format has one;
- a delimited text file (CSV, TSV) has no cell type, so the text gains a
  leading apostrophe, the mark spreadsheet programs read as "this is text".

A plain number such as ``-12.50`` is not formula-like: a figure written as text
keeps its sign. Authored formula cells are a separate channel and never pass
through here.
"""

from __future__ import annotations

import re
from typing import Final

_FORMULA_LEADS: Final[frozenset[str]] = frozenset({"=", "+", "-", "@", "\t", "\r"})
_PLAIN_NUMBER: Final[re.Pattern[str]] = re.compile(r"[+-]?\d[\d.,]*")
_TEXT_MARK: Final[str] = "'"


def is_formula_like(text: str) -> bool:
    """Whether a spreadsheet program would read ``text`` as a formula rather than as words."""
    return bool(text) and text[0] in _FORMULA_LEADS and _PLAIN_NUMBER.fullmatch(text) is None


def neutralise_csv_text(text: str) -> str:
    """Return ``text`` for a delimited file: a formula-like value gains a leading apostrophe."""
    return _TEXT_MARK + text if is_formula_like(text) else text


__all__ = ["is_formula_like", "neutralise_csv_text"]
