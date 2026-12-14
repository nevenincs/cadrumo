"""Modelo 115 registry behaviour for quarterly rental withholding filings."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from .....core.resources.bundled_data import bundled_path
from ..bindings import resolve_available_bound_inputs_by_casilla_id
from ..formula_runtime import calculate_registry_snapshot
from ..schema_input_kind import InputKind
from .authored_editions import filing_year_envelope
from .registry_tree import bundled_modelo_components
from .snapshot_support import build_snapshot

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def test_modelo_115_validated_snapshot_owns_workflow_surfaces() -> None:
    modelo, catalogues = bundled_modelo_components("115")

    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=filing_year_envelope().horizon,
        period="1T",
    )

    assert snapshot.revision.orden_aplicabilidad == ("orden-2000-11-20:apartado-primero",)
    construct = snapshot.revision.constructs[0]
    linked_by_surface = {
        link.surface: link for link in snapshot.revision.application_links if link.id in construct.application_links
    }
    assert {
        "calculation",
        "filing",
        "export",
        "review",
        "approval",
        "reconciliation",
        "extractor",
        "portal",
        "deadline",
        "workflow",
    } <= set(linked_by_surface)
    assert all(link.requires_snapshot for link in linked_by_surface.values())


def test_modelo_115_binds_retenciones_aggregation_and_calculates_rent_withholding() -> None:
    """M115 count/base come from retenciones aggregation; box 03 is the withholding practised, not 19 % of the base."""

    modelo, catalogues = bundled_modelo_components("115")
    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=filing_year_envelope().horizon,
        period="1T",
    )
    casillas = {casilla.id: casilla for casilla in snapshot.revision.casillas}
    bindings = {binding.id: binding for binding in snapshot.revision.bindings}

    assert casillas["01"].input_kind is InputKind.BOUND
    assert casillas["01"].binding == "modelo-115-perceptores"
    assert bindings["modelo-115-perceptores"].source == "retenciones_aggregation"
    assert casillas["02"].input_kind is InputKind.BOUND
    assert casillas["02"].binding == "modelo-115-base-retenciones"
    assert bindings["modelo-115-base-retenciones"].source == "retenciones_aggregation"
    assert casillas["03"].input_kind is InputKind.BOUND
    assert casillas["03"].binding == "modelo-115-retenciones"
    assert bindings["modelo-115-retenciones"].source == "retenciones_aggregation"

    binding_values = {
        "modelo-115-perceptores": Decimal("1"),
        "modelo-115-base-retenciones": Decimal("2700.00"),
        "modelo-115-retenciones": Decimal("513.01"),
    }
    inputs = {
        **resolve_available_bound_inputs_by_casilla_id(snapshot.revision, binding_values),
        "04": Decimal("0"),
    }
    result = calculate_registry_snapshot(
        snapshot,
        operation=pinned_operation_for_tests(),
        inputs=inputs,
        date_context={"filing_period": date(filing_year_envelope().horizon, 3, 31)},
        binding_values=binding_values,
    )

    assert result.values["01"] == Decimal("1")
    assert result.values["02"] == Decimal("2700.00")
    assert result.values["03"] == Decimal("513.01")
    assert result.values["05"] == Decimal("513.01")
