"""The form options serve the facts each basis stage and opening status carries, and the Modelo 130 periods."""

from __future__ import annotations

import pytest

from cadrumo.application.actividad_asset.activity_asset_read_models import ActivityAssetFormOptionsView
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.renta.actividad_asset.lifecycle import (
    BASIS_STAGE_FACTS,
    OPENING_STATUS_FACTS,
    AssetBasisStage,
    AssetKind,
    OpeningHistoryStatus,
)

from .test_register import NAME, register_operations, register_revision

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon


def form_options_stage_facts_options(tax_year: int = _YEAR) -> ActivityAssetFormOptionsView:
    operations, _ = register_operations()
    operations.create(register_revision(), NAME)
    return operations.form_options(asset_kind=AssetKind.MATERIAL, tax_year=tax_year)


def test_each_basis_stage_serves_its_facts_and_only_the_whole_property_stage_is_property() -> None:
    options = form_options_stage_facts_options()

    assert {item.stage: item.facts for item in options.basis_stages} == dict(BASIS_STAGE_FACTS)
    assert {item.stage for item in options.basis_stages if item.is_property} == {AssetBasisStage.WHOLE_PROPERTY}


def test_each_opening_status_serves_the_facts_it_can_state() -> None:
    assert {item.status: item.facts for item in form_options_stage_facts_options().opening_statuses} == dict(
        OPENING_STATUS_FACTS
    )


def test_a_known_opening_serves_the_facts_only_a_non_zero_amount_states() -> None:
    by_status = {item.status: item for item in form_options_stage_facts_options().opening_statuses}

    known = by_status[OpeningHistoryStatus.KNOWN]
    assert set(known.amount_facts) == {"amortization_method", "covered_through_tax_year"}
    assert set(known.amount_facts) < set(known.facts)
    assert by_status[OpeningHistoryStatus.MISSING].amount_facts == ()


def test_the_modelo_130_periods_come_from_the_registry_selector() -> None:
    assert form_options_stage_facts_options().m130_periods == ("1T", "2T", "3T", "4T")
