"""Answer a register sweep's questions from a test register that only knows how to walk."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol

from cadrumo.application.live.errors import LiveAeatSessionEndedError
from cadrumo.application.live.expedientes_ports import ExpedientesDeclaration
from cadrumo.application.live.filed_history_discovery import (
    RegisterReadingAvailability,
    register_reading_availability,
)
from cadrumo.application.live.filed_register_ledger import FiledRegisterLedger, FiledRegisterReading
from cadrumo.application.live.filed_register_sweep import (
    FiledRegisterAnswerKind,
    FiledRegisterFailureReason,
    FiledRegisterPairAnswer,
    FiledRegisterSweepResult,
    filed_register_answer,
)
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError

#: The sign-in a test register reports unless it says otherwise.
TEST_SIGN_IN_METHOD = "certificate"


def _register_row(row: Any) -> ExpedientesDeclaration:
    """Return ``row`` as the register row a sweep carries, copying a test stand-in field by field."""
    if isinstance(row, ExpedientesDeclaration):
        return row
    return ExpedientesDeclaration(
        **{name: getattr(row, name) for name in ExpedientesDeclaration.model_fields if hasattr(row, name)}
    )


class _Walked(Protocol):
    def walk(self, *, modelo: str, ejercicio: int) -> Awaitable[Sequence[Any]]: ...


class WalkedRegisterQuestions:
    """Turn each walk of a test register into the answer a sweep expects.

    Rows are a listing, an ended session is reported as one, an access refusal
    is raised as the real form raises it, and any other failure is a failed question.
    """

    def __init__(self, register: _Walked, *, on_failure: Callable[[str, int, Exception], None] | None = None) -> None:
        """Bind the register to walk and an optional observer of its failures."""
        self._register = register
        self._on_failure = on_failure

    async def offered_modelos(self) -> tuple[str, ...]:
        """Name no offered modelo, so every planned pair is asked."""
        return ()

    async def answer(self, *, modelo: str, ejercicio: int) -> FiledRegisterPairAnswer:
        """Walk one pair and classify the outcome."""
        try:
            rows = await self._register.walk(modelo=modelo, ejercicio=ejercicio)
        except LiveAeatSessionEndedError:
            reason = FiledRegisterFailureReason.SESSION_ENDED
        except ProfileAccessRefusedError:
            raise
        except Exception as exc:
            if self._on_failure is not None:
                self._on_failure(modelo, ejercicio, exc)
            reason = FiledRegisterFailureReason.FORM_UNDRIVABLE
        else:
            return filed_register_answer(
                modelo, ejercicio, FiledRegisterAnswerKind.ROWS, rows=tuple(_register_row(row) for row in rows)
            )
        return filed_register_answer(modelo, ejercicio, FiledRegisterAnswerKind.FAILED, failure_reason=reason)


def walked_question_forms(register: _Walked) -> tuple[WalkedRegisterQuestions]:
    """Return the one question form of a test register."""
    return (WalkedRegisterQuestions(register),)


def listed_nothing_availability(*pairs: tuple[str, int]) -> RegisterReadingAvailability:
    """Return what discovery reads from a register that was asked ``pairs`` and listed nothing for any."""
    from cadrumo.core.time.clock import now

    sweep = FiledRegisterSweepResult(
        answers=tuple(
            filed_register_answer(modelo, ejercicio, FiledRegisterAnswerKind.ROWS) for modelo, ejercicio in pairs
        )
    )
    ledger = FiledRegisterLedger().with_sweep(sweep, asked_at=now(), sign_in_method=TEST_SIGN_IN_METHOD)
    return register_reading_availability(pairs, FiledRegisterReading(ledger=ledger, sweep=sweep))


__all__ = ["TEST_SIGN_IN_METHOD", "WalkedRegisterQuestions", "listed_nothing_availability", "walked_question_forms"]
