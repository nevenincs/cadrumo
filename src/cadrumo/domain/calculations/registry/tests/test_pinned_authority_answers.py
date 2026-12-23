"""A pinned authority keeps the public answers asked of it, and only while it lives."""

from __future__ import annotations

import gc
import weakref

import pytest

from ..authority import PinnedAuthorityOperation
from ..errors import RegistryValidationError

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def _fresh(operation: PinnedAuthorityOperation) -> PinnedAuthorityOperation:
    return PinnedAuthorityOperation(operation.reader, operation.generation)


def test_an_answer_is_computed_once_and_kept_on_its_authority(authority_operation: PinnedAuthorityOperation) -> None:
    pinned = _fresh(authority_operation)
    computed: list[str] = []

    def compute() -> int:
        computed.append("asked")
        return 7

    assert pinned.remembered_answer(("question", 1), compute) == 7
    assert pinned.remembered_answer(("question", 1), compute) == 7
    assert computed == ["asked"]
    other = _fresh(authority_operation)
    assert other.remembered_answer(("question", 1), compute) == 7
    assert computed == ["asked", "asked"], "a second authority object must not see the first one's answers"


def test_a_refusal_is_asked_again(authority_operation: PinnedAuthorityOperation) -> None:
    pinned = _fresh(authority_operation)
    asked: list[str] = []

    def refuse() -> int:
        asked.append("asked")
        raise RegistryValidationError("not declared")

    for _ in range(2):
        with pytest.raises(RegistryValidationError):
            pinned.remembered_answer(("refused",), refuse)
    assert asked == ["asked", "asked"]


def test_the_answers_are_released_with_their_authority(authority_operation: PinnedAuthorityOperation) -> None:
    class Answer:
        pass

    pinned = _fresh(authority_operation)
    held = weakref.ref(pinned.remembered_answer(("held",), Answer))
    owner = weakref.ref(pinned)
    assert held() is not None, "the authority holds its answer while it lives"
    del pinned
    gc.collect()

    assert owner() is None
    assert held() is None, "an answer must not outlive the authority it was read from"
