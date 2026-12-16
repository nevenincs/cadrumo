"""Contract tests for the 2025 Modelo 100 inventory selector."""

from __future__ import annotations

from collections.abc import Iterator
from itertools import product

import pytest
from pydantic import ValidationError

from .....core.aggregation import (
    BindingAggregation,
    BindingAggregationOp,
    BindingSourceKind,
)
from .....core.modelo import Modelo
from .....domain.calculations.registry.authority import bundled_indexed_authority
from ..authority import PinnedAuthorityOperation
from ..binding_provider_registration import validator_for
from ..binding_selector_utils import binding_row_set_selector
from ..binding_value_contract import (
    BindingDataType,
    BindingValueChannel,
    BindingValueContract,
)
from ..inventory_bindings import InventoryProvider, validate_inventory_binding
from ..schema import BindingDefinition
from .authored_editions import filing_year_envelope, newest_authored_edition

_MONEY_VALUE = BindingValueContract(data_type=BindingDataType.MONEY, channel=BindingValueChannel.DECIMAL)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture(autouse=True)
def _pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    """Hold the authority the runtime holds, so code that reads a form fact has it."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


_OPERATION_DESTINATIONS = {
    "complete_acquisition_cost": "0181",
    "closing_minus_opening_positive": "0177",
    "opening_minus_closing_positive": "0182",
}


def _selector(
    operation: str,
    target_casilla_id: str,
) -> dict[str, object]:
    return {
        "modelo": Modelo("100"),
        "projection_grain": "taxpayer_year_activity",
        "fact": "row_field",
        "record": "inventory_activity",
        "grouping": "per_inventory_activity",
        "row_field": operation,
        "target_casilla_id": target_casilla_id,
    }


def _constructed_provider(operation: str, target_casilla_id: str) -> InventoryProvider:
    """Build a provider bypassing validation, as a snapshot build may receive one."""
    return InventoryProvider.model_construct(
        modelo=Modelo("100"),
        projection_grain="taxpayer_year_activity",
        fact="row_field",
        record="inventory_activity",
        grouping="per_inventory_activity",
        row_field=operation,
        target_casilla_id=target_casilla_id,
    )


@pytest.mark.parametrize(("operation", "destination"), tuple(_OPERATION_DESTINATIONS.items()))
def test_inventory_selector_accepts_each_exact_operation_destination(
    operation: str,
    destination: str,
) -> None:
    selector = InventoryProvider.model_validate(_selector(operation, destination))

    assert selector.target_casilla_id == destination
    assert selector.projection_grain == "taxpayer_year_activity"
    assert selector.fact == "row_field"
    assert selector.record == "inventory_activity"
    assert selector.grouping == "per_inventory_activity"
    assert selector.row_field == operation


@pytest.mark.parametrize(
    ("operation", "destination"),
    tuple(
        (operation, destination)
        for operation, destination in product(_OPERATION_DESTINATIONS, _OPERATION_DESTINATIONS.values())
        if _OPERATION_DESTINATIONS[operation] != destination
    ),
)
def test_inventory_binding_validator_refuses_crossed_operation_destination_identity(
    operation: str,
    destination: str,
    registry_authority: PinnedAuthorityOperation,
) -> None:
    binding = BindingDefinition.model_construct(
        id="inventory-crossed",
        provider=_constructed_provider(operation, destination),
        value=_MONEY_VALUE,
        aggregation=BindingAggregation(op=BindingAggregationOp.ROWS),
    )

    failures = validate_inventory_binding(binding, authority=registry_authority)

    assert len(failures) == 1
    assert "must target casilla" in failures[0]


@pytest.mark.parametrize(
    "mutation",
    [
        {"filing_year": filing_year_envelope().floor},
        {"filing_year": str(filing_year_envelope().horizon)},
        {"modelo": "130"},
        {"projection_grain": "taxpayer_year"},
        {"actividad_id": "literal-activity-forbidden"},
        {"actividad_id": "*"},
        {"fact": "scalar"},
        {"record": "activity"},
        {"grouping": "taxpayer_year"},
        {"operation": "complete_acquisition_cost"},
        {"row_field": "signed_stock_variation"},
        {"signed": True},
        {"source_ready": True},
    ],
)
def test_inventory_selector_refuses_unsupported_scope_stale_signed_and_readiness_claims(
    mutation: dict[str, object],
) -> None:
    raw = _selector("complete_acquisition_cost", "0181")
    raw.update(mutation)

    with pytest.raises(ValidationError):
        InventoryProvider.model_validate(raw)


def test_inventory_selector_requires_complete_row_template_shape() -> None:
    raw = _selector("complete_acquisition_cost", "0181")
    del raw["grouping"]

    with pytest.raises(ValidationError, match="grouping"):
        InventoryProvider.model_validate(raw)


def test_inventory_selector_roundtrips_without_taxpayer_activity_identity() -> None:
    selector = InventoryProvider.model_validate(_selector("complete_acquisition_cost", "0181"))

    assert "actividad_id" not in selector.model_dump()
    assert InventoryProvider.model_validate(selector.model_dump()) == selector


def test_inventory_binding_validator_preserves_the_operation_destination_failure(
    registry_authority: PinnedAuthorityOperation,
) -> None:
    binding = BindingDefinition.model_construct(
        id="inventory-stock-increase",
        # ``model_construct`` on both levels: the binding-level validator owns
        # the registry's destination for the operation.
        provider=_constructed_provider("closing_minus_opening_positive", "0182"),
        value=_MONEY_VALUE,
        aggregation=BindingAggregation(op=BindingAggregationOp.ROWS),
    )

    failures = validate_inventory_binding(binding, authority=registry_authority)

    assert len(failures) == 1
    assert "must target casilla '0177', not '0182'" in failures[0]


def test_inventory_binding_validator_requires_rows_aggregation(registry_authority: PinnedAuthorityOperation) -> None:
    binding = BindingDefinition.model_construct(
        id="inventory-purchases",
        provider=InventoryProvider.model_validate(_selector("complete_acquisition_cost", "0181")),
        value=_MONEY_VALUE,
        aggregation=BindingAggregation(op=BindingAggregationOp.SUM),
    )

    assert validate_inventory_binding(binding, authority=registry_authority) == [
        "binding 'inventory-purchases' inventory operation template requires aggregation op 'rows'",
    ]


def test_inventory_binding_reuses_the_canonical_row_set_projection() -> None:
    binding = BindingDefinition(
        id="inventory-purchases",
        provider=InventoryProvider.model_validate(_selector("complete_acquisition_cost", "0181")),
        value=_MONEY_VALUE,
        aggregation=BindingAggregation(op=BindingAggregationOp.ROWS),
        legal_refs=("rd-439-2007:art-75",),
        source_refs=(f"aeat-renta-{newest_authored_edition('100')}-inventory",),
    )

    row_set = binding_row_set_selector(binding)

    assert row_set is not None
    assert row_set.fact == "row_field"
    assert row_set.record == "inventory_activity"
    assert row_set.grouping == "per_inventory_activity"
    assert row_set.row_field == "complete_acquisition_cost"


def test_inventory_selector_is_frozen_and_has_only_the_three_unsigned_destinations() -> None:
    selector = InventoryProvider.model_validate(_selector("complete_acquisition_cost", "0181"))

    assert set(_OPERATION_DESTINATIONS.values()) == {"0177", "0181", "0182"}
    assert "0155" not in _OPERATION_DESTINATIONS.values()
    assert selector.model_config["frozen"] is True


def test_enrolled_inventory_validator_reports_the_crossed_destination(
    registry_authority: PinnedAuthorityOperation,
) -> None:
    """The validator the dispatch table hands the snapshot build carries the same tooth."""
    binding = BindingDefinition.model_construct(
        id="inventory-stock-decrease",
        provider=_constructed_provider("opening_minus_closing_positive", "0181"),
        value=_MONEY_VALUE,
        aggregation=BindingAggregation(op=BindingAggregationOp.ROWS),
    )
    validator = validator_for(BindingSourceKind.INVENTORY)

    assert validator is not None
    failures = validator(binding, authority=registry_authority)

    assert len(failures) == 1
    assert "must target casilla '0182', not '0181'" in failures[0]


def test_inventory_binding_validator_refuses_an_unknown_operation(registry_authority: PinnedAuthorityOperation) -> None:
    """An operation outside the declared vocabulary is unknown, never silently accepted."""
    binding = BindingDefinition.model_construct(
        id="inventory-invented",
        provider=_constructed_provider("invented_operation", "0181"),
        value=_MONEY_VALUE,
        aggregation=BindingAggregation(op=BindingAggregationOp.ROWS),
    )

    failures = validate_inventory_binding(binding, authority=registry_authority)

    assert len(failures) == 1
    assert "inventory-invented" in failures[0]
    assert "invented_operation" in failures[0]
