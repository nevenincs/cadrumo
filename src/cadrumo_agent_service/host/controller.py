"""Own one cadrumo-agent process tree for the signed-in profile's current generation.

The controller starts the agent inside a contained process tree, resolves the
profile's provider credentials while the agent imports, writes them once as a
standard-input frame, and waits for a single ready line. It publishes the agent only while the
sign-in and provider-settings generations it started under are still current.
Closing the agent's standard input is the stop signal. The tree is terminated
whole once its agent has exited, or at the central last-resort timeout. A tree that ends before its
ready line with the native host's launch-profile refusal status is a typed
refusal that records the host's own code and subject.
"""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from threading import Event, Lock
from typing import Final, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from cadrumo.core.logging import get_logger
from cadrumo_client.contracts.contracts import NATIVE_HOST_LAUNCH_PROFILE_REFUSED_EXIT_CODE
from cadrumo_client.contracts.deadline_budget import (
    DEFAULT_TIMEOUT_POLICY,
    OrchestrationTimeoutError,
    TimeoutDeadline,
    TimeoutPolicy,
)

from .credential_frame import AgentCredential, CredentialFrameError, build_credential_frame, wipe
from .native_refusal import NativeLaunchRefusal, native_launch_refusal_from

_LOGGER = get_logger(__name__)
_RETIREMENT_LOGGER = _LOGGER.getChild("retirement")
"""Each retirement's phases; kept apart so the launch path's own records stay what they are."""

READY_LINE_MAX_BYTES: Final = 4 * 1024
EXIT_OBSERVATION_SECONDS: Final = 2.0
"""How long a tree whose pipe ended is given to report the status it exited with."""
STANDARD_ERROR_SETTLE_SECONDS: Final = 1.0
"""How long a tree that has exited is given to finish delivering its standard error."""
HOSTING_CONTRACT: Final = 1
"""The one hosting-contract version this host speaks; an agent announcing another is refused."""


class AgentHostState(StrEnum):
    """Where the controller is in one agent tree's life."""

    DETACHED = "detached"
    STARTING = "starting"
    READY = "ready"
    STOPPING = "stopping"


class AgentHostRefusal(StrEnum):
    """Closed reasons the agent is not available, worded by each frontend."""

    SIGNED_OUT = "signed_out"
    CREDENTIALS_UNAVAILABLE = "credentials_unavailable"
    CREDENTIALS_INVALID = "credentials_invalid"
    LAUNCH_FAILED = "launch_failed"
    LAUNCH_PROFILE_REFUSED = "launch_profile_refused"
    NOT_READY = "not_ready"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    AGENT_REFUSED = "agent_refused"
    STALE_GENERATION = "stale_generation"
    ALREADY_RUNNING = "already_running"
    AGENT_INCOMPATIBLE = "agent_incompatible"
    STORES_NEWER = "stores_newer"
    STORES_UNPREPARED = "stores_unprepared"


CALLER_ENDED_REFUSALS: frozenset[AgentHostRefusal] = frozenset({AgentHostRefusal.CANCELLED, AgentHostRefusal.TIMEOUT})
"""The refusals that end an agent call because its caller cancelled or ran out of time, not because the agent failed."""


class AgentHostError(RuntimeError):
    """A typed refusal; it carries no credential, path or process detail.

    The one exception is a native launch-profile refusal, which carries the
    host's closed code and the plain name it concerns, never a value.
    """

    def __init__(
        self,
        reason: AgentHostRefusal,
        *,
        agent_code: str | None = None,
        native_refusal: NativeLaunchRefusal | None = None,
    ) -> None:
        """Keep the closed reason, the agent's own closed code and the native host's closed refusal."""
        detail = agent_code if native_refusal is None or native_refusal.code is None else native_refusal.code.value
        super().__init__(reason.value if detail is None else f"{reason.value}:{detail}")
        self.reason = reason
        self.agent_code = agent_code
        self.native_refusal = native_refusal
        self.cancel_cause: str | None = None


