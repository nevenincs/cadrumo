"""Modelo file-flow application tests split by workflow."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from cadrumo.adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from cadrumo.adapters.persistence.storage.operator_scope import build_operator_scope_ports
from cadrumo.application.calculations.observations_repository import APP_FILING_SOURCE_KIND
from cadrumo.application.modelo.action_errors import (
    CalculationRevisionStateError,
    ModeloWorkflowGateError,
)
from cadrumo.application.modelo.calculation_bucket_actions import (
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from cadrumo.application.modelo.calculation_revision_queries import get_calculation_revision
from cadrumo.application.modelo.filing_actions import file_modelo_revision, list_filing_records
from cadrumo.application.modelo.work_lifecycle import get_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.application.workflow.abort import WorkflowAbortReason
from cadrumo.application.workflow.persistence import WorkflowRunRepository
from cadrumo.application.workflow.run_models import WorkflowDeadlineContextDetails, WorkflowStage
from cadrumo.core.filing_timeliness import FilingTimeliness
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.published_authority import PublishedGovernedFactSource
from cadrumo.domain.deadlines.effective_close import resolve_effective_filing_deadline
from cadrumo.domain.deadlines.festivos import DeadlineHolidayCoverage
from cadrumo.domain.modelos.calculation_revision import CalculationRevisionCatalogue, CalculationRevisionState
from cadrumo.domain.modelos.filing_record import (
    AeatConfirmationState,
    FilingDeclarationKind,
    FilingOrigin,
    ModeloRecord,
    ModeloRecordStatus,
)
from cadrumo.entrypoints.adapter_composition_work_ports import build_filing_action_ports
from cadrumo.entrypoints.tests.filing_record_read_support import persisted_filing_record
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import (
    DEFAULT_130_BASELINE_INPUTS,
    DEFAULT_130_BINDING_VALUES,
    FILE_FLOW_PROFILE_ID,
    T1,
    T2,
    T3,
    T4,
    T5,
    Repos,
    calculation_ports_for_test,
    file_revision,
    file_revision_result,
    seed_work_unit,
    target_filing_records,
    verify_revision,
    workflow_profile,
)
from cadrumo.entrypoints.tests.profile_persistence.verification_repository_support import (
    build_test_certificate_secret_backend_factory,
)

from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation

_OPERATOR_SCOPE_PORTS = build_operator_scope_ports()

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

# Supported exercises whose Modelo 130 first-quarter window (closing in April) had
# closed before the fixture filing clock, so filing one then is late. The floor is
# excluded: its prior-year Modelo 100 carry lies below the support envelope.
_SUPPORT = PublishedGovernedFactSource().supported_filing_years()
_CLOSED_M130_EXERCISES = tuple(year for year in _SUPPORT.years if _SUPPORT.floor < year < T3.year)

_FILING_BUCKET_ID = "12121212-1212-4212-8212-121212121212"


def test_file_requires_verificado_completo_state(repos: Repos) -> None:
    """A borrador revision cannot be filed; only verificado-completo
    revisions are eligible."""

    wu_repo, cr_repo, _fr_repo, _, bv_repo = repos
    work_unit = seed_work_unit(wu_repo)
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bv_repo,
    ) as _calculation_ports_70:
        revision = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            casilla_inputs={},
            binding_values=DEFAULT_130_BINDING_VALUES,
            ports=_calculation_ports_70,
            clock=T1,
        ).revision
    with (
        pytest.raises(CalculationRevisionStateError, match=r"state|verified|VERIFIED") as raised,
        bundled_indexed_authority().operation() as operation,
    ):
        file_modelo_revision(
            revision.calculation_revision_id,
            approved_verification_report_id="0" * 64,  # absent: BORRADOR refusal precedes approval
            actor="operator-A",
            workflow_profile=workflow_profile(),
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            ports=build_filing_action_ports(bucket_id=work_unit.bucket_id, operation=operation),
            clock=T2,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        )
    failure = raised.value.precondition_failure
    assert failure is not None
    assert failure.scenario_id == "modelo.work.file.calculation_revision.unverified"
    assert raised.value.terminal_precondition_verdict is failure.verdict
    assert failure.verdict.action is not None
    assert failure.verdict.action.action_id == "operator.modelo.work.verify"
    assert failure.verdict.argument_bindings[0].value == work_unit.work_unit_id


@pytest.mark.parametrize("reject_final_read", [False, True])
def test_file_creates_filing_record_and_advances_pointers(
    repos: Repos, monkeypatch: pytest.MonkeyPatch, reject_final_read: bool, operation: PinnedAuthorityOperation
) -> None:
    """The happy-path file flow: calculate → verify
    → file. After file: a ModeloRecord exists, the revision is in
    FILED state, the work unit's filed_calculation_revision_id and
    current_filing_record_id pointers point at the new IDs, and
    filing-record current_for(...) resolves to the new record."""

    wu_repo, cr_repo, fr_repo, vr_repo, bv_repo = repos
    work_unit = seed_work_unit(wu_repo)
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bv_repo,
    ) as _calculation_ports_112:
        revision = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            casilla_inputs={**DEFAULT_130_BASELINE_INPUTS},
            binding_values=DEFAULT_130_BINDING_VALUES,
            ports=_calculation_ports_112,
            clock=T1,
        ).revision
    verify_revision(
        revision.calculation_revision_id,
        revision=revision,
        work_unit=work_unit,
        actor="operator-A",
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        verification_repository=vr_repo,
        filing_repository=fr_repo,
        bucket_event_repository=bv_repo,
        clock=T2,
    )
    reads: list[str] = []
    load = cr_repo.load
    load_revisioned = cr_repo.load_revisioned
    before_revisions = load(operation=operation)
    before_filings = fr_repo.load(operation=operation)
    before_work_units = wu_repo.load()

    def counted_load(*, operation: PinnedAuthorityOperation) -> CalculationRevisionCatalogue:
        reads.append("load")
        return load(operation=operation)

    def counted_load_revisioned(
        *,
        operation: PinnedAuthorityOperation,
    ) -> tuple[CalculationRevisionCatalogue, str]:
        reads.append("load_revisioned")
        if reject_final_read:
            raise ValueError("final catalogue read refused")
        return load_revisioned(operation=operation)

    monkeypatch.setattr(cr_repo, "load", counted_load)
    monkeypatch.setattr(cr_repo, "load_revisioned", counted_load_revisioned)

    def publish() -> ModeloRecord:
        outcome = file_revision_result(
            revision.calculation_revision_id,
            revision=revision,
            work_unit=work_unit,
            actor="operator-A",
            notes="Q1 IVA",
            work_unit_repository=wu_repo,
            calculation_repository=cr_repo,
            filing_repository=fr_repo,
            bucket_event_repository=bv_repo,
            clock=T3,
        )
        record = outcome.record
        assert isinstance(record, ModeloRecord)
        # Filed inside the plazo voluntario of Modelo 130 1T, so the posture is
        # decided at filing time and kept on the receipt rather than left for the
        # operator to infer from ``original``.
        assert record.filing_timeliness is FilingTimeliness.EN_PLAZO
        assert outcome.filing_timeliness is FilingTimeliness.EN_PLAZO
        return record

    if reject_final_read:
        with pytest.raises(ValueError, match="final catalogue read refused"):
            publish()
        assert reads == ["load", "load_revisioned"]
        assert fr_repo.load(operation=operation) == before_filings
        assert wu_repo.load() == before_work_units
        assert load(operation=operation) == before_revisions
        return

    filing = publish()

    assert reads == ["load", "load_revisioned"], f"filing catalogue reads: {reads}"
    assert filing.status is ModeloRecordStatus.VIGENTE
    assert filing.aeat_accepted is False
    assert filing.notes == "Q1 IVA"
    assert filing.filed_by == "operator-A"
    assert filing.calculation_revision_id == revision.calculation_revision_id
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bv_repo,
    ) as _calculation_ports_152:
        refreshed_revision = get_calculation_revision(
            revision.calculation_revision_id,
            ports=_calculation_ports_152,
        )
    assert refreshed_revision.state is CalculationRevisionState.PRESENTADO
    assert refreshed_revision.filed_at == T3
    assert refreshed_revision.filed_by == "operator-A"

    refreshed_wu = get_work_unit(
        work_unit.work_unit_id,
        ports=WorkLifecyclePorts(work_unit_repository=wu_repo, bucket_event_repository=bv_repo),
    )
    assert refreshed_wu.current_calculation_revision_id == revision.calculation_revision_id
    assert refreshed_wu.filed_calculation_revision_id == revision.calculation_revision_id
    assert refreshed_wu.current_filing_record_id == filing.filing_record_id

    # The filing-record catalogue's current_for query resolves to
    # the new record — this is the canonical "which revision is THE
    # Q1 filed answer?" lookup that downstream consumers
    # (aggregation, amendments) use.
    catalogue = fr_repo.load(operation=operation)
    current = catalogue.current_for(
        bucket_id=work_unit.bucket_id,
        modelo=work_unit.modelo,
        filing_year=work_unit.filing_year,
        period=work_unit.period,
    )
    assert current is not None
    assert current.filing_record_id == filing.filing_record_id


@pytest.mark.parametrize("filing_year", _CLOSED_M130_EXERCISES)
def test_file_records_verified_modelo_130_as_late_non_official_local_filing(repos: Repos, filing_year: int) -> None:
    """A real historical M130 obligation can be marked filed locally after verification."""

    wu_repo, cr_repo, fr_repo, vr_repo, bv_repo = repos
    work_unit = seed_work_unit(wu_repo, filing_year=filing_year)
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bv_repo,
    ) as _calculation_ports_194:
        revision = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            casilla_inputs=DEFAULT_130_BASELINE_INPUTS,
            binding_values=DEFAULT_130_BINDING_VALUES,
            ports=_calculation_ports_194,
            clock=T1,
        ).revision
    verify_revision(
        revision.calculation_revision_id,
        revision=revision,
        work_unit=work_unit,
        actor="operator-A",
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        verification_repository=vr_repo,
        bucket_event_repository=bv_repo,
        clock=T2,
    )

    outcome = file_revision_result(
        revision.calculation_revision_id,
        revision=revision,
        work_unit=work_unit,
        actor="operator-A",
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        filing_repository=fr_repo,
        bucket_event_repository=bv_repo,
        clock=T3,
    )
    filing = outcome.record

    assert filing.status is ModeloRecordStatus.VIGENTE
    assert filing.aeat_accepted is False
    assert filing.external_evidence is None
    # The declaration kind stays ``original``, so lateness has to be carried as
    # its own fact or no consumer of the file result can see the late-filing
    # consequence of a closed-window filing. Which fact the exercise supports
    # depends on its own holiday calendar: without one the effective close is
    # not established, and an unverified nominal close is only a lower bound,
    # so the posture is unknown rather than late.
    deadline = resolve_effective_filing_deadline(
        str(work_unit.modelo),
        work_unit.filing_year,
        work_unit.period,
        operation=published_authority_operation(),
    )
    assert deadline is not None
    calendar_published = deadline.holiday_coverage is not DeadlineHolidayCoverage.CALENDAR_UNAVAILABLE
    expected_timeliness = FilingTimeliness.EXTEMPORANEA if calendar_published else FilingTimeliness.UNKNOWN
    assert filing.declaration_kind is FilingDeclarationKind.ORIGINAL
    assert filing.filing_timeliness is expected_timeliness
    assert outcome.filing_timeliness is expected_timeliness
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bv_repo,
    ) as _calculation_ports_230:
        refreshed = get_calculation_revision(
            revision.calculation_revision_id,
            ports=_calculation_ports_230,
        )
    assert refreshed.state is CalculationRevisionState.PRESENTADO
    assert get_work_unit(
        work_unit.work_unit_id,
        ports=WorkLifecyclePorts(work_unit_repository=wu_repo, bucket_event_repository=bv_repo),
    ).filed_calculation_revision_id == (revision.calculation_revision_id)
    observation = CalculationObservationRepository().load_observation(
        "130",
        Period.from_year_and_code(filing_year, "1T"),
    )
    assert observation is not None
    assert observation.source_kind == APP_FILING_SOURCE_KIND
    assert APP_FILING_SOURCE_KIND == "app_filing"

    workflow_runs = WorkflowRunRepository(objects=bv_repo.secure_object_repository).list()
    target_run = next(
        run
        for run in workflow_runs
        if run.obligation is not None and run.obligation.modelo == "130" and run.obligation.period == work_unit.period
    )
    assert target_run.final_stage is WorkflowStage.DONE
    computing = next(step for step in target_run.steps if step.stage is WorkflowStage.COMPUTING_DEADLINES)
    assert computing.success is True
    assert isinstance(computing.details, WorkflowDeadlineContextDetails)
    # The gate and the receipt answer alike: a window the shift calendar cannot
    # establish is never reported closed, so no overdue marker is recorded.
    assert computing.details.overdue is (True if calendar_published else None)
    assert computing.details.extemporanea is (True if calendar_published else None)

    assert target_filing_records(
        list_filing_records(
            ports=build_filing_action_ports(bucket_id=work_unit.bucket_id, operation=published_authority_operation()),
            operation=published_authority_operation(),
        ),
        work_unit,
    ) == (filing,)


def test_file_refuses_future_period_before_filing_window_opens(repos: Repos) -> None:
    wu_repo, cr_repo, fr_repo, vr_repo, bv_repo = repos
    work_unit = seed_work_unit(wu_repo, filing_year=2026, period="3T")
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bv_repo,
    ) as _calculation_ports_278:
        revision = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            casilla_inputs=DEFAULT_130_BASELINE_INPUTS,
            binding_values={
                **DEFAULT_130_BINDING_VALUES,
                "modelo-130-resultados-negativos-anteriores": Decimal("0"),
                # No 1T or 2T return was made, so the operator enters the prior pagos fraccionados by hand.
                "modelo-130-pagos-fraccionados-anteriores": Decimal("0"),
            },
            ports=_calculation_ports_278,
            clock=T1,
        ).revision
    verify_revision(
        revision.calculation_revision_id,
        revision=revision,
        work_unit=work_unit,
        actor="operator-A",
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        verification_repository=vr_repo,
        bucket_event_repository=bv_repo,
        clock=T2,
    )

    with pytest.raises(ModeloWorkflowGateError) as gate_error:
        file_revision(
            revision.calculation_revision_id,
            revision=revision,
            work_unit=work_unit,
            actor="operator-A",
            work_unit_repository=wu_repo,
            calculation_repository=cr_repo,
            filing_repository=fr_repo,
            bucket_event_repository=bv_repo,
            clock=T3,
        )

    assert gate_error.value.result.aborted_reason is WorkflowAbortReason.NO_PENDING_OBLIGATION
    terminal_step = gate_error.value.result.steps[-1]
    assert terminal_step.summary_locale_key == "application.workflow.steps.deadline_future"
    assert isinstance(terminal_step.details, WorkflowDeadlineContextDetails)
    assert terminal_step.details.filing_window is not None
    assert terminal_step.details.filing_window.value == "future"
    assert terminal_step.precondition_verdict is not None
    assert terminal_step.precondition_verdict.failed_condition_id == "workflow.deadline.filing_window_open"
    assert terminal_step.precondition_verdict.action is not None
    assert terminal_step.precondition_verdict.action.action_id == "operator.modelo.export"
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bv_repo,
    ) as _calculation_ports_320:
        refreshed = get_calculation_revision(
            revision.calculation_revision_id,
            ports=_calculation_ports_320,
        )
    assert refreshed.state is CalculationRevisionState.VERIFICADO_COMPLETO
    assert (
        target_filing_records(
            list_filing_records(
                ports=build_filing_action_ports(
                    bucket_id=work_unit.bucket_id, operation=published_authority_operation()
                ),
                operation=published_authority_operation(),
            ),
            work_unit,
        )
        == ()
    )


@pytest.mark.parametrize("filing_year", _CLOSED_M130_EXERCISES)
def test_file_records_overdue_modelo_130_as_late_local_filing(repos: Repos, filing_year: int) -> None:
    """A real but closed M130 obligation can still seed the local carry chain."""

    wu_repo, cr_repo, fr_repo, vr_repo, bv_repo = repos
    work_unit = seed_work_unit(wu_repo, filing_year=filing_year)
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bv_repo,
    ) as _calculation_ports_345:
        revision = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            casilla_inputs=DEFAULT_130_BASELINE_INPUTS,
            binding_values=DEFAULT_130_BINDING_VALUES,
            ports=_calculation_ports_345,
            clock=T1,
        ).revision
    verify_revision(
        revision.calculation_revision_id,
        revision=revision,
        work_unit=work_unit,
        actor="operator-A",
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        verification_repository=vr_repo,
        filing_repository=fr_repo,
        bucket_event_repository=bv_repo,
        clock=T2,
    )

    filing = file_revision(
        revision.calculation_revision_id,
        revision=revision,
        work_unit=work_unit,
        actor="operator-A",
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        filing_repository=fr_repo,
        bucket_event_repository=bv_repo,
        clock=T3,
    )

    assert filing.status is ModeloRecordStatus.VIGENTE
    assert filing.aeat_accepted is False
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bv_repo,
    ) as _calculation_ports_381:
        refreshed = get_calculation_revision(
            revision.calculation_revision_id,
            ports=_calculation_ports_381,
        )
    assert refreshed.state is CalculationRevisionState.PRESENTADO
    assert get_work_unit(
        work_unit.work_unit_id,
        ports=WorkLifecyclePorts(work_unit_repository=wu_repo, bucket_event_repository=bv_repo),
    ).filed_calculation_revision_id == (revision.calculation_revision_id)


def test_filing_record_supersession_preserves_audit_history(repos: Repos) -> None:
    """Re-filing a later verified revision supersedes the prior
    filing. The prior filing record moves to SUPERSEDED with the
    supersession metadata captured; the prior calculation revision
    moves from FILED to FILED_SUPERSEDED. The new filing becomes
    CURRENT. ``history_for(...)`` returns both records in
    filed_at order."""

    wu_repo, cr_repo, fr_repo, vr_repo, bv_repo = repos
    work_unit = seed_work_unit(wu_repo)
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bv_repo,
    ) as _calculation_ports_410:
        # First filing: revision-1, filed at T3.
        revision_one = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            casilla_inputs={**DEFAULT_130_BASELINE_INPUTS},
            binding_values=DEFAULT_130_BINDING_VALUES,
            ports=_calculation_ports_410,
            clock=T1,
        ).revision
    verify_revision(
        revision_one.calculation_revision_id,
        revision=revision_one,
        work_unit=work_unit,
        actor="operator-A",
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        verification_repository=vr_repo,
        filing_repository=fr_repo,
        bucket_event_repository=bv_repo,
        clock=T2,
    )
    filing_one = file_revision(
        revision_one.calculation_revision_id,
        revision=revision_one,
        work_unit=work_unit,
        actor="operator-A",
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        filing_repository=fr_repo,
        bucket_event_repository=bv_repo,
        clock=T3,
    )
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bv_repo,
    ) as _calculation_ports_450:
        # Second filing: revision-2 with corrected inputs, filed at T5.
        revision_two = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            # The first verification seeded the prior-year Modelo 100 evidence, which now supplies the
            # previous-year income binding; a typed value that differs would contest it.
            casilla_inputs={**DEFAULT_130_BASELINE_INPUTS},
            ports=_calculation_ports_450,
            clock=T4,
        ).revision
    verify_revision(
        revision_two.calculation_revision_id,
        revision=revision_two,
        work_unit=work_unit,
        actor="operator-A",
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        verification_repository=vr_repo,
        filing_repository=fr_repo,
        bucket_event_repository=bv_repo,
        clock=T4,
    )
    filing_two = file_revision(
        revision_two.calculation_revision_id,
        revision=revision_two,
        work_unit=work_unit,
        actor="operator-A",
        notes="corrected after audit",
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        filing_repository=fr_repo,
        bucket_event_repository=bv_repo,
        clock=T5,
    )

    # New filing is current.
    assert filing_two.status is ModeloRecordStatus.VIGENTE
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bv_repo,
    ) as _calculation_ports_486:
        refreshed_revision_two = get_calculation_revision(
            revision_two.calculation_revision_id,
            ports=_calculation_ports_486,
        )
    assert refreshed_revision_two.state is CalculationRevisionState.PRESENTADO

    # Prior filing is superseded; prior revision moved to FILED_SUPERSEDED.
    refreshed_filing_one = persisted_filing_record(
        filing_one.filing_record_id,
        ports=build_filing_action_ports(bucket_id=work_unit.bucket_id, operation=published_authority_operation()),
    )
    assert refreshed_filing_one.status is ModeloRecordStatus.SUPERSEDIDO
    assert refreshed_filing_one.superseded_at == T5
    assert refreshed_filing_one.superseded_by_filing_record_id == filing_two.filing_record_id
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bv_repo,
    ) as _calculation_ports_505:
        refreshed_revision_one = get_calculation_revision(
            revision_one.calculation_revision_id,
            ports=_calculation_ports_505,
        )
    assert refreshed_revision_one.state is CalculationRevisionState.PRESENTADO_SUPERSEDIDO
    assert refreshed_revision_one.superseded_at == T5

    # current_for resolves to the new filing only.
    catalogue = fr_repo.load(operation=published_authority_operation())
    current = catalogue.current_for(
        bucket_id=work_unit.bucket_id,
        modelo=work_unit.modelo,
        filing_year=work_unit.filing_year,
        period=work_unit.period,
    )
    assert current is not None
    assert current.filing_record_id == filing_two.filing_record_id

    # history_for returns both records in filed_at order.
    history = catalogue.history_for(
        bucket_id=work_unit.bucket_id,
        modelo=work_unit.modelo,
        filing_year=work_unit.filing_year,
        period=work_unit.period,
    )
    assert tuple(r.filing_record_id for r in history) == (
        filing_one.filing_record_id,
        filing_two.filing_record_id,
    )

    # Work-unit pointers point at the new filing.
    refreshed_wu = get_work_unit(
        work_unit.work_unit_id,
        ports=WorkLifecyclePorts(work_unit_repository=wu_repo, bucket_event_repository=bv_repo),
    )
    assert refreshed_wu.filed_calculation_revision_id == revision_two.calculation_revision_id
    assert refreshed_wu.current_filing_record_id == filing_two.filing_record_id


def test_list_filing_records_excludes_superseded_by_default(repos: Repos) -> None:
    """The default listing surfaces operator-visible state (current
    filings). Pass include_superseded=True to walk audit history."""

    wu_repo, cr_repo, fr_repo, vr_repo, bv_repo = repos
    work_unit = seed_work_unit(wu_repo)
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bv_repo,
    ) as _calculation_ports_557:
        revision_one = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            casilla_inputs={**DEFAULT_130_BASELINE_INPUTS},
            binding_values=DEFAULT_130_BINDING_VALUES,
            ports=_calculation_ports_557,
            clock=T1,
        ).revision
    verify_revision(
        revision_one.calculation_revision_id,
        revision=revision_one,
        work_unit=work_unit,
        actor="operator-A",
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        verification_repository=vr_repo,
        filing_repository=fr_repo,
        bucket_event_repository=bv_repo,
        clock=T2,
    )
    file_revision(
        revision_one.calculation_revision_id,
        revision=revision_one,
        work_unit=work_unit,
        actor="operator-A",
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        filing_repository=fr_repo,
        bucket_event_repository=bv_repo,
        clock=T3,
    )
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        bucket_event_repository=bv_repo,
    ) as _calculation_ports_592:
        revision_two = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            # The first verification seeded the prior-year Modelo 100 evidence, which now supplies the
            # previous-year income binding; a typed value that differs would contest it.
            casilla_inputs={**DEFAULT_130_BASELINE_INPUTS},
            ports=_calculation_ports_592,
            clock=T4,
        ).revision
    verify_revision(
        revision_two.calculation_revision_id,
        revision=revision_two,
        work_unit=work_unit,
        actor="operator-A",
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        verification_repository=vr_repo,
        filing_repository=fr_repo,
        bucket_event_repository=bv_repo,
        clock=T4,
    )
    file_revision(
        revision_two.calculation_revision_id,
        revision=revision_two,
        work_unit=work_unit,
        actor="operator-A",
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
        filing_repository=fr_repo,
        bucket_event_repository=bv_repo,
        clock=T5,
    )

    default_listing = list_filing_records(
        ports=build_filing_action_ports(bucket_id=work_unit.bucket_id, operation=published_authority_operation()),
        operation=published_authority_operation(),
    )
    target_default_listing = target_filing_records(default_listing, work_unit)
    assert len(target_default_listing) == 1
    assert target_default_listing[0].status is ModeloRecordStatus.VIGENTE

    with_history = list_filing_records(
        include_superseded=True,
        ports=build_filing_action_ports(bucket_id=work_unit.bucket_id, operation=published_authority_operation()),
        operation=published_authority_operation(),
    )
    assert len(target_filing_records(with_history, work_unit)) == 2


def test_list_filing_records_orders_multiple_periods_without_period_comparison(repos: Repos) -> None:
    from cadrumo.domain.modelos.codes import ModeloCode
    from cadrumo.domain.modelos.filing_record import ModeloRecord, ModeloRecordCatalogue, derive_filing_record_id

    _, _, fr_repo, _, _ = repos
    q1 = Period.from_year_and_code(2025, "1T")
    q2 = Period.from_year_and_code(2025, "2T")
    record_1 = ModeloRecord(
        filing_record_id=derive_filing_record_id(
            work_unit_id="1" * 64,
            calculation_revision_id="2" * 64,
            filed_by="operator-A",
        ),
        work_unit_id="1" * 64,
        calculation_revision_id="2" * 64,
        bucket_id=_FILING_BUCKET_ID,
        modelo=ModeloCode("130"),
        filing_year=2025,
        period=q1,
        filed_at=T1,
        filed_by="operator-A",
        origin=FilingOrigin.LOCAL,
        confirmation=AeatConfirmationState.PENDIENTE,
        declaration_kind=FilingDeclarationKind.ORIGINAL,
    )
    record_2 = ModeloRecord(
        filing_record_id=derive_filing_record_id(
            work_unit_id="3" * 64,
            calculation_revision_id="4" * 64,
            filed_by="operator-A",
        ),
        work_unit_id="3" * 64,
        calculation_revision_id="4" * 64,
        bucket_id=_FILING_BUCKET_ID,
        modelo=ModeloCode("130"),
        filing_year=2025,
        period=q2,
        filed_at=T2,
        filed_by="operator-A",
        origin=FilingOrigin.LOCAL,
        confirmation=AeatConfirmationState.PENDIENTE,
        declaration_kind=FilingDeclarationKind.ORIGINAL,
    )
    fr_repo.save(
        ModeloRecordCatalogue(
            records={
                record_2.filing_record_id: record_2,
                record_1.filing_record_id: record_1,
            },
        ),
        operation=published_authority_operation(),
    )

    listed = list_filing_records(
        ports=replace(
            build_filing_action_ports(bucket_id=FILE_FLOW_PROFILE_ID, operation=published_authority_operation()),
            filing_repository=fr_repo,
        ),
        operation=published_authority_operation(),
    )

    assert tuple(record.period.registry_token for record in listed) == ("1T", "2T")


def test_list_filing_records_filters_by_modelo(repos: Repos) -> None:
    from cadrumo.domain.modelos.codes import ModeloCode
    from cadrumo.domain.modelos.filing_record import ModeloRecord, ModeloRecordCatalogue, derive_filing_record_id

    _, _, fr_repo, _, _ = repos
    period = Period.from_year_and_code(2025, "0A")
    record_100 = ModeloRecord(
        filing_record_id=derive_filing_record_id(
            work_unit_id="1" * 64,
            calculation_revision_id="2" * 64,
            filed_by="operator-A",
        ),
        work_unit_id="1" * 64,
        calculation_revision_id="2" * 64,
        bucket_id=_FILING_BUCKET_ID,
        modelo=ModeloCode("100"),
        filing_year=2025,
        period=period,
        filed_at=T1,
        filed_by="operator-A",
        origin=FilingOrigin.LOCAL,
        confirmation=AeatConfirmationState.PENDIENTE,
        declaration_kind=FilingDeclarationKind.ORIGINAL,
    )
    record_130 = ModeloRecord(
        filing_record_id=derive_filing_record_id(
            work_unit_id="3" * 64,
            calculation_revision_id="4" * 64,
            filed_by="operator-A",
        ),
        work_unit_id="3" * 64,
        calculation_revision_id="4" * 64,
        bucket_id=_FILING_BUCKET_ID,
        modelo=ModeloCode("130"),
        filing_year=2025,
        period=period,
        filed_at=T2,
        filed_by="operator-A",
        origin=FilingOrigin.LOCAL,
        confirmation=AeatConfirmationState.PENDIENTE,
        declaration_kind=FilingDeclarationKind.ORIGINAL,
    )
    fr_repo.save(
        ModeloRecordCatalogue(
            records={
                record_100.filing_record_id: record_100,
                record_130.filing_record_id: record_130,
            },
        ),
        operation=published_authority_operation(),
    )

    listed = list_filing_records(
        modelo="100",
        ports=replace(
            build_filing_action_ports(bucket_id=FILE_FLOW_PROFILE_ID, operation=published_authority_operation()),
            filing_repository=fr_repo,
        ),
        operation=published_authority_operation(),
    )

    assert tuple(record.modelo for record in listed) == (ModeloCode("100"),)
