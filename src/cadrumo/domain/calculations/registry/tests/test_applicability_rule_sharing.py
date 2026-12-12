"""A pinned operation hydrates each modelo's applicability rule once, and only for its own generation.

A published generation answers each rule's fragment from a row, so no
revision is read for it. A calendar still asks for the same modelos hundreds of
times, so the hydrated rule is shared under the operation that is the
governed-fact scope. The counters observe the real revision loader and the real
rule hydration without replacing them.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from types import CodeType, FrameType

import pytest

from cadrumo.core.modelo import Modelo

from ..applicability import _hydrate_declared_applicability_rule, _modelo_applicability_rule, hydrate_applicability_rule
from ..authority import PinnedAuthorityOperation
from ..governed_fact_scope import validating_governed_facts

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_REVISION_CODE: CodeType = PinnedAuthorityOperation.revision.__code__
_HYDRATION_CODE: CodeType = hydrate_applicability_rule.__code__


@contextmanager
def _counting_calls(code: CodeType) -> Generator[list[int]]:
    """Count calls into the real function owning ``code``, observing them without altering them."""
    count = [0]
    previous = sys.getprofile()

    def observe(frame: FrameType, event: str, arg: object) -> None:
        del arg
        if event == "call" and frame.f_code is code:
            count[0] += 1

    sys.setprofile(observe)
    try:
        yield count
    finally:
        sys.setprofile(previous)


def _revision_reads_during(action: Callable[[], object]) -> int:
    with _counting_calls(_REVISION_CODE) as count:
        action()
    return count[0]


def _hydrations_during(action: Callable[[], object]) -> int:
    with _counting_calls(_HYDRATION_CODE) as count:
        action()
    return count[0]


def _every_rule(operation: PinnedAuthorityOperation) -> list[object]:
    return [_modelo_applicability_rule(modelo, operation=operation) for modelo in sorted(operation.modelo_ids())]


def test_a_scoped_operation_reads_no_revision_for_a_rule_it_already_hydrated(
    operation: PinnedAuthorityOperation,
) -> None:
    first = _every_rule(operation)

    hydrations = _hydrations_during(lambda: _every_rule(operation))

    assert any(rule is not None for rule in first)
    assert hydrations == 0, f"{hydrations} hydrations of rules the operation already hydrated"


def test_the_installed_authority_answers_every_rule_without_reading_a_revision(
    operation: PinnedAuthorityOperation,
) -> None:
    other = PinnedAuthorityOperation(operation.reader, operation.generation)

    with validating_governed_facts(other):
        reads = _revision_reads_during(lambda: _every_rule(other))

    assert reads == 0, f"{reads} revision reads for rules the installed authority publishes"


def test_the_shared_rule_is_the_rule_a_fresh_hydration_reads(operation: PinnedAuthorityOperation) -> None:
    modelos = sorted(operation.modelo_ids())

    shared = [_modelo_applicability_rule(modelo, operation=operation) for modelo in modelos]
    fresh = [_hydrate_declared_applicability_rule(operation, Modelo(modelo)) for modelo in modelos]

    assert shared == fresh


def test_another_operation_over_the_same_reader_hydrates_its_own_rules(operation: PinnedAuthorityOperation) -> None:
    _every_rule(operation)
    other = PinnedAuthorityOperation(operation.reader, operation.generation)

    with validating_governed_facts(other):
        hydrations = _hydrations_during(lambda: _every_rule(other))

    assert hydrations > 0, "a rule shared by one operation answered another operation's read"


def test_an_operation_outside_its_own_scope_reads_its_revisions_every_time(
    operation: PinnedAuthorityOperation,
) -> None:
    other = PinnedAuthorityOperation(operation.reader, operation.generation)
    with validating_governed_facts(other):
        _every_rule(other)

    # ``operation`` is the scope here, so ``other`` is read outside its own scope.
    hydrations = _hydrations_during(lambda: _every_rule(other))

    assert hydrations > 0, "a rule read outside its operation's scope was served from a shared rule"
