"""What the register of filed declarations last answered, and what a sync still has to ask.

The ledger keeps the last answer to every ``(modelo, ejercicio)`` pair with the
moment it was asked and the way the taxpayer was signed in. A later sync asks
only the pairs whose answer can have changed or was never read, and every
operation that needs the register reads the same ledger instead of walking the
register for itself.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Final, Protocol

from pydantic import BaseModel, Field, model_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.models import STRICT_FROZEN_CONFIG
from .filed_data_ports import FiledEffectGuard
from .filed_register_sweep import (
    FiledRegisterAnswerKind,
    FiledRegisterPairAnswer,
    FiledRegisterQuestionPort,
    FiledRegisterSweepResult,
    filed_register_answer,
    sweep_filed_register,
)

#: For how long an answer is not asked again. The operations of one sync run
#: within it, so they share the first one's sweep.
FILED_REGISTER_ANSWER_FRESH_SECONDS: Final = 900

#: The one record a profile keeps its register answers in.
FILED_REGISTER_LEDGER_KEY = "filed-register"


class FiledRegisterStoredAnswer(BaseModel):
    """One answer the register gave, with when and under which sign-in it was asked."""

    model_config = STRICT_FROZEN_CONFIG

    answer: FiledRegisterPairAnswer
    asked_at: datetime
    sign_in_method: str = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _was_asked(self) -> FiledRegisterStoredAnswer:
        if self.answer.kind is FiledRegisterAnswerKind.NOT_ASKED:
            raise ValueError("a question that was not asked has no answer to keep")
        return self


class FiledRegisterLedger(BaseModel):
    """The last answer to every pair a profile's syncs have asked."""

    model_config = STRICT_FROZEN_CONFIG

    answers: tuple[FiledRegisterStoredAnswer, ...] = ()
    #: The modelos the register offered when it was last asked.
    offered_modelos: tuple[str, ...] = ()
    #: When a sync last decided, signed in, what to ask.
    planned_at: datetime | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _one_answer_per_pair(self) -> FiledRegisterLedger:
        pairs = [stored.answer.pair for stored in self.answers]
        if len(pairs) != len(set(pairs)):
            raise ValueError("the register ledger keeps one answer per pair")
        return self

    def by_pair(self) -> dict[tuple[str, int], FiledRegisterStoredAnswer]:
        """Return the stored answers by pair."""
        return {stored.answer.pair: stored for stored in self.answers}

    def with_sweep(
        self, sweep: FiledRegisterSweepResult, *, asked_at: datetime, sign_in_method: str
    ) -> FiledRegisterLedger:
        """Return the ledger after ``sweep``; a pair it did not ask keeps its earlier answer."""
        stored = self.by_pair()
        for answer in sweep.answers:
            if answer.kind is not FiledRegisterAnswerKind.NOT_ASKED:
                stored[answer.pair] = FiledRegisterStoredAnswer(
                    answer=answer, asked_at=asked_at, sign_in_method=sign_in_method
                )
        return FiledRegisterLedger(
            answers=tuple(stored[pair] for pair in sorted(stored)),
            offered_modelos=self.offered_modelos if sweep.offered_modelos is None else sweep.offered_modelos,
            planned_at=asked_at,
        )


class FiledRegisterLedgerPort(Protocol):
    """Encrypted, exact-profile custody of the register ledger."""

    def load(self) -> FiledRegisterLedger:
        """Return the stored ledger, empty when the profile has none."""
        ...

    def store(self, ledger: FiledRegisterLedger) -> None:
        """Replace the stored ledger."""
        ...


class OpenedFiledRegister(Protocol):
    """An authenticated register, open for one sync's questions."""

    @property
    def walk_timeout_ms(self) -> int:
        """Return the longest one register question may take."""
        ...

    @property
    def sign_in_method(self) -> str:
        """Return how the taxpayer is signed in."""
        ...

    @property
    def question_forms(self) -> Sequence[FiledRegisterQuestionPort]:
        """Return the open forms, one per worker."""
        ...


def plan_filed_register_questions(
    grid: Sequence[tuple[str, int]],
    ledger: FiledRegisterLedger,
    *,
    today: date,
    fresh_since: datetime,
    sign_in_method: str | None,
    full: bool = False,
    run_began: datetime | None = None,
) -> tuple[tuple[str, int], ...]:
    """Return the pairs of ``grid`` this sync has to ask, in grid order.

    A pair is asked when it was never answered, when its last answer failed, or
    when it belongs to an open filing year, the current one and the one before,
    whose answer can still change. A modelo the register refused to one way of
    signing in is asked again only under another. ``full`` asks everything.

    An answer newer than ``fresh_since`` is never asked again, so the operations
    of one sync share the first one's sweep. ``sign_in_method`` is ``None`` when
    it is not known yet: a refused modelo then counts as still to ask unless a
    sync decided on it after ``fresh_since``. ``run_began`` is when the operation
    asking began: a pair that failed since then failed in this very run, and is
    reported as failed instead of being asked a second time.
    """
    pairs = tuple(dict.fromkeys(grid))
    if full:
        return pairs
    stored = ledger.by_pair()
    open_years = {today.year, today.year - 1}
    decided_lately = ledger.planned_at is not None and ledger.planned_at >= fresh_since
    plan: list[tuple[str, int]] = []
    for pair in pairs:
        known = stored.get(pair)
        if known is None:
            plan.append(pair)
        elif known.answer.kind is FiledRegisterAnswerKind.FAILED:
            if run_began is None or known.asked_at < run_began:
                plan.append(pair)
        elif known.answer.kind is FiledRegisterAnswerKind.NOT_READABLE_WITH_SIGN_IN:
            if (not decided_lately) if sign_in_method is None else known.sign_in_method != sign_in_method:
                plan.append(pair)
        elif pair[1] in open_years and known.asked_at < fresh_since:
            plan.append(pair)
    return tuple(plan)


