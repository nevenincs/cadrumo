"""The overview status report resolves its Sede-only IRNR modelo from the pinned authority."""

from __future__ import annotations

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.form_codes import form_for_role
from ...state_projection_auth import ProjectionAuthReadiness
from ...state_projection_models import OperatorStateProjection, ProjectionActiveProfile, ProjectionWorkspaceSummary
from ..calendar_models import OverviewStatusReport
from ..next_actions import OverviewStatusNextStepId, build_overview_status_next_steps
from ..status_report import overview_status_report_from_projection

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]


def _projection() -> OperatorStateProjection:
    return OperatorStateProjection(
        active_profile=ProjectionActiveProfile(
            profile_id="11111111-1111-4111-8111-111111111111",
            label="synthetic-profile",
            health_status="ready",
            registered_bucket=True,
            record_present=True,
        ),
        auth=ProjectionAuthReadiness(),
        workspace=ProjectionWorkspaceSummary(transactions=3),
    )


def test_non_resident_profile_carries_the_authority_irnr_modelo(operation: PinnedAuthorityOperation) -> None:
    """A non-resident profile is diverted to the modelo the registry routes IRNR income to."""
    expected = form_for_role("irnr.income", authority=operation)

    report = overview_status_report_from_projection(
        _projection(),
        operation=operation,
        raw_values={"taxpayer.fiscal_residency": "non_resident_irnr"},
    )

    assert report.sede_only_irnr_modelo == expected
    assert report.unsupported_work_create_modelos == (expected,)
    steps = {step.step_id: step for step in build_overview_status_next_steps(report)}
    diverted = steps[OverviewStatusNextStepId.MODELO_210_SEDE_ONLY].next_action
    assert diverted is not None
    assert diverted.action.action_id == "operator.modelo.describe"
    assert [(binding.argument_name, binding.value) for binding in diverted.argument_bindings] == [("modelo", expected)]
    assert OverviewStatusNextStepId.START_WORK_UNIT_FROM_LEDGER not in steps


@pytest.mark.parametrize("raw_values", [None, {}, {"taxpayer.fiscal_residency": "resident_irpf"}])
def test_resident_or_undeclared_profile_has_no_sede_only_modelo(
    operation: PinnedAuthorityOperation,
    raw_values: dict[str, object] | None,
) -> None:
    """Only a residency that requires a country diverts work creation."""
    report = overview_status_report_from_projection(_projection(), operation=operation, raw_values=raw_values)

    assert report.sede_only_irnr_modelo is None
    assert report.unsupported_work_create_modelos == ()
    steps = {step.step_id for step in build_overview_status_next_steps(report)}
    assert OverviewStatusNextStepId.MODELO_210_SEDE_ONLY not in steps
    assert OverviewStatusNextStepId.START_WORK_UNIT_FROM_LEDGER in steps


def test_report_refuses_a_sede_only_modelo_it_does_not_list_as_unsupported() -> None:
    """The diverted modelo must be one the report lists as lacking a local work-create path."""
    with pytest.raises(ValueError, match="Sede-only IRNR modelo"):
        OverviewStatusReport(
            transactions=0,
            invoices=0,
            drafts=0,
            unreadable_rows=0,
            sede_only_irnr_modelo="210",
        )
