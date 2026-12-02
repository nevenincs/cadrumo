"""The Operations catalogue offers every registered operation, derived from the registry alone.

Nothing here lists the operations the catalogue must contain: the expected set
is whatever the production registry publishes, so an operation registered
later is required here without this module changing.
"""

from __future__ import annotations

from functools import lru_cache

import pytest

from .....application.operations.registry import OperationRegistry
from .....application.operations.schema_identity import OperationSchemaIdentityV1
from .....core.config import override_settings
from ....tests.production_operation_registry import production_operation_registry
from ...palette_matching import fold_accents
from ..catalogue import OperationCatalogueSourceV1, OperationCatalogueV1, build_operation_catalogue
from ..destination import OPERATION_FOCUS_KEY, OPERATIONS_DESTINATION
from ..palette import operation_navigation_target

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


@lru_cache(maxsize=1)
def _registry() -> OperationRegistry:
    return production_operation_registry()


@lru_cache(maxsize=1)
def _catalogue() -> OperationCatalogueV1:
    return build_operation_catalogue(_registry())


def test_every_registered_operation_is_offered() -> None:
    registered = [contract.definition_id for contract in _registry().public_contract_set.definitions]

    offered = [entry.definition_id for entry in _catalogue().entries]

    assert offered == registered
    assert len(offered) > 200


def test_every_entry_carries_the_registered_contract_and_its_own_input_model() -> None:
    registry = _registry()

    for entry in _catalogue().entries:
        definition = registry.lookup(entry.definition_id)
        assert entry.contract == registry.lookup_public_contract(entry.definition_id)
        registered_result = entry.contract.result_schema
        if registered_result is None:
            assert entry.result_type is None
        else:
            assert entry.result_type is registry.lookup_public_schema_binding(registered_result).model_type
            assert registered_result == OperationSchemaIdentityV1.from_model(
                schema_id=registered_result.schema_id,
                schema_version=registered_result.schema_version,
                model_type=entry.result_type,
            )
        assert entry.typed_operator_input == (entry.contract.transient_financial_operand is not None)
        if not entry.typed_operator_input:
            assert entry.input_type is definition.request_type
            described = registry.describe_public_definition(entry.definition_id)
            assert entry.input_json_schema == described.request_json_schema


def test_an_operation_with_a_typed_operator_input_is_entered_as_that_input() -> None:
    typed = [entry for entry in _catalogue().entries if entry.typed_operator_input]

    assert typed
    for entry in typed:
        assert entry.input_type is not _registry().lookup(entry.definition_id).request_type
        assert "submission" in entry.input_type.model_fields


def test_a_replay_key_is_accepted_exactly_where_the_contract_declares_no_typed_operator_input() -> None:
    entries = _catalogue().entries

    for entry in entries:
        assert entry.accepts_replay_key is (entry.contract.transient_financial_operand is None)
    assert any(entry.accepts_replay_key for entry in entries)
    assert any(not entry.accepts_replay_key for entry in entries)


def test_grouping_places_every_operation_under_exactly_one_family_in_reading_order() -> None:
    catalogue = _catalogue()

    with override_settings(cadrumo_output_language="es"):
        grouped = catalogue.grouped()
        family_names = [fold_accents(entries[0].family_name).casefold() for _family, entries in grouped]
        entry_names = [[fold_accents(entry.name).casefold() for entry in entries] for _family, entries in grouped]

    families = [family for family, _entries in grouped]
    assert len(families) == len(set(families))
    assert family_names == sorted(family_names)
    assert all(names == sorted(names) for names in entry_names)
    listed = [entry.definition_id for _family, entries in grouped for entry in entries]
    assert sorted(listed) == sorted(entry.definition_id for entry in catalogue.entries)
    assert all(entry.family == family for family, entries in grouped for entry in entries)


def test_search_finds_an_operation_by_its_localized_name_and_description_and_not_by_its_identifier() -> None:
    catalogue = _catalogue()
    entry = catalogue.entry("config.google.login")
    assert entry is not None

    with override_settings(cadrumo_output_language="es"):
        assert entry.name == "Iniciar sesión en Google"
        by_name = catalogue.search("iniciar SESION google")
        by_description = catalogue.search("navegador")
        by_identifier = catalogue.search("config.google.login")
        everything = catalogue.search("")

    assert entry in by_name
    assert entry in by_description
    assert by_identifier == ()
    assert catalogue.search("no-registered-operation-is-called-this") == ()
    assert everything == catalogue.entries


def test_every_operation_has_its_own_navigation_target() -> None:
    catalogue = _catalogue()

    tokens = {entry.focus_token for entry in catalogue.entries}

    assert len(tokens) == len(catalogue.entries)
    for entry in catalogue.entries:
        target = operation_navigation_target(entry)
        assert target.destination == OPERATIONS_DESTINATION
        assert target.focus.semantic_key == OPERATION_FOCUS_KEY
        assert target.focus.restore_token is not None
        assert catalogue.entry_for_token(target.focus.restore_token) is entry


def test_the_catalogue_is_composed_once_however_often_it_is_read() -> None:
    compositions: list[int] = []

    def registry() -> OperationRegistry:
        compositions.append(1)
        return _registry()

    source = OperationCatalogueSourceV1(registry)

    assert compositions == []
    first = source.load()
    assert source.load() is first
    assert compositions == [1]
