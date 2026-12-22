"""Every model a profile's first reads build is named by its defining module and is built by the preparation."""

from __future__ import annotations

from typing import Final

import pytest

from ...core.deferred_models import named_models
from ..first_read_models import FIRST_READ_MODELS, imported_models, prepare_first_read_models

pytestmark = [pytest.mark.hex_entrypoint]

_FIRST_VIEW_OPERATIONS: Final[tuple[str, ...]] = (
    "workbench.home",
    "ledger.list",
    "ledger.status",
    "ledger.entry-options",
    "live.sync.status",
    "overview.calendar",
    "live.notifications.latest",
    "user-profile.record-groups",
)
"""The operations the desktop submits as it opens Home, ledger, AEAT sync, calendar, notifications and records."""


@pytest.mark.unit
def test_every_named_first_read_model_is_a_model_of_its_own_module_and_is_built() -> None:
    prepare_first_read_models()

    for declaration in FIRST_READ_MODELS:
        module_name, names = declaration.module, declaration.names
        for name, model in zip(names, named_models(imported_models((declaration,))), strict=True):
            assert model.__module__ == module_name, f"{module_name}.{name} is defined in {model.__module__}"
            assert model.__name__ == name, f"{module_name}.{name} is named {model.__name__}"
            assert not name.startswith("_"), f"{module_name}.{name} is private to its module"
            assert model.__pydantic_complete__, f"{module_name}.{name} is still deferred"


@pytest.mark.integration
def test_the_first_views_schema_models_are_exactly_what_their_operations_groups_bind() -> None:
    from ...application.operations.contract_manifest import load_operation_contract_manifest
    from ..first_read_models import FIRST_VIEW_SCHEMA_MODELS
    from ..operation_composition import build_manifest_operation_registry

    manifest = load_operation_contract_manifest()
    registry = build_manifest_operation_registry()
    composed_together = {
        definition_id
        for operation in _FIRST_VIEW_OPERATIONS
        for definition_id in manifest.groups[manifest.entries[operation].group]
    }
    bound = {
        (binding.model_type.__module__, binding.model_type.__name__)
        for definition_id in composed_together
        for binding in registry.lookup_public_registration(definition_id).schema_bindings
    }
    named = {(declaration.module, name) for declaration in FIRST_VIEW_SCHEMA_MODELS for name in declaration.names}

    assert named == bound
