"""Direct application proof that verify/file refuse revisions of discarded work."""

from __future__ import annotations

from typing import Any

import pytest

from cadrumo.adapters.persistence.storage.operator_scope import build_operator_scope_ports
from cadrumo.application.modelo.action_errors import CalculationRevisionNotFoundError
from cadrumo.application.modelo.calculation_bucket_actions import (
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from cadrumo.application.modelo.filing_actions import file_modelo_revision
from cadrumo.application.modelo.verification_actions import verify_modelo_revision_with_preconditions
from cadrumo.application.modelo.work_lifecycle import discard_work_unit
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.modelos.calculation_revision import CalculationRevisionState
from cadrumo.entrypoints.adapter_composition_work_ports import (
    build_calculation_action_ports,
    build_filing_action_ports,
    build_work_lifecycle_ports,
)
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import (
    DEFAULT_130_BASELINE_INPUTS,
    DEFAULT_130_BINDING_VALUES,
    FILE_FLOW_PROFILE_ID,
    T1,
    T2,
    T3,
    T4,
    Repos,
    seed_work_unit,
    verify_revision,
    workflow_profile,
)
from cadrumo.entrypoints.tests.profile_persistence.verification_repository_support import (
    build_test_certificate_secret_backend_factory,
    build_test_verification_repository_bundle,
)

_OPERATOR_SCOPE_PORTS = build_operator_scope_ports()

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def _calculate_modelo_revision(work_unit_id: str, **kwargs: Any) -> Any:
    for key in ("work_unit_repository", "calculation_repository", "bucket_event_repository"):
        kwargs.pop(key, None)
    with bundled_indexed_authority().operation() as operation:
        return calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit_id,
            ports=build_calculation_action_ports(bucket_id=FILE_FLOW_PROFILE_ID, operation=operation),
            **kwargs,
        ).revision


def _discard_work_unit(work_unit_id: str, **kwargs: Any) -> Any:
    kwargs.pop("repository", None)
    kwargs.pop("bucket_event_repository", None)
    return discard_work_unit(
        work_unit_id,
        ports=build_work_lifecycle_ports(bucket_id=FILE_FLOW_PROFILE_ID),
        **kwargs,
    )


def _verify_modelo_revision_with_preconditions(calculation_revision_id: str, **kwargs: Any) -> Any:
    for key in (
        "work_unit_repository",
        "calculation_repository",
        "filing_repository",
        "verification_repository",
        "bucket_event_repository",
    ):
        kwargs.pop(key, None)
    with bundled_indexed_authority().operation() as operation:
        return verify_modelo_revision_with_preconditions(
            calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification_repositories=build_test_verification_repository_bundle(),
            operation=operation,
            **kwargs,
        )


def _verify_with_repositories(calculation_revision_id: str, repos: Repos) -> Any:
    """Verify one revision as operator A over the fixture repositories at the fourth tick."""
    (
        work_unit_repository,
        calculation_repository,
        filing_repository,
        verification_repository,
        bucket_event_repository,
    ) = repos
    return _verify_modelo_revision_with_preconditions(
        calculation_revision_id,
        actor="operator-A",
        workflow_profile=workflow_profile(),
        work_unit_repository=work_unit_repository,
        calculation_repository=calculation_repository,
        filing_repository=filing_repository,
        verification_repository=verification_repository,
        bucket_event_repository=bucket_event_repository,
        clock=T4,
        operator_scope_ports=_OPERATOR_SCOPE_PORTS,
    )


def _file_modelo_revision(calculation_revision_id: str, **kwargs: Any) -> Any:
    for key in (
        "work_unit_repository",
        "calculation_repository",
        "filing_repository",
        "verification_repository",
        "bucket_event_repository",
    ):
        kwargs.pop(key, None)
    with bundled_indexed_authority().operation() as operation:
        return file_modelo_revision(
            calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            ports=build_filing_action_ports(bucket_id=FILE_FLOW_PROFILE_ID, operation=operation),
            operation=operation,
            **kwargs,
        )


def _calculated_target(repos: Repos):
    work_unit_repository, calculation_repository, _, _, bucket_event_repository = repos
    work_unit = seed_work_unit(work_unit_repository)
    revision = _calculate_modelo_revision(
        work_unit.work_unit_id,
        actor="operator-A",
        casilla_inputs=DEFAULT_130_BASELINE_INPUTS,
        binding_values=DEFAULT_130_BINDING_VALUES,
        work_unit_repository=work_unit_repository,
        calculation_repository=calculation_repository,
        bucket_event_repository=bucket_event_repository,
        clock=T1,
    )
    return work_unit, revision


def _verified_target(repos: Repos, operation: PinnedAuthorityOperation):
    """Create a real granting report with the shared clean-source fixture."""
    work_unit, revision = _calculated_target(repos)
    (
        work_unit_repository,
        calculation_repository,
        filing_repository,
        verification_repository,
        bucket_event_repository,
    ) = repos
    report = verify_revision(
        revision.calculation_revision_id,
        revision=revision,
        work_unit=work_unit,
        actor="operator-A",
        work_unit_repository=work_unit_repository,
        calculation_repository=calculation_repository,
        filing_repository=filing_repository,
        verification_repository=verification_repository,
        bucket_event_repository=bucket_event_repository,
        clock=T2,
    )
    assert report.granted_verificado_completo is True
    stored = calculation_repository.load(operation=operation).get(revision.calculation_revision_id)
    assert stored is not None
    assert stored.state is CalculationRevisionState.VERIFICADO_COMPLETO
    return work_unit, revision