@dataclass(frozen=True, slots=True)
class AgentGenerations:
    """The authority an agent tree was started under; neither value is secret."""

    sign_in: str
    provider_settings: str


@dataclass(frozen=True, slots=True)
class ResolvedAgentCredentials:
    """Credentials for one start, owned by the controller until it wipes them."""

    generations: AgentGenerations
    credentials: Mapping[str, AgentCredential]
    gateway_bearer: bytearray | None = None
    """The bearer a client of the agent's gateway presents, carried on the same frame."""
    host_token: bytearray | None = None
    """The host's own token, which alone admits a background request; never the bearer."""


class AgentCredentialSource(Protocol):
    """Resolve the signed-in profile's credentials for the hosted assistant."""

    def resolve_for_agent(self, *, deadline: TimeoutDeadline | None = None) -> ResolvedAgentCredentials:
        """Return fresh credential buffers, or raise ``AgentHostError``."""
        ...

    def current_generations(self, *, deadline: TimeoutDeadline | None = None) -> AgentGenerations | None:
        """Return the current generations without refreshing the session's idle time."""
        ...


class AgentProcess(Protocol):
    """One contained agent tree reached through its private standard pipes."""

    def write_input(self, data: bytearray) -> None:
        """Write and flush these bytes to the agent's standard input."""
        ...

    def read_output_line(self, *, limit: int, timeout: float) -> bytes:
        """Return one newline-terminated line; raise ``TimeoutError`` past the bound, ``EOFError`` if output ends."""
        ...

    def cancel_output_wait(self) -> None:
        """Wake a pending output wait without waiting for the lifecycle owner."""
        ...

    def settled_standard_error(self, *, timeout: float) -> bytes:
        """Return the last bytes the agent wrote to standard error, once it has stopped writing or at the bound."""
        ...

    def close_input(self) -> None:
        """Close the agent's standard input: its stop signal."""
        ...

    def wait(self, *, timeout: float) -> int | None:
        """Return the exit status, or ``None`` if the agent is still running at the bound."""
        ...

    def terminate(self, *, timeout: float) -> None:
        """End the whole tree and confirm no member remains."""
        ...

    def work_done(self) -> tuple[int, ...] | None:
        """What the whole tree has done so far, unchanged only while no member runs or performs I/O.

        ``None`` where it cannot be observed.
        """
        ...

    def contains_process_id(self, process_id: int) -> bool:
        """Whether this live process belongs to the agent's tree, as the kernel's containment says."""
        ...


class AgentProcessLauncher(Protocol):
    """Start an agent tree in a containment the host owns."""

    def launch(
        self, *, executable: Path, arguments: Sequence[str], directory: Path, environment: Mapping[str, str]
    ) -> AgentProcess:
        """Start the tree with an explicit environment and private standard pipes."""
        ...


@dataclass(frozen=True, slots=True)
class AgentLaunch:
    """What to start; it holds no credential, profile identity or session value."""

    executable: Path
    arguments: tuple[str, ...]
    directory: Path
    environment: Mapping[str, str]
    timeout_policy: TimeoutPolicy = DEFAULT_TIMEOUT_POLICY
    termination_timeout_seconds: float = 10.0
    """Final containment confirmation after termination has already been ordered."""


