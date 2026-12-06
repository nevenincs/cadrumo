"""The work-create applicability guard must not refuse an unanswered payer fact.

``modelo_work_create_applicability_refusal`` blocks creation on a
``NOT_APPLICABLE`` verdict. The withholding and intracommunity payer facts are
three-state, so a profile record that carries no answer at all leaves the
verdict INCOMPLETE and the guard must let the work unit be created for every
modelo those facts gate; only a stored ``false`` is the operator's own no,
which does block it.

The record is a real :func:`create_user_profile_record` value under the pinned
authority schema, shared with the projection test that owns it, and the guard
is the one the create operation calls.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from ....core.period import Period
from ....core.time.clock import frozen_clock
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from ...user_profile.tests.payer_fact_record_support import (
    DECLARED_TAXPAYER_FACTS,
    PAYER_FACT_GATED_MODELOS,
    PROFILE_ID,
    payer_fact_record,
)
from ..declaration_targets import declaration_targets
from ..profile_readiness_gate import modelo_applicability_refusal
from ..work_create_policy import modelo_work_create_applicability_refusal

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.mark.parametrize("modelo", PAYER_FACT_GATED_MODELOS)
def test_an_unanswered_payer_fact_does_not_refuse_work_creation(
    modelo: str,
    operation: PinnedAuthorityOperation,
) -> None:
    refusal = modelo_work_create_applicability_refusal(
        modelo,
        period=Period.from_year_and_code(filing_year_envelope().horizon, "0A"),
        allow_not_applicable=False,
        record=payer_fact_record(operation, answer=None),
        operation=operation,
    )

    assert refusal is None


@pytest.mark.parametrize("modelo", PAYER_FACT_GATED_MODELOS)
def test_a_stated_no_refuses_work_creation(modelo: str, operation: PinnedAuthorityOperation) -> None:
    refusal = modelo_work_create_applicability_refusal(
        modelo,
        period=Period.from_year_and_code(filing_year_envelope().horizon, "0A"),
        allow_not_applicable=False,
        record=payer_fact_record(operation, answer=False),
        operation=operation,
    )

    assert refusal is not None
    assert refusal.modelo == modelo


def test_work_surfaces_project_the_exact_historical_period(operation: PinnedAuthorityOperation) -> None:
    current = operation.supported_filing_years().horizon
    past = current - 1
    path = "withholding.pays_professionals_with_retencion"
    record = create_user_profile_record(
        context=operation.profile_create_context(),
        profile_id=PROFILE_ID,
        setup_state=ProfileSetupState.COMPLETE,
        facts=(
            *DECLARED_TAXPAYER_FACTS,
            UserProfileFact(path="withholding.has_employees", value=False),
            UserProfileFact(path="censo.large_company", value=False),
            UserProfileFact(path=path, value=True, valid_from=date(past, 1, 1), valid_to=date(past, 6, 30)),
            UserProfileFact(path=path, value=False, valid_from=date(past, 7, 1), valid_to=date(past, 9, 30)),
            UserProfileFact(path=path, value=True, valid_from=date(past, 10, 1), valid_to=date(past, 12, 31)),
            UserProfileFact(path=path, value=False, valid_from=date(current, 1, 1)),
        ),
    )
    with frozen_clock(datetime(current, 2, 1, tzinfo=UTC)):
        targets = {(target.modelo, target.period): target for target in declaration_targets(operation, profile=record)}
        for modelo, year, code, blocked in (
            ("111", past, "1T", False),
            ("111", past, "3T", True),
            ("190", past, "0A", False),
            ("111", current, "1T", True),
            ("190", current, "0A", True),
        ):
            period = Period.from_year_and_code(year, code)
            create_refusal = modelo_work_create_applicability_refusal(
                modelo, period=period, allow_not_applicable=False, record=record, operation=operation
            )
            readiness_refusal = modelo_applicability_refusal(
                record=record, bucket_id=PROFILE_ID, modelo=modelo, period=period, operation=operation
            )
            assert (create_refusal is not None) is blocked
            assert (readiness_refusal is not None) is blocked
            assert (targets[modelo, period].not_applicable_reason is not None) is blocked
