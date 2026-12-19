"""A hand-recorded Modelo 303 is the operator's attestation of the return and feeds the carry."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from cadrumo.adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
from cadrumo.adapters.persistence.profile.justificante import JustificanteRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_verification_reports import VerificationReportCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.calculations.cross_period_clean_state import evaluate_cross_period_clean_state
from cadrumo.application.calculations.m303_carry_ingress import validate_normalized_m303_carry_observation_envelope
from cadrumo.application.calculations.observations_repository import ObservationSourceKind
from cadrumo.application.modelo.action_errors import ModeloLocalObservationError
from cadrumo.application.modelo.filing_record_view_operation import ModeloFilingObservationLayersProjection
from cadrumo.application.modelo.iva_wallet_prior_period import prior_period_carry_evidence
from cadrumo.application.modelo.local_observation_actions import (
    LocalObservationPorts,
    record_operator_local_observation,
)
from cadrumo.application.modelo.local_observation_projection import project_recorded_observation
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.modelo import Modelo
from cadrumo.core.observed_header_fact import ObservedHeaderFact
from cadrumo.core.period import Period
from cadrumo.core.result_disposition import ResultDisposition
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.bindings import CasillaObservation, RegistryModeloObservation
from cadrumo.domain.calculations.registry.casilla_membership import casillas_by_id
from cadrumo.domain.calculations.registry.iva_compensation_annual_partition_bindings import (
    M303_COMPENSATION_AVAILABLE_CASILLA,
    M303_COMPENSATION_GENERADA_CASILLA,
    M303_COMPENSATION_POSTERIOR_CASILLA,
    M303_COMPENSATION_RESULTADO_CASILLA,
)
from cadrumo.domain.calculations.registry.tests.published_authority import published_snapshot
from cadrumo.domain.calculations.registry.tests.registry_observations import revision_id_for_observation

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_CAPTURED_AT = datetime(2026, 8, 11, 10, 0, tzinfo=UTC)
_FILING_YEAR = 2025
_FIRST_QUARTER = Period.from_year_and_code(_FILING_YEAR, "1T")
_LAST_QUARTER = Period.from_year_and_code(_FILING_YEAR, "4T")


def _ports(repository: CalculationObservationRepository, profile_bucket_id: str) -> LocalObservationPorts:
    return LocalObservationPorts(
        bucket_id=profile_bucket_id,
        observation_repository=repository,
        bucket_event_repository=BucketEventHistoryRepository(),
        work_unit_repository=WorkUnitCatalogueRepository(),
    )


def _record(
    ports: LocalObservationPorts,
    period: Period,
    values: dict[str, Decimal],
    operation: PinnedAuthorityOperation,
) -> None:
    record_operator_local_observation(
        modelo=Modelo("303").value,
        filing_year=_FILING_YEAR,
        period=period,
        casilla_values=values,
        reason="paper return figures",
        actor="operator-A",
        ports=ports,
        clock=_CAPTURED_AT,
        operation=operation,
    )


def _second_quarter_carry(
    repository: CalculationObservationRepository, operation: PinnedAuthorityOperation
) -> tuple[Decimal, str]:
    evidence = prior_period_carry_evidence(
        snapshot=published_snapshot(Modelo("303").value, filing_year=_FILING_YEAR, period="2T"),
        operation=operation,
        repository=repository,
        history_repository=IvaCompensationHistoryRepository(),
    )
    recurrence = evidence.recurrence
    assert recurrence is not None
    return recurrence.amount, recurrence.source_kind


def test_a_hand_recorded_first_quarter_credit_feeds_the_second_quarter_compensation(tmp_path: Path) -> None:
    """A negative 1T result recorded by hand carries in full: a non-final quarter can only compensate."""
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path) as profile,
    ):
        repository = CalculationObservationRepository()
        _record(
            _ports(repository, profile.bucket_id),
            _FIRST_QUARTER,
            {M303_COMPENSATION_RESULTADO_CASILLA: Decimal("-100.00")},
            operation,
        )

        stored = repository.load_observation(Modelo("303").value, _FIRST_QUARTER)
        assert stored is not None
        assert stored.source_kind is ObservationSourceKind.OPERATOR_MANUAL
        assert stored.result_disposition is not None
        assert stored.result_disposition.disposition is ResultDisposition.COMPENSACION
        assert stored.result_disposition.provenance_kind == "operator_attested"
        assert validate_normalized_m303_carry_observation_envelope(stored, operation=operation) == stored
        assert stored.observation.casilla_values[M303_COMPENSATION_AVAILABLE_CASILLA] == Decimal("100.00")

        assert _second_quarter_carry(repository, operation) == (Decimal("100.00"), "operator_manual")


def test_a_second_quarter_whose_first_quarter_was_recorded_by_hand_verifies(tmp_path: Path) -> None:
    """The hand 1T is the operator's attestation of that return: 2T is clean on it, disclosed as a hand source."""
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path) as profile,
    ):
        repository = CalculationObservationRepository()
        _record(
            _ports(repository, profile.bucket_id),
            _FIRST_QUARTER,
            {M303_COMPENSATION_RESULTADO_CASILLA: Decimal("-100.00")},
            operation,
        )

        verdict = evaluate_cross_period_clean_state(
            published_snapshot(Modelo("303").value, filing_year=_FILING_YEAR, period="2T"),
            operation=operation,
            bucket_id=profile.bucket_id,
            observation_repository=repository,
            filing_repository=ModeloRecordCatalogueRepository(),
            calculation_repository=CalculationRevisionCatalogueRepository(),
            verification_repository=VerificationReportCatalogueRepository(),
            justificante_repository=JustificanteRepository(),
        )

        first_quarter = tuple(
            dependency
            for dependency in verdict.dependencies
            if dependency.requirement.source_modelo == Modelo("303").value
            and dependency.requirement.period == _FIRST_QUARTER
        )
        assert first_quarter
        for dependency in first_quarter:
            assert dependency.blockers == ()
            assert dependency.observation_source_kind is ObservationSourceKind.OPERATOR_MANUAL
            assert dependency.operator_hand_observation_advisory
        assert verdict.clean, verdict.blockers


