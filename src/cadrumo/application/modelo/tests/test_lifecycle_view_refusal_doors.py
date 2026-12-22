"""Lifecycle refusal doors resolve against the catalogue as every frontend resolves them."""

from __future__ import annotations

import pytest

from ....core.operator_action_enums import ActionArgumentStatus
from ...operator_actions.catalogue import lookup_action
from ...operator_surface.action_targets import recorded_action_target_reconciliation
from ...operator_surface.precondition_action import resolve_precondition_action
from ..lifecycle_view_refusal_doors import verification_reports_verdict
from ..refusal_door_verdicts import VERIFICATION_REPORT_LIST_ACTION_ID

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_REVISION_ID = "c" * 64


def test_the_verification_reports_door_binds_the_revision_from_the_evidence_its_catalogue_declares() -> None:
    """The catalogue reads the revision from condition evidence, so the verdict states that evidence."""
    verdict = verification_reports_verdict("approved_verification_report", _REVISION_ID)

    door = resolve_precondition_action(verdict, target_reconciliation=recorded_action_target_reconciliation)

    assert door.action is not None
    assert door.action.action_id == VERIFICATION_REPORT_LIST_ACTION_ID
    (declared,) = lookup_action(VERIFICATION_REPORT_LIST_ACTION_ID).argument_specifications
    (bound,) = door.argument_bindings
    assert bound.status is ActionArgumentStatus.RESOLVED
    assert (bound.argument_name, bound.value) == ("calculation_revision_id", _REVISION_ID)
    assert (bound.source, bound.source_key, bound.source_evidence_id) == (
        declared.source,
        declared.source_key,
        declared.source_evidence_id,
    )
    assert door.missing_argument_names == ()