class _ReadyLine(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    event: str = Field(pattern=r"^agent_ready$")
    gateway_port: int = Field(ge=1, le=65535)
    agent_version: str = Field(min_length=1, max_length=64)
    hosting_contract: int = Field(ge=HOSTING_CONTRACT, le=HOSTING_CONTRACT)


class _RefusalLine(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    event: str = Field(pattern=r"^refused$")
    code: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")


@dataclass(frozen=True, slots=True)
class AgentReady:
    """A published, running agent for exactly these generations."""

    generations: AgentGenerations
    gateway_port: int
    agent_version: str
    hosting_contract: int


class AgentHostController:
    """Start, publish and retire one agent tree; at most one exists at a time."""

    def __init__(
        self, *, launcher: AgentProcessLauncher, credentials: AgentCredentialSource, launch: AgentLaunch
    ) -> None:
        """Bind the containment, the credential source and the fixed launch description."""
        self._launcher = launcher
        self._credentials = credentials
        self._launch = launch
        self._lock = Lock()
        self._cancelled = Event()
        self._state = AgentHostState.DETACHED
        self._process: AgentProcess | None = None
        self._ready: AgentReady | None = None
        self._superseded: AgentReady | None = None

    @property
    def state(self) -> AgentHostState:
        """The controller's current state."""
        return self._state

    def start(self, *, deadline: TimeoutDeadline | None = None) -> AgentReady:
        """Start the agent for the current generations and return it once ready.

        Any failure leaves no process behind and the controller detached.
        """
        with self._lock:
            if self._state is not AgentHostState.DETACHED:
                raise AgentHostError(AgentHostRefusal.ALREADY_RUNNING)
            self._state = AgentHostState.STARTING
        deadline = self._launch.timeout_policy.deadline() if deadline is None else deadline
        try:
            ready = self._start(deadline)
            # Runtime IPC remains outside the lock, but inside the startup owner's cleanup boundary.
            generations = self._credentials.current_generations(deadline=deadline)
            deadline.remaining_seconds()
            with self._lock:
                if self._cancelled.is_set():
                    raise AgentHostError(AgentHostRefusal.CANCELLED)
                if generations != ready.generations:
                    raise AgentHostError(AgentHostRefusal.STALE_GENERATION)
                self._ready = ready
                self._state = AgentHostState.READY
            return ready
        except BaseException as error:
            self._retire(
                deadline=deadline,
                timeout=isinstance(error, OrchestrationTimeoutError)
                or (isinstance(error, AgentHostError) and error.reason is AgentHostRefusal.TIMEOUT),
            )
            if isinstance(error, OrchestrationTimeoutError):
                raise AgentHostError(AgentHostRefusal.TIMEOUT) from error
            raise

    def published(self, *, deadline: TimeoutDeadline | None = None) -> AgentReady | None:
        """Return the running agent only while its generations are still current.

        A tree whose generations went stale is withheld, not retired: retiring
        waits on the tree's exit, and that belongs to the lifecycle owner, which
        replaces the tree and says so, never to whichever reader noticed first.
        """
        with self._lock:
            ready = self._ready
            process = self._process
            if ready is None or process is None:
                return None
            try:
                if process.wait(timeout=0) is not None:
                    return None
            except Exception:
                # Readers withhold an unobservable tree; only its owner retires it.
                return None
        if self._credentials.current_generations(deadline=deadline) != ready.generations:
            return None
        with self._lock:
            current = self._ready is ready and self._process is process and self._superseded is not ready
            return ready if current else None

    def superseded(self) -> bool:
        """Whether a ready tree runs under generations that are no longer current, or was superseded."""
        with self._lock:
            ready = self._ready
            marked = ready is not None and self._superseded is ready
        return ready is not None and (marked or self._credentials.current_generations() != ready.generations)

    def supersede(self) -> None:
        """Withhold the ready tree as superseded by a setting its generations do not cover.

        The local engine setting is kept apart from the provider settings, so
        its change moves no generation; its owner marks the tree instead, and
        the lifecycle owner replaces it as it replaces any superseded tree.
        """
        with self._lock:
            self._superseded = self._ready

    def cancel_start(self) -> None:
        """Invalidate publication and wake startup; its owner retains cleanup responsibility."""
        self._cancelled.set()
        with self._lock:
            process = self._process
        if process is not None:
            process.cancel_output_wait()

    def stop(self, *, deadline: TimeoutDeadline | None = None) -> None:
        """Signal a starting owner, or retire a running tree until exit or timeout termination."""
        with self._lock:
            starting = self._state is AgentHostState.STARTING
            if starting:
                self._cancelled.set()
        if starting:
            self.cancel_start()
            return
        self._retire(deadline=deadline)

    def contains_process_id(self, process_id: int) -> bool:
        """Whether the process is a member of this controller's agent tree, starting or running.

        A failed check answers ``True``: a process that cannot be shown to be
        outside the tree is treated as the agent.
        """
        with self._lock:
            process = self._process
        if process is None:
            return False
        try:
            return process.contains_process_id(process_id)
        except Exception:
            return True

    def _read_ready_line(self, process: AgentProcess, deadline: TimeoutDeadline) -> bytes:
        try:
            return process.read_output_line(limit=READY_LINE_MAX_BYTES, timeout=deadline.remaining_seconds())
        except InterruptedError as error:
            raise AgentHostError(AgentHostRefusal.CANCELLED) from error
        except TimeoutError as error:
            raise AgentHostError(AgentHostRefusal.TIMEOUT) from error
        except (EOFError, OSError) as error:
            if self._cancelled.is_set():
                raise AgentHostError(AgentHostRefusal.CANCELLED) from error
            raise _ended_before_ready(process, AgentHostRefusal.NOT_READY, observe=EXIT_OBSERVATION_SECONDS) from error

    def _start(self, deadline: TimeoutDeadline) -> AgentReady:
        started = time.monotonic()
        if self._cancelled.is_set():
            raise AgentHostError(AgentHostRefusal.CANCELLED)
        # The hosted gateway imports before waiting for its credential frame.
        # Start that work beside credential resolution. It cannot read stores,
        # bind a listener or serve until the frame arrives; a resolution failure
        # retires this owned tree through start()'s existing failure path.
        try:
            process = self._launcher.launch(
                executable=self._launch.executable,
                arguments=self._launch.arguments,
                directory=self._launch.directory,
                environment=self._launch.environment,
            )
        except AgentHostError:
            raise
        except Exception as error:
            raise AgentHostError(AgentHostRefusal.LAUNCH_FAILED) from error
        with self._lock:
            self._process = process
        if self._cancelled.is_set():
            raise AgentHostError(AgentHostRefusal.CANCELLED)
        spawned = time.monotonic()
        resolved = self._credentials.resolve_for_agent(deadline=deadline)
        credentials_ready = time.monotonic()
        frame = _resolved_credential_frame(resolved)
        try:
            frame_built = time.monotonic()
            if self._cancelled.is_set():
                raise AgentHostError(AgentHostRefusal.CANCELLED)
            try:
                process.write_input(frame)
                framed = time.monotonic()
            except OSError as error:
                raise _ended_before_ready(
                    process, AgentHostRefusal.LAUNCH_FAILED, observe=EXIT_OBSERVATION_SECONDS
                ) from error
        finally:
            wipe(frame)
        line = self._read_ready_line(process, deadline)
        if self._cancelled.is_set():
            raise AgentHostError(AgentHostRefusal.CANCELLED)
        ready = _ready_from_line(line, resolved.generations)
        _LOGGER.debug(
            "agent gateway timing process_spawn_seconds=%.3f access_setup_seconds=%.3f frame_build_seconds=%.3f "
            "frame_write_seconds=%.3f ready_wait_seconds=%.3f total_seconds=%.3f",
            spawned - started,
            credentials_ready - spawned,
            frame_built - credentials_ready,
            framed - frame_built,
            time.monotonic() - framed,
            time.monotonic() - started,
        )
        return ready

    def _retire(self, *, deadline: TimeoutDeadline | None = None, timeout: bool = False) -> None:
        with self._lock:
            process = self._process
            self._process = None
            self._ready = None
            self._state = AgentHostState.STOPPING if process is not None else AgentHostState.DETACHED
        if process is None:
            return
        if deadline is None:
            deadline = self._launch.timeout_policy.deadline()
        signalled = time.monotonic()
        ended_by = "unobserved"
        stopped = signalled
        try:
            with contextlib.suppress(OSError):
                process.close_input()
            # Wait for completion or the last-resort timeout, then end the whole
            # tree: an exited agent can leave descendants running.
            ended_by = "timeout" if timeout else self._await_stop(process, deadline)
            stopped = time.monotonic()
            process.terminate(timeout=self._launch.termination_timeout_seconds)
        except BaseException:
            failed = time.monotonic()
            _RETIREMENT_LOGGER.warning(
                "agent tree not retired: stop %s after %.3f s, termination unconfirmed after %.3f s",
                ended_by,
                stopped - signalled,
                failed - stopped,
            )
            with self._lock:
                self._process = process
                self._state = AgentHostState.STOPPING
            raise
        else:
            ended = time.monotonic()
            _RETIREMENT_LOGGER.info(
                "agent tree retired: stop %s after %.3f s, tree ended %.3f s later, %.3f s in all",
                ended_by,
                stopped - signalled,
                ended - stopped,
                ended - signalled,
            )
            with self._lock:
                self._state = AgentHostState.DETACHED

    def _await_stop(self, process: AgentProcess, deadline: TimeoutDeadline) -> str:
        """Wait for the agent to exit; say how the wait ended.

        Exit is the completion signal. Only the central timeout can
        end an unresponsive tree; lack of CPU or I/O activity is not failure.
        """
        try:
            if process.wait(timeout=deadline.remaining_seconds()) is not None:
                return "exited"
        except OrchestrationTimeoutError:
            pass
        return "timeout"


def _ended_before_ready(process: AgentProcess, refusal: AgentHostRefusal, *, observe: float) -> AgentHostError:
    """The refusal for a tree that gave no ready line: the native host's own when it exited that way.

    The host refuses a launch that breaks the image's launch profile before
    Python starts, by its reserved exit status and one standard-error line.
    Reading them is diagnosis only: every failure before the ready line is a
    typed refusal whether or not either is found.
    """
    try:
        status = process.wait(timeout=observe)
    except Exception:
        return AgentHostError(refusal)
    if status != NATIVE_HOST_LAUNCH_PROFILE_REFUSED_EXIT_CODE:
        return AgentHostError(refusal)
    try:
        tail = process.settled_standard_error(timeout=STANDARD_ERROR_SETTLE_SECONDS)
    except Exception:
        tail = b""
    native = native_launch_refusal_from(tail)
    # The host writes the name concerned, never its value; the line is read as a closed code and a plain name only.
    _LOGGER.warning(
        "agent launch refused by the native host exit=%d native_refusal=%s subject=%s",
        status,
        "unrecognized" if native.code is None else native.code.value,
        "unrecognized" if native.subject is None else native.subject,
    )
    return AgentHostError(AgentHostRefusal.LAUNCH_PROFILE_REFUSED, native_refusal=native)


def _ready_from_line(line: bytes, generations: AgentGenerations) -> AgentReady:
    try:
        document = json.loads(line)
    except (ValueError, UnicodeDecodeError) as error:
        raise AgentHostError(AgentHostRefusal.NOT_READY) from error
    try:
        ready = _ReadyLine.model_validate(document)
    except ValidationError:
        try:
            refusal = _RefusalLine.model_validate(document)
        except ValidationError as error:
            raise AgentHostError(AgentHostRefusal.NOT_READY) from error
        raise AgentHostError(AgentHostRefusal.AGENT_REFUSED, agent_code=refusal.code) from None
    return AgentReady(
        generations=generations,
        gateway_port=ready.gateway_port,
        agent_version=ready.agent_version,
        hosting_contract=ready.hosting_contract,
    )


def _resolved_credential_frame(resolved: ResolvedAgentCredentials) -> bytearray:
    try:
        return build_credential_frame(
            resolved.credentials, gateway_bearer=resolved.gateway_bearer, host_token=resolved.host_token
        )
    except CredentialFrameError as error:
        raise AgentHostError(AgentHostRefusal.CREDENTIALS_INVALID) from error
    finally:
        for credential in resolved.credentials.values():
            wipe(credential.secret)
        if resolved.gateway_bearer is not None:
            wipe(resolved.gateway_bearer)
        if resolved.host_token is not None:
            wipe(resolved.host_token)
