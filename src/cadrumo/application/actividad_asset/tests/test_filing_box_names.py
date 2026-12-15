"""The filing handoff names every box from the registry layout and tells the two Modelo 130 rows apart."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from cadrumo.application.actividad_asset.operation_dtos import ActivityAssetFilingHandoffSnapshot
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.period import Period
from cadrumo.domain.renta.actividad_asset.lifecycle import AssetKind

from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from .operations_support import build_operations, build_revision

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_FIRST = build_revision().in_service_date.year


@pytest.fixture(autouse=True)
def _pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    """Hold the authority the runtime holds, so code that reads a form fact has it."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


_PERIOD = Period.from_year_and_code(_FIRST, "4T")


def test_the_two_modelo_130_rows_share_a_box_and_are_named_apart_by_their_asset_kind() -> None:
    handoff = build_operations().filing_handoff(tax_year=_FIRST, m130_period=_PERIOD, language=OutputLanguage.ES)

    material, intangible = handoff.material_m130, handoff.intangible_m130
    assert material is not None
    assert intangible is not None
    assert material.target_casilla_id == intangible.target_casilla_id
    assert material.box_name != intangible.box_name
    # Amortization joins the expenses box 02 is built from, before any simplified-modality provision.
    assert (
        material.box_name
        == "Gastos deducibles antes de la provisión de la modalidad simplificada - Inmovilizado material"
    )
    assert intangible.box_name == (
        "Gastos deducibles antes de la provisión de la modalidad simplificada - Inmovilizado intangible"
    )


def test_the_modelo_100_boxes_are_named_by_the_registry_layout_in_the_language_asked() -> None:
    operations = build_operations()

    spanish = operations.filing_handoff(tax_year=_FIRST, language=OutputLanguage.ES)
    english = operations.filing_handoff(tax_year=_FIRST, language=OutputLanguage.EN)

    assert spanish.material_m100_box_name == "Amortización del inmovilizado material"
    assert spanish.intangible_m100_box_name == "Amortización del inmovilizado inmaterial"
    assert english.material_m100_box_name == "Depreciation of tangible fixed assets"
    assert english.intangible_m100_box_name == "Depreciation of intangible fixed assets"


def test_the_names_reach_the_wire_beside_their_box_and_restore_from_it() -> None:
    handoff = build_operations().filing_handoff(tax_year=_FIRST, m130_period=_PERIOD, language=OutputLanguage.EN)

    wire = ActivityAssetFilingHandoffSnapshot.from_domain(handoff)

    assert wire.material_m100 is not None
    assert wire.material_m100.box_name == "Depreciation of tangible fixed assets"
    assert wire.material_m130 is not None
    assert wire.intangible_m130 is not None
    assert (wire.material_m130.asset_kind, wire.intangible_m130.asset_kind) == (
        AssetKind.MATERIAL,
        AssetKind.INTANGIBLE,
    )
    assert (
        wire.material_m130.box_name == "Deductible expenses before the simplified-modality provision - Tangible asset"
    )
    assert wire.to_domain() == handoff
