"""Every message model the runtime relays a first operation in is named by its defining module and is built."""

from __future__ import annotations

import pytest

from cadrumo.core.deferred_models import named_models

from ..first_operation_models import FIRST_OPERATION_MODELS, imported_models, prepare_first_operation_models

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def test_every_named_first_operation_model_is_a_model_of_its_own_module_and_is_built() -> None:
    prepare_first_operation_models()
    for declaration in FIRST_OPERATION_MODELS:
        module_name, names = declaration.module, declaration.names
        for name, model in zip(names, named_models(imported_models((declaration,))), strict=True):
            assert model.__module__ == module_name, f"{module_name}.{name} is defined in {model.__module__}"
            assert model.__name__ == name, f"{module_name}.{name} is named {model.__name__}"
            assert not name.startswith("_"), f"{module_name}.{name} is private to its module"
            assert model.__pydantic_complete__, f"{module_name}.{name} is still deferred"
