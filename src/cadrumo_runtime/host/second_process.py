"""A profile worker's second processes for reads, as the worker owns them.

One interpreter runs one thread at a time, so a read used to take turns with
every write, every other read and every long piece of work of its profile.
The worker starts a second process, with its own command line, once a person
is admitted, and another when a read finds the first one busy. While no write
runs in the worker it serves a read itself whenever no second process is
free, so that read never waits for a process. Beside a write, a read waits a
moment for one instead, and runs in the worker only if none comes free.

Custody stays with the worker. Each read lends the key of the worker's live
session for that read's exchange; when the worker's material is released
every second process is told to give the key back, or is stopped if it is
reading. Any failure of an exchange stops that process, and the read runs in
the worker.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock, Thread
from typing import BinaryIO, cast

from pydantic import BaseModel, TypeAdapter

from cadrumo.adapters.persistence.storage.master_key.lent_key_session import lend_active_key_session
from cadrumo.application.operations.execution_actor import OperationExecutionCaller, OperationExecutionCallerReader
from cadrumo.application.operations.models import OperationDefinitionId, OperationIdentity, OperationRequest
from cadrumo.application.operations.persistence.journal import serialize_operation_operand
from cadrumo.application.operations.second_process_read import SecondProcessAnswer
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.application.user_profile.language_resolver import resolve_active_profile_output_language
from cadrumo.core.logging import get_logger
from cadrumo.core.package_interpreter import ROLE_IMAGE_OPTION, interpreter_command
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity

from .second_process_frames import SecondProcessClosedError, read_frame, read_message, text, write_frame, write_message

_LOGGER = get_logger(__name__)

SECOND_PROCESS_ARGUMENT = "--second-process"

# Two reads beside the worker's own work; each process holds its own composed registry.
_PROCESS_LIMIT = 2
_STOP_SECONDS = 5.0
# How long a read beside a write waits for a second process: about one read's length, far less than a start.
_WAIT_SECONDS = 2.0
_WAIT_POLL_SECONDS = 0.01
_VENV_LAUNCHER_VARIABLE = "__PYVENV_LAUNCHER__"
_CALLER = TypeAdapter(OperationExecutionCaller)


def second_process_command(own: Sequence[str], interpreter: Sequence[str]) -> list[str]:
    """Return the command line a worker's second process starts with.

    ``own`` is the command line the worker's interpreter was started with, and
    ``interpreter`` the prefix that starts this package's interpreter in a
    child. A worker the Cadrumo binary hosts was started by that binary in its
    interpreter role: the interpreter the worker reports is not the binary,
    and the option naming the binary is one the binary adds itself. Its second
    process is started as the worker was, by the binary in the same role, with
    the worker's remaining arguments. Any other worker starts the interpreter
    it runs in, with its whole command line. Either way one flag is added.
    """
    if len(interpreter) == 1:
        return [*own, SECOND_PROCESS_ARGUMENT]
    arguments = list(own[1:])
    if arguments[:1] == ["-X"] and arguments[1:2] and arguments[1].startswith(f"{ROLE_IMAGE_OPTION}="):
        del arguments[:2]
    return [*interpreter, *arguments, SECOND_PROCESS_ARGUMENT]


@dataclass(eq=False, slots=True)
class _Reader:
    """One second process and what the worker knows of it."""

    process: subprocess.Popen[bytes] | None = None
    ready: bool = False
    busy: bool = False
    # Held for every write to and read from this process's pipes.
    pipes: Lock = field(default_factory=Lock)


class _DeclinedError(Exception):
    """The second process handed a read back; ``lasting`` when it can never answer that operation."""

    def __init__(self, *, lasting: bool) -> None:
        super().__init__()
        self.lasting = lasting


class WorkerSecondProcess:
    """Start, lend to and stop the worker's second processes."""

    def __init__(
        self,
        identity: ProfileWorkerIdentity,
        *,
        storage_root: Path,
        generation: Callable[[], str],
        caller: OperationExecutionCallerReader,
    ) -> None:
        """Hold the worker's identity; nothing starts until :meth:`prepare` or a read asks.

        ``generation`` names the authority generation the worker pinned, asked
        for only once the worker has composed its registry. ``caller`` is the
        worker's own answer for who an invocation was admitted for.
        """
        self._identity = identity
        self._caller = caller
        self._storage_root = storage_root
        self._generation = generation
        self._guard = Lock()
        self._readers: list[_Reader] = []
        self._closed = False
        # Operations a second process said it can never answer; running them there first only repeats the work.
        self._kept_in_worker: set[OperationDefinitionId] = set()

    def prepare(self) -> None:
        """Start the first second process ahead of the first read; a worker with one already starts none."""
        with self._guard:
            if self._closed or self._readers:
                return
            starting = _Reader()
            self._readers.append(starting)
        Thread(target=self._start, args=(starting,), name="profile-second-process-start", daemon=True).start()

    async def read[RequestPayloadT: BaseModel](
        self, request: OperationRequest[RequestPayloadT], identity: OperationIdentity, *, beside_writes: bool
    ) -> SecondProcessAnswer | None:
        """Run one read in a second process, or return ``None`` for the worker to run it."""
        if request.omit_failure_detail or identity.definition_id in self._kept_in_worker:
            return None
        reader = self._claim()
        if reader is None and beside_writes:
            loop = asyncio.get_running_loop()
            gives_up_at = loop.time() + _WAIT_SECONDS
            while reader is None and loop.time() < gives_up_at and self._any_process():
                await asyncio.sleep(_WAIT_POLL_SECONDS)
                reader = self._claim()
        if reader is None:
            return None
        message: dict[str, object] = {
            "kind": "read",
            "identity": identity.model_dump_json(),
            "payload": serialize_operation_operand(request.payload).decode(),
            # Words are rendered in the language the worker serves now, which only the worker keeps current.
            "language": resolve_active_profile_output_language(),
            # Who the read was admitted for, from the worker's own admission binding; absent when it has none.
            "caller": self._admitted_caller(identity),
        }
        try:
            answer = await asyncio.to_thread(self._exchange, reader, message)
        except _DeclinedError as declined:
            # A declined read runs again in the worker, which owns whatever refusal it ends in.
            if declined.lasting:
                self._kept_in_worker.add(identity.definition_id)
            return None
        except SecondProcessClosedError:
            self._stop(reader)
            return None
        except BaseException:
            # A cancelled read leaves its exchange unfinished; the process cannot be lent again.
            self._stop(reader)
            raise
        finally:
            with self._guard:
                reader.busy = False
        return answer

    def key_released(self) -> None:
        """Have every second process give the key back; stop one that is reading with it."""
        with self._guard:
            readers = [(reader, reader.busy) for reader in self._readers]
        for reader, busy in readers:
            process = reader.process
            if process is None:
                continue
            if busy:
                self._stop(reader)
                continue
            try:
                with reader.pipes:
                    write_message(cast(BinaryIO, process.stdin), {"kind": "return"})
            except SecondProcessClosedError:
                self._stop(reader)

    def close(self) -> None:
        """Stop every second process for good."""
        with self._guard:
            self._closed = True
            readers = list(self._readers)
        for reader in readers:
            self._stop(reader)

    def _admitted_caller(self, identity: OperationIdentity) -> str | None:
        try:
            return _CALLER.dump_json(self._caller(identity)).decode()
        except ProfileAccessRefusedError:
            return None

    def _any_process(self) -> bool:
        with self._guard:
            return not self._closed and bool(self._readers)

    def _claim(self) -> _Reader | None:
        """Take a ready, idle process for one read; start another in the background when none is free."""
        with self._guard:
            if self._closed:
                return None
            for reader in self._readers:
                if reader.ready and not reader.busy:
                    reader.busy = True
                    return reader
            if len(self._readers) < _PROCESS_LIMIT and all(reader.ready for reader in self._readers):
                starting = _Reader()
                self._readers.append(starting)
                Thread(target=self._start, args=(starting,), name="profile-second-process-start", daemon=True).start()
            return None

    def _start(self, reader: _Reader) -> None:
        environment = dict(os.environ)
        command = second_process_command(sys.orig_argv, interpreter_command())
        if sys.platform == "win32" and command[0] == sys.orig_argv[0] and sys.executable != command[0]:
            # This worker is a virtual environment's base interpreter, started directly with the
            # launcher's own variable; the interpreter consumed it, so its second process is given it again.
            environment[_VENV_LAUNCHER_VARIABLE] = sys.executable
        try:
            process = subprocess.Popen(  # noqa: S603 -- the worker's own command line, with one flag added
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                cwd=self._storage_root,
                env=environment,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            with self._guard:
                reader.process = process
                closed = self._closed
            if closed:
                raise SecondProcessClosedError
            with reader.pipes:
                write_message(
                    cast(BinaryIO, process.stdin), {"kind": "open", "identity": self._identity.model_dump_json()}
                )
                ready = read_message(cast(BinaryIO, process.stdout))
            # Both processes must read one authority generation, or a read could differ by where it ran.
            if ready.get("kind") != "ready" or text(ready, "generation") != self._generation():
                raise SecondProcessClosedError
            with self._guard:
                reader.ready = True
        except (OSError, SecondProcessClosedError) as error:
            _LOGGER.warning("profile second process did not start error_type=%s", type(error).__name__)
            self._stop(reader)
            with self._guard:
                # A second process that cannot start is not tried again; every read stays in the worker.
                self._closed = True

    def _exchange(self, reader: _Reader, message: dict[str, object]) -> SecondProcessAnswer | None:
        process = reader.process
        if process is None:
            raise SecondProcessClosedError
        with reader.pipes:
            # Lent only now, under the pipe lock: a release that came first leaves nothing to lend.
            loan = lend_active_key_session(str(self._identity.binding.profile_id))
            if loan is None:
                return None
            requests, answers = cast(BinaryIO, process.stdin), cast(BinaryIO, process.stdout)
            write_message(
                requests, {**message, "opened_at": loan.opened_at.isoformat(), "deadline": loan.deadline.isoformat()}
            )
            write_frame(requests, loan.dek)
            reply = read_message(answers)
            if reply.get("kind") != "answer":
                if reply.get("kind") != "declined":
                    raise SecondProcessClosedError
                raise _DeclinedError(lasting=reply.get("lasting") is True)
            phases, no_effect = reply.get("phases"), reply.get("no_effect")
            if (
                type(phases) is not list
                or not all(type(phase) is str for phase in cast(list[object], phases))
                or type(no_effect) is not bool
            ):
                raise SecondProcessClosedError
            return SecondProcessAnswer(
                phases=tuple(cast(list[str], phases)), declared_no_effect=no_effect, result=bytes(read_frame(answers))
            )

    def _stop(self, reader: _Reader) -> None:
        with self._guard:
            if reader in self._readers:
                self._readers.remove(reader)
            process, reader.process, reader.ready = reader.process, None, False
        if process is None:
            return
        with suppress(OSError):
            process.kill()
        for pipe in (process.stdin, process.stdout):
            if pipe is not None:
                with suppress(OSError, ValueError):
                    pipe.close()
        try:
            process.wait(timeout=_STOP_SECONDS)
        except subprocess.TimeoutExpired:
            _LOGGER.warning("profile second process did not stop in time")
