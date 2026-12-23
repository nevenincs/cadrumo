"""One sweep of the AEAT register of filed declarations, asked through a port.

Every operation that needs to know what the register holds reads it from the
result of one sweep. The sweep asks each ``(modelo, ejercicio)`` question once,
deals the questions over the forms it is given, and returns every answer in
memory. It writes nothing: storing the answers is one later pass by the caller.

An answer is one of five kinds and they never stand in for one another. A pair
that was not asked, or whose question failed, is reported as exactly that and
never as a pair with nothing filed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from enum import StrEnum
from time import monotonic
from typing import Final, Protocol

from pydantic import BaseModel, Field, model_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.logging import get_logger
from ...core.models import STRICT_FROZEN_CONFIG
from .expedientes_ports import ExpedientesDeclaration

log = get_logger(__name__)

# Questions failed in a row, for a reason that is the form's and not the
# question's, before one form is taken to have stopped working.
_FORM_FAILURES_LIMIT: Final = 3


class FiledRegisterAnswerKind(StrEnum):
    """What the register said about one ``(modelo, ejercicio)`` pair."""

    #: The register listed the pair's declarations; none is a genuine answer.
    ROWS = "rows"
    #: The register does not offer the modelo, or the year for it.
    NOT_OFFERED = "not_offered"
    #: The register refuses the modelo to this way of signing in, whatever the year.
    NOT_READABLE_WITH_SIGN_IN = "not_readable_with_sign_in"
    #: The question was asked and no answer could be read.
    FAILED = "failed"
    #: The question was never asked.
    NOT_ASKED = "not_asked"


class FiledRegisterFailureReason(StrEnum):
    """Why a question that was asked has no answer."""

    FORM_MESSAGE = "form_message"
    FORM_UNDRIVABLE = "form_undrivable"
    TIMEOUT = "timeout"
    INCOMPLETE_LISTING = "incomplete_listing"
    SESSION_ENDED = "session_ended"


# Failures that say the form itself is not answering.
_FORM_FAILURES: Final = frozenset({FiledRegisterFailureReason.FORM_UNDRIVABLE, FiledRegisterFailureReason.TIMEOUT})


class FiledRegisterPairAnswer(BaseModel):
    """The register's answer to one ``(modelo, ejercicio)`` question."""

    model_config = STRICT_FROZEN_CONFIG

    modelo: str = Field(min_length=1, max_length=16)
    ejercicio: int
    kind: FiledRegisterAnswerKind
    rows: tuple[ExpedientesDeclaration, ...] = ()
    failure_reason: FiledRegisterFailureReason | None = None
    #: For an incomplete listing: the rows the page showed and the rows it said there are.
    rendered_count: int | None = Field(default=None, ge=0)
    declared_total: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _kind_matches_content(self) -> FiledRegisterPairAnswer:
        if self.rows and self.kind is not FiledRegisterAnswerKind.ROWS:
            raise ValueError("only a listing answer carries rows")
        if (self.failure_reason is not None) != (self.kind is FiledRegisterAnswerKind.FAILED):
            raise ValueError("a failed answer, and only a failed answer, names its reason")
        if (self.rendered_count is not None or self.declared_total is not None) and (
            self.failure_reason is not FiledRegisterFailureReason.INCOMPLETE_LISTING
        ):
            raise ValueError("only an incomplete listing carries row counts")
        if any((row.modelo, row.ejercicio) != (self.modelo, self.ejercicio) for row in self.rows):
            raise ValueError("a listing answer carries only its own pair's rows")
        return self

    @property
    def pair(self) -> tuple[str, int]:
        """Return the pair this answers."""
        return self.modelo, self.ejercicio


def filed_register_answer(
    modelo: str,
    ejercicio: int,
    kind: FiledRegisterAnswerKind,
    *,
    rows: Sequence[ExpedientesDeclaration] = (),
    failure_reason: FiledRegisterFailureReason | None = None,
    rendered_count: int | None = None,
    declared_total: int | None = None,
) -> FiledRegisterPairAnswer:
    """Build one answer."""
    return FiledRegisterPairAnswer(
        modelo=modelo,
        ejercicio=ejercicio,
        kind=kind,
        rows=tuple(rows),
        failure_reason=failure_reason,
        rendered_count=rendered_count,
        declared_total=declared_total,
    )


