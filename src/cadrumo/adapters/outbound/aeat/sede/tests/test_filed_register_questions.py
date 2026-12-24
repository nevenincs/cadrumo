"""The on-screen register form answers a sweep's questions without loading itself again for a message.

These run the real sweep over the real form driver in a real browser, against a
page that behaves like the ZK form.
"""

from __future__ import annotations

import asyncio

import pytest

from ......application.live.filed_register_sweep import (
    FiledRegisterAnswerKind,
    FiledRegisterFailureReason,
    FiledRegisterSweepResult,
    sweep_filed_register,
)
from ......domain.calculations.registry.authority import bundled_indexed_authority
from ..declarations import DeclaracionesRegisterSession
from .declarations_register_test_support import offline_aeat_session
from .zk_register_fake import YEAR, FakeRegister, browser_page

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

_FILED = {
    ("303", YEAR): (f"{YEAR}30300000001A", f"{YEAR}30300000002B"),
    ("303", YEAR - 1): (f"{YEAR - 1}30300000001C",),
    ("100", YEAR - 1): (f"{YEAR - 1}10000000001D",),
}
_YEARS = (YEAR, YEAR - 1, YEAR - 2)


def _sweep(
    register: FakeRegister,
    plan: tuple[tuple[str, int], ...],
    *,
    workers: int = 1,
    through_engine: bool = False,
    forms: list[int] | None = None,
) -> FiledRegisterSweepResult:
    async def run() -> FiledRegisterSweepResult:
        async with browser_page(register) as page:
            others = [await page.context.new_page() for _ in range(workers - 1)]
            for other in others:
                await other.route("**/*", register.serve)
            with bundled_indexed_authority().operation() as operation:
                session = DeclaracionesRegisterSession(
                    offline_aeat_session(),
                    page,
                    page.context,
                    operation=operation,
                    worker_pages=others,
                    through_engine=through_engine,
                )
                if forms is not None:
                    forms.append(len(session.question_forms))
                return await sweep_filed_register(plan, forms=session.question_forms, question_timeout_seconds=20)

    return asyncio.run(run())


def _answers(result: FiledRegisterSweepResult) -> dict[tuple[str, int], tuple[str, ...] | str]:
    return {
        answer.pair: tuple(row.expediente_id for row in answer.rows)
        if answer.kind is FiledRegisterAnswerKind.ROWS
        else (answer.failure_reason or answer.kind).value
        for answer in result.answers
    }


def test_one_form_load_answers_the_whole_plan() -> None:
    register = FakeRegister(_FILED)
    plan = tuple((modelo, year) for modelo in ("303", "100") for year in _YEARS)

    result = _sweep(register, plan)

    assert _answers(result) == {pair: _FILED.get(pair, ()) for pair in plan}
    assert register.form_loads == 1
    assert register.searches == list(plan)


def test_a_year_the_form_does_not_offer_is_answered_without_a_search_or_a_load() -> None:
    register = FakeRegister(_FILED, years=(YEAR, YEAR - 1))
    plan = (("303", YEAR), ("303", YEAR - 2), ("303", YEAR - 3), ("303", YEAR - 1))

    result = _sweep(register, plan)

    assert _answers(result) == {
        ("303", YEAR): _FILED[("303", YEAR)],
        ("303", YEAR - 2): "not_offered",
        ("303", YEAR - 3): "not_offered",
        ("303", YEAR - 1): _FILED[("303", YEAR - 1)],
    }
    assert register.searches == [("303", YEAR), ("303", YEAR - 1)]
    assert register.form_loads == 1


def test_a_sign_in_refusal_is_closed_and_settles_the_modelo_with_one_question_and_no_load() -> None:
    register = FakeRegister(_FILED, modelos=("100", "303", "390"), sign_in_refused=("390",))
    plan = (("303", YEAR), *(("390", year) for year in _YEARS), ("303", YEAR - 1), ("100", YEAR - 1))

    result = _sweep(register, plan)

    answers = _answers(result)
    assert [answers[("390", year)] for year in _YEARS] == ["not_readable_with_sign_in"] * 3
    # The modelos either side of the refused one are read on the same form.
    assert answers[("303", YEAR)] == _FILED[("303", YEAR)]
    assert answers[("303", YEAR - 1)] == _FILED[("303", YEAR - 1)]
    assert answers[("100", YEAR - 1)] == _FILED[("100", YEAR - 1)]
    assert register.searches.count(("390", YEAR)) == 1
    assert [pair for pair in register.searches if pair[0] == "390"] == [("390", YEAR)]
    assert register.accepted == 1
    assert register.form_loads == 1


