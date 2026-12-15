"""Named models whose validators Pydantic deferred are built on request, and only models are accepted."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from ..deferred_models import DeferredModels, build_deferred_models

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


class DeferredParent(BaseModel):
    child: DeferredChild


class DeferredChild(BaseModel):
    value: int


def test_a_deferred_model_is_built_once_and_then_validates() -> None:
    assert not DeferredParent.__pydantic_complete__

    assert build_deferred_models((DeferredModels(__name__, ("DeferredParent",)),)) == 1
    assert DeferredParent.__pydantic_complete__
    assert build_deferred_models((DeferredModels(__name__, ("DeferredParent",)),)) == 0
    assert DeferredParent.model_validate({"child": {"value": 1}}).child.value == 1


def test_a_name_that_is_not_a_model_is_refused() -> None:
    with pytest.raises(TypeError, match="not a Pydantic model"):
        build_deferred_models((DeferredModels(__name__, ("build_deferred_models",)),))


def test_an_unknown_name_is_refused() -> None:
    with pytest.raises(AttributeError):
        build_deferred_models((DeferredModels(__name__, ("NoSuchModel",)),))
