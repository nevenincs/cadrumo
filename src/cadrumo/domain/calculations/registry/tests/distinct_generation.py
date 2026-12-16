"""A pinned operation of a logical generation distinct from an existing one, reading the same components."""

from __future__ import annotations

from hashlib import sha256

from ..authority import PinnedAuthorityOperation
from ..authority_artifact import AuthorityComponentQuery, AuthorityGenerationPin
from ..authority_store import SQLiteAuthorityReader


class DistinctGenerationReader:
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


def distinct_generation_operation(operation: PinnedAuthorityOperation) -> PinnedAuthorityOperation:
    """Return an operation over ``operation``'s components pinned to another logical generation."""
    assert isinstance(operation.reader, SQLiteAuthorityReader)
    reader = DistinctGenerationReader(operation.reader, operation.generation)
    return PinnedAuthorityOperation(reader, reader.pin())
