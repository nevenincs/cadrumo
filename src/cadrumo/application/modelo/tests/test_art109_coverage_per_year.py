"""The RIRPF art. 109 answer decides one ejercicio's pagos fraccionados.

Art. 109.2 releases a year's payments when, "en el año natural anterior", at
least 70 % of the activity income bore withholding, so one year can owe Modelo
130 while the next does not. The records are real profile records under the
pinned authority, and each reader is the one production calls.
"""

from __future__ import annotations

from datetime import date

import pytest

from ....core.period import Period
from ....domain.calculations.registry.applicability import derive_modelo_applicability
from ....domain.calculations.registry.applicability_models import ApplicabilityVerdict
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.user_profile.setup_answers import ART109_COVERAGE_PROFILE_PATH
from ....domain.user_profile.values import (
    ProfileSetupState,
    UserProfileFact,
    UserProfileRecord,
    create_user_profile_record,
)
from ...user_profile.projections import projection_for_taxpayer
from ...user_profile.tests.payer_fact_record_support import DECLARED_TAXPAYER_FACTS, PROFILE_ID
from ..art109_activity_income import art109_measured_period
from ..work_create_policy import modelo_work_create_applicability_refusal

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _answer(value: bool, year: int) -> UserProfileFact:
    return UserProfileFact(
        path=ART109_COVERAGE_PROFILE_PATH, value=value, valid_from=date(year, 1, 1), valid_to=date(year, 12, 31)
    )


def _record(operation: PinnedAuthorityOperation, *facts: UserProfileFact) -> UserProfileRecord:
    return create_user_profile_record(
        context=operation.profile_create_context(),
        profile_id=PROFILE_ID,
        facts=(*DECLARED_TAXPAYER_FACTS, *facts),
        setup_state=ProfileSetupState.COMPLETE,
    )


def _verdict(operation: PinnedAuthorityOperation, record: UserProfileRecord, year: int) -> ApplicabilityVerdict:
    as_of = date(year, 12, 31)
    profile = projection_for_taxpayer(record, schema=operation.profile_schema(), as_of=as_of, authority=operation)
    return derive_modelo_applicability(profile, "130", reference_date=as_of, operation=operation).verdict


def test_each_year_reads_its_own_answer(operation: PinnedAuthorityOperation) -> None:
    exempt = operation.supported_filing_years().horizon
    owing = exempt - 1
    record = _record(operation, _answer(False, owing), _answer(True, exempt))

    assert _verdict(operation, record, owing) is ApplicabilityVerdict.APPLICABLE
    assert _verdict(operation, record, exempt) is ApplicabilityVerdict.NOT_APPLICABLE
    assert _verdict(operation, record, owing - 1) is ApplicabilityVerdict.INCOMPLETE


@pytest.mark.parametrize("value", [True, False])
def test_an_undated_answer_decides_no_year(operation: PinnedAuthorityOperation, value: bool) -> None:
    record = _record(operation, UserProfileFact(path=ART109_COVERAGE_PROFILE_PATH, value=value))

    assert _verdict(operation, record, operation.supported_filing_years().horizon) is ApplicabilityVerdict.INCOMPLETE


def test_creating_a_130_is_refused_only_for_the_exempt_year(operation: PinnedAuthorityOperation) -> None:
    exempt = operation.supported_filing_years().horizon
    owing = exempt - 1
    record = _record(operation, _answer(False, owing), _answer(True, exempt))

    refusals = {
        year: modelo_work_create_applicability_refusal(
            "130",
            period=Period.from_year_and_code(year, "1T"),
            allow_not_applicable=False,
            record=record,
            operation=operation,
        )
        for year in (owing - 1, owing, exempt)
    }

    assert refusals[owing - 1] is None
    assert refusals[owing] is None
    refused = refusals[exempt]
    assert refused is not None
    assert refused.modelo == "130"


def test_the_previous_year_is_measured_except_in_the_year_the_activity_starts(
    operation: PinnedAuthorityOperation,
) -> None:
    year = operation.supported_filing_years().horizon
    quarter = Period.from_year_and_code(year, "2T")

    assert art109_measured_period(quarter, activity_start_date=date(year - 3, 5, 1)) == Period.from_year_and_code(
        year - 1, "0A"
    )
    assert art109_measured_period(quarter, activity_start_date=None) == Period.from_year_and_code(year - 1, "0A")
    assert art109_measured_period(quarter, activity_start_date=date(year, 2, 1)) == quarter