def _official_first_quarter(operation: PinnedAuthorityOperation) -> RegistryModeloObservation:
    revision = operation.snapshot(
        Modelo("303").value, filing_year=_FILING_YEAR, period=_FIRST_QUARTER.registry_token
    ).revision
    definitions = casillas_by_id(revision)

    def observed(casilla_id: CasillaId, value: Decimal) -> CasillaObservation:
        definition = definitions[casilla_id]
        return CasillaObservation(
            casilla_id=casilla_id,
            value=value,
            legal_refs=tuple(definition.legal_refs),
            source_refs=tuple(definition.source_refs),
        )

    return RegistryModeloObservation(
        modelo=Modelo("303").value,
        filing_year=_FILING_YEAR,
        period=_FIRST_QUARTER.registry_token,
        observations=(
            observed(M303_COMPENSATION_POSTERIOR_CASILLA, Decimal("7.00")),
            observed(M303_COMPENSATION_RESULTADO_CASILLA, Decimal("-20.00")),
        ),
    )


def test_overriding_one_figure_of_an_official_return_keeps_its_carry(tmp_path: Path) -> None:
    """A hand correction of one casilla keeps the official record's other figures and its disposition."""
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path) as profile,
    ):
        repository = CalculationObservationRepository()
        official = _official_first_quarter(operation)
        repository.save(
            repository.prepare_observation_envelope(
                official,
                source_kind=ObservationSourceKind.AEAT_SEDE_JUSTIFICANTE,
                captured_at=_CAPTURED_AT,
                source_headers=(
                    ObservedHeaderFact(
                        header_key="filing.result_disposition",
                        value=ResultDisposition.COMPENSACION.value,
                        source_artefact_kind="submitted_file",
                        source_locator="modelo-303-fichero-boe:declaration-type:C",
                    ),
                ),
                stamped_revision_id=revision_id_for_observation(official),
                operation=operation,
            )
        )
        assert _second_quarter_carry(repository, operation) == (Decimal("27.00"), "aeat_sede_justificante")

        _record(
            _ports(repository, profile.bucket_id),
            _FIRST_QUARTER,
            {"iva.cuota-devengada-total": Decimal("10.00")},
            operation,
        )

        layers = repository.load_observation_layers(Modelo("303").value, _FIRST_QUARTER)
        assert layers.official is not None
        effective = layers.effective
        assert effective is not None
        assert effective.source_kind is ObservationSourceKind.OPERATOR_MANUAL
        assert effective.result_disposition is not None
        assert effective.result_disposition.disposition is ResultDisposition.COMPENSACION
        assert effective.result_disposition.provenance_kind == "operator_attested"
        values = effective.observation.casilla_values
        assert values[M303_COMPENSATION_RESULTADO_CASILLA] == Decimal("-20.00")
        assert values[validated_casilla_id("iva.cuota-devengada-total", surface="test")] == Decimal("10.00")
        assert _second_quarter_carry(repository, operation) == (Decimal("27.00"), "operator_manual")


