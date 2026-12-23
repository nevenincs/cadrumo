"""A public object's governed walk is not repeated under its owner once it passed, and nothing else is skipped."""

from __future__ import annotations

import gc
from typing import Any, Self

import pytest
from pydantic import BaseModel

from .....core.models import STRICT_FROZEN_CONFIG
from .. import governed_fact_boundary as boundary
from ..governed_fact_boundary import PublicWalkMemo, validate_governed_model
from ..governed_fact_scope import GovernedFactSource

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_WALKED: list[str] = []
_REFUSING: set[str] = set()
_REPLACING: set[str] = set()


class _Member(BaseModel):
    """A governed model that records every walk of it."""

    model_config = STRICT_FROZEN_CONFIG

    name: str

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        del authority
        _WALKED.append(self.name)
        if self.name in _REFUSING:
            raise ValueError(f"{self.name} is refused")
        if self.name in _REPLACING:
            return self.model_copy()
        return self


class _Holder(BaseModel):
    model_config = STRICT_FROZEN_CONFIG

    members: tuple[_Member, ...]


class _Owner:
    """A governed-fact owner the walk only passes along."""

    def resolve_governed_fact(self, query: Any) -> Any:
        raise AssertionError(f"not consulted: {query}")

    def supported_filing_years(self) -> Any:
        raise AssertionError("not consulted")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> PublicWalkMemo:
    walks = PublicWalkMemo()
    monkeypatch.setattr(boundary, "PUBLIC_WALKS", walks)
    _WALKED.clear()
    _REFUSING.clear()
    _REPLACING.clear()
    return walks


def _walk[ModelT: BaseModel](value: ModelT, owner: GovernedFactSource) -> ModelT:
    return validate_governed_model(value, authority=owner)


def test_an_admitted_object_is_walked_once_under_its_owner(_fresh: PublicWalkMemo) -> None:
    owner = _Owner()
    shared, private = _Member(name="shared"), _Member(name="private")
    _fresh.admit(owner, shared)

    for _ in range(3):
        assert _walk(_Holder(members=(shared, private)), owner).members == (shared, private)

    assert _WALKED == ["shared", "private", "private", "private"]


def test_an_equal_object_that_is_not_the_admitted_one_is_walked(_fresh: PublicWalkMemo) -> None:
    owner = _Owner()
    shared = _Member(name="shared")
    _fresh.admit(owner, shared)
    _walk(shared, owner)

    _walk(_Holder(members=(_Member(name="shared"),)), owner)

    assert _WALKED == ["shared", "shared"]


def test_a_refused_walk_is_never_remembered(_fresh: PublicWalkMemo) -> None:
    owner = _Owner()
    shared = _Member(name="shared")
    _fresh.admit(owner, shared)
    _REFUSING.add("shared")

    for _ in range(2):
        with pytest.raises(ValueError, match="shared is refused"):
            _walk(_Holder(members=(shared,)), owner)
    _REFUSING.clear()
    _walk(shared, owner)
    _walk(shared, owner)

    assert _WALKED == ["shared"] * 3


def test_a_walk_that_replaces_the_object_is_never_remembered(_fresh: PublicWalkMemo) -> None:
    owner = _Owner()
    shared = _Member(name="shared")
    _fresh.admit(owner, shared)
    _REPLACING.add("shared")

    first, second = _walk(shared, owner), _walk(shared, owner)

    assert first is not shared
    assert second is not shared
    assert _WALKED == ["shared", "shared"]


def test_another_owner_walks_again_and_an_owner_takes_its_admissions_with_it(_fresh: PublicWalkMemo) -> None:
    owner, other = _Owner(), _Owner()
    shared = _Member(name="shared")
    _fresh.admit(owner, shared)
    _walk(shared, owner)

    _walk(shared, other)
    _walk(shared, owner)
    del owner
    gc.collect()

    assert _WALKED == ["shared", "shared"]
    assert _fresh.owners == {}


def test_an_object_never_admitted_is_walked_every_time(_fresh: PublicWalkMemo) -> None:
    owner = _Owner()
    _fresh.admit(owner, _Member(name="other"))
    private = _Member(name="private")

    _walk(private, owner)
    _walk(private, owner)

    assert _WALKED == ["private", "private"]
