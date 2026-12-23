"""An element that keeps a class of the other modality's table is named with the classes its own table offers.

The simplified modality has a table of its own (RIRPF art. 30.1.a, Orden de 27 de marzo de 1998), so
a class of the general table (LIS art. 12.1.a) bounds none of its coefficients and no charge follows.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import newest_authored_edition
from ....domain.modelos.calculation_revision_sources import CalculationNoteSentence
from ....domain.renta.actividad_asset.election import (
    ActivityAssetAmortizationElection,
    AmortizationMethod,
    DirectEstimationRegime,
)
from ...actividad_asset.history import ActivityAssetHistory
from ..source_mesh import CalculationSourceResolution
from .ledger_source_mesh_support import m130_box, register_asset, resolve_m100, resolve_m130

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_YEAR = newest_authored_edition("100")


def _history(class_key: str) -> ActivityAssetHistory:
    computer = register_asset(
        "workstation",
        transaction_id="a" * 64,
        basis=Decimal("1000.00"),
        in_service=date(_YEAR, 1, 1),
        election=ActivityAssetAmortizationElection(
            regime=DirectEstimationRegime.SIMPLIFIED,
            method=AmortizationMethod.LINEAR,
            authority_class_key=class_key,
            linear_coefficient=Decimal("0.25"),
        ),
    )
    return ActivityAssetHistory(revisions=(computer,))


def _unavailable(resolution: CalculationSourceResolution) -> dict[str, str]:
    (finding,) = [item for item in resolution.diagnostics if item.reason == "activity_asset_accrual_unavailable"]
    assert finding.fact is not None
    assert finding.fact.sentence is CalculationNoteSentence.ACCRUAL_CLASS_OUTSIDE_TABLE
    assert finding.fact.element_refs == ("workstation",)
    return dict(finding.fact.values)


def test_a_class_of_the_general_table_is_named_with_the_simplified_ones(operation: PinnedAuthorityOperation) -> None:
    history = _history("equipo-proceso-informacion")

    annual = resolve_m100(history=history, year=_YEAR, operation=operation)
    instalment = resolve_m130(history, "4T", year=_YEAR, operation=operation)

    for named in (_unavailable(annual), _unavailable(instalment)):
        assert named["table_class"] == "Equipos para procesos de información"
        offered = named["table_classes"].split("; ")
        assert "Equipos para tratamiento de la información y sistemas y programas informáticos" in offered
        assert "Edificios y otras construcciones" in offered
        assert "Equipos para procesos de información" not in offered
    assert m130_box(instalment) == Decimal("0")


def test_the_simplified_class_amortizes_the_same_element(operation: PinnedAuthorityOperation) -> None:
    """1.000,00 at 25 % is 250,00 in the year.

    The instalment deducts it as it accrues; the annual return deducts the charge once it is
    recorded, so it names the 250,00 that waits on that.
    """
    history = _history("equipo-informacion-software")

    annual = resolve_m100(history=history, year=_YEAR, operation=operation)
    instalment = resolve_m130(history, "4T", year=_YEAR, operation=operation)

    (waiting,) = [item.fact for item in annual.diagnostics if item.reason == "activity_asset_claim_gap"]
    assert waiting is not None
    assert waiting.sentence is CalculationNoteSentence.CLAIM_GAP_ACCRUED
    assert dict(waiting.values)["amount"] == "250.00"
    assert m130_box(instalment) == Decimal("250.00")
    for resolution in (annual, instalment):
        assert "activity_asset_accrual_unavailable" not in {item.reason for item in resolution.diagnostics}
