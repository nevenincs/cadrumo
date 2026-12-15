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
from hashlib import sha256
from types import CodeType, FrameType

import pytest

from cadrumo.core.modelo import Modelo

from ..applicability import _hydrate_declared_applicability_rule, _modelo_applicability_rule, hydrate_applicability_rule
from ..authority import PinnedAuthorityOperation
from ..authority_artifact import AuthorityComponentQuery, AuthorityGenerationPin
from ..authority_store import SQLiteAuthorityReader
from .fact_scope import outside_governed_fact_validation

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

    with outside_governed_fact_validation():
        reads = _revision_reads_during(lambda: _every_rule(other))

    assert reads == 0, f"{reads} revision reads for rules the installed authority publishes"


def test_the_shared_rule_is_the_rule_a_fresh_hydration_reads(operation: PinnedAuthorityOperation) -> None:
    modelos = sorted(operation.modelo_ids())

    shared = [_modelo_applicability_rule(modelo, operation=operation) for modelo in modelos]
    fresh = [_hydrate_declared_applicability_rule(operation, Modelo(modelo)) for modelo in modelos]

    assert shared == fresh


def test_same_generation_operation_shares_rules_outside_ambient_scope(operation: PinnedAuthorityOperation) -> None:
    _every_rule(operation)
    other = PinnedAuthorityOperation(operation.reader, operation.generation)

    with outside_governed_fact_validation():
        hydrations = _hydrations_during(lambda: _every_rule(other))

    assert hydrations == 0, "two operations of the same published generation must share cached applicability rules"


class _DistinctGenerationReader:
    """Delegate component loads to an existing reader under a distinct logical generation."""

    def __init__(self, base: SQLiteAuthorityReader, base_pin: AuthorityGenerationPin) -> None:
        self._base = base
        self._base_pin = base_pin
        self._pin = AuthorityGenerationPin(
            logical_generation=sha256(f"{base_pin.logical_generation}-distinct".encode()).hexdigest(),
            reader_incarnation=base_pin.reader_incarnation,
        )

    def pin(self) -> AuthorityGenerationPin:
        return self._pin

    def load(self, query: AuthorityComponentQuery, *, pin: AuthorityGenerationPin) -> object:
        if pin != self._pin:
            raise RuntimeError("stale pin")
        return self._base.load(query, pin=self._base_pin)

    def component_queries(self) -> tuple[AuthorityComponentQuery, ...]:
        return self._base.component_queries()


def test_different_generation_hydrates_its_own_rules(operation: PinnedAuthorityOperation) -> None:
    _every_rule(operation)
    assert isinstance(operation.reader, SQLiteAuthorityReader)
    distinct_reader = _DistinctGenerationReader(operation.reader, operation.generation)
    other = PinnedAuthorityOperation(distinct_reader, distinct_reader.pin())

    with outside_governed_fact_validation():
        hydrations = _hydrations_during(lambda: _every_rule(other))

    assert hydrations > 0, "a distinct logical generation must not reuse rules from another generation"
