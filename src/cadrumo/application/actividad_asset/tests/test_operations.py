from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from functools import cache

import pytest

from cadrumo.application.actividad_asset.modality import direct_estimation_modality
from cadrumo.application.actividad_asset.operations import ActivityAssetOperations
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.renta.actividad_asset.election import (
    AcquiredCondition,
    ActivityAssetAmortizationElection,
    AmortizationMethod,
    DirectEstimationRegime,
    LowValueElection,
)
from cadrumo.domain.renta.actividad_asset.errors import (
    ActividadAssetIncompleteError,
    ActividadAssetUnsupportedError,
    ActividadAssetValidationError,
)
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
from cadrumo.domain.renta.actividad_asset.schedule import (
    AssetScheduleHistory,
    ScheduleAuthority,
    ScheduledAmortizationCharge,
    schedule_charge,
)
from cadrumo.domain.transactions.enums import TransactionDirection
from cadrumo.domain.transactions.models import Transaction

from ....domain.calculations.registry.authority import bundled_indexed_authority
from .ledger_support import MemoryLedger, acquisition_transaction
from .register_support import MemoryRepository, describing, memory_register_authority
from .test_register import FIRST_YEAR

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.fixture(autouse=True)
def _pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    """Hold the authority the runtime holds, so code that reads a form fact has it."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


_LINEAR = ActivityAssetAmortizationElection(
    regime=DirectEstimationRegime.SIMPLIFIED,
    method=AmortizationMethod.LINEAR,
    authority_class_key="equipo-informacion-software",
)


@cache
def _acquisition() -> Transaction:
    return acquisition_transaction()


def ledger() -> MemoryLedger:
    return MemoryLedger(_acquisition())


def simplified() -> DirectEstimationRegime:
    return DirectEstimationRegime.SIMPLIFIED


def _normal() -> DirectEstimationRegime:
    return DirectEstimationRegime.NORMAL


def operations_revision(
    *,
    asset_id: str = "laptop-1",
    basis_amount: Decimal = Decimal("2000"),
    non_deductible_iva: Decimal = Decimal("0"),
    acquisition_id: str | None = None,
    number: int = 1,
    supersedes: str | None = None,
    election: ActivityAssetAmortizationElection = _LINEAR,
) -> ActivityAssetRevision:
    return ActivityAssetRevision(
        asset_id=asset_id,
        revision_number=number,
        supersedes_revision_id=supersedes,
        acquisition=AcquisitionLineageReference(
            observed_transaction_id=acquisition_id or _acquisition().transaction_id,
            invoice_evidence_id="invoice-1",
            evidence_fingerprint="b" * 64,
        ),
        acquisition_shape=AcquisitionShape.PRIMARY_PURCHASE,
        asset_kind=AssetKind.MATERIAL,
        basis=ActivityAssetBasis(
            stage=AssetBasisStage.BUSINESS_ALLOCATED,
            basis_amount=basis_amount,
            non_deductible_iva=non_deductible_iva,
            prior_allocation_provenance="ledger allocation allocation-1",
        ),
        in_service_date=date(FIRST_YEAR, 1, 1),
        opening_history=OpeningAmortizationHistory(status=OpeningHistoryStatus.KNOWN, accumulated_amount=Decimal("0")),
        acquired_condition=AcquiredCondition.NEW,
        amortization=election,
    )


def linear_forecast(
    revision: ActivityAssetRevision,
    *,
    covered_from: date,
    covered_until: date,
    history: AssetScheduleHistory,
    requested_free_amount: Decimal | None = None,
) -> ScheduledAmortizationCharge:
    return schedule_charge(
        revision,
        ScheduleAuthority(
            tax_year=FIRST_YEAR,
            asset_kind=AssetKind.MATERIAL,
            method=AmortizationMethod.LINEAR,
            election_fingerprint=revision.amortization.fingerprint,
            annual_rate=Decimal("0.26"),
            maximum_period_ends_on=date(FIRST_YEAR + 10, 1, 1),
            authority_generation="irpf-2025-assets-test-v1",
            source_reference="AEAT simplified direct-estimation table 2025",
        ),
        covered_from=covered_from,
        covered_until=covered_until,
        history=history,
        requested_free_amount=requested_free_amount,
    )


def test_frontend_operations_share_one_create_forecast_claim_and_projection_path() -> None:
    repository = MemoryRepository()
    operations = ActivityAssetOperations(
        repository=repository,
        ledger=ledger(),
        forecast_operation=linear_forecast,
        taxpayer_modality=simplified,
        register_authority=memory_register_authority(),
    )
    revision = operations_revision()

    operations.create(revision, describing(revision))
    forecast = operations.forecast(
        asset_id=revision.asset_id,
        covered_from=date(FIRST_YEAR, 1, 1),
        covered_until=date(FIRST_YEAR + 1, 1, 1),
    )
    assert forecast.amount == Decimal("520.00")
    assert repository.history.claims == ()

    first = operations.record_claim(forecast, creating_operation="actividad_asset.claim")
    retry = operations.record_claim(forecast, creating_operation="actividad_asset.claim")
    assert retry.reused_existing_claim is True
    assert retry.claim.claim_id == first.claim.claim_id
    assert len(repository.history.claims) == 1

    handoff = operations.filing_handoff(
        tax_year=FIRST_YEAR,
        m130_period=Period.from_year_and_code(FIRST_YEAR, "4T"),
    )
    assert handoff.material_m100 is not None
    assert handoff.material_m100.amount == Decimal("520.00")
    assert handoff.material_m130 is not None
    assert handoff.material_m130.amount == Decimal("520.00")
    assert handoff.material_m100.claim_ids == (first.claim.claim_id,)
    assert [item.schedule_fingerprint for item in handoff.material_m130.contributions] == [
        forecast.schedule_fingerprint
    ]
    assert handoff.intangible_m100 is not None
    assert handoff.intangible_m100.amount == Decimal("0.00")


def test_forecast_passes_effective_history_split_at_the_tax_year() -> None:
    repository = MemoryRepository()
    seen: list[AssetScheduleHistory] = []

    def recording_forecast(
        revision: ActivityAssetRevision,
        *,
        covered_from: date,
        covered_until: date,
        history: AssetScheduleHistory,
        requested_free_amount: Decimal | None = None,
    ) -> ScheduledAmortizationCharge:
        seen.append(history)
        return linear_forecast(
            revision,
            covered_from=covered_from,
            covered_until=covered_until,
            history=history,
            requested_free_amount=requested_free_amount,
        )

    operations = ActivityAssetOperations(
        repository=repository,
        ledger=ledger(),
        forecast_operation=recording_forecast,
        taxpayer_modality=simplified,
        register_authority=memory_register_authority(),
    )
    revision = operations_revision()
    operations.create(revision, describing(revision))
    first_quarter = operations.forecast(
        asset_id=revision.asset_id, covered_from=date(FIRST_YEAR, 1, 1), covered_until=date(FIRST_YEAR, 4, 1)
    )
    operations.record_claim(first_quarter, creating_operation="test.q1")
    operations.forecast(
        asset_id=revision.asset_id, covered_from=date(FIRST_YEAR, 4, 1), covered_until=date(FIRST_YEAR, 7, 1)
    )

    assert seen[-1].accumulated_in_tax_year == first_quarter.amount
    assert seen[-1].accumulated_before_tax_year == Decimal("0")
    assert seen[-1].election_fingerprints_in_tax_year == (revision.amortization.fingerprint,)


def test_correction_must_supersede_the_current_revision() -> None:
    operations = ActivityAssetOperations(
        repository=MemoryRepository(),
        ledger=ledger(),
        forecast_operation=linear_forecast,
        taxpayer_modality=simplified,
        register_authority=memory_register_authority(),
    )
    first = operations_revision()
    operations.create(first, describing(first))

    with pytest.raises(ActividadAssetValidationError, match="correction_must_supersede_current"):
        operations.correct(operations_revision(number=2, supersedes="c" * 64))

    corrected = operations_revision(number=2, supersedes=first.revision_id)
    history = operations.correct(corrected)
    assert operations.inspect(first.asset_id) == (first, corrected)
    assert history.revisions[-1] == corrected


def test_operations_use_effective_profile_history_for_the_free_depreciation_cap_without_forecast_consumption() -> None:
    repository = MemoryRepository()

    def free_forecast(
        revision: ActivityAssetRevision,
        *,
        covered_from: date,
        covered_until: date,
        history: AssetScheduleHistory,
        requested_free_amount: Decimal | None = None,
    ) -> ScheduledAmortizationCharge:
        return schedule_charge(
            revision,
            ScheduleAuthority(
                tax_year=FIRST_YEAR,
                asset_kind=AssetKind.MATERIAL,
                method=AmortizationMethod.LOW_VALUE_FREE,
                election_fingerprint=revision.amortization.fingerprint,
                authority_generation="irpf-2025-published-test",
                source_reference="modelo-100:2025:low-value-free",
                free_depreciation_unit_threshold=Decimal("300.00"),
                free_depreciation_annual_cap=Decimal("500.00"),
                low_value=revision.amortization.low_value,
            ),
            covered_from=covered_from,
            covered_until=covered_until,
            history=history,
            requested_free_amount=requested_free_amount,
        )

    def low_value(asset_id: str) -> ActivityAssetRevision:
        return operations_revision(
            asset_id=asset_id,
            basis_amount=Decimal("300.00"),
            election=ActivityAssetAmortizationElection(
                regime=DirectEstimationRegime.NORMAL,
                method=AmortizationMethod.LOW_VALUE_FREE,
                authority_class_key="mobiliario",
                low_value=LowValueElection(
                    election_reference=f"election-{asset_id}",
                    new_material_evidence_reference="canonical-new-material-evidence",
                ),
            ),
        )

    operations = ActivityAssetOperations(
        repository=repository,
        ledger=ledger(),
        forecast_operation=free_forecast,
        taxpayer_modality=_normal,
        register_authority=memory_register_authority(),
    )
    first_asset = low_value("low-value-first")
    second_asset = low_value("low-value-second")
    operations.create(first_asset, describing(first_asset))
    operations.create(second_asset, describing(second_asset))

    forecast = operations.forecast(
        asset_id=first_asset.asset_id,
        covered_from=date(FIRST_YEAR, 1, 1),
        covered_until=date(FIRST_YEAR + 1, 1, 1),
        requested_free_amount=Decimal("300.00"),
    )
    assert repository.history.claims == ()
    operations.record_claim(forecast, creating_operation="test.free-depreciation")

    with pytest.raises(ActividadAssetUnsupportedError, match="free_amount_exceeds_annual_cap"):
        operations.forecast(
            asset_id=second_asset.asset_id,
            covered_from=date(FIRST_YEAR, 1, 1),
            covered_until=date(FIRST_YEAR + 1, 1, 1),
            requested_free_amount=Decimal("300.00"),
        )
    exact_cap_forecast = operations.forecast(
        asset_id=second_asset.asset_id,
        covered_from=date(FIRST_YEAR, 1, 1),
        covered_until=date(FIRST_YEAR + 1, 1, 1),
        requested_free_amount=Decimal("200.00"),
    )
    operations.record_claim(exact_cap_forecast, creating_operation="test.free-depreciation")
    assert sum((claim.amount for claim in repository.history.claims), Decimal("0")) == Decimal("500.00")


def test_forecast_refuses_an_election_the_taxpayer_modality_does_not_declare() -> None:
    repository = MemoryRepository()
    revision = operations_revision()
    ActivityAssetOperations(
        repository=repository,
        ledger=ledger(),
        forecast_operation=linear_forecast,
        taxpayer_modality=simplified,
        register_authority=memory_register_authority(),
    ).create(revision, describing(revision))
    operations = ActivityAssetOperations(
        repository=repository,
        ledger=ledger(),
        forecast_operation=linear_forecast,
        taxpayer_modality=_normal,
        register_authority=memory_register_authority(),
    )

    with pytest.raises(ActividadAssetValidationError, match="profile_modality_mismatch"):
        operations.forecast(
            asset_id=revision.asset_id,
            covered_from=date(FIRST_YEAR, 1, 1),
            covered_until=date(FIRST_YEAR + 1, 1, 1),
        )


@pytest.mark.parametrize(
    ("profile_token", "expected"),
    [("directa_normal", DirectEstimationRegime.NORMAL), ("directa_simplificada", DirectEstimationRegime.SIMPLIFIED)],
)
def test_profile_direct_estimation_tokens_resolve_through_governed_authority(
    profile_token: str,
    expected: DirectEstimationRegime,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    assert direct_estimation_modality(profile_token, authority=authority_operation) is expected


@pytest.mark.parametrize(
    ("profile_token", "error", "key"),
    [
        (None, ActividadAssetIncompleteError, "modality_not_declared"),
        ("objetiva", ActividadAssetUnsupportedError, "modality_not_direct_estimation"),
    ],
)
def test_absent_or_objective_profile_regime_refuses(
    profile_token: str | None,
    error: type[Exception],
    key: str,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    with pytest.raises(error) as refused:
        direct_estimation_modality(profile_token, authority=authority_operation)
    assert getattr(refused.value, "translated_message", None) == f"ledger.actividad_asset.errors.{key}"


def _operations(*transactions: Transaction) -> ActivityAssetOperations:
    return ActivityAssetOperations(
        repository=MemoryRepository(),
        ledger=MemoryLedger(*transactions),
        forecast_operation=linear_forecast,
        taxpayer_modality=simplified,
        register_authority=memory_register_authority(),
    )


def test_creation_refuses_an_acquisition_the_ledger_does_not_hold() -> None:
    operations = _operations()

    with pytest.raises(ActividadAssetValidationError, match="acquisition_transaction_missing"):
        operations.create(operations_revision(), describing(operations_revision()))
    with pytest.raises(ActividadAssetValidationError, match="asset_not_found"):
        operations.inspect("laptop-1")


def test_creation_refuses_an_acquisition_that_is_not_a_payment() -> None:
    received = acquisition_transaction(provider_id="refund-1", direction=TransactionDirection.INCOMING)

    with pytest.raises(ActividadAssetValidationError, match="acquisition_transaction_not_payment"):
        _operations(received).create(operations_revision(acquisition_id=received.transaction_id), describing())


def test_price_and_non_deductible_iva_are_bounded_by_what_the_transaction_paid() -> None:
    operations = _operations(_acquisition())

    # The row paid 2,420.00 = 2,000.00 base + 420.00 IVA, so 2,000.00 + 420.00 is exactly admissible.
    exact = operations_revision(non_deductible_iva=Decimal("420.00"))
    assert operations.create(exact, describing(exact)).revisions == (exact,)

    with pytest.raises(ActividadAssetValidationError, match="acquisition_cost_exceeds_payment"):
        _operations(_acquisition()).create(
            operations_revision(asset_id="over-paid", non_deductible_iva=Decimal("500.00")),
            describing(),
        )
    with pytest.raises(ActividadAssetValidationError, match="acquisition_price_exceeds_base"):
        _operations(_acquisition()).create(
            operations_revision(asset_id="over-base", basis_amount=Decimal("2000.01")),
            describing(),
        )
    with pytest.raises(ActividadAssetValidationError, match="acquisition_iva_exceeds_transaction_iva"):
        _operations(_acquisition()).create(
            operations_revision(
                asset_id="over-iva", basis_amount=Decimal("1500.00"), non_deductible_iva=Decimal("421.00")
            ),
            describing(),
        )


def test_a_foreign_currency_acquisition_is_compared_by_its_euro_value() -> None:
    dollars = acquisition_transaction(
        provider_id="usd-1",
        amount=Decimal("100.00"),
        taxable_base=None,
        iva_amount=None,
        currency="USD",
        value_in_eur=Decimal("92.00"),
    )
    unconverted = acquisition_transaction(
        provider_id="usd-2",
        amount=Decimal("100.00"),
        taxable_base=None,
        iva_amount=None,
        currency="USD",
    )

    accepted = operations_revision(basis_amount=Decimal("92.00"), acquisition_id=dollars.transaction_id)
    assert _operations(dollars).create(accepted, describing()).revisions == (accepted,)
    with pytest.raises(ActividadAssetValidationError, match="acquisition_cost_exceeds_payment"):
        _operations(dollars).create(
            operations_revision(basis_amount=Decimal("92.01"), acquisition_id=dollars.transaction_id),
            describing(),
        )
    with pytest.raises(ActividadAssetValidationError, match="acquisition_currency_unconverted"):
        _operations(unconverted).create(
            operations_revision(basis_amount=Decimal("92.00"), acquisition_id=unconverted.transaction_id),
            describing(),
        )


def test_a_correction_is_checked_against_the_ledger_like_a_creation() -> None:
    operations = _operations(_acquisition())
    first = operations_revision()
    operations.create(first, describing(first))

    with pytest.raises(ActividadAssetValidationError, match="acquisition_transaction_missing"):
        operations.correct(operations_revision(number=2, supersedes=first.revision_id, acquisition_id="d" * 64))
    with pytest.raises(ActividadAssetValidationError, match="acquisition_cost_exceeds_payment"):
        operations.correct(
            operations_revision(number=2, supersedes=first.revision_id, non_deductible_iva=Decimal("500.00")),
        )
    corrected = operations_revision(number=2, supersedes=first.revision_id, non_deductible_iva=Decimal("100.00"))
    assert operations.correct(corrected).revisions == (first, corrected)


def _with_evidence(revision: ActivityAssetRevision, evidence_id: str, fingerprint: str) -> ActivityAssetRevision:
    acquisition = revision.acquisition.model_copy(
        update={"invoice_evidence_id": evidence_id, "evidence_fingerprint": fingerprint}
    )
    return revision.model_copy(update={"acquisition": acquisition})


@pytest.mark.parametrize(
    ("evidence_id", "fingerprint"),
    [
        ("invoice-1", "c" * 64),
        ("invoice-9", "b" * 64),
    ],
    ids=["wrong_fingerprint", "evidence_the_row_does_not_hold"],
)
def test_creation_refuses_evidence_other_than_the_one_the_row_holds(evidence_id: str, fingerprint: str) -> None:
    operations = _operations(_acquisition())

    with pytest.raises(ActividadAssetValidationError) as refused:
        operations.create(_with_evidence(operations_revision(), evidence_id, fingerprint), describing())

    assert refused.value.translated_message == "ledger.actividad_asset.errors.acquisition_evidence_not_current"
    assert refused.value.context == {"transaction_id": _acquisition().transaction_id}


def test_creation_refuses_a_fingerprint_for_a_row_that_holds_no_invoice() -> None:
    bare = acquisition_transaction(provider_id="bare-1", purchase_invoice_evidence_id=None)

    with pytest.raises(ActividadAssetValidationError, match="acquisition_evidence_not_current"):
        _operations(bare).create(operations_revision(acquisition_id=bare.transaction_id), describing())


def test_a_correction_refuses_evidence_the_row_no_longer_holds_and_keeps_an_unchanged_lineage() -> None:
    held = ledger()
    operations = ActivityAssetOperations(
        repository=MemoryRepository(),
        ledger=held,
        forecast_operation=linear_forecast,
        taxpayer_modality=simplified,
        register_authority=memory_register_authority(),
    )
    first = operations_revision()
    operations.create(first, describing(first))
    held.attach(_acquisition().transaction_id, "invoice-2", "c" * 64)

    restated = operations_revision(number=2, supersedes=first.revision_id, non_deductible_iva=Decimal("100.00"))
    with pytest.raises(ActividadAssetValidationError, match="acquisition_evidence_not_current"):
        operations.correct(_with_evidence(restated, "invoice-1", "c" * 64))
    assert operations.correct(restated).revisions == (first, restated)
    reattached = _with_evidence(
        operations_revision(number=3, supersedes=restated.revision_id, non_deductible_iva=Decimal("100.00")),
        "invoice-2",
        "c" * 64,
    )
    assert operations.correct(reattached).revisions[-1] == reattached


def test_a_refused_cost_names_the_exact_figures_in_its_context() -> None:
    with pytest.raises(ActividadAssetValidationError) as refused:
        _operations(_acquisition()).create(operations_revision(non_deductible_iva=Decimal("500.00")), describing())

    assert refused.value.context == {
        "cost": Decimal("2500.00"),
        "price": Decimal("2000"),
        "non_deductible_iva": Decimal("500.00"),
        "paid": Decimal("2420.00"),
    }
