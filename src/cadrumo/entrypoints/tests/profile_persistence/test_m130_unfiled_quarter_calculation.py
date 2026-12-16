"""A later Modelo 130 quarter is calculated from what the earlier one holds, and filed only after it.

Box 05 adds the positive boxes 07 of the earlier quarters of the year. A filed
quarter that does not show its box 07 is read through the boxes it does show;
a quarter that is not filed is read from its own latest calculation, and the
later quarter then waits for it before it can be checked, exported or recorded.

Real encrypted stores, the real source mesh and the real engine. All
identifiers and amounts are synthetic, and the expected figures are worked by
hand: 20 % of the net income, less earlier payments and withholdings.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.application.user_profile.tests.persona_profile_facts import persona_facts_beneath

from ....adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ....adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from ....adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from ....adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from ....adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ....adapters.persistence.storage.tests.profile_capsule_runtime import seed_test_profile_record
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.modelo.calculation_bucket_actions import (
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from ....application.modelo.calculation_note_gate import (
    ModeloCalculationBlockedError,
    require_work_unit_calculation_unblocked,
)
from ....application.modelo.work_lifecycle import create_work_unit
from ....application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from ....application.modelo.work_missing_input import ModeloPriorPeriodUnfiledError, ModeloWorkMissingInputError
from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.calculations.registry.tests.registry_observations import registry_grounded_modelo_observation
from ....domain.modelos.calculation_revision import CalculationRevision
from ....domain.modelos.calculation_revision_sources import CalculationNoteSentence, CalculationSourceIssue
from ....domain.modelos.work_unit import WorkUnit
from ....domain.user_profile.tests.profile_creation_authority import profile_creation_context_for_test
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from .file_flow_test_support import calculation_ports_for_test, seed_m130_activity

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_BUCKET_ID = "33333333-3333-4333-8333-333333333333"
_PRIOR_NET_INCOME = "irpf.previous_year_economic_activity_net_income"
_PAYMENTS_CARRY = "modelo-130-pagos-fraccionados-anteriores"
_NEGATIVE_RESULTS_CARRY = "modelo-130-resultados-negativos-anteriores"
# Above the 12.000 euro limit of art. 110.3.c, so no minoración enters any expected figure.
_ABOVE_THE_MINORACION = Decimal("30000")


@pytest.fixture
def objects(tmp_path: Path) -> Generator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        yield profile.repository


@pytest.fixture
def year(objects: SecureObjectRepository, operation: PinnedAuthorityOperation) -> int:
    """The newest supported year, with a professional whose activity started long before it."""
    filing_year = operation.supported_filing_years().horizon
    stamp = datetime(filing_year, 4, 1, tzinfo=UTC)
    seed_test_profile_record(
        create_user_profile_record(
            setup_state=ProfileSetupState.COMPLETE,
            profile_id=_BUCKET_ID,
            facts=persona_facts_beneath(
                (
                    UserProfileFact(path="identity.tax_id", value="12345678Z"),
                    UserProfileFact(path="identity.name", value="Test"),
                    UserProfileFact(path="identity.surnames", value="Operator"),
                    UserProfileFact(path="activities.description", value="economic activity"),
                    UserProfileFact(path="activities.iae_epigraph", value="844"),
                    UserProfileFact(path="taxpayer_type.irpf_income_categories", value="actividad_economica"),
                    # The normal modality, so box 02 holds no provision the expected figures leave out.
                    UserProfileFact(path="irpf.estimation_regime", value="directa_normal"),
                    UserProfileFact(path="censo.activity_start_date", value=date(filing_year - 5, 1, 1)),
                )
            ),
            created_at=stamp,
            updated_at=stamp,
            context=profile_creation_context_for_test(),
        ),
    )
    return filing_year


def _quarter(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation, *, year: int, period: str
) -> WorkUnit:
    return create_work_unit(
        bucket_id=_BUCKET_ID,
        modelo="130",
        filing_year=year,
        period=Period.from_year_and_code(year, period),
        revision_id=str(published_snapshot("130", filing_year=year, period=period).revision.id),
        ports=WorkLifecyclePorts(
            work_unit_repository=WorkUnitCatalogueRepository(objects=objects),
            bucket_event_repository=BucketEventHistoryRepository(objects=objects),
        ),
        operation=operation,
    )


def _calculate(
    objects: SecureObjectRepository,
    work_unit: WorkUnit,
    *,
    stated: Mapping[str, Decimal] | None = None,
) -> CalculationRevision:
    with calculation_ports_for_test(
        bucket_id=_BUCKET_ID,
        work_unit_repository=WorkUnitCatalogueRepository(objects=objects),
        calculation_repository=CalculationRevisionCatalogueRepository(objects=objects),
        bucket_event_repository=BucketEventHistoryRepository(objects=objects),
    ) as ports:
        return calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            actor="operator-A",
            binding_values={_PRIOR_NET_INCOME: _ABOVE_THE_MINORACION, **(stated or {})},
            ports=ports,
        ).revision


def _file(
    objects: SecureObjectRepository,
    operation: PinnedAuthorityOperation,
    *,
    year: int,
    period: str,
    shown: Mapping[str, str],
) -> None:
    """Store the return a quarter was filed with, holding only the boxes it shows."""
    values: dict[CasillaId, Decimal] = {validated_casilla_id(box): Decimal(value) for box, value in shown.items()}
    filed = registry_grounded_modelo_observation(modelo="130", filing_year=year, period=period, casilla_values=values)
    repository = CalculationObservationRepository(objects=objects)
    repository.save(
        repository.prepare_observation_envelope(
            filed,
            source_kind="app_filing",
            stamped_revision_id=published_snapshot("130", filing_year=year, period=period).revision.id,
            operation=operation,
        )
    )


def _unfiled_notes(revision: CalculationRevision) -> list[CalculationSourceIssue]:
    return [issue for issue in revision.source_issues if issue.reason == "prior_period_unfiled"]


def test_a_filed_quarter_that_hides_its_payment_is_read_from_the_boxes_it_shows(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation, year: int
) -> None:
    _file(objects, operation, year=year, period="1T", shown={"04": "900.00", "05": "0", "06": "150.25", "19": "749.75"})

    revision = _calculate(objects, _quarter(objects, operation, year=year, period="2T"))

    assert revision.casilla_values["05"] == Decimal("749.75")
    assert _unfiled_notes(revision) == []
    (settled,) = [row for row in revision.source_provenance if row.contributor_source_kind == "settled_by_design"]
    assert settled.source_casilla_ids == ("07",)
    assert settled.source_filing_year == year
    # The formulas the figure was worked out with are named, beside the return it was read from.
    formula_ids = {
        formula.id
        for formula in published_snapshot("130", filing_year=year, period="1T").revision.formulas
        if formula.target_casilla_id == "07"
    }
    assert formula_ids
    assert all(formula_id in settled.source_ref for formula_id in formula_ids)


def test_a_filed_quarter_at_a_loss_adds_no_payment(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation, year: int
) -> None:
    _file(objects, operation, year=year, period="1T", shown={"02": "1200.00", "03": "-1200.00", "19": "0"})

    revision = _calculate(objects, _quarter(objects, operation, year=year, period="2T"))

    assert revision.casilla_values["05"] == Decimal("0")


def test_a_filed_quarter_that_does_not_settle_its_payment_still_refuses(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation, year: int
) -> None:
    """A profit with no payment shown is unknown: reading it as nothing paid would overstate the next payment."""
    _file(objects, operation, year=year, period="1T", shown={"03": "3000.00", "19": "0"})
    second = _quarter(objects, operation, year=year, period="2T")

    with pytest.raises(ModeloWorkMissingInputError) as refused:
        _calculate(objects, second)

    assert refused.value.binding_id == _PAYMENTS_CARRY
    assert not isinstance(refused.value, ModeloPriorPeriodUnfiledError)


def test_an_unfiled_quarter_supplies_its_calculation_and_holds_back_every_later_step(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation, year: int
) -> None:
    first = _quarter(objects, operation, year=year, period="1T")
    seed_m130_activity(first, income=Decimal("4000"), expense=Decimal("1000"))
    first_head = _calculate(objects, first)
    assert first_head.casilla_values["07"] == Decimal("600.00")
    second = _quarter(objects, operation, year=year, period="2T")

    revision = _calculate(objects, second)

    assert revision.casilla_values["05"] == Decimal("600.00")
    (note,) = _unfiled_notes(revision)
    assert note.fact is not None
    assert note.fact.sentence is CalculationNoteSentence.PRIOR_PERIOD_READ_FROM_CALCULATION
    assert {("modelo", "130"), ("period", f"1T {year}")} <= set(note.fact.values)
    read = [row for row in revision.source_provenance if row.contributor_source_kind == "local_calculation"]
    assert {row.fingerprint for row in read} == {first_head.calculation_revision_id}
    for action in ("verify", "export", "file"):
        with pytest.raises(ModeloCalculationBlockedError) as blocked:
            require_work_unit_calculation_unblocked(
                work_unit=second, revision=revision, action=action, operation=operation
            )
        assert blocked.value.translated_message == "application.modelo.calc_diagnostic.prior_period_unfiled.what"


def test_once_the_earlier_quarter_is_filed_the_later_one_reads_the_filing_and_is_released(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation, year: int
) -> None:
    first = _quarter(objects, operation, year=year, period="1T")
    seed_m130_activity(first, income=Decimal("4000"), expense=Decimal("1000"))
    _calculate(objects, first)
    second = _quarter(objects, operation, year=year, period="2T")
    assert _unfiled_notes(_calculate(objects, second))
    _file(objects, operation, year=year, period="1T", shown={"07": "580.00", "16": "0", "19": "580.00"})

    revision = _calculate(objects, second)

    # What was filed is the fact, even where it differs from the calculation kept here.
    assert revision.casilla_values["05"] == Decimal("580.00")
    assert _unfiled_notes(revision) == []
    require_work_unit_calculation_unblocked(work_unit=second, revision=revision, action="export", operation=operation)


def test_a_quarter_with_neither_filing_nor_calculation_is_the_only_one_refused(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation, year: int
) -> None:
    first = _quarter(objects, operation, year=year, period="1T")
    seed_m130_activity(first, income=Decimal("4000"), expense=Decimal("1000"))
    _calculate(objects, first)
    third = _quarter(objects, operation, year=year, period="3T")

    with pytest.raises(ModeloPriorPeriodUnfiledError) as refused:
        _calculate(objects, third)

    assert refused.value.unfiled_period == Period.from_year_and_code(year, "2T")
    assert [need.period.registry_token for need in refused.value.source_needs] == ["2T"]


def test_the_figures_the_filer_states_stand_over_the_unfiled_calculation(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation, year: int
) -> None:
    first = _quarter(objects, operation, year=year, period="1T")
    seed_m130_activity(first, income=Decimal("4000"), expense=Decimal("1000"))
    _calculate(objects, first)

    revision = _calculate(
        objects,
        _quarter(objects, operation, year=year, period="2T"),
        stated={_PAYMENTS_CARRY: Decimal("555.00"), _NEGATIVE_RESULTS_CARRY: Decimal("0")},
    )

    assert revision.casilla_values["05"] == Decimal("555.00")
    assert _unfiled_notes(revision) == []