def filed_register_failure_text(answer: FiledRegisterPairAnswer) -> tuple[str, str]:
    """Return the type and the message that report a pair the register gave no listing for.

    Such a pair is named as exactly what happened to it (failed, with the
    reason; not asked; not readable with this sign-in) and never as nothing filed.
    """
    reason = answer.failure_reason.value if answer.failure_reason is not None else answer.kind.value
    message = f"the register gave no listing for modelo {answer.modelo} ejercicio {answer.ejercicio}: {reason}"
    if answer.rendered_count is not None and answer.declared_total is not None:
        message += f" (rendered {answer.rendered_count} of {answer.declared_total} declared rows)"
    return f"filed_register_{reason}", message


class FiledRegisterQuestionPort(Protocol):
    """One form of the register, able to answer one question at a time.

    An implementation owns whatever it asks through (an open page, a set of
    direct requests) and never raises for a question it could not answer: it
    answers :attr:`FiledRegisterAnswerKind.FAILED` with the reason.
    """

    async def offered_modelos(self) -> tuple[str, ...]:
        """Return every modelo the register offers."""
        ...

    async def answer(self, *, modelo: str, ejercicio: int) -> FiledRegisterPairAnswer:
        """Ask the register for one pair and classify what it said."""
        ...


class FiledRegisterSweepResult(BaseModel):
    """Every answer of one sweep, in the order the questions were planned."""

    model_config = STRICT_FROZEN_CONFIG

    answers: tuple[FiledRegisterPairAnswer, ...] = ()
    #: The modelos the register offered; ``None`` when no question was planned.
    offered_modelos: tuple[str, ...] | None = None
    cancelled: bool = False
    session_ended: bool = False

    def count(self, kind: FiledRegisterAnswerKind) -> int:
        """Return how many pairs were answered with ``kind``."""
        return sum(1 for answer in self.answers if answer.kind is kind)


class _Sweep:
    """The shared state of one sweep's workers."""

    def __init__(
        self,
        *,
        offered: frozenset[str],
        question_timeout_seconds: float,
        cancelled: Callable[[], bool] | None,
        on_answer: Callable[[int, int], Awaitable[None]] | None,
        total: int,
    ) -> None:
        self.offered = offered
        self.question_timeout_seconds = question_timeout_seconds
        self._cancelled = cancelled
        self._on_answer = on_answer
        self._total = total
        self.answers: dict[tuple[str, int], FiledRegisterPairAnswer] = {}
        self.was_cancelled = False
        self.session_ended = False

    def stopped(self) -> bool:
        """Return whether no further question may be asked by any worker."""
        if self._cancelled is not None and self._cancelled():
            self.was_cancelled = True
        return self.was_cancelled or self.session_ended

    async def record(self, answer: FiledRegisterPairAnswer) -> None:
        """Keep one answer and report the progress."""
        self.answers[answer.pair] = answer
        if self._on_answer is not None:
            await self._on_answer(len(self.answers), self._total)


async def _ask(
    form: FiledRegisterQuestionPort, modelo: str, ejercicio: int, *, worker: int, timeout_seconds: float
) -> FiledRegisterPairAnswer:
    """Ask one question within its time, and log how long the answer took."""
    began = monotonic()
    try:
        async with asyncio.timeout(timeout_seconds):
            answer = await form.answer(modelo=modelo, ejercicio=ejercicio)
    except TimeoutError:
        answer = filed_register_answer(
            modelo, ejercicio, FiledRegisterAnswerKind.FAILED, failure_reason=FiledRegisterFailureReason.TIMEOUT
        )
    log.info(
        "filed register question worker=%d modelo=%s ejercicio=%d kind=%s reason=%s rows=%d seconds=%.2f",
        worker,
        modelo,
        ejercicio,
        answer.kind.value,
        answer.failure_reason.value if answer.failure_reason is not None else "-",
        len(answer.rows),
        monotonic() - began,
    )
    return answer


async def _work(
    sweep: _Sweep, form: FiledRegisterQuestionPort, questions: Sequence[tuple[str, tuple[int, ...]]], *, worker: int
) -> None:
    """Ask one worker's questions, modelo by modelo, on its own form."""
    form_failures = 0
    for modelo, ejercicios in questions:
        # A register that names what it offers settles the rest at once; one
        # that names nothing is asked pair by pair.
        settled = FiledRegisterAnswerKind.NOT_OFFERED if sweep.offered and modelo not in sweep.offered else None
        for ejercicio in ejercicios:
            if settled is not None:
                await sweep.record(filed_register_answer(modelo, ejercicio, settled))
                continue
            if sweep.stopped() or form_failures >= _FORM_FAILURES_LIMIT:
                # Left out of the answers: the merge reports it as not asked.
                continue
            answer = await _ask(form, modelo, ejercicio, worker=worker, timeout_seconds=sweep.question_timeout_seconds)
            await sweep.record(answer)
            if answer.kind is FiledRegisterAnswerKind.NOT_READABLE_WITH_SIGN_IN:
                # The refusal is the modelo's, so one question settles all its years.
                settled = answer.kind
            form_failures = form_failures + 1 if answer.failure_reason in _FORM_FAILURES else 0
            if answer.failure_reason is FiledRegisterFailureReason.SESSION_ENDED:
                sweep.session_ended = True


