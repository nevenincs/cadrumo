"""The setup flow takes the art. 109 answer one ejercicio at a time, beside and apart from the art. 7 election."""

from __future__ import annotations

from datetime import date

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.user_profile.setup_answers import ART109_COVERAGE_PROFILE_PATH
from ....domain.user_profile.values import UserProfileFact
from ..errors import WizardMissingFlagError
from ..imputation_election import (
    ART109_QUESTION_ID,
    ART109_YEAR_QUESTION_ID,
    CRITERION_PROFILE_PATH,
    CRITERION_QUESTION_ID,
    YEAR_QUESTION_ID,
    election_changes,
)
from ..models import WizardFlow
from .registry_setup_flow_support import registry_setup_flow as registry_setup_flow

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

#: A year below the support floor: the answers are stated for any ejercicio, not only supported ones.
_YEAR = filing_year_envelope().floor - 1


def _windows(changes: tuple[UserProfileFact, ...]) -> dict[str, tuple[object, date | None, date | None]]:
    return {change.path: (change.value, change.valid_from, change.valid_to) for change in changes}


def test_one_change_states_the_two_answers_for_different_years(
    registry_setup_flow: WizardFlow, operation: PinnedAuthorityOperation
) -> None:
    changes = election_changes(
        registry_setup_flow,
        {
            CRITERION_QUESTION_ID: "devengo",
            YEAR_QUESTION_ID: str(_YEAR),
            ART109_QUESTION_ID: "true",
            ART109_YEAR_QUESTION_ID: str(_YEAR + 1),
        },
        authority=operation,
    )

    written = _windows(changes)
    assert written[CRITERION_PROFILE_PATH][1:] == (date(_YEAR, 1, 1), date(_YEAR, 12, 31))
    assert written[ART109_COVERAGE_PROFILE_PATH][1:] == (date(_YEAR + 1, 1, 1), date(_YEAR + 1, 12, 31))


def test_the_answer_without_its_year_is_refused_naming_its_own_year_question(
    registry_setup_flow: WizardFlow, operation: PinnedAuthorityOperation
) -> None:
    with pytest.raises(WizardMissingFlagError) as refused:
        election_changes(
            registry_setup_flow, {ART109_QUESTION_ID: "true", YEAR_QUESTION_ID: str(_YEAR)}, authority=operation
        )

    assert refused.value.context is not None
    assert refused.value.context["missing"] == (ART109_YEAR_QUESTION_ID,)