@dataclass(frozen=True, slots=True)
class FiledRegisterReading:
    """What is known about the register after one sync's sweep, if it needed one."""

    ledger: FiledRegisterLedger
    #: The sweep this sync ran; ``None`` when every answer it needs was already held.
    sweep: FiledRegisterSweepResult | None = None

    def answer(self, modelo: str, ejercicio: int) -> FiledRegisterPairAnswer:
        """Return the pair's last answer; a pair never answered reads as not asked."""
        stored = self.ledger.by_pair().get((modelo, ejercicio))
        if stored is None:
            return filed_register_answer(modelo, ejercicio, FiledRegisterAnswerKind.NOT_ASKED)
        return stored.answer

    @property
    def asked_now(self) -> frozenset[tuple[str, int]]:
        """Return the pairs this sync's sweep asked and got any answer for."""
        if self.sweep is None:
            return frozenset()
        return frozenset(
            answer.pair for answer in self.sweep.answers if answer.kind is not FiledRegisterAnswerKind.NOT_ASKED
        )

    @property
    def session_ended(self) -> bool:
        """Return whether the AEAT ended the session during this sync's sweep."""
        return self.sweep is not None and self.sweep.session_ended


def _fresh_since(moment: datetime, fresh_seconds: int, answered_since: datetime | None) -> datetime:
    fresh_since = moment - timedelta(seconds=fresh_seconds)
    return fresh_since if answered_since is None else min(fresh_since, answered_since)


def filed_register_sweep_needed(
    grid: Sequence[tuple[str, int]],
    ledger: FiledRegisterLedger,
    *,
    today: date,
    moment: datetime,
    fresh_seconds: int = FILED_REGISTER_ANSWER_FRESH_SECONDS,
    answered_since: datetime | None = None,
    full: bool = False,
) -> bool:
    """Return whether any pair of ``grid`` has to be asked before signing in to find out how.

    ``answered_since`` is when the operation asking began: an answer it got
    itself, in an earlier stage, is never asked again however long that stage took.
    """
    return bool(
        plan_filed_register_questions(
            grid,
            ledger,
            today=today,
            fresh_since=_fresh_since(moment, fresh_seconds, answered_since),
            sign_in_method=None,
            full=full,
            run_began=answered_since,
        )
    )


async def read_filed_register(
    grid: Sequence[tuple[str, int]],
    *,
    ledger: FiledRegisterLedger,
    register: OpenedFiledRegister,
    today: date,
    moment: datetime,
    fresh_seconds: int = FILED_REGISTER_ANSWER_FRESH_SECONDS,
    answered_since: datetime | None = None,
    answered_at: Callable[[], datetime] | None = None,
    full: bool = False,
    cancelled: Callable[[], bool] | None = None,
    on_answer: Callable[[int, int], Awaitable[None]] | None = None,
) -> FiledRegisterReading:
    """Ask an open register what this sync still has to ask and return the ledger it leaves.

    Nothing is stored here: the caller stores :attr:`FiledRegisterReading.ledger`
    in its own single persistence pass. The answers are dated when the sweep
    ends, read from ``answered_at``, so a long sweep does not age them before
    the next operation of the same sync reads them.
    """
    plan = plan_filed_register_questions(
        grid,
        ledger,
        today=today,
        fresh_since=_fresh_since(moment, fresh_seconds, answered_since),
        sign_in_method=register.sign_in_method,
        full=full,
        run_began=answered_since,
    )
    sweep = await sweep_filed_register(
        plan,
        forms=register.question_forms,
        question_timeout_seconds=register.walk_timeout_ms / 1000,
        cancelled=cancelled,
        on_answer=on_answer,
    )
    return FiledRegisterReading(
        ledger=ledger.with_sweep(
            sweep,
            asked_at=moment if answered_at is None else max(moment, answered_at()),
            sign_in_method=register.sign_in_method,
        ),
        sweep=sweep,
    )


def stop_requested(cancelled: Callable[[], bool] | None) -> bool:
    """Return whether the caller asked the sync to stop; nothing is written from then on."""
    return cancelled is not None and cancelled()


async def store_filed_register_ledger(
    port: FiledRegisterLedgerPort, ledger: FiledRegisterLedger, *, effect_guard: FiledEffectGuard | None
) -> None:
    """Store the ledger inside the caller's local-effect fence, when it has one."""
    if effect_guard is None:
        port.store(ledger)
        return
    async with effect_guard():
        port.store(ledger)


__all__ = [
    "FILED_REGISTER_LEDGER_KEY",
    "FiledRegisterLedger",
    "FiledRegisterLedgerPort",
    "FiledRegisterReading",
    "FiledRegisterStoredAnswer",
    "OpenedFiledRegister",
    "filed_register_sweep_needed",
    "plan_filed_register_questions",
    "read_filed_register",
    "stop_requested",
    "store_filed_register_ledger",
]
