"""A simplified-modality register reaches the Modelo 100 amortisation box through the published table.

The expected figures do not come from the registry: they are the coefficients the Orden of 27 March 1998
(BOE-A-1998-7200, apartado Primero) gives the simplified table that RIRPF art. 30.1.a applies, so each
year's box is checked against the official text rather than against the engine's own reading of it.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest

from cadrumo.application.actividad_asset.operations import ActivityAssetOperations
from cadrumo.application.calculations.actividad_asset_schedule import forecast_activity_asset_charge
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.ledger_renta_gastos_estimacion_directa_bindings import (
    activity_asset_amortization_casillas,
)
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.renta.actividad_asset.election import (
    AcquiredCondition,
    ActivityAssetAmortizationElection,
    AmortizationMethod,
    DirectEstimationRegime,
)
from cadrumo.domain.renta.actividad_asset.errors import ActividadAssetUnsupportedError
from cadrumo.domain.renta.actividad_asset.lifecycle import (
    AcquisitionLineageReference,
    AcquisitionShape,
    ActivityAssetBasis,
    ActivityAssetRevision,
    AssetBasisStage,
    AssetKind,
    OpeningAmortizationHistory,
    OpeningHistoryStatus,
)
from cadrumo.domain.renta.actividad_asset.register_records import ActivityAssetDescriptorFacts
from cadrumo.domain.renta.actividad_asset.schedule import AssetScheduleHistory, ScheduledAmortizationCharge
from cadrumo.domain.transactions.models import Transaction

from .ledger_support import MemoryLedger, acquisition_transaction
from .register_support import MemoryRepository, memory_register_authority

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

# Orden de 27 de marzo de 1998, apartado Primero: group 5 and group 1 of the simplified table.
_INFORMATION_EQUIPMENT = ("equipo-informacion-software", Decimal("2000.00"), Decimal("0.26"))
_BUILDING = ("edificio-otra-construccion", Decimal("90000.00"), Decimal("0.03"))
# A normal-table row the simplified table does not hold: group 5 covers it there under its own key.
_NORMAL_ONLY_CLASS = "equipo-proceso-informacion"


@pytest.fixture(autouse=True)
def _pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _published_forecast(
    revision: ActivityAssetRevision,
    *,
    covered_from: date,
    covered_until: date,
    history: AssetScheduleHistory,
    requested_free_amount: Decimal | None = None,
) -> ScheduledAmortizationCharge:
    with bundled_indexed_authority().operation() as operation:
        return forecast_activity_asset_charge(
            revision,
            modelo_100_revision=operation.revision_for_context("100", filing_year=covered_from.year, period="0A"),
            authority_generation=operation.pin().logical_generation,
            covered_from=covered_from,
            covered_until=covered_until,
            history=history,
            taxpayer_workforce=lambda: (),
            legal_reference=operation.legal_reference,
            requested_free_amount=requested_free_amount,
        )


def _acquisition(year: int, class_key: str, basis: Decimal) -> Transaction:
    return acquisition_transaction(
        provider_id=f"acquisition-{class_key}",
        amount=basis * Decimal("1.21"),
        taxable_base=basis,
        iva_amount=basis * Decimal("0.21"),
        booked_date=date(year, 1, 1),
        purchase_invoice_evidence_id=f"invoice-{class_key}",
    )


def _revision(year: int, class_key: str, basis: Decimal, acquisition: Transaction) -> ActivityAssetRevision:
    return ActivityAssetRevision(
        asset_id=class_key,
        revision_number=1,
        supersedes_revision_id=None,
        acquisition=AcquisitionLineageReference(
            observed_transaction_id=acquisition.transaction_id,
            invoice_evidence_id=f"invoice-{class_key}",
            evidence_fingerprint=_fingerprint(class_key),
        ),
        acquisition_shape=AcquisitionShape.PRIMARY_PURCHASE,
        asset_kind=AssetKind.MATERIAL,
        basis=ActivityAssetBasis(
            stage=AssetBasisStage.BUSINESS_ALLOCATED,
            basis_amount=basis,
            non_deductible_iva=Decimal("0"),
            prior_allocation_provenance=f"ledger allocation {class_key}",
        ),
        in_service_date=date(year, 1, 1),
        opening_history=OpeningAmortizationHistory(status=OpeningHistoryStatus.KNOWN, accumulated_amount=Decimal("0")),
        acquired_condition=AcquiredCondition.NEW,
        amortization=ActivityAssetAmortizationElection(
            regime=DirectEstimationRegime.SIMPLIFIED,
            method=AmortizationMethod.LINEAR,
            authority_class_key=class_key,
        ),
    )


def _fingerprint(class_key: str) -> str:
    return ("c" if class_key == _INFORMATION_EQUIPMENT[0] else "d") * 64


def _simplified_register(year: int) -> ActivityAssetOperations:
    elements = (_INFORMATION_EQUIPMENT, _BUILDING)
    acquisitions = {key: _acquisition(year, key, basis) for key, basis, _ in elements}
    operations = ActivityAssetOperations(
        repository=MemoryRepository(),
        ledger=MemoryLedger(
            *acquisitions.values(), evidence={f"invoice-{key}": _fingerprint(key) for key in acquisitions}
        ),
        forecast_operation=_published_forecast,
        taxpayer_modality=lambda: DirectEstimationRegime.SIMPLIFIED,
        register_authority=memory_register_authority(),
    )
    for key, basis, _ in elements:
        operations.create(_revision(year, key, basis, acquisitions[key]), ActivityAssetDescriptorFacts(name=key))
    return operations


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_simplified_assets_plan_forecast_claim_and_hand_off_the_official_table_charge(year: int) -> None:
    operations = _simplified_register(year)

    for key, basis, coefficient in (_INFORMATION_EQUIPMENT, _BUILDING):
        official = (basis * coefficient).quantize(Decimal("0.01"))
        row = next(row for row in operations.plan(key) if row.tax_year == year)
        assert row.absence is None
        assert row.coefficient is not None
        assert row.planned is not None
        assert Decimal(row.coefficient.decimal) == coefficient
        assert Decimal(row.planned.decimal) == official
        assert row.edition is not None
        assert row.edition.projected is (row.edition.authored_filing_year != year)
        charge = operations.forecast(asset_id=key, covered_from=date(year, 1, 1), covered_until=date(year + 1, 1, 1))
        assert charge.amount == official
        operations.record_claim(charge, creating_operation=f"test.claim.{key}.{year}")

    handoff = operations.filing_handoff(tax_year=year)

    with bundled_indexed_authority().operation() as operation:
        material_box = activity_asset_amortization_casillas(
            operation.revision_for_context("100", filing_year=filing_year_envelope().horizon, period="0A")
        )[AssetKind.MATERIAL]
    assert handoff.material_m100 is not None
    assert handoff.material_m100.target_casilla_id == material_box
    assert handoff.material_m100.amount == sum(
        (
            (basis * coefficient).quantize(Decimal("0.01"))
            for _, basis, coefficient in (_INFORMATION_EQUIPMENT, _BUILDING)
        ),
        Decimal("0"),
    )
    assert handoff.m100_gaps == ()


def test_a_normal_table_class_on_a_simplified_election_names_the_simplified_classes() -> None:
    year = filing_year_envelope().horizon
    acquisition = _acquisition(year, _INFORMATION_EQUIPMENT[0], _INFORMATION_EQUIPMENT[1])
    revision = _revision(year, _INFORMATION_EQUIPMENT[0], _INFORMATION_EQUIPMENT[1], acquisition).model_copy(
        update={
            "amortization": ActivityAssetAmortizationElection(
                regime=DirectEstimationRegime.SIMPLIFIED,
                method=AmortizationMethod.LINEAR,
                authority_class_key=_NORMAL_ONLY_CLASS,
            )
        }
    )

    with pytest.raises(ActividadAssetUnsupportedError, match="table_class_not_enrolled") as refused:
        _published_forecast(
            revision,
            covered_from=date(year, 1, 1),
            covered_until=date(year + 1, 1, 1),
            history=AssetScheduleHistory(),
        )

    context = refused.value.context or {}
    offered = str(context["regime_table_class_keys"]).split(", ")
    assert _NORMAL_ONLY_CLASS not in offered
    assert {_INFORMATION_EQUIPMENT[0], _BUILDING[0]} <= set(offered)
