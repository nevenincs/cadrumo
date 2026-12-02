"""Accent-blind matching for the command palette.

Textual's fuzzy matcher compares characters exactly, so "Diagnostico" never
matched "Diagnóstico". Folding is applied per character and keeps the string
length, so the match offsets still index the original text for highlighting.
"""

from __future__ import annotations

import unicodedata
from typing import override

from textual.command import Provider
from textual.content import Content
from textual.fuzzy import Matcher
from textual.style import Style


def fold_accents(text: str) -> str:
    """Replace each accented letter by its base letter, one character for one."""
    folded: list[str] = []
    for char in text:
        decomposed = unicodedata.normalize("NFD", char)
        base, marks = decomposed[:1], decomposed[1:]
        folded.append(base if marks and all(unicodedata.combining(mark) for mark in marks) else char)
    return "".join(folded)


class AccentBlindMatcher(Matcher):
    """A fuzzy matcher that ignores accents on both the query and the candidate."""

    def __init__(self, query: str, *, match_style: Style | None = None, case_sensitive: bool = False) -> None:
        """Fold the typed query once."""
        super().__init__(fold_accents(query), match_style=match_style, case_sensitive=case_sensitive)

    @override
    def match(self, candidate: str) -> float:
        """Score the candidate with its accents folded."""
        return super().match(fold_accents(candidate))

    @override
    def highlight(self, candidate: str) -> Content:
        """Highlight the folded match on the original, accented text."""
        content = Content.from_markup(candidate)
        score, offsets = self.fuzzy_search.match(self.query, fold_accents(candidate))
        if not score:
            return content
        for offset in offsets:
            if not candidate[offset].isspace():
                content = content.stylize(self.match_style, offset, offset + 1)
        return content


class AccentBlindProvider(Provider):
    """A palette provider whose matcher ignores accents."""

    @override
    def matcher(self, user_input: str, case_sensitive: bool = False) -> Matcher:
        """Return the accent-blind matcher for the typed text."""
        return AccentBlindMatcher(user_input, match_style=self.match_style, case_sensitive=case_sensitive)
