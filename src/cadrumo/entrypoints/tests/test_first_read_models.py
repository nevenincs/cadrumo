"""Every model a profile's first reads build is named by its defining module and is built by the preparation."""

from __future__ import annotations

from importlib import import_module

import pytest
from pydantic import BaseModel

from ..first_read_models import FIRST_READ_MODELS, prepare_first_read_models

pytestmark = [pytest.mark.hex_entrypoint]


@pytest.mark.unit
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


@pytest.mark.integration
def test_the_first_views_schema_models_are_exactly_what_their_operations_groups_bind() -> None:
    from ...application.operations.contract_manifest import load_operation_contract_manifest
    from ..first_read_models import FIRST_VIEW_OPERATIONS, FIRST_VIEW_SCHEMA_MODELS
    from ..operation_composition import build_manifest_operation_registry

    manifest = load_operation_contract_manifest()
    registry = build_manifest_operation_registry()
    composed_together = {
        definition_id
        for operation in FIRST_VIEW_OPERATIONS
        for definition_id in manifest.groups[manifest.entries[operation].group]
    }
    bound = {
        (binding.model_type.__module__, binding.model_type.__name__)
        for definition_id in composed_together
        for binding in registry.lookup_public_registration(definition_id).schema_bindings
    }
    named = {(module_name, name) for module_name, names in FIRST_VIEW_SCHEMA_MODELS.items() for name in names}

    assert named == bound
