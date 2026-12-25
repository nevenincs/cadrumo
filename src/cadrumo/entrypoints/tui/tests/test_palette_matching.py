"""The palette matcher finds the letters it should and stays bounded for any query."""

from __future__ import annotations

import tracemalloc
from itertools import combinations

import pytest

from ..palette_matching import AccentBlindMatcher

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_DESCRIPTION = (
    "Importar extracto bancario  Lee los movimientos de un extracto, los presenta para su revisión y, "
    "una vez aceptados, los registra en el libro sin repetir ninguno de los que ya estaban anotados. "
    "Import a bank statement  Reads the transactions, presents them for review and records them in the ledger."
)
_PEAK_BYTES = 1024 * 1024


def _offsets(query: str, candidate: str) -> list[int]:
    return sorted(
        offset
        for span in AccentBlindMatcher(query).highlight(candidate).spans
        for offset in range(span.start, span.end)
    )


def test_scoring_does_not_hold_every_alignment_in_memory() -> None:
    # Tens of thousands of alignments: enough to exceed the bound, few enough to fail quickly.
    matcher = AccentBlindMatcher("a" * 6)
    tracemalloc.start()
    try:
        score = matcher.match("xa" * 20)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert score > 0
    assert peak < _PEAK_BYTES


@pytest.mark.parametrize(
    ("query", "matches"),
    [("import statement", True), ("iniciar sesion google", True), ("e" * 200, False), ("e " * 100, False)],
    ids=["import-statement", "iniciar-sesion-google", "200-repeated", "200-alternating"],
)
def test_a_long_query_against_a_long_description_is_answered(query: str, matches: bool) -> None:
    assert (AccentBlindMatcher(query).match(f"{_DESCRIPTION} {_DESCRIPTION}") > 0) is matches


def test_a_two_hundred_letter_scattered_query_still_matches() -> None:
    text = f"{_DESCRIPTION} {_DESCRIPTION}"
    query = text[::2][:200]

    assert query.lower() not in text.lower()
    assert AccentBlindMatcher(query).match(text) > 0


@pytest.mark.parametrize("query", ["ab", "aba", "bca", "cab", "aabb", "cc", "a b", "d"])
@pytest.mark.parametrize("candidate", ["abc abcab", "cab ba acb", "b a c a b", "aabbcc", "abd", ""])
def test_a_query_matches_exactly_when_its_letters_occur_in_order(query: str, candidate: str) -> None:
    spelled = any("".join(letters) == query for letters in combinations(candidate, len(query)))

    assert (AccentBlindMatcher(query).match(candidate) > 0) is spelled


def test_the_match_takes_whole_words_over_scattered_letters() -> None:
    text = "Iniciar la gestión sin sesión en Google"

    assert "".join(text[offset] for offset in _offsets("sesion google", text)) == "sesiónGoogle"
    assert _offsets("sesion google", text)[0] == text.index("sesión")


def test_the_match_prefers_word_starts_between_equally_whole_runs() -> None:
    assert _offsets("ac", "xa xc a c") == [6, 8]


def test_accents_are_ignored_in_the_query_and_in_the_text() -> None:
    assert AccentBlindMatcher("diagnostico").match("Diagnóstico") > 0
    assert AccentBlindMatcher("diagnóstico").match("Diagnostico") > 0


def test_a_closer_match_scores_higher() -> None:
    matcher = AccentBlindMatcher("iniciar sesion google")

    assert matcher.match("Iniciar sesión en Google") > matcher.match(_DESCRIPTION + " inicia sesiones con google") > 0
    assert AccentBlindMatcher("salir").match("Salir") > AccentBlindMatcher("salir").match("Salir ahora") > 0
