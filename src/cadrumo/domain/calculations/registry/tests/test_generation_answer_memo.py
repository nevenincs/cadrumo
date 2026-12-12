"""Public registry answers are derived once per published generation and retain no components."""

from __future__ import annotations

import pytest

from ..authority import PinnedAuthorityOperation
from ..authority_artifact import AuthorityGenerationPin
from ..authority_store import AuthorityStoreCutoverError, GenerationAnswerMemo, SQLiteAuthorityReader

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def test_an_answer_is_derived_once_per_generation_and_only_missing_keys_are_derived(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    memo = GenerationAnswerMemo[str, int]()
    derived: list[str] = []

    def derive(key: str) -> int:
        derived.append(key)
        return len(key)

    reader, pin = authority_operation.reader, authority_operation.generation
    assert memo.answers(reader, pin, ("a", "bb"), derive) == {"a": 1, "bb": 2}
    assert memo.answers(reader, pin, ("bb", "ccc", "a"), derive) == {"bb": 2, "ccc": 3, "a": 1}
    assert memo.answer(reader, pin, "a", lambda: derive("a")) == 1

    assert derived == ["a", "bb", "ccc"]


def test_a_reader_that_is_not_an_admitted_published_database_is_asked_every_time(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    memo = GenerationAnswerMemo[str, int]()
    derived: list[str] = []

    def derive() -> int:
        derived.append("key")
        return 1

    for _ in range(2):
        memo.answer(object(), authority_operation.generation, "key", derive)

    assert derived == ["key", "key"]


def test_a_pin_of_another_reader_incarnation_is_refused(authority_operation: PinnedAuthorityOperation) -> None:
    memo = GenerationAnswerMemo[str, int]()
    foreign = AuthorityGenerationPin(authority_operation.generation.logical_generation, "0" * 64)

    with pytest.raises(AuthorityStoreCutoverError):
        memo.answer(authority_operation.reader, foreign, "key", lambda: 1)


def test_deriving_an_answer_leaves_the_shared_component_budget_as_it_found_it(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    memo = GenerationAnswerMemo[None, int]()
    reader = authority_operation.reader
    assert isinstance(reader, SQLiteAuthorityReader)
    before = reader.stats()

    def derive() -> int:
        return sum(
            len(authority_operation.revision(modelo, metadata.id).live_cross_references)
            for modelo in authority_operation.modelo_ids()
            for metadata in authority_operation.modelo_directory(modelo).revisions
        )

    assert memo.answer(authority_operation.reader, authority_operation.generation, None, derive) >= 0
    after = reader.stats()

    assert (after.entries, after.retained_weight) == (before.entries, before.retained_weight)
