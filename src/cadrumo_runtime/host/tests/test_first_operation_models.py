"""Every message model the runtime relays a first operation in is named by its defining module and is built."""

from __future__ import annotations

from importlib import import_module

import pytest
from pydantic import BaseModel

from ..first_operation_models import FIRST_OPERATION_MODELS, prepare_first_operation_models

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def test_every_named_first_operation_model_is_a_model_of_its_own_module_and_is_built() -> None:
    prepare_first_operation_models()
    for module_name, names in FIRST_OPERATION_MODELS.items():
        module = import_module(module_name)
        for name in names:
            model = getattr(module, name)
            assert isinstance(model, type) and issubclass(model, BaseModel), f"{module_name}.{name}"
            assert model.__module__ == module_name, f"{module_name}.{name} is defined in {model.__module__}"
            assert not name.startswith("_"), f"{module_name}.{name} is private to its module"
            assert model.__pydantic_complete__, f"{module_name}.{name} is still deferred"
