"""The register is asked through the page's own engine, and on screen whenever the engine proves nothing.

These run the real question sequence in a real browser against a page that
behaves like the ZK form: it gathers the events of one turn into one request,
sends nothing for a value a list already holds, and has an engine that says when
it has finished. What the live register's own engine does with a control pressed
from inside the page is not something this page can show.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

import pytest

from ......application.live.filed_register_sweep import (
    FiledRegisterAnswerKind,
    FiledRegisterPairAnswer,
    FiledRegisterSweepResult,
    sweep_filed_register,
)
from ......domain.calculations.registry.authority import bundled_indexed_authority
from ......domain.calculations.registry.remote_state_guard import RemoteStateGuardPolicy
from ...playwright import Page
from .. import declarations
from ..declarations import DeclaracionesRegisterSession, EngineRegisterQuestions
from ..declarations_fetch import READ_GUARD_POLICY
from ..zk_engine import EngineSteps
from .declarations_register_test_support import offline_aeat_session
from .zk_register_fake import YEAR, FakeRegister, browser_page

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

_FILED = {
    ("303", YEAR): (f"{YEAR}30300000001A", f"{YEAR}30300000002B"),
    ("303", YEAR - 1): (f"{YEAR - 1}30300000001C",),
    ("100", YEAR - 1): (f"{YEAR - 1}10000000001D",),
}
_YEARS = (YEAR, YEAR - 1, YEAR - 2)
_MODELO = ("modelo",)
_YEAR_AND_SEARCH = ("year", "search")
_SEARCH = ("search",)
_LOGGER = "cadrumo.adapters.outbound.aeat.sede.declarations"


def _sweep(register: FakeRegister, plan: tuple[tuple[str, int], ...]) -> FiledRegisterSweepResult:
    async def run() -> FiledRegisterSweepResult:
        async with browser_page(register) as page:
            with bundled_indexed_authority().operation() as operation:
                session = DeclaracionesRegisterSession(
                    offline_aeat_session(), page, page.context, operation=operation, through_engine=True
                )
                return await sweep_filed_register(plan, forms=session.question_forms, question_timeout_seconds=20)

    return asyncio.run(run())


def _ask(
    register: FakeRegister,
    asked: Callable[[EngineRegisterQuestions, Page], Awaitable[list[FiledRegisterPairAnswer]]],
    *,
    steps: EngineSteps | None = None,
) -> list[tuple[str, ...] | str]:
    async def run() -> list[FiledRegisterPairAnswer]:
        async with browser_page(register) as page:
            questions = EngineRegisterQuestions.on_page(page, steps=steps)
            await questions.offered_modelos()
            return await asked(questions, page)

    return [_said(answer) for answer in asyncio.run(run())]


def _said(answer: FiledRegisterPairAnswer) -> tuple[str, ...] | str:
    if answer.kind is FiledRegisterAnswerKind.ROWS:
        return tuple(row.expediente_id for row in answer.rows)
    return (answer.failure_reason or answer.kind).value


def _pairs(
    *pairs: tuple[str, int],
) -> Callable[[EngineRegisterQuestions, Page], Awaitable[list[FiledRegisterPairAnswer]]]:
    async def asked(questions: EngineRegisterQuestions, _page: Page) -> list[FiledRegisterPairAnswer]:
        return [await questions.answer(modelo=modelo, ejercicio=year) for modelo, year in pairs]

    return asked


def _engine_left(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if "engine not used" in record.getMessage()]


def test_a_plan_is_answered_on_one_form_with_one_request_for_each_modelo_and_one_for_each_pair(
    caplog: pytest.LogCaptureFixture,
) -> None:
    register = FakeRegister(_FILED)
    plan = tuple((modelo, year) for modelo in ("303", "100") for year in _YEARS)

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        result = _sweep(register, plan)

    assert {answer.pair: _said(answer) for answer in result.answers} == {pair: _FILED.get(pair, ()) for pair in plan}
    assert register.form_loads == 1
    assert register.searches == list(plan)
    assert register.requests == [_MODELO, *[_YEAR_AND_SEARCH] * 3, _MODELO, *[_YEAR_AND_SEARCH] * 3]
    assert _engine_left(caplog) == []


def test_a_value_the_form_already_holds_is_not_sent_and_not_waited_for() -> None:
    register = FakeRegister(_FILED)

    answers = _ask(register, _pairs(("303", YEAR), ("303", YEAR), ("100", YEAR)))

    assert answers == [_FILED[("303", YEAR)], _FILED[("303", YEAR)], ()]
    # The same pair again is a search alone. After a change of modelo the year the list still shows is
    # pressed with the search, and the page sends nothing for it.
    assert register.requests == [_MODELO, _YEAR_AND_SEARCH, _SEARCH, _MODELO, _SEARCH]


def test_every_press_is_announced_to_the_read_guard_by_name_before_it_is_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register = FakeRegister(_FILED)
    announced: list[str] = []
    guard = declarations.assert_declarations_read_browser_action

    def recorded(action: str, *, policy: RemoteStateGuardPolicy = READ_GUARD_POLICY) -> None:
        # The real guard still decides: an action it does not admit raises here.
        guard(action, policy=policy)
        announced.append(f"{action}@{len(register.requests)}")

    monkeypatch.setattr(declarations, "assert_declarations_read_browser_action", recorded)

    async def asked(questions: EngineRegisterQuestions, _page: Page) -> list[FiledRegisterPairAnswer]:
        announced.clear()
        return [await questions.answer(modelo="303", ejercicio=YEAR)]

    assert _ask(register, asked) == [_FILED[("303", YEAR)]]
    # Each name is followed by the number of requests the page had sent when it was announced.
    assert announced == [
        "select-modelo@0",
        "select-option-303@0",
        "select-ejercicio@1",
        "select-ejercicio@1",
        f"select-option-{YEAR}@1",
        "buscar-declaraciones-presentadas@1",
    ]
    assert register.requests == [_MODELO, _YEAR_AND_SEARCH]


def test_a_page_with_no_engine_is_asked_on_screen_and_the_step_is_named(caplog: pytest.LogCaptureFixture) -> None:
    register = FakeRegister(_FILED, engine=False)
    plan = (("303", YEAR), ("303", YEAR - 1))

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        answers = _ask(register, _pairs(*plan))

    assert answers == [_FILED[pair] for pair in plan]
    assert register.form_loads == 1
    assert len(_engine_left(caplog)) == len(plan)
    assert all(line.endswith("step=no_engine") for line in _engine_left(caplog))


def test_an_answer_that_is_not_the_searchs_own_is_asked_again_on_screen_and_never_believed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    register = FakeRegister(_FILED, trouble={("303", YEAR - 1): "previous rows"})

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        answers = _ask(register, _pairs(("303", YEAR), ("303", YEAR - 1)))

    assert answers == [_FILED[("303", YEAR)], _FILED[("303", YEAR - 1)]]
    assert [line.rsplit("step=", 1)[1] for line in _engine_left(caplog)] == ["answer_not_the_searchs_own"]


@pytest.mark.parametrize("when", ["searched", "chosen"])
def test_a_sign_in_refusal_is_closed_by_its_one_button_and_the_form_goes_on(when: str) -> None:
    register = (
        FakeRegister(_FILED, sign_in_refused=("100",))
        if when == "searched"
        else FakeRegister(_FILED, refused_when_chosen=("100",))
    )

    answers = _ask(register, _pairs(("100", YEAR - 1), ("303", YEAR)))

    assert answers == [FiledRegisterAnswerKind.NOT_READABLE_WITH_SIGN_IN.value, _FILED[("303", YEAR)]]
    assert register.accepted == 1
    assert register.form_loads == 1


def test_a_failed_search_fails_its_own_pair_with_a_reason_and_never_reads_as_nothing_filed() -> None:
    register = FakeRegister(_FILED, refuses=("100",))

    answers = _ask(register, _pairs(("100", YEAR - 1), ("303", YEAR)))

    assert answers == ["form_message", _FILED[("303", YEAR)]]
    assert register.form_loads == 1


@pytest.mark.parametrize(
    ("steps", "requests"),
    [
        (
            EngineSteps(year_with_search=False),
            [_MODELO, ("year",), _SEARCH, _MODELO, _SEARCH, _MODELO, ("year",), _SEARCH],
        ),
        (
            EngineSteps(modelo_with_search=True),
            [_MODELO, _YEAR_AND_SEARCH, _MODELO, _SEARCH, ("modelo", "year", "search")],
        ),
        (
            EngineSteps(years_read_unopened=True),
            [_MODELO, _YEAR_AND_SEARCH, _MODELO, _SEARCH, _MODELO, _YEAR_AND_SEARCH],
        ),
    ],
    ids=["year_apart", "modelo_together", "years_unopened"],
)
def test_each_way_of_taking_steps_together_gives_the_same_answers(
    steps: EngineSteps, requests: list[tuple[str, ...]]
) -> None:
    register = FakeRegister(_FILED)
    plan = (("303", YEAR), ("100", YEAR), ("303", YEAR - 1))

    assert _ask(register, _pairs(*plan), steps=steps) == [_FILED.get(pair, ()) for pair in plan]
    assert register.requests == requests
