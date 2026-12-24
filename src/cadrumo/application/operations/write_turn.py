"""One write at a time in the process that serves a profile's operations.

Writes of one profile contend twice: for the one interpreter thread that
prepares them and for the store's one write lock. Run together, four writes
each take as long as the four in a row. A supervisor therefore gives the
writes it admits a turn each, in the order they arrive.

A write that only works on local records holds its turn for its whole run. A
write that may wait on something else -- a browser, a model, a person, a
deadline or a request to stop -- runs as before and takes a turn only for
each section in which it commits. A read never takes one.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Coroutine
from contextlib import suppress
from enum import StrEnum

from ...core.operations import OperationCancellation, OperationDeadline, OperationEffect
from .operation_definition import OperationDefinition

# A read permits no effect, or an unknown one when it is interrupted.
_READ_EFFECTS = frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})


class WriteTurnScope(StrEnum):
    """For how much of its run an operation holds the turn."""

    NONE = "none"
    SECTION = "section"
    EXECUTION = "execution"


def write_turn_scope(definition: OperationDefinition) -> WriteTurnScope:
    """Return how ``definition`` takes its turn, from what it declares.

    A definition that may stop on request, run against a deadline or a stall
    bound, own a process or a task, ask the person something or sign in to
    AEAT can stay in its run for minutes without writing. Held for that long,
    the turn would keep every other write of the profile waiting, and a
    request to stop it could not be answered while it waited for one. Such a
    definition takes a turn for each of its irreversible sections instead.
    """
    capabilities = definition.capabilities
    if capabilities.permitted_effects <= _READ_EFFECTS:
        return WriteTurnScope.NONE
    if (
        capabilities.cancellation is not OperationCancellation.UNSUPPORTED
        or capabilities.deadline is not OperationDeadline.ABSENT
        or capabilities.owned_resources
        or definition.interaction_kinds
        or definition.aeat_sign_in
        or definition.stall_bound is not None
    ):
        return WriteTurnScope.SECTION
    return WriteTurnScope.EXECUTION


class WriteTurns:
    """Hand the turn to one write at a time, in arrival order.

    ``hold_seconds`` bounds how long the write whose turn it is keeps the
    others waiting. A write that has not finished by then keeps running, and
    the next one runs beside it, as every write did before turns existed: an
    executor that never returns then delays a profile's writes instead of
    ending them. Without a bound the turn is held until it is given back.
    """

    def __init__(self, *, hold_seconds: float | None = None) -> None:
        """Start with the turn free and nobody waiting."""
        self._hold_seconds = hold_seconds
        self._waiting: deque[asyncio.Event] = deque()
        self._holder: object | None = None
        self._held_since = 0.0
        self._running = 0

    def writing(self) -> bool:
        """Whether an operation that may write is running or waiting for its turn."""
        return self._running > 0

    async def run[ResultT](self, scope: WriteTurnScope, executor: Coroutine[None, None, ResultT]) -> ResultT:
        """Run ``executor`` as ``scope`` says: at once, or once the turn is its own.

        An executor whose wait for the turn is cancelled never starts.
        """
        if scope is WriteTurnScope.NONE:
            return await executor
        self._running += 1
        try:
            if scope is WriteTurnScope.SECTION:
                return await executor
            try:
                token = await self.take()
            except BaseException:
                executor.close()
                raise
            try:
                return await executor
            finally:
                self.give_back(token)
        finally:
            self._running -= 1

    async def take(self) -> object:
        """Wait for the turn and return the token that gives it back."""
        loop = asyncio.get_running_loop()
        token = object()
        if self._holder is None and not self._waiting:
            self._holder, self._held_since = token, loop.time()
            return token
        woken = asyncio.Event()
        self._waiting.append(woken)
        try:
            while True:
                if self._waiting[0] is not woken:
                    await woken.wait()
                elif self._holder is None:
                    break
                elif self._hold_seconds is None:
                    await woken.wait()
                else:
                    remaining = self._held_since + self._hold_seconds - loop.time()
                    if remaining <= 0:
                        break
                    with suppress(TimeoutError):
                        await asyncio.wait_for(woken.wait(), remaining)
                woken.clear()
        except BaseException:
            self._waiting.remove(woken)
            self._wake_first()
            raise
        self._waiting.popleft()
        self._holder, self._held_since = token, loop.time()
        # The write now first in line starts counting how long this one holds the turn.
        self._wake_first()
        return token

    def give_back(self, token: object) -> None:
        """End the turn ``token`` names; a turn another write already took over is left alone."""
        if self._holder is token:
            self._holder = None
            self._wake_first()

    def _wake_first(self) -> None:
        if self._waiting:
            self._waiting[0].set()


__all__ = ["WriteTurnScope", "WriteTurns", "write_turn_scope"]