def _discard_target(*, work_unit, repos: Repos) -> None:
    work_unit_repository, _, _, _, bucket_event_repository = repos
    _discard_work_unit(
        work_unit.work_unit_id,
        actor="operator-A",
        repository=work_unit_repository,
        bucket_event_repository=bucket_event_repository,
        clock=T3,
    )


def _catalogue_snapshot(
    repos: Repos, operation: PinnedAuthorityOperation
) -> tuple[object, object, object, object, object]:
    (
        work_unit_repository,
        calculation_repository,
        filing_repository,
        verification_repository,
        bucket_event_repository,
    ) = repos
    return (
        work_unit_repository.load(),
        calculation_repository.load(operation=operation),
        filing_repository.load(operation=operation),
        verification_repository.load(),
        bucket_event_repository.load(),
    )


def _assert_terminal_parent_refusal(
    raised: pytest.ExceptionInfo[CalculationRevisionNotFoundError],
    *,
    verb: str,
    calculation_revision_id: str,
    work_unit_id: str,
) -> None:
    error = raised.value
    assert error.translated_message == "application.modelo.errors.calculation_revision_parent_work_unit_discarded"
    assert error.context is not None
    assert error.context["calculation_revision_id"] == calculation_revision_id
    assert error.context["work_unit_id"] == work_unit_id
    assert error.context["work_unit_state"] == "descartado"
    failure = error.precondition_failure
    assert failure is not None
    assert failure.identity == (
        f"modelo.work.{verb}",
        f"modelo.work.{verb}.calculation_revision.addresses_calculation",
        f"modelo.work.{verb}.calculation_revision.work_unit_target_discarded",
    )
    assert failure.verdict.action is not None
    assert failure.verdict.action.action_id == "operator.modelo.work.create"
    assert {item.argument_name for item in failure.verdict.argument_bindings} == {"modelo", "year", "period"}
    assert failure.verdict.no_recovery_outcome is None


def test_direct_verify_rejects_discarded_draft_without_creating_a_report_or_event(
    repos: Repos, operation: PinnedAuthorityOperation
) -> None:
    """The application service refuses before draft verification can persist anything."""
    work_unit, revision = _calculated_target(repos)
    _discard_target(work_unit=work_unit, repos=repos)
    before = _catalogue_snapshot(repos, operation=operation)

    with pytest.raises(CalculationRevisionNotFoundError) as raised:
        _verify_with_repositories(revision.calculation_revision_id, repos)

    _assert_terminal_parent_refusal(
        raised,
        verb="verify",
        calculation_revision_id=revision.calculation_revision_id,
        work_unit_id=work_unit.work_unit_id,
    )
    assert _catalogue_snapshot(repos, operation=operation) == before


def test_direct_verify_rejects_discarded_verified_revision_before_idempotent_return(
    repos: Repos, operation: PinnedAuthorityOperation
) -> None:
    """A discarded parent beats the verified-revision no-op and leaves its report untouched."""
    work_unit, revision = _verified_target(repos, operation=operation)
    _discard_target(work_unit=work_unit, repos=repos)
    before = _catalogue_snapshot(repos, operation=operation)

    with pytest.raises(CalculationRevisionNotFoundError) as raised:
        _verify_with_repositories(revision.calculation_revision_id, repos)

    _assert_terminal_parent_refusal(
        raised,
        verb="verify",
        calculation_revision_id=revision.calculation_revision_id,
        work_unit_id=work_unit.work_unit_id,
    )
    assert _catalogue_snapshot(repos, operation=operation) == before


def test_direct_file_rejects_discarded_verified_revision_without_a_filing(
    repos: Repos, operation: PinnedAuthorityOperation
) -> None:
    """The file service reads the same lifecycle authority before creating a record."""
    work_unit, revision = _verified_target(repos, operation=operation)
    (
        work_unit_repository,
        calculation_repository,
        filing_repository,
        verification_repository,
        bucket_event_repository,
    ) = repos
    granting = tuple(
        report
        for report in verification_repository.load().reports.values()
        if report.calculation_revision_id == revision.calculation_revision_id and report.granted_verificado_completo
    )
    assert len(granting) == 1
    _discard_target(work_unit=work_unit, repos=repos)
    before = _catalogue_snapshot(repos, operation=operation)

    with pytest.raises(CalculationRevisionNotFoundError) as raised:
        _file_modelo_revision(
            revision.calculation_revision_id,
            approved_verification_report_id=granting[0].verification_report_id,
            actor="operator-A",
            workflow_profile=workflow_profile(),
            work_unit_repository=work_unit_repository,
            calculation_repository=calculation_repository,
            filing_repository=filing_repository,
            verification_repository=verification_repository,
            bucket_event_repository=bucket_event_repository,
            clock=T4,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
        )

    _assert_terminal_parent_refusal(
        raised,
        verb="file",
        calculation_revision_id=revision.calculation_revision_id,
        work_unit_id=work_unit.work_unit_id,
    )
    assert _catalogue_snapshot(repos, operation=operation) == before
