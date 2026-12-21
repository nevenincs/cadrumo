"""The ledger selection grammar's wire tokens are syntax only in the complete grammar."""

from __future__ import annotations

import pytest

from cadrumo.application.review.filter import ledger_filter_grammar

from ..signal_tokens import LEDGER_FILTER_VALUE_LISTS, filtered_translation_text

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


def _words(value: str) -> set[str]:
    return set(filtered_translation_text(value)[0].replace(":", " ").split())


def test_complete_grammar_removes_keys_and_value_lists_and_keeps_prose() -> None:
    words = _words(ledger_filter_grammar() + " misspeling")
    assert not {"status", "pending", "parser", "personal", "outgoing", "account", "direction"} & words
    assert {"Selection", "clauses", "description", "misspeling"} <= words


@pytest.mark.parametrize("index", range(len(LEDGER_FILTER_VALUE_LISTS)))
def test_a_changed_value_list_leaves_the_whole_cell_visible(index: int) -> None:
    values = LEDGER_FILTER_VALUE_LISTS[index]
    changed = ledger_filter_grammar().replace(values, values.replace(", ", ", extra, ", 1))
    assert "extra" in _words(changed)
    assert {"status", "direction"} <= _words(changed)


def test_value_lists_outside_the_grammar_stay_prose() -> None:
    value = " ".join(LEDGER_FILTER_VALUE_LISTS) + " status account"
    assert {"pending", "parser", "status", "account"} <= _words(value)
