"""The register sweep, its workers and its plan, with the register port faked."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import override

import pytest

from cadrumo.application.live.expedientes_ports import ExpedientesDeclaration
from cadrumo.application.live.filed_register_ledger import (
    FiledRegisterLedger,
    filed_register_sweep_needed,
    plan_filed_register_questions,
    read_filed_register,
)
from cadrumo.application.live.filed_register_sweep import (
    FiledRegisterAnswerKind,
    FiledRegisterFailureReason,
    FiledRegisterPairAnswer,
    FiledRegisterSweepResult,
    deal_filed_register_questions,
    filed_register_answer,
    sweep_filed_register,
)
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.core.period import Period
from cadrumo.core.time.clock import today_madrid
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_TODAY = today_madrid()
_OPEN = _TODAY.year
_CLOSED = _TODAY.year - 3
_NOW = datetime(_TODAY.year, _TODAY.month, _TODAY.day, 12, tzinfo=UTC)
_METHOD = "certificate"
_OTHER_METHOD = "clave_movil"
_REFUSED = "390"


def _row(modelo: str, ejercicio: int, number: int = 1) -> ExpedientesDeclaration:
    return ExpedientesDeclaration(
        modelo=modelo,
        ejercicio=ejercicio,
        period=Period.from_year_and_code(ejercicio, "1T"),
        expediente_id=f"{number:020d}",
        estado="ALTA",
        presented_at=_NOW,
    )


class _Form:
    """A register that answers from a table and records what it was asked."""

    def __init__(
        self,
        *,
        offered: tuple[str, ...] = ("130", "303", _REFUSED),
        filed: dict[tuple[str, int], int] | None = None,
        failing: FiledRegisterFailureReason | None = None,
        delay: float = 0.0,
    ) -> None:
        self.offered = offered
        self.filed = filed or {}
        self.failing = failing
        self.delay = delay
        self.asked: list[tuple[str, int]] = []
        self.offered_reads = 0

    async def offered_modelos(self) -> tuple[str, ...]:
        self.offered_reads += 1
        return self.offered

    async def answer(self, *, modelo: str, ejercicio: int) -> FiledRegisterPairAnswer:
        self.asked.append((modelo, ejercicio))
        await asyncio.sleep(self.delay)
        if self.failing is not None:
            return filed_register_answer(modelo, ejercicio, FiledRegisterAnswerKind.FAILED, failure_reason=self.failing)
        if modelo == _REFUSED:
            return filed_register_answer(modelo, ejercicio, FiledRegisterAnswerKind.NOT_READABLE_WITH_SIGN_IN)
        count = self.filed.get((modelo, ejercicio), 0)
        return filed_register_answer(
            modelo,
            ejercicio,
            FiledRegisterAnswerKind.ROWS,
            rows=[_row(modelo, ejercicio, number) for number in range(1, count + 1)],
        )


class _Opened:
    def __init__(self, *forms: _Form, sign_in_method: str = _METHOD) -> None:
        self.question_forms = forms
        self.sign_in_method = sign_in_method
        self.walk_timeout_ms = 5000


def _kinds(answers: tuple[FiledRegisterPairAnswer, ...]) -> dict[tuple[str, int], FiledRegisterAnswerKind]:
    return {answer.pair: answer.kind for answer in answers}


@pytest.mark.asyncio
async def test_each_pair_is_asked_once_and_answered_in_plan_order() -> None:
    form = _Form(filed={("303", _CLOSED): 2})
    plan = (("303", _OPEN), ("303", _CLOSED), ("130", _OPEN), ("303", _OPEN))

    result = await sweep_filed_register(plan, forms=(form,), question_timeout_seconds=5)

    assert form.asked == [("303", _OPEN), ("303", _CLOSED), ("130", _OPEN)]
    assert form.offered_reads == 1
    assert [answer.pair for answer in result.answers] == [("303", _OPEN), ("303", _CLOSED), ("130", _OPEN)]
    assert [len(answer.rows) for answer in result.answers] == [0, 2, 0]
    assert result.count(FiledRegisterAnswerKind.ROWS) == 3


@pytest.mark.asyncio
async def test_a_refusal_of_the_sign_in_settles_every_year_of_the_modelo_with_one_question() -> None:
    form = _Form()
    plan = ((_REFUSED, _OPEN), (_REFUSED, _OPEN - 1), (_REFUSED, _CLOSED), ("303", _OPEN))

    result = await sweep_filed_register(plan, forms=(form,), question_timeout_seconds=5)

    assert form.asked == [(_REFUSED, _OPEN), ("303", _OPEN)]
    kinds = _kinds(result.answers)
    assert [kinds[pair] for pair in plan[:3]] == [FiledRegisterAnswerKind.NOT_READABLE_WITH_SIGN_IN] * 3
    assert kinds[("303", _OPEN)] is FiledRegisterAnswerKind.ROWS


@pytest.mark.asyncio
async def test_a_modelo_the_register_does_not_offer_is_answered_without_a_question() -> None:
    form = _Form(offered=("303",))

    result = await sweep_filed_register((("130", _OPEN), ("303", _OPEN)), forms=(form,), question_timeout_seconds=5)

    assert form.asked == [("303", _OPEN)]
    assert _kinds(result.answers)[("130", _OPEN)] is FiledRegisterAnswerKind.NOT_OFFERED


@pytest.mark.asyncio
async def test_a_form_that_stops_working_leaves_the_rest_not_asked_never_empty() -> None:
    form = _Form(failing=FiledRegisterFailureReason.FORM_UNDRIVABLE)
    plan = tuple(("303", _OPEN - back) for back in range(6))

    result = await sweep_filed_register(plan, forms=(form,), question_timeout_seconds=5)

    assert len(form.asked) == 3
    assert result.count(FiledRegisterAnswerKind.FAILED) == 3
    assert result.count(FiledRegisterAnswerKind.NOT_ASKED) == 3
    assert result.count(FiledRegisterAnswerKind.ROWS) == 0


@pytest.mark.asyncio
async def test_a_form_that_stops_working_hands_its_pairs_to_a_form_that_still_answers() -> None:
    stopped = _Form(failing=FiledRegisterFailureReason.FORM_UNDRIVABLE)
    answering = _Form()
    plan = tuple((modelo, _OPEN - back) for modelo in ("303", "130") for back in range(5))

    result = await sweep_filed_register(plan, forms=(stopped, answering), question_timeout_seconds=5)

    assert len(stopped.asked) == 3
    assert result.count(FiledRegisterAnswerKind.FAILED) == 3
    assert result.count(FiledRegisterAnswerKind.NOT_ASKED) == 0
    assert result.count(FiledRegisterAnswerKind.ROWS) == 7
    assert sorted(stopped.asked + answering.asked) == sorted(plan)


@pytest.mark.asyncio
async def test_pairs_handed_on_with_no_form_left_stay_not_asked() -> None:
    forms = (
        _Form(failing=FiledRegisterFailureReason.FORM_UNDRIVABLE),
        _Form(failing=FiledRegisterFailureReason.TIMEOUT),
    )
    plan = tuple((modelo, _OPEN - back) for modelo in ("303", "130") for back in range(5))

    result = await sweep_filed_register(plan, forms=forms, question_timeout_seconds=5)

    assert [len(form.asked) for form in forms] == [3, 3]
    assert result.count(FiledRegisterAnswerKind.FAILED) == 6
    assert result.count(FiledRegisterAnswerKind.NOT_ASKED) == 4


@pytest.mark.asyncio
async def test_a_question_over_its_time_fails_as_a_timeout() -> None:
    form = _Form(delay=0.2)

    result = await sweep_filed_register((("303", _OPEN),), forms=(form,), question_timeout_seconds=0.01)

    assert result.answers[0].failure_reason is FiledRegisterFailureReason.TIMEOUT


@pytest.mark.asyncio
async def test_an_ended_session_stops_every_worker_and_is_reported() -> None:
    ended = _Form(failing=FiledRegisterFailureReason.SESSION_ENDED)
    other = _Form(delay=0.05)
    plan = (("303", _OPEN), ("130", _OPEN), ("303", _CLOSED), ("130", _CLOSED))

    result = await sweep_filed_register(plan, forms=(ended, other), question_timeout_seconds=5)

    assert result.session_ended
    assert ended.asked == [("303", _OPEN)]
    assert other.asked == [("130", _OPEN)]
    assert _kinds(result.answers)[("130", _CLOSED)] is FiledRegisterAnswerKind.NOT_ASKED


class _RevokedForm(_Form):
    """A register whose question is cut short by the loss of the authority to ask it."""

    def __init__(self, refusal: Exception) -> None:
        super().__init__()
        self.refusal = refusal

    @override
    async def answer(self, *, modelo: str, ejercicio: int) -> FiledRegisterPairAnswer:
        self.asked.append((modelo, ejercicio))
        raise self.refusal


@pytest.mark.parametrize(
    "refusal",
    [
        ProfileAccessRefusedError(AccessDenialCode.GRANT_INACTIVE),
        AutomationCustodyError(AutomationCustodyCode.UNAVAILABLE),
    ],
)
@pytest.mark.asyncio
async def test_the_loss_of_authority_stops_the_sweep_as_itself_and_answers_no_pair(refusal: Exception) -> None:
    revoked = _RevokedForm(refusal)
    plan = (("303", _OPEN), ("303", _CLOSED))

    with pytest.raises(type(refusal)) as raised:
        await sweep_filed_register(plan, forms=(revoked,), question_timeout_seconds=5)

    assert raised.value is refusal
    assert revoked.asked == [("303", _OPEN)]


@pytest.mark.asyncio
async def test_cancellation_between_questions_returns_what_was_answered() -> None:
    form = _Form(filed={("303", _OPEN): 1})
    plan = (("303", _OPEN), ("303", _CLOSED), ("130", _OPEN))

    result = await sweep_filed_register(
        plan, forms=(form,), question_timeout_seconds=5, cancelled=lambda: len(form.asked) >= 1
    )

    assert result.cancelled
    assert form.asked == [("303", _OPEN)]
    assert [answer.kind for answer in result.answers] == [
        FiledRegisterAnswerKind.ROWS,
        FiledRegisterAnswerKind.NOT_ASKED,
        FiledRegisterAnswerKind.NOT_ASKED,
    ]
    assert len(result.answers[0].rows) == 1


def test_questions_are_dealt_a_whole_modelo_to_one_worker_the_same_way_every_time() -> None:
    plan = (("303", _OPEN), ("130", _OPEN), ("303", _CLOSED), ("390", _OPEN), ("130", _CLOSED))

    hands = deal_filed_register_questions(plan, workers=2)

    assert hands == (
        (("303", (_OPEN, _CLOSED)), ("390", (_OPEN,))),
        (("130", (_OPEN, _CLOSED)),),
    )
    assert deal_filed_register_questions(plan, workers=2) == hands


@pytest.mark.asyncio
async def test_several_workers_ask_at_once_and_merge_to_the_single_worker_answer() -> None:
    filed = {("303", _OPEN): 2, ("130", _CLOSED): 1}
    plan = tuple((modelo, year) for modelo in ("303", "130", _REFUSED, "111") for year in (_OPEN, _CLOSED))
    offered = ("130", "303", _REFUSED)
    alone = _Form(offered=offered, filed=filed)
    workers = tuple(_Form(offered=offered, filed=filed, delay=0.05) for _ in range(3))

    expected = await sweep_filed_register(plan, forms=(alone,), question_timeout_seconds=5)
    began = asyncio.get_running_loop().time()
    result = await sweep_filed_register(plan, forms=workers, question_timeout_seconds=5)
    elapsed = asyncio.get_running_loop().time() - began

    assert result == expected
    assert sorted(pair for form in workers for pair in form.asked) == sorted(alone.asked)
    assert all(form.asked for form in workers)
    assert sum(form.offered_reads for form in workers) == 1
    # Five questions of 0.05 s each: three workers finish in well under their sum.
    assert elapsed < 0.05 * len(alone.asked)


def test_the_plan_is_everything_first_and_afterwards_only_what_can_have_changed() -> None:
    """The incremental rule, with every year read from the clock."""
    years = tuple(_OPEN - back for back in range(5))
    answered = tuple((modelo, year) for modelo in ("130", "303", _REFUSED) for year in years)
    grid = (*answered, ("111", years[-1]))
    never_synced = FiledRegisterLedger()
    long_ago, fresh_since = _NOW - timedelta(days=30), _NOW - timedelta(minutes=15)

    first = plan_filed_register_questions(
        grid, never_synced, today=_TODAY, fresh_since=fresh_since, sign_in_method=_METHOD
    )
    assert first == grid

    failed = ("130", years[-1])
    swept = FiledRegisterSweepResult(
        answers=tuple(
            filed_register_answer(
                modelo,
                year,
                FiledRegisterAnswerKind.NOT_READABLE_WITH_SIGN_IN
                if modelo == _REFUSED
                else FiledRegisterAnswerKind.FAILED
                if (modelo, year) == failed
                else FiledRegisterAnswerKind.ROWS,
                failure_reason=FiledRegisterFailureReason.FORM_MESSAGE if (modelo, year) == failed else None,
            )
            for modelo, year in answered
        ),
        offered_modelos=("111", "130", "303", _REFUSED),
    )
    ledger = never_synced.with_sweep(swept, asked_at=long_ago, sign_in_method=_METHOD)

    later = plan_filed_register_questions(grid, ledger, today=_TODAY, fresh_since=fresh_since, sign_in_method=_METHOD)
    open_years = (_TODAY.year, _TODAY.year - 1)
    assert later == (
        *(("130", year) for year in open_years),
        failed,
        *(("303", year) for year in open_years),
        ("111", years[-1]),
    )

    other_sign_in = plan_filed_register_questions(
        grid, ledger, today=_TODAY, fresh_since=fresh_since, sign_in_method=_OTHER_METHOD
    )
    assert set(other_sign_in) - set(later) == {(_REFUSED, year) for year in years}

    everything = plan_filed_register_questions(
        grid, ledger, today=_TODAY, fresh_since=fresh_since, sign_in_method=_METHOD, full=True
    )
    assert everything == grid

    same_sync = plan_filed_register_questions(
        answered,
        never_synced.with_sweep(
            swept.model_copy(update={"answers": swept.answers[1:]}), asked_at=_NOW, sign_in_method=_METHOD
        ),
        today=_TODAY,
        fresh_since=fresh_since,
        sign_in_method=_METHOD,
    )
    assert same_sync == (answered[0], failed)


@pytest.mark.asyncio
async def test_a_later_sync_asks_only_open_years_failures_and_pairs_never_answered() -> None:
    grid = tuple((modelo, year) for modelo in ("303", _REFUSED) for year in (_OPEN, _OPEN - 1, _CLOSED))
    first = _Opened(_Form(filed={("303", _CLOSED): 1}))
    earlier = _NOW - timedelta(days=30)
    reading = await read_filed_register(
        grid,
        ledger=FiledRegisterLedger(),
        register=first,
        today=_TODAY,
        moment=earlier,
        fresh_seconds=900,
    )
    assert reading.asked_now == frozenset(grid)

    widened = (*grid, ("130", _CLOSED))
    later = _Opened(_Form(filed={("303", _CLOSED): 1}))
    again = await read_filed_register(
        widened,
        ledger=reading.ledger,
        register=later,
        today=_TODAY,
        moment=_NOW,
        fresh_seconds=900,
    )

    assert later.question_forms[0].asked == [("303", _OPEN), ("303", _OPEN - 1), ("130", _CLOSED)]
    assert len(again.answer("303", _CLOSED).rows) == 1
    assert again.answer(_REFUSED, _CLOSED).kind is FiledRegisterAnswerKind.NOT_READABLE_WITH_SIGN_IN
    assert again.answer("111", _OPEN).kind is FiledRegisterAnswerKind.NOT_ASKED


@pytest.mark.asyncio
async def test_a_pair_that_failed_in_this_run_is_not_asked_a_second_time_by_its_next_stage() -> None:
    grid = (("303", _OPEN), ("303", _CLOSED))
    began = _NOW - timedelta(minutes=2)
    first_stage = await read_filed_register(
        grid,
        ledger=FiledRegisterLedger(),
        register=_Opened(_Form(failing=FiledRegisterFailureReason.FORM_MESSAGE)),
        today=_TODAY,
        moment=began,
        answered_at=lambda: _NOW - timedelta(minutes=1),
    )
    assert _kinds(first_stage.sweep.answers if first_stage.sweep else ()) == dict.fromkeys(
        grid, FiledRegisterAnswerKind.FAILED
    )

    def needed(answered_since: datetime | None) -> bool:
        return filed_register_sweep_needed(
            grid, first_stage.ledger, today=_TODAY, moment=_NOW, answered_since=answered_since
        )

    # The next stage of the same run reads the failures; it does not ask again.
    assert needed(began) is False
    next_stage = _Opened(_Form())
    reading = await read_filed_register(
        grid, ledger=first_stage.ledger, register=next_stage, today=_TODAY, moment=_NOW, answered_since=began
    )
    assert next_stage.question_forms[0].asked == []
    assert reading.answer("303", _CLOSED).failure_reason is FiledRegisterFailureReason.FORM_MESSAGE
    # Another run, minutes later, asks a failed pair again.
    assert needed(None) is True
    assert needed(_NOW) is True


@pytest.mark.asyncio
async def test_a_refused_modelo_is_asked_again_only_under_another_sign_in_or_a_full_sync() -> None:
    grid = ((_REFUSED, _OPEN), (_REFUSED, _CLOSED))
    earlier = _NOW - timedelta(days=30)
    reading = await read_filed_register(
        grid,
        ledger=FiledRegisterLedger(),
        register=_Opened(_Form()),
        today=_TODAY,
        moment=earlier,
        fresh_seconds=900,
    )
    fresh_since = _NOW - timedelta(seconds=900)

    def plan(method: str | None, *, full: bool = False) -> tuple[tuple[str, int], ...]:
        return plan_filed_register_questions(
            grid, reading.ledger, today=_TODAY, fresh_since=fresh_since, sign_in_method=method, full=full
        )

    assert plan(_METHOD) == ()
    assert plan(_OTHER_METHOD) == grid
    assert plan(_METHOD, full=True) == grid
    # Before signing in the method is unknown, so the refusal still has to be decided on.
    assert plan(None) == grid


@pytest.mark.asyncio
async def test_the_operations_of_one_sync_share_the_first_ones_sweep() -> None:
    grid = (("303", _OPEN), (_REFUSED, _OPEN), ("130", _CLOSED))
    reading = await read_filed_register(
        grid,
        ledger=FiledRegisterLedger(),
        register=_Opened(_Form()),
        today=_TODAY,
        moment=_NOW,
        fresh_seconds=900,
    )
    minutes_later = _NOW + timedelta(minutes=5)

    assert not filed_register_sweep_needed(grid, reading.ledger, today=_TODAY, moment=minutes_later, fresh_seconds=900)
    assert filed_register_sweep_needed(
        grid, reading.ledger, today=_TODAY, moment=minutes_later, fresh_seconds=900, full=True
    )
    assert filed_register_sweep_needed(
        grid, reading.ledger, today=_TODAY, moment=_NOW + timedelta(hours=1), fresh_seconds=900
    )


@pytest.mark.asyncio
async def test_a_failed_answer_is_kept_as_failed_and_asked_again() -> None:
    grid = (("303", _CLOSED),)
    reading = await read_filed_register(
        grid,
        ledger=FiledRegisterLedger(),
        register=_Opened(_Form(failing=FiledRegisterFailureReason.FORM_MESSAGE)),
        today=_TODAY,
        moment=_NOW,
        fresh_seconds=900,
    )

    assert reading.answer("303", _CLOSED).kind is FiledRegisterAnswerKind.FAILED
    assert filed_register_sweep_needed(
        grid, reading.ledger, today=_TODAY, moment=_NOW + timedelta(minutes=1), fresh_seconds=900
    )
