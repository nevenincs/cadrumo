"""Every model a profile's first reads build is named by its defining module and is built by the preparation."""

from __future__ import annotations

from importlib import import_module

import pytest
from pydantic import BaseModel

from ..first_read_models import FIRST_READ_MODELS, prepare_first_read_models

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def test_every_named_first_read_model_is_a_model_of_its_own_module_and_is_built() -> None:
    prepare_first_read_models()

    for module_name, names in FIRST_READ_MODELS.items():
        module = import_module(module_name)
        for name in names:
            model = getattr(module, name)
            assert isinstance(model, type) and issubclass(model, BaseModel), f"{module_name}.{name}"
            assert model.__module__ == module_name, f"{module_name}.{name} is defined in {model.__module__}"
            assert not name.startswith("_"), f"{module_name}.{name} is private to its module"
            assert model.__pydantic_complete__, f"{module_name}.{name} is still deferred"