def test_a_last_quarter_credit_is_decided_by_the_stated_generated_compensation(tmp_path: Path) -> None:
    """In 4T a refund is open, so the generated compensation decides; stating none of it is a devolución."""
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path) as profile,
    ):
        repository = CalculationObservationRepository()
        _record(
            _ports(repository, profile.bucket_id),
            _LAST_QUARTER,
            {M303_COMPENSATION_RESULTADO_CASILLA: Decimal("-40.00"), M303_COMPENSATION_GENERADA_CASILLA: Decimal("0")},
            operation,
        )

        stored = repository.load_observation(Modelo("303").value, _LAST_QUARTER)
        assert stored is not None
        assert stored.result_disposition is not None
        assert stored.result_disposition.disposition is ResultDisposition.DEVOLUCION
        assert stored.observation.casilla_values[M303_COMPENSATION_AVAILABLE_CASILLA] == Decimal("0")


@pytest.mark.parametrize(
    ("period", "values", "missing"),
    [
        (_LAST_QUARTER, {M303_COMPENSATION_RESULTADO_CASILLA: Decimal("-40.00")}, M303_COMPENSATION_GENERADA_CASILLA),
        (_FIRST_QUARTER, {"iva.cuota-devengada-total": Decimal("10.00")}, M303_COMPENSATION_RESULTADO_CASILLA),
    ],
)
def test_a_hand_303_whose_figures_cannot_decide_its_disposition_names_the_casilla(
    tmp_path: Path, period: Period, values: dict[str, Decimal], missing: CasillaId
) -> None:
    """Nothing is stored, and the refusal names exactly the casilla whose figure would decide it."""
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path) as profile,
    ):
        repository = CalculationObservationRepository()
        with pytest.raises(ModeloLocalObservationError) as refused:
            _record(_ports(repository, profile.bucket_id), period, values, operation)

        context = refused.value.context
        assert context is not None
        assert context["decides_disposition_casillas"] == missing
        assert context["refused_casilla_count"] == 1
        assert repository.load_observation(Modelo("303").value, period) is None


@pytest.mark.parametrize("resultado", ["-10.00", "0.00", "10.00"])
def test_a_hand_303_result_projects_the_record_that_now_stands(tmp_path: Path, resultado: str) -> None:
    """The recorded result names every persisted row, the derived carry rows included, so it projects."""
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path) as profile,
    ):
        repository = CalculationObservationRepository()
        result = record_operator_local_observation(
            modelo=Modelo("303").value,
            filing_year=_FILING_YEAR,
            period=_FIRST_QUARTER,
            casilla_values={M303_COMPENSATION_RESULTADO_CASILLA: resultado},
            reason="paper return figures",
            actor="operator-A",
            ports=_ports(repository, profile.bucket_id),
            clock=_CAPTURED_AT,
            operation=operation,
        )

        layers = repository.load_observation_layers(Modelo("303").value, _FIRST_QUARTER)
        projection = project_recorded_observation(
            profile_id=uuid4(),
            result=result,
            layers=ModeloFilingObservationLayersProjection.from_layers(layers),
        )

        stored = layers.effective
        assert stored is not None
        assert result.casilla_values == stored.observation.casilla_values
        assert len(result.casilla_values) > 1
        assert {row.casilla_id for row in projection.casilla_values} == set(stored.observation.casilla_values)
        assert dict((row.casilla_id, row.value) for row in projection.casilla_values)[
            M303_COMPENSATION_RESULTADO_CASILLA
        ] == str(Decimal(resultado))
