"""Registry formula runtime input-validation tests."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from .....core.casilla_id import CasillaId
from ..errors import CasillaConstraintViolationError, RegistryValidationError
from ..formula_runtime import calculate_registry_snapshot
from ..formula_text_inputs import validated_text_input_casilla_ids
from ..schema import ModeloDefinition, RegistrySnapshot
from ..schema_catalogues import RegistryCatalogues
from ..schema_surfaces import CasillaConstraints
from .authored_editions import filing_year_envelope
from .formula_runtime_support import (
    M130_AGRARIAN_VOLUME_CASILLA,
    M130_AGRARIAN_WITHHELD_CASILLA,
    M130_GASTOS_PREVIOS_CASILLA,
    M130_HOME_DEDUCTION_CASILLA,
    M130_INGRESOS_CASILLA,
    M130_NORMAL_MODALITY,
    M130_PAGO_FRACCIONADO_CASILLA,
    M130_PRIOR_RETURN_RESULT_CASILLA,
    M130_RETENCIONES_CASILLA,
    PREVIOUS_PERIOD_NEGATIVE_RESULT_BINDING,
    PREVIOUS_YEAR_NET_INCOME_BINDING,
    modelo_180_snapshot_with_inactive_relation_period,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_YEAR = filing_year_envelope().horizon


def test_registry_formula_runtime_rejects_non_decimal_input(
    committed_modelo_130_snapshot: RegistrySnapshot,
) -> None:
    with pytest.raises(RegistryValidationError, match="must be a Decimal"):
        calculate_registry_snapshot(
            committed_modelo_130_snapshot,
            operation=pinned_operation_for_tests(),
            inputs={M130_INGRESOS_CASILLA: 100},
            date_context={"filing_period": date(_YEAR, 3, 31)},
            enum_binding_values=M130_NORMAL_MODALITY,
        )


def test_registry_formula_runtime_rejects_non_string_input_key_at_entry(
    committed_modelo_130_snapshot: RegistrySnapshot,
) -> None:
    with pytest.raises(
        RegistryValidationError,
        match=r"input keys must be canonical casilla\.id strings",
    ) as refused:
        calculate_registry_snapshot(
            committed_modelo_130_snapshot,
            operation=pinned_operation_for_tests(),
            inputs={1: Decimal("1"), "bad key": Decimal("2")},
            date_context={"filing_period": date(_YEAR, 3, 31)},
            enum_binding_values=M130_NORMAL_MODALITY,
        )
    assert refused.value.translated_message == "errors.calc.unknown_input_casillas"
    assert refused.value.context == {"casilla_ids": "1"}


def test_registry_formula_runtime_aggregates_malformed_input_keys_with_numeric_identity(
    committed_modelo_130_snapshot: RegistrySnapshot,
) -> None:
    with pytest.raises(RegistryValidationError) as refused:
        calculate_registry_snapshot(
            committed_modelo_130_snapshot,
            operation=pinned_operation_for_tests(),
            inputs={"bad key": Decimal("1"), "also bad": Decimal("2")},
            date_context={"filing_period": date(_YEAR, 3, 31)},
            enum_binding_values=M130_NORMAL_MODALITY,
        )
    assert refused.value.translated_message == "errors.calc.unknown_input_casillas"
    assert refused.value.context == {"casilla_ids": "also bad,bad key"}


def test_registry_formula_runtime_rejects_noncanonical_text_input_keys_at_entry(
    committed_modelo_130_snapshot: RegistrySnapshot,
) -> None:
    with pytest.raises(
        RegistryValidationError,
        match=r"text_input keys must be canonical casilla\.id strings",
    ) as refused:
        calculate_registry_snapshot(
            committed_modelo_130_snapshot,
            operation=pinned_operation_for_tests(),
            inputs={},
            text_inputs={1: "general", "bad key": "general"},
            date_context={"filing_period": date(_YEAR, 3, 31)},
            enum_binding_values=M130_NORMAL_MODALITY,
        )
    assert refused.value.translated_message == "errors.calc.unknown_text_input_casillas"
    assert refused.value.context == {"casilla_ids": "1"}

    with pytest.raises(
        RegistryValidationError,
        match=r"text_input keys must be canonical casilla\.id strings",
    ) as refused:
        calculate_registry_snapshot(
            committed_modelo_130_snapshot,
            operation=pinned_operation_for_tests(),
            inputs={},
            text_inputs={"bad key": "general", "also bad": "other"},
            date_context={"filing_period": date(_YEAR, 3, 31)},
            enum_binding_values=M130_NORMAL_MODALITY,
        )
    assert refused.value.translated_message == "errors.calc.unknown_text_input_casillas"
    assert refused.value.context == {"casilla_ids": "also bad,bad key"}


def test_validated_text_inputs_strip_operator_whitespace_before_runtime_use() -> None:
    """Direct service callers get the same stripped text-casilla semantics as CLI callers."""

    assert validated_text_input_casilla_ids({"tipo_renta": " inmobiliaria "}) == {"tipo_renta": "inmobiliaria"}


def test_validated_text_inputs_reject_blank_after_stripping() -> None:
    """Whitespace-only text values cannot silently enter formula or verification channels."""

    with pytest.raises(RegistryValidationError, match="must be a non-empty string"):
        validated_text_input_casilla_ids({"tipo_renta": "   "})


def test_registry_formula_runtime_rejects_binding_id_supplied_as_casilla_input(
    committed_modelo_130_snapshot: RegistrySnapshot,
) -> None:
    with pytest.raises(RegistryValidationError, match="unknown registry input casilla ids"):
        calculate_registry_snapshot(
            committed_modelo_130_snapshot,
            operation=pinned_operation_for_tests(),
            inputs={PREVIOUS_YEAR_NET_INCOME_BINDING: Decimal("13000")},
            date_context={"filing_period": date(_YEAR, 3, 31)},
            enum_binding_values=M130_NORMAL_MODALITY,
        )


def test_registry_formula_runtime_rejects_unknown_binding_values(
    committed_modelo_130_snapshot: RegistrySnapshot,
) -> None:
    with pytest.raises(RegistryValidationError, match="unknown registry binding ids"):
        calculate_registry_snapshot(
            committed_modelo_130_snapshot,
            operation=pinned_operation_for_tests(),
            inputs={},
            date_context={"filing_period": date(_YEAR, 3, 31)},
            enum_binding_values=M130_NORMAL_MODALITY,
            binding_values={
                PREVIOUS_YEAR_NET_INCOME_BINDING: Decimal("13000"),
                "unknown-binding": Decimal("1"),
            },
        )


def test_registry_formula_runtime_rejects_unknown_relation_values(
    committed_modelo_180_snapshot: RegistrySnapshot,
) -> None:
    with pytest.raises(RegistryValidationError, match="unknown registry binding ids"):
        calculate_registry_snapshot(
            committed_modelo_180_snapshot,
            operation=pinned_operation_for_tests(),
            inputs={},
            date_context={"filing_period": date(_YEAR, 12, 31)},
            relation_values={
                "modelo-180-115-base-anual": Decimal("550.00"),
                "modelo-180-115-retenciones-anual": Decimal("114.00"),
                "unknown-relation": Decimal("1"),
            },
        )


def test_registry_formula_runtime_rejects_relation_values_inactive_for_snapshot_period(
    registry_tree: tuple[tuple[ModeloDefinition, ...], RegistryCatalogues],
) -> None:
    snapshot = modelo_180_snapshot_with_inactive_relation_period(registry_tree)

    with pytest.raises(RegistryValidationError, match="unknown registry relation ids"):
        calculate_registry_snapshot(
            snapshot,
            operation=pinned_operation_for_tests(),
            inputs={},
            date_context={"filing_period": date(_YEAR, 4, 20)},
            relation_values={"modelo-180-115-base-anual": Decimal("1")},
        )


def _complete_m130_inputs() -> dict[CasillaId, Decimal]:
    return {
        M130_INGRESOS_CASILLA: Decimal("100"),
        M130_GASTOS_PREVIOS_CASILLA: Decimal("0"),
        M130_RETENCIONES_CASILLA: Decimal("0"),
        M130_AGRARIAN_VOLUME_CASILLA: Decimal("0"),
        M130_AGRARIAN_WITHHELD_CASILLA: Decimal("0"),
        M130_HOME_DEDUCTION_CASILLA: Decimal("0"),
        M130_PRIOR_RETURN_RESULT_CASILLA: Decimal("0"),
    }


def _complete_m130_bindings() -> dict[str, Decimal]:
    return {
        PREVIOUS_YEAR_NET_INCOME_BINDING: Decimal("13000"),
        PREVIOUS_PERIOD_NEGATIVE_RESULT_BINDING: Decimal("0"),
    }


def test_registry_formula_runtime_defaults_filing_period_axis_from_snapshot(
    committed_modelo_130_snapshot: RegistrySnapshot,
) -> None:
    result = calculate_registry_snapshot(
        committed_modelo_130_snapshot,
        operation=pinned_operation_for_tests(),
        inputs=_complete_m130_inputs(),
        date_context={},
        binding_values=_complete_m130_bindings(),
        enum_binding_values=M130_NORMAL_MODALITY,
    )

    assert M130_PAGO_FRACCIONADO_CASILLA in result.values
    assert M130_PAGO_FRACCIONADO_CASILLA in {entry.target_casilla_id for entry in result.entries}


def test_registry_formula_runtime_rejects_missing_non_snapshot_parameter_axis(
    committed_modelo_130_snapshot: RegistrySnapshot,
) -> None:
    target = committed_modelo_130_snapshot.revision.parameters[0]
    values = tuple(value.model_copy(update={"date_axis": "devengo_date"}) for value in target.values)
    parameters = (
        target.model_copy(update={"values": values}),
        *committed_modelo_130_snapshot.revision.parameters[1:],
    )
    mutated_revision = committed_modelo_130_snapshot.revision.model_copy(update={"parameters": parameters})
    mutated_snapshot = committed_modelo_130_snapshot.model_copy(update={"revision": mutated_revision})

    with pytest.raises(RegistryValidationError, match="requires date axis 'devengo_date'"):
        calculate_registry_snapshot(
            mutated_snapshot,
            operation=pinned_operation_for_tests(),
            inputs=_complete_m130_inputs(),
            date_context={},
            binding_values=_complete_m130_bindings(),
            enum_binding_values=M130_NORMAL_MODALITY,
        )


def _snapshot_with_zero_range_manual_cost(snapshot: RegistrySnapshot) -> RegistrySnapshot:
    """Pin a declared manual-cost range without changing the actual formula graph."""
    target = next(casilla for casilla in snapshot.revision.casillas if casilla.id == M130_GASTOS_PREVIOS_CASILLA)
    constrained = target.model_copy(
        update={
            "constraints": CasillaConstraints(
                min_value=Decimal("0"),
                max_value=Decimal("0"),
                legal_refs=target.legal_refs,
                source_refs=target.source_refs,
            ),
        },
    )
    revision = snapshot.revision.model_copy(
        update={"casillas": tuple(constrained if row.id == target.id else row for row in snapshot.revision.casillas)},
    )
    return snapshot.model_copy(update={"revision": revision})


@pytest.mark.parametrize("value", [Decimal("1"), Decimal("-1")])
def test_numeric_manual_input_must_obey_declared_range_before_formula_execution(
    committed_modelo_130_snapshot: RegistrySnapshot,
    value: Decimal,
) -> None:
    snapshot = _snapshot_with_zero_range_manual_cost(committed_modelo_130_snapshot)
    with pytest.raises(CasillaConstraintViolationError) as refused:
        calculate_registry_snapshot(
            snapshot,
            operation=pinned_operation_for_tests(),
            inputs={M130_GASTOS_PREVIOS_CASILLA: value},
            date_context={},
        )
    context = refused.value.context
    assert context is not None
    assert context["casilla_id"] == M130_GASTOS_PREVIOS_CASILLA
    assert context["value"] == str(value)
    assert context["legal_refs"]
    assert context["source_refs"]


def test_zero_numeric_manual_input_preserves_actual_calculation_results(
    committed_modelo_130_snapshot: RegistrySnapshot,
) -> None:
    inputs = _complete_m130_inputs()
    bindings = _complete_m130_bindings()
    original = calculate_registry_snapshot(
        committed_modelo_130_snapshot,
        operation=pinned_operation_for_tests(),
        inputs=inputs,
        binding_values=bindings,
        enum_binding_values=M130_NORMAL_MODALITY,
        date_context={},
    )
    constrained = calculate_registry_snapshot(
        _snapshot_with_zero_range_manual_cost(committed_modelo_130_snapshot),
        operation=pinned_operation_for_tests(),
        inputs=inputs,
        binding_values=bindings,
        enum_binding_values=M130_NORMAL_MODALITY,
        date_context={},
    )
    assert constrained == original


def test_input_key_and_decimal_type_refusals_remain_before_numeric_range_checks(
    committed_modelo_130_snapshot: RegistrySnapshot,
) -> None:
    snapshot = _snapshot_with_zero_range_manual_cost(committed_modelo_130_snapshot)
    with pytest.raises(RegistryValidationError, match="unknown registry input casilla ids"):
        calculate_registry_snapshot(
            snapshot,
            operation=pinned_operation_for_tests(),
            inputs={M130_GASTOS_PREVIOS_CASILLA: Decimal("1"), "unknown-casilla": Decimal("0")},
            date_context={},
        )
    with pytest.raises(RegistryValidationError, match="must be a Decimal"):
        calculate_registry_snapshot(
            snapshot, operation=pinned_operation_for_tests(), inputs={M130_GASTOS_PREVIOS_CASILLA: 1}, date_context={}
        )