def deal_filed_register_questions(
    plan: Sequence[tuple[str, int]], *, workers: int
) -> tuple[tuple[tuple[str, tuple[int, ...]], ...], ...]:
    """Deal the planned pairs over ``workers`` hands, a whole modelo to one hand.

    A modelo stays with one worker because its form keeps the modelo selected
    from one year to the next and because a refusal of the modelo settles all
    its years. Modelos are dealt in turn in the order the plan first names them,
    so the same plan always deals the same hands.
    """
    by_modelo: dict[str, list[int]] = {}
    for modelo, ejercicio in plan:
        years = by_modelo.setdefault(modelo, [])
        if ejercicio not in years:
            years.append(ejercicio)
    hands: list[list[tuple[str, tuple[int, ...]]]] = [[] for _ in range(max(1, workers))]
    for position, (modelo, years) in enumerate(by_modelo.items()):
        hands[position % len(hands)].append((modelo, tuple(years)))
    return tuple(tuple(hand) for hand in hands)


async def sweep_filed_register(
    plan: Sequence[tuple[str, int]],
    *,
    forms: Sequence[FiledRegisterQuestionPort],
    question_timeout_seconds: float,
    cancelled: Callable[[], bool] | None = None,
    on_answer: Callable[[int, int], Awaitable[None]] | None = None,
) -> FiledRegisterSweepResult:
    """Ask the register every planned question once and return all the answers.

    One worker runs per form. Between questions each worker checks ``cancelled``
    and stops when it says so; what was answered stands and the rest is
    reported as not asked. A session the AEAT ends stops every worker the same
    way. Nothing is stored here.

    Args:
        plan: The ``(modelo, ejercicio)`` pairs to ask, each at most once.
        forms: The open forms, one per worker.
        question_timeout_seconds: The longest one question may take.
        cancelled: Whether the caller wants the sweep to stop.
        on_answer: Told how many pairs are settled of how many planned.
    """
    pairs = tuple(dict.fromkeys(plan))
    if not pairs:
        return FiledRegisterSweepResult()
    if not forms:
        raise ValueError("a filed register sweep needs at least one form")
    began = monotonic()
    offered = await forms[0].offered_modelos()
    log.info("filed register sweep offered modelos=%d seconds=%.2f", len(offered), monotonic() - began)
    sweep = _Sweep(
        offered=frozenset(offered),
        question_timeout_seconds=question_timeout_seconds,
        cancelled=cancelled,
        on_answer=on_answer,
        total=len(pairs),
    )
    hands = deal_filed_register_questions(pairs, workers=len(forms))
    async with asyncio.TaskGroup() as group:
        for worker, (form, hand) in enumerate(zip(forms, hands, strict=True)):
            if hand:
                group.create_task(_work(sweep, form, hand, worker=worker))
    result = FiledRegisterSweepResult(
        answers=tuple(
            sweep.answers.get(pair) or filed_register_answer(pair[0], pair[1], FiledRegisterAnswerKind.NOT_ASKED)
            for pair in pairs
        ),
        offered_modelos=tuple(offered),
        cancelled=sweep.was_cancelled,
        session_ended=sweep.session_ended,
    )
    log.info(
        "filed register sweep done workers=%d pairs=%d rows=%d not_offered=%d not_readable=%d failed=%d "
        "not_asked=%d seconds=%.2f",
        len(forms),
        len(pairs),
        result.count(FiledRegisterAnswerKind.ROWS),
        result.count(FiledRegisterAnswerKind.NOT_OFFERED),
        result.count(FiledRegisterAnswerKind.NOT_READABLE_WITH_SIGN_IN),
        result.count(FiledRegisterAnswerKind.FAILED),
        result.count(FiledRegisterAnswerKind.NOT_ASKED),
        monotonic() - began,
    )
    return result


__all__ = [
    "FiledRegisterAnswerKind",
    "FiledRegisterFailureReason",
    "FiledRegisterPairAnswer",
    "FiledRegisterQuestionPort",
    "FiledRegisterSweepResult",
    "deal_filed_register_questions",
    "filed_register_answer",
    "filed_register_failure_text",
    "sweep_filed_register",
]