def test_another_message_fails_its_own_question_only_and_never_reads_as_nothing_filed() -> None:
    register = FakeRegister(_FILED, trouble={("303", YEAR - 1): "complaint"})
    plan = (("303", YEAR), ("303", YEAR - 1), ("303", YEAR - 2))

    result = _sweep(register, plan)

    assert _answers(result) == {
        ("303", YEAR): _FILED[("303", YEAR)],
        ("303", YEAR - 1): FiledRegisterFailureReason.FORM_MESSAGE.value,
        ("303", YEAR - 2): (),
    }
    assert register.accepted == 1
    assert register.form_loads == 1


@pytest.mark.parametrize("trouble", ["refused", "previous rows"])
def test_an_answer_that_proves_nothing_is_asked_again_on_a_form_loaded_again(trouble: str) -> None:
    register = FakeRegister(_FILED, trouble={("303", YEAR - 1): trouble})

    result = _sweep(register, (("303", YEAR), ("303", YEAR - 1)))

    assert _answers(result) == {("303", YEAR): _FILED[("303", YEAR)], ("303", YEAR - 1): _FILED[("303", YEAR - 1)]}
    assert register.form_loads == 2


def test_a_form_whose_messages_will_not_close_is_loaded_again_only_a_bounded_number_of_times() -> None:
    register = FakeRegister(_FILED, modelos=("100", "303"), refuses=("303",), messages_stay=True)
    plan = (*(("303", YEAR - back) for back in range(3)), ("100", YEAR - 1))

    result = _sweep(register, plan)

    answers = _answers(result)
    assert all(answers[("303", YEAR - back)] != () for back in range(3))
    assert result.count(FiledRegisterAnswerKind.ROWS) <= 1
    # The first load and no more than two after it, however many questions fail.
    assert register.form_loads <= 3


def test_two_worker_pages_answer_the_plan_between_them_like_one() -> None:
    plan = tuple((modelo, year) for modelo in ("303", "100") for year in _YEARS)
    alone = _sweep(FakeRegister(_FILED), plan)
    register = FakeRegister(_FILED)

    result = _sweep(register, plan, workers=2)

    assert result == alone
    assert sorted(register.searches) == sorted(plan)
    assert register.form_loads == 2


def test_three_engine_forms_answer_the_plan_between_them_like_one_form_on_screen() -> None:
    modelos = ("303", "100", "190")
    plan = tuple((modelo, year) for modelo in modelos for year in _YEARS)
    alone = _sweep(FakeRegister(_FILED, modelos=modelos), plan)
    register = FakeRegister(_FILED, modelos=modelos)
    forms: list[int] = []

    result = _sweep(register, plan, workers=3, through_engine=True, forms=forms)

    assert forms == [3]
    assert result == alone
    # Each pair is asked once, on one form only, and each form loads itself once.
    assert sorted(register.searches) == sorted(plan)
    assert register.form_loads == 3


def test_one_engine_form_is_what_the_register_gives_without_worker_pages() -> None:
    plan = tuple(("303", year) for year in _YEARS)
    register = FakeRegister(_FILED)
    forms: list[int] = []

    result = _sweep(register, plan, through_engine=True, forms=forms)

    assert forms == [1]
    assert _answers(result) == {pair: _FILED.get(pair, ()) for pair in plan}
    assert register.form_loads == 1


def test_a_modelo_with_no_year_to_choose_fails_and_does_not_spoil_the_next() -> None:
    register = FakeRegister(_FILED, modelos=("036", "303"), years=(YEAR,), yearless=("036",))

    result = _sweep(register, (("036", YEAR), ("303", YEAR)))

    assert _answers(result) == {
        ("036", YEAR): FiledRegisterFailureReason.FORM_UNDRIVABLE.value,
        ("303", YEAR): _FILED[("303", YEAR)],
    }


def test_a_form_that_stops_giving_years_is_left_and_keeps_what_it_answered() -> None:
    broken = ("036", "100", "111")
    register = FakeRegister(_FILED, modelos=("303", *broken, "190"), years=(YEAR,), yearless=broken)

    result = _sweep(register, tuple((modelo, YEAR) for modelo in ("303", *broken, "190")))

    assert _answers(result) == {
        ("303", YEAR): _FILED[("303", YEAR)],
        **{(modelo, YEAR): FiledRegisterFailureReason.FORM_UNDRIVABLE.value for modelo in broken},
        ("190", YEAR): FiledRegisterAnswerKind.NOT_ASKED.value,
    }
