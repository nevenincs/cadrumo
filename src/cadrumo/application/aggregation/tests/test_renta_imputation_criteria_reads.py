"""A year's imputation criterion asked again is the same answer, and each ask notes the facts it read.

Every row of a ledger asks the criterion of its year, so the criteria hold what
they found at a path. A calculation records the profile paths it reads to tell
later whether an edit moved it, so an ask answered from what is held must note
the same paths as the first one did.
"""

from __future__ import annotations

from datetime import date

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.user_profile.values import UserProfileFact
from ...user_profile.profile_read_recorder import recording_profile_reads
from ..renta_imputation import ActivityImputationCriterion, ImputationCriteria

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_CASH = ActivityImputationCriterion.COBROS_Y_PAGOS.value


def _facts(*, criterion: str | None) -> tuple[UserProfileFact, ...]:
    start = date(_YEAR, 1, 1)
    stated = (
        ()
        if criterion is None
        else (UserProfileFact(path="irpf.activity_income_imputation_criterion", value=criterion, valid_from=start),)
    )
    return (
        *stated,
        UserProfileFact(path="irpf.estimation_regime", value="directa_simplificada", valid_from=start),
        UserProfileFact(path="irpf.codigo_comercio_accounting", value=False, valid_from=start),
        UserProfileFact(path="censo.activity_start_date", value=date(_YEAR - 2, 3, 1)),
    )


def _answers(
    criteria: ImputationCriteria, *, operation: PinnedAuthorityOperation
) -> tuple[tuple[tuple[str, int], object], ...]:
    asked: list[tuple[tuple[str, int], object]] = []
    for year in (_YEAR - 1, _YEAR):
        asked.extend(
            (
                (("usable", year), criteria.usable(year, authority=operation)),
                (("applied", year), criteria.applied(year, authority=operation)),
                (("declared", year), criteria.declared(year)),
                (("refusal", year), criteria.refusal(year, authority=operation)),
                (("unsettled", year), criteria.unsettled(year, authority=operation)),
                (
                    ("precedes", year),
                    criteria.precedes_activity(date(_YEAR - 3, 6, 1), as_of=date(year, 12, 31)),
                ),
            )
        )
    return tuple(asked)


@pytest.mark.parametrize("criterion", [None, _CASH, ActivityImputationCriterion.DEVENGO.value])
def test_an_ask_answered_from_what_is_held_equals_a_first_ask_and_notes_the_same_paths(
    criterion: str | None, *, operation: PinnedAuthorityOperation
) -> None:
    facts = _facts(criterion=criterion)
    held = ImputationCriteria(facts=facts)

    with recording_profile_reads() as first:
        first_answers = _answers(held, operation=operation)
    with recording_profile_reads() as again:
        answers_again = _answers(held, operation=operation)
    with recording_profile_reads() as fresh:
        fresh_answers = _answers(ImputationCriteria(facts=facts), operation=operation)

    assert answers_again == first_answers == fresh_answers
    noted = first.entries(facts)
    assert noted
    assert again.entries(facts) == noted == fresh.entries(facts)


def test_a_year_stating_cash_and_one_stating_nothing_keep_their_own_answers(
    *, operation: PinnedAuthorityOperation
) -> None:
    criteria = ImputationCriteria(facts=_facts(criterion=_CASH))

    for _ask in range(2):
        assert criteria.declared(_YEAR) is ActivityImputationCriterion.COBROS_Y_PAGOS
        assert criteria.declared(_YEAR - 1) is None
        assert criteria.applied(_YEAR - 1, authority=operation) is ActivityImputationCriterion.DEVENGO
    assert criteria == ImputationCriteria(facts=_facts(criterion=_CASH))
