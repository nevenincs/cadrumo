"""Asset creation, correction and plan: modality fit, the expected schedule, one refusal per request, a year of
construction.

Every figure is synthetic.  The used-building rule is RIS art. 4.3: a building under ten years old is not a used
element, so a construction year decides it only where every day of that year gives the same age.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from cadrumo.application.actividad_asset.activity_asset_executors import (
    activity_asset_executors_refusal,
    admitted_creation,
)
from cadrumo.application.actividad_asset.operation_dtos import ActivityAssetRevisionSnapshot
from cadrumo.application.actividad_asset.operations import ActivityAssetOperations
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import tr
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.renta.actividad_asset.election import (
    AcquiredCondition,
    ActivityAssetAmortizationElection,
    AmortizationMethod,
    DirectEstimationRegime,
)
from cadrumo.domain.renta.actividad_asset.errors import (
    REQUEST_FACTS_REFUSED_KEY,
    ActividadAssetCombinedRefusalError,
    ActividadAssetError,
    ActividadAssetIncompleteError,
    ActividadAssetUnsupportedError,
    ActividadAssetValidationError,
    combined_refusal,
)
from cadrumo.domain.renta.actividad_asset.lifecycle import (
    AcquisitionLineageReference,
    AcquisitionShape,
    ActivityAssetBasis,
    ActivityAssetRevision,
    AssetBasisStage,
    AssetKind,
    ConstructionYearOrDate,
    OpeningAmortizationHistory,
    OpeningHistoryStatus,
    OwnershipMode,
)
from cadrumo.domain.renta.actividad_asset.schedule import construction_age_bounds

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from .ledger_support import MemoryLedger
from .register_support import MemoryRepository, describing, memory_register_authority
from .test_register import ACQUISITION, FIRST_YEAR, register_forecast

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_ERRORS = "ledger.actividad_asset.errors."
_SIMPLIFIED_CLASS = "equipo-informacion-software"
_NORMAL_ONLY_CLASS = "equipo-proceso-informacion"
_NORMAL_BUILDING_CLASS = "edificio-industrial"
_BASIS = Decimal("2000.00")


@pytest.fixture(autouse=True)
def _pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _revision(
    *,
    regime: DirectEstimationRegime = DirectEstimationRegime.SIMPLIFIED,
    class_key: str = _SIMPLIFIED_CLASS,
    condition: AcquiredCondition = AcquiredCondition.NEW,
    built: ConstructionYearOrDate | None = None,
    in_service: date = date(FIRST_YEAR, 1, 1),
    number: int = 1,
    supersedes: str | None = None,
) -> ActivityAssetRevision:
    return ActivityAssetRevision(
        asset_id="element-1",
        revision_number=number,
        supersedes_revision_id=supersedes,
        acquisition=AcquisitionLineageReference(
            observed_transaction_id=ACQUISITION.transaction_id,
            invoice_evidence_id="invoice-1",
            evidence_fingerprint="b" * 64,
        ),
        acquisition_shape=AcquisitionShape.PRIMARY_PURCHASE,
        asset_kind=AssetKind.MATERIAL,
        basis=ActivityAssetBasis(
            stage=AssetBasisStage.BUSINESS_ALLOCATED,
            basis_amount=_BASIS,
            non_deductible_iva=Decimal("0"),
            prior_allocation_provenance="ledger allocation allocation-1",
        ),
        in_service_date=in_service,
        opening_history=OpeningAmortizationHistory(status=OpeningHistoryStatus.KNOWN, accumulated_amount=Decimal("0")),
        acquired_condition=condition,
        building_construction_date=built,
        amortization=ActivityAssetAmortizationElection(
            regime=regime, method=AmortizationMethod.LINEAR, authority_class_key=class_key
        ),
    )


def _operations(
    modality: DirectEstimationRegime,
    repository: MemoryRepository | None = None,
    *,
    today: date | None = None,
) -> ActivityAssetOperations:
    def regime() -> DirectEstimationRegime:
        return modality

    return ActivityAssetOperations(
        repository=MemoryRepository() if repository is None else repository,
        ledger=MemoryLedger(ACQUISITION),
        forecast_operation=register_forecast,
        taxpayer_modality=regime,
        register_authority=memory_register_authority(today=today),
    )


def _refused(action: Callable[[], object]) -> ActividadAssetError:
    with pytest.raises(ActividadAssetError) as refused:
        action()
    return refused.value


# T4-I2: one modality guard at create, plan and forecast.


def test_an_election_of_the_profiles_modality_is_created_and_planned() -> None:
    operations = _operations(DirectEstimationRegime.SIMPLIFIED)
    revision = _revision()

    operations.create(revision, describing(revision))

    assert operations.plan(revision.asset_id)


def test_creation_refuses_another_modality_naming_both_and_the_classes_of_the_declared_table() -> None:
    operations = _operations(DirectEstimationRegime.NORMAL)
    revision = _revision()

    refused = _refused(lambda: operations.create(revision, describing(revision)))

    assert isinstance(refused, ActividadAssetValidationError)
    assert refused.translated_message == _ERRORS + "profile_modality_mismatch"
    facts = dict(refused.context or {})
    assert facts["elected"] == DirectEstimationRegime.SIMPLIFIED.value
    assert facts["declared"] == DirectEstimationRegime.NORMAL.value
    offered = str(facts["declared_table_class_keys"]).split(", ")
    assert _NORMAL_ONLY_CLASS in offered
    assert _SIMPLIFIED_CLASS not in offered


def test_creation_refuses_a_class_the_modality_table_does_not_hold() -> None:
    operations = _operations(DirectEstimationRegime.SIMPLIFIED)
    revision = _revision(class_key=_NORMAL_ONLY_CLASS)

    refused = _refused(lambda: operations.create(revision, describing(revision)))

    assert isinstance(refused, ActividadAssetUnsupportedError)
    assert refused.translated_message == _ERRORS + "table_class_not_enrolled"


def test_the_plan_refuses_an_element_once_the_profile_declares_another_modality() -> None:
    repository = MemoryRepository()
    revision = _revision()
    _operations(DirectEstimationRegime.SIMPLIFIED, repository).create(revision, describing(revision))

    refused = _refused(lambda: _operations(DirectEstimationRegime.NORMAL, repository).plan(revision.asset_id))

    assert refused.translated_message == _ERRORS + "profile_modality_mismatch"


# T4-I3: the per-year maximum and the expected schedule that ends at the basis.


def test_unclaimed_maxima_exceed_the_basis_while_the_expected_schedule_ends_at_it() -> None:
    operations = _operations(DirectEstimationRegime.SIMPLIFIED, today=date(FIRST_YEAR + 6, 12, 31))
    revision = _revision()
    operations.create(revision, describing(revision))

    rows = operations.plan(revision.asset_id)

    maxima = [Decimal(row.planned.decimal) for row in rows if row.planned is not None]
    expected = [Decimal(row.expected.decimal) for row in rows if row.expected is not None]
    assert sum(maxima, Decimal("0")) > _BASIS
    assert sum(expected, Decimal("0")) == _BASIS
    last = rows[-1].expected_through
    assert last is not None and Decimal(last.decimal) == _BASIS
    for row in rows:
        if row.planned is not None and row.expected is not None:
            assert Decimal(row.expected.decimal) <= Decimal(row.planned.decimal)


def test_a_claimed_year_is_on_the_expected_schedule_at_what_it_records() -> None:
    operations = _operations(DirectEstimationRegime.SIMPLIFIED, today=date(FIRST_YEAR + 6, 12, 31))
    revision = _revision()
    operations.create(revision, describing(revision))
    half = operations.forecast(
        asset_id=revision.asset_id, covered_from=date(FIRST_YEAR, 1, 1), covered_until=date(FIRST_YEAR + 1, 1, 1)
    )
    operations.record_claim(half, creating_operation="test.claim")

    first = operations.plan(revision.asset_id)[0]

    assert first.expected is not None
    assert Decimal(first.expected.decimal) == Decimal(first.claimed.decimal) == half.amount


# T4-I7: every fault of a request in one refusal, each named; distinct lineage words.


def test_a_revision_breaking_several_rules_is_refused_once_naming_each() -> None:
    valid = ActivityAssetRevisionSnapshot.from_domain(_revision())
    broken = ActivityAssetRevisionSnapshot.model_validate(
        valid.model_dump()
        | {
            "residual_value": {"decimal": "999999"},
            "building_construction_date": date(FIRST_YEAR - 30, 1, 1),
        }
    )

    refused = _refused(broken.to_domain)

    assert refused.translated_message == REQUEST_FACTS_REFUSED_KEY
    facts = dict(refused.context or {})
    assert facts["count"] == 2
    assert facts["fields"] == "residual_value, building_construction_date"
    assert facts["fault_01"] == _ERRORS + "residual_value_not_below_basis"
    assert facts["fault_02"] == _ERRORS + "building_construction_date_requires_used_asset"
    refusal = activity_asset_executors_refusal(refused, OutputLanguage.ES)
    assert refusal is not None and refusal.refusal_words is not None
    words = refusal.refusal_words
    assert "1) " in words and "2) " in words and "%{" not in words
    assert tr(_ERRORS + "residual_value_not_below_basis", locale="es") in words


def test_a_single_fault_stays_its_own_refusal() -> None:
    valid = ActivityAssetRevisionSnapshot.from_domain(_revision())
    broken = ActivityAssetRevisionSnapshot.model_validate(
        valid.model_dump() | {"residual_value": {"decimal": "999999"}}
    )

    assert _refused(broken.to_domain).translated_message == _ERRORS + "residual_value_not_below_basis"


def test_a_basis_breaking_several_stage_rules_is_refused_once_naming_each() -> None:
    valid = ActivityAssetRevisionSnapshot.from_domain(_revision())
    broken = ActivityAssetRevisionSnapshot.model_validate(
        valid.model_dump()
        | {
            "basis": valid.basis.model_dump()
            | {
                "stage": AssetBasisStage.TAXPAYER_OWNED,
                "prior_allocation_provenance": None,
                "ownership_mode": OwnershipMode.SOLE,
                "is_property": True,
            }
        }
    )

    refused = _refused(broken.to_domain)

    assert isinstance(refused, ActividadAssetCombinedRefusalError)
    assert refused.translated_message == REQUEST_FACTS_REFUSED_KEY
    facts = dict(refused.context or {})
    assert facts["count"] == 3
    assert facts["fields"] == "ownership_mode, is_property, business_use_share"
    assert facts["fault_01"] == _ERRORS + "basis_stage_refuses_fact"
    assert facts["fault_02"] == _ERRORS + "basis_mixed_use_needs_whole_property"
    assert facts["fault_03"] == _ERRORS + "basis_share_out_of_range"
    assert [fault.translated_message for fault in refused.faults] == [facts[f"fault_0{n}"] for n in (1, 2, 3)]


def test_an_unreadable_record_is_refused_once_with_the_choices_its_election_leaves_unstated() -> None:
    valid = ActivityAssetRevisionSnapshot.from_domain(_revision())
    broken = ActivityAssetRevisionSnapshot.model_validate(
        valid.model_dump()
        | {
            "basis": valid.basis.model_dump()
            | {
                "stage": AssetBasisStage.TAXPAYER_OWNED,
                "prior_allocation_provenance": None,
                "ownership_mode": OwnershipMode.SOLE,
                "is_property": True,
            }
        }
    )

    refused = _refused(lambda: admitted_creation(broken))

    assert isinstance(refused, ActividadAssetCombinedRefusalError)
    facts = dict(refused.context or {})
    assert facts["count"] == 4
    assert facts["fields"] == "ownership_mode, is_property, business_use_share, linear_coefficient"
    assert facts["fault_04"] == _ERRORS + "election_requires_fact"
    assert REQUEST_FACTS_REFUSED_KEY not in {fault.translated_message for fault in refused.faults}


def test_a_creation_refuses_an_unstated_choice_with_the_acquisition_the_ledger_lacks() -> None:
    operations = ActivityAssetOperations(
        repository=MemoryRepository(),
        ledger=MemoryLedger(),
        forecast_operation=register_forecast,
        taxpayer_modality=lambda: DirectEstimationRegime.SIMPLIFIED,
        register_authority=memory_register_authority(),
    )
    revision, admission_faults = admitted_creation(ActivityAssetRevisionSnapshot.from_domain(_revision()))

    refused = _refused(lambda: operations.create(revision, describing(revision), admission_faults=admission_faults))

    facts = dict(refused.context or {})
    assert facts["count"] == 2
    assert facts["fault_01"] == _ERRORS + "election_requires_fact"
    assert facts["fault_01__field"] == "linear_coefficient"
    assert facts["fault_02"] == _ERRORS + "acquisition_transaction_missing"


def test_a_combined_refusal_joining_more_faults_lists_each_fault_once_flat() -> None:
    first = ActividadAssetValidationError(context={"field": "a"}, translated_message=_ERRORS + "one")
    second = ActividadAssetValidationError(context={"field": "b"}, translated_message=_ERRORS + "two")
    third = ActividadAssetValidationError(context={"field": "c"}, translated_message=_ERRORS + "three")
    inner = combined_refusal([first, second])

    joined = combined_refusal([inner, third]) if inner is not None else None

    assert isinstance(joined, ActividadAssetCombinedRefusalError)
    assert joined.faults == (first, second, third)
    assert dict(joined.context or {})["fields"] == "a, b, c"
    assert all(not isinstance(fault, ActividadAssetCombinedRefusalError) for fault in joined.faults)


def test_a_used_building_without_its_construction_date_is_refused_at_creation() -> None:
    operations = _operations(DirectEstimationRegime.NORMAL)
    revision = _revision(
        regime=DirectEstimationRegime.NORMAL, class_key=_NORMAL_BUILDING_CLASS, condition=AcquiredCondition.USED
    )

    refused = _refused(lambda: operations.create(revision, describing(revision)))

    assert isinstance(refused, ActividadAssetIncompleteError)
    assert refused.translated_message == _ERRORS + "used_building_requires_construction_date"


def test_a_used_building_with_its_construction_date_is_created() -> None:
    operations = _operations(DirectEstimationRegime.NORMAL)
    revision = _revision(
        regime=DirectEstimationRegime.NORMAL,
        class_key=_NORMAL_BUILDING_CLASS,
        condition=AcquiredCondition.USED,
        built=date(FIRST_YEAR - 30, 5, 1),
    )

    history = operations.create(revision, describing(revision))

    assert history.revisions == (revision,)


def test_a_correction_that_supersedes_no_current_revision_names_the_id_to_pass() -> None:
    operations = _operations(DirectEstimationRegime.SIMPLIFIED)
    current = _revision()
    operations.create(current, describing(current))
    stale = _revision(number=2, supersedes="a" * 64, in_service=date(FIRST_YEAR, 2, 1))

    refused = _refused(lambda: operations.correct(stale))

    assert refused.translated_message == _ERRORS + "correction_must_supersede_current"
    facts = dict(refused.context or {})
    assert facts["current_revision_id"] == current.revision_id
    assert facts["current_revision_number"] == 1
    refusal = activity_asset_executors_refusal(refused, OutputLanguage.ES)
    assert refusal is not None and refusal.refusal_words is not None
    assert current.revision_id in refusal.refusal_words


def test_a_creation_not_at_revision_one_says_to_correct_instead() -> None:
    operations = _operations(DirectEstimationRegime.SIMPLIFIED)
    revision = _revision(number=2, supersedes="a" * 64)

    refused = _refused(lambda: operations.create(revision, describing(revision)))

    assert refused.translated_message == _ERRORS + "creation_requires_first_revision"
    assert dict(refused.context or {})["revision_number"] == 2


@pytest.mark.parametrize("language", list(OutputLanguage))
def test_the_three_lineage_refusals_say_different_things(language: OutputLanguage) -> None:
    keys = ("correction_must_supersede_current", "creation_requires_first_revision", "claim_not_under_current_revision")

    sentences = {tr(_ERRORS + key, locale=language.value) for key in keys}

    assert len(sentences) == len(keys)


# T4-I8: a construction year is kept as a year, and read only to the precision a rule needs.


def test_a_construction_year_is_kept_as_a_year_through_the_request_record() -> None:
    year = FIRST_YEAR - 30
    revision = _revision(
        regime=DirectEstimationRegime.NORMAL,
        class_key=_NORMAL_BUILDING_CLASS,
        condition=AcquiredCondition.USED,
        built=year,
    )
    snapshot = ActivityAssetRevisionSnapshot.from_domain(revision)

    stated = snapshot.model_dump(mode="json")["building_construction_date"]
    restored = ActivityAssetRevisionSnapshot.model_validate_json(snapshot.model_dump_json()).to_domain()

    assert stated == year
    assert restored.building_construction_date == year
    assert restored.revision_id == revision.revision_id


def test_a_construction_year_is_created_when_every_day_of_it_makes_the_building_used() -> None:
    operations = _operations(DirectEstimationRegime.NORMAL)
    revision = _revision(
        regime=DirectEstimationRegime.NORMAL,
        class_key=_NORMAL_BUILDING_CLASS,
        condition=AcquiredCondition.USED,
        built=FIRST_YEAR - 30,
    )

    assert operations.create(revision, describing(revision)).revisions == (revision,)


def test_a_construction_year_that_leaves_the_ten_year_test_open_asks_for_the_day() -> None:
    operations = _operations(DirectEstimationRegime.NORMAL)
    revision = _revision(
        regime=DirectEstimationRegime.NORMAL,
        class_key=_NORMAL_BUILDING_CLASS,
        condition=AcquiredCondition.USED,
        built=FIRST_YEAR - 10,
        in_service=date(FIRST_YEAR, 6, 30),
    )

    refused = _refused(lambda: operations.create(revision, describing(revision)))

    assert refused.translated_message == _ERRORS + "used_building_construction_year_ambiguous"
    assert dict(refused.context or {})["construction_year"] == FIRST_YEAR - 10


def test_a_construction_year_after_entry_into_service_is_refused_and_the_same_year_is_not() -> None:
    with pytest.raises(ValidationError, match="building_construction_date_after_service"):
        _revision(condition=AcquiredCondition.USED, built=FIRST_YEAR + 1)

    assert _revision(condition=AcquiredCondition.USED, built=FIRST_YEAR).building_construction_date == FIRST_YEAR


def test_a_day_gives_one_age_and_a_year_the_ages_of_its_first_and_last_day() -> None:
    on = date(FIRST_YEAR, 6, 30)

    assert construction_age_bounds(date(FIRST_YEAR - 10, 6, 30), on) == (10, 10)
    assert construction_age_bounds(FIRST_YEAR - 10, on) == (9, 10)
    assert construction_age_bounds(FIRST_YEAR - 10, date(FIRST_YEAR, 12, 31)) == (10, 10)


def test_a_correction_to_a_class_of_the_other_table_is_refused_naming_this_tables_classes() -> None:
    operations = _operations(DirectEstimationRegime.SIMPLIFIED)
    current = _revision()
    operations.create(current, describing(current))
    corrected = _revision(class_key=_NORMAL_ONLY_CLASS, number=2, supersedes=current.revision_id)

    refused = _refused(lambda: operations.correct(corrected))

    assert refused.translated_message == _ERRORS + "table_class_not_enrolled"
    refusal = activity_asset_executors_refusal(refused, OutputLanguage.ES)
    assert refusal is not None and refusal.refusal_words is not None
    assert _NORMAL_ONLY_CLASS in refusal.refusal_words
    assert _SIMPLIFIED_CLASS in refusal.refusal_words
