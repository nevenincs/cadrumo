"""Accent-blind matching for the command palette.

Textual's fuzzy matcher compares characters exactly, so "Diagnostico" never
matched "Diagnóstico". Folding is applied per character and keeps the string
length, so the match offsets still index the original text for highlighting.

Textual's matcher also builds every alignment of the query before it scores
one, and their number grows exponentially with the query: a few typed words
against one description exhaust the memory. Here one alignment is chosen in
time and memory bounded by the query length times the text length.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from typing import override

from textual.command import Provider
from textual.content import Content
from textual.fuzzy import FuzzySearch, Matcher
from textual.style import Style


def fold_accents(text: str) -> str:
    """Replace each accented letter by its base letter, one character for one."""
    folded: list[str] = []
    for char in text:
        decomposed = unicodedata.normalize("NFD", char)
        base, marks = decomposed[:1], decomposed[1:]
        folded.append(base if marks and all(unicodedata.combining(mark) for mark in marks) else char)
    return "".join(folded)


class BoundedFuzzySearch(FuzzySearch):
    """Textual's fuzzy search, scoring one chosen alignment instead of every possible one."""

    @override
    def match(self, query: str, candidate: str) -> tuple[float, Sequence[int]]:
        """Return the score and offsets of the best alignment, or ``(0.0, ())`` when there is none."""
        cache_key = (query, candidate)
        if (cached := self.cache.get(cache_key)) is not None:
            return cached
        result = self._scored(query, candidate)
        self.cache[cache_key] = result
        return result

    def _scored(self, query: str, candidate: str) -> tuple[float, Sequence[int]]:
        if not self.case_sensitive:
            query, candidate = query.lower(), candidate.lower()
        if not query:
            return 0.0, ()
        if (start := candidate.find(query)) != -1:
            offsets = range(start, start + len(query))
            return self.score(candidate, offsets) * (2.0 if candidate == query else 1.5), offsets
        aligned = _best_alignment(query, candidate, self.get_first_letters(candidate))
        return (self.score(candidate, aligned), aligned) if aligned else (0.0, ())


def _best_alignment(query: str, candidate: str, first_letters: frozenset[int]) -> tuple[int, ...]:
    """Return the offsets that spell ``query`` in order in the fewest runs, then on the most word starts.

    Each query letter keeps one best predecessor per position it occurs at, so
    the work is at most ``len(query) * len(candidate)`` steps.
    """
    if not _is_subsequence(query, candidate):
        return ()
    # One run fewer outweighs every word start the query could gain.
    run_cost = len(query) + 1
    reached: dict[int, int] = {}
    predecessors: list[dict[int, int]] = []
    for index, letter in enumerate(query):
        values: dict[int, int] = {}
        came_from: dict[int, int] = {}
        best_value, best_position = 0, -1
        for position, character in enumerate(candidate):
            if character == letter and (index == 0 or best_position != -1):
                value, previous = best_value - run_cost, best_position
                if (joined := reached.get(position - 1)) is not None and joined >= value:
                    value, previous = joined, position - 1
                values[position] = value + (position in first_letters)
                came_from[position] = previous
            if (before := reached.get(position)) is not None and (best_position == -1 or before > best_value):
                best_value, best_position = before, position
        reached = values
        predecessors.append(came_from)
    offset = max(reached, key=lambda position: reached[position])
    offsets = [offset]
    for came_from in reversed(predecessors[1:]):
        offset = came_from[offset]
        offsets.append(offset)
    return tuple(reversed(offsets))


def _is_subsequence(query: str, candidate: str) -> bool:
    remaining = iter(candidate)
    return all(letter in remaining for letter in query)


class AccentBlindMatcher(Matcher):
    """A fuzzy matcher that ignores accents on both the query and the candidate."""

    def __init__(self, query: str, *, match_style: Style | None = None, case_sensitive: bool = False) -> None:
        """Fold the typed query once."""
        super().__init__(fold_accents(query), match_style=match_style, case_sensitive=case_sensitive)
        self.fuzzy_search = BoundedFuzzySearch(case_sensitive)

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
