"""The keep-green rungs on a verified native package: the bundled agent's tool server and the stdio key door.

Service-tree admission exists only in a runtime started from a package, whose
service descriptors name the agent service. The session here starts that
package's runtime on a marked development root, a synthetic signed-in
profile, a held person session and the agent service admitted under it, as
the desktop host does, with the stand-in model server listening where Cadrumo
points the local llama.cpp lane. K1 first starts the packaged tool server
outside the tree, which must be refused, then begins one run on that lane
through the gateway: the bundled agent mounts the same tool server and calls
its status tool. While the turn is held open the probe reads the person's
session inventory and the tool server's ancestry itself; once the tool server
has ended it reads the inventory again. The agent's relayed tool result is secondary
evidence only. K3 issues a key as the person does and launches the stdio key
door with it; once the door entry no longer takes a key, the same launch must
be refused instead.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
import time
from collections.abc import Callable, Generator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol
from uuid import UUID, uuid4

import anyio
import httpx2
import psutil
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

from cadrumo.core.config_runtime_fields import LLAMA_SERVER_ADDRESS
from cadrumo_agent_service.installed_client import SERVICE_ID
from cadrumo_agent_service.providers.domain.record import LocalEngine
from cadrumo_runtime.application.development_root import mark_development_root
from dev.desktop_agent_live.disposable_root import create_root, remove_root, temporary_parent
from dev.packaging.command_execution import run_command
from dev.paths import REPO_ROOT
from dev.runtime_lifecycle import agent_key_proposal
from dev.runtime_lifecycle.agent_service_session import (
    close_holder,
    logout_profile,
    require_runtime_stopped,
    validate_agent_event,
    validate_service_lease,
    validate_service_ready,
)
from dev.runtime_lifecycle.caller_owned_root import (
    AcceptanceError,
    Programs,
    caller_owned_runtime,
    consumer_environment,
)
from dev.runtime_lifecycle.package_copy import CheckoutComparison, compare_with_checkout, verify_package
from dev.runtime_lifecycle.packaged_service_process import PackagedServiceProcess, package_default_engine
from dev.runtime_lifecycle.proof_support import Profile, create_profile, identify_profile, login_profile, state_taxpayer

from .catalogue import Rung
from .evaluation import CheckOutcome, DriverMissingError, LadderCheckError, PartMissingError, RungCheck
from .stand_in_model_server import MODEL_ID, ModelRecord, model_server
from .tree_judgement import held_status, origin_sub_check, relayed_admission, tree_session
from .verdicts import RungState

SOURCE_ROOT: Final = REPO_ROOT / "src"
"""The checkout's source tree a package is compared with."""
STAND_IN_PART: Final = "harness.stand-in-model-server"
"""The harness part K1 drives the product through; named missing once the agent no longer accepts it."""
_LANE: Final = ("llamacpp", "api")
_MOUNT_SECONDS: Final = 180.0
_STATUS_SECONDS: Final = 90.0
_KEY_SECONDS: Final = 150.0
_END_SECONDS: Final = 90.0
_RUN_MESSAGE: Final = "Call the status tool of the cadrumo tool server once."
OUTSIDE_ADMITTED: Final = "a tool server started outside the service tree was admitted"


@dataclass(frozen=True, slots=True)
class PackageInput:
    """A verified package and whether its first-party modules equal the checkout's."""

    root: Path
    manifest_digest: str
    matches_checkout: bool
    differing_modules: int


def read_package(root: Path) -> PackageInput:
    """Verify ``root`` against its own manifest and compare its first-party modules with the checkout."""
    identity = verify_package(root.resolve(strict=True))
    comparison: CheckoutComparison = compare_with_checkout(Path(identity.root), SOURCE_ROOT)
    differing = len(comparison.differing) + len(comparison.only_in_package) + len(comparison.only_in_checkout)
    return PackageInput(Path(identity.root), identity.manifest_digest, differing == 0, differing)


def _descriptors(package: Path) -> list[dict[str, Any]]:
    document: object = json.loads((package / "data" / "service-descriptors.json").read_text(encoding="utf-8"))
    return [item for item in document if isinstance(item, dict)] if isinstance(document, list) else []


def package_missing_parts(package: Path) -> dict[str, tuple[str, ...]]:
    """Return, per keep-green rung, the parts the package does not show."""
    agent = next((item for item in _descriptors(package) if item.get("service_id") == SERVICE_ID), None)
    service_missing = () if agent is not None else ("package.agent-service",)
    engine_missing = () if package_default_engine(package) is LocalEngine.LLAMACPP else ("package.llama-server",)
    console = agent is not None and any(
        re.search(r"(?i)attribution|console", name) and bool(value) for name, value in agent.items()
    )
    return {
        "inside.bundled-agent": (*service_missing, *engine_missing),
        "inside.console": (*service_missing, *(() if console else ("package.console-helper",))),
        "legacy.stdio-key": (),
    }


async def _stdio_status(
    command: Path, arguments: list[str], environment: Mapping[str, str], cwd: Path
) -> dict[str, Any]:
    parameters = StdioServerParameters(command=str(command), args=arguments, env=dict(environment), cwd=cwd)
    with anyio.fail_after(_STATUS_SECONDS):
        async with Client(parameters, mode="legacy") as client:
            result = await client.call_tool("status", {})
    return result.structured_content if isinstance(result.structured_content, dict) else {}


class PersonHolder(Protocol):
    """The held person session: one correlated command at a time."""

    def command(self, action: str, **fields: Any) -> dict[str, Any]:
        """Submit one command and return its correlated reply."""
        ...


@dataclass(slots=True)
class ServiceTree:
    """The package's runtime, the signed-in profile, the held session and the admitted agent service."""

    package: Path
    programs: Programs
    run_directory: Path
    root: Path
    environment: dict[str, str]
    profile: Profile
    service_image: Path
    agent_event: dict[str, Any]
    admin_port: int
    admin_bearer: bytearray
    holder: PersonHolder
    gateway_bearer: bytearray
    model: ModelRecord | None
    """The stand-in model server, or ``None`` when another program holds its address."""


@contextmanager
def service_tree(package: Path, run_directory: Path) -> Generator[ServiceTree]:
    """Start the package's runtime, sign a synthetic profile in, hold it and admit the agent service."""
    if sys.platform != "win32":
        raise DriverMissingError("a held person session on this system")
    from dev.runtime_lifecycle.windows_holder import WindowsRuntimeSessionHolder

    programs = Programs.of(package)
    parent = temporary_parent(os.environ)
    root = create_root(parent)
    with ExitStack() as cleanup:
        cleanup.callback(_remove_disposable_root, root, parent)
        mark_development_root(root)
        run_directory.mkdir(parents=True, exist_ok=True)
        model = _stand_in_model(cleanup)
        environment = consumer_environment(root)
        environment["CADRUMO_LOG_STDERR_LEVEL"] = "WARNING"
        runtime = cleanup.enter_context(caller_owned_runtime(programs, environment, run_directory / "runtime.log"))
        cleanup.callback(require_runtime_stopped, runtime)
        if runtime.ready().get("kind") != "runtime_ready":
            raise AcceptanceError("the package runtime did not announce readiness")
        profile = create_profile(programs, environment, "ladder-tree")
        if login_profile(programs, environment, profile):
            cleanup.callback(logout_profile, programs, environment)
        profile = identify_profile(programs, environment, profile)
        state_taxpayer(programs, environment, profile)
        if profile.profile_id is None:
            raise AcceptanceError("the created profile has no identity")
        holder = WindowsRuntimeSessionHolder(
            programs.runtime,
            profile_id=profile.profile_id,
            environment=environment,
            password=bytearray(profile.password, "utf-8"),
            frontend="cli",
        )
        cleanup.callback(close_holder, holder)
        service_image = (package / "bin" / "cadrumo-agent-service.exe").resolve(strict=True)
        bearer = bytearray(secrets.token_urlsafe(48), "ascii")
        gateway_bearer = bytearray(secrets.token_urlsafe(48), "ascii")
        kept_admin, kept_gateway = bytearray(bearer), bytearray(gateway_bearer)
        for kept in (kept_admin, kept_gateway):
            cleanup.callback(kept.__setitem__, slice(None), bytes(len(kept)))
        service = PackagedServiceProcess(
            service_image,
            profile_id=profile.profile_id,
            environment=environment,
            directory=root,
            bearer=bearer,
            gateway_bearer=gateway_bearer,
            local_engine_default=package_default_engine(package),
        )
        cleanup.callback(service.close)
        ready = service.event()
        validate_service_ready(ready, holder, profile)
        admission = holder.command(
            "service_admission", recipient_connection_id=ready["connection_id"], service_id=SERVICE_ID
        )
        validate_service_lease(admission, holder, ready, profile)
        agent_event = service.event()
        validate_agent_event(agent_event)
        yield ServiceTree(
            package,
            programs,
            run_directory,
            root,
            environment,
            profile,
            service_image,
            agent_event,
            ready["admin_port"],
            kept_admin,
            holder,
            kept_gateway,
            model,
        )


def _stand_in_model(cleanup: ExitStack) -> ModelRecord | None:
    """Serve the stand-in model where Cadrumo points the llama.cpp lane, or ``None`` when that address is taken."""
    host, _, port = LLAMA_SERVER_ADDRESS.rpartition(":")
    try:
        model = cleanup.enter_context(model_server(host, int(port)))
    except OSError:
        return None
    model.holding = True
    return model


def _remove_disposable_root(root: Path, parent: Path) -> None:
    left = remove_root(root, parent)
    if left:
        raise AcceptanceError(f"{len(left)} paths of the disposable root could not be removed")


def _service_process(image: Path) -> psutil.Process:
    found: list[psutil.Process] = [item for item in psutil.Process().children() if _image(item) == image]
    if len(found) != 1:
        raise LadderCheckError("the agent service is not exactly one child of the probe")
    return found[0]


def _image(process: psutil.Process) -> Path | None:
    try:
        return Path(process.exe()).resolve()
    except (psutil.Error, OSError):
        return None


def mounts_in_tree(tool_server: Path, service: psutil.Process) -> list[psutil.Process]:
    """Return the live tool-server processes whose ancestry, read here, reaches the service."""
    mounts: list[psutil.Process] = []
    for process in psutil.process_iter():
        if _image(process) != tool_server:
            continue
        try:
            if any(
                parent.pid == service.pid and parent.create_time() == service.create_time()
                for parent in process.parents()
            ):
                mounts.append(process)
        except psutil.Error:
            continue
    return mounts


def _begin_run(tree: ServiceTree) -> int:
    provider, transport = _LANE
    port = tree.agent_event["gateway_port"]
    body = {
        "run_id": uuid4().hex,
        "message": _RUN_MESSAGE,
        "agent": {
            "provider": provider,
            "transport": transport,
            "model": MODEL_ID,
            "workspace_root": tree.agent_event["workspace_root"],
        },
    }
    authorization = "Bearer " + bytes(tree.gateway_bearer).decode("ascii")
    with httpx2.Client(timeout=90, follow_redirects=False) as client:
        response = client.post(f"http://127.0.0.1:{port}/v1/runs", json=body, headers={"Authorization": authorization})
    return response.status_code


def person_sessions(tree: ServiceTree) -> list[dict[str, Any]]:
    """Read the person's session inventory of the profile through the runtime's own command."""
    result = run_command(
        [str(tree.programs.runtime), "--format", "json", "config", "profile", "sessions"],
        cwd=tree.root,
        environment=tree.environment,
        input_text="",
        timeout_seconds=_STATUS_SECONDS,
        errors="replace",
    )
    try:
        document = json.loads(result.stdout)
    except ValueError as error:
        raise LadderCheckError("the person's session inventory could not be read") from error
    body = document.get("result") if isinstance(document, dict) else None
    sessions = body.get("sessions") if isinstance(body, dict) else None
    if result.returncode != 0 or not isinstance(sessions, list) or document.get("active_profile") != tree.profile.name:
        raise LadderCheckError("the person's session inventory could not be read")
    return [item for item in sessions if isinstance(item, dict)]


def _ended(process: psutil.Process) -> bool:
    try:
        process.wait(timeout=_END_SECONDS)
    except psutil.TimeoutExpired:
        return False
    except psutil.Error:
        return True
    return True


class ServiceTreeRun:
    """Start the package's service tree once, for the keep-green rungs that reach it."""

    def __init__(self, package: PackageInput, run_directory: Path) -> None:
        """Keep the package and run directory; nothing starts until a reachable rung asks."""
        self.package = package
        self.run_directory = run_directory
        self._resources = ExitStack()
        self._tree: ServiceTree | None = None

    def tree(self) -> ServiceTree:
        """Return the started tree."""
        if self._tree is None:
            self._tree = self._resources.enter_context(service_tree(self.package.root, self.run_directory / "tree"))
        return self._tree

    def close(self) -> None:
        """End the service, the held session and the runtime."""
        self._resources.close()


def _inside_bundled_agent(run: ServiceTreeRun) -> RungCheck:
    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        tree = run.tree()
        model = tree.model
        if model is None:
            raise LadderCheckError("another program holds the local model server's address")
        if tree.agent_event.get("event") != "agent_ready":
            raise LadderCheckError(f"the agent did not start: {tree.agent_event.get('code')}")
        service = _service_process(tree.service_image)
        outside = anyio.run(
            _stdio_status, tree.programs.mcp, ["--surface", "full"], tree.environment, tree.run_directory
        )
        if held_status(outside) is not None:
            raise LadderCheckError(OUTSIDE_ADMITTED)
        before = person_sessions(tree)
        if _begin_run(tree) != 201 or not model.result_seen.wait(_MOUNT_SECONDS):
            if not any(item.get("path") == "/v1/chat/completions" for item in model.requests):
                raise PartMissingError(STAND_IN_PART)
            raise LadderCheckError("the bundled agent called no status tool of a mounted tool server")
        try:
            mounts = mounts_in_tree(tree.programs.mcp, service)
            if len(mounts) != 1:
                raise LadderCheckError(f"{len(mounts)} tool servers descend from the service tree")
            session = tree_session(before, person_sessions(tree))
        finally:
            model.release.set()
        if not _ended(mounts[0]):
            raise LadderCheckError("the tool server did not end with its run")
        after = person_sessions(tree)
        if any(item.get("session_id") == session.get("session_id") for item in after):
            raise LadderCheckError("the tool server's session outlived the tool server")
        if len(after) != len(before):
            raise LadderCheckError("the person's session count did not return to its starting value")
        sub_checks = {"session-origin": origin_sub_check(session)} if "session-origin" in reachable else {}
        return CheckOutcome(
            RungState.PASSED,
            "refused outside the tree; a session under the service's appeared for the tree's one tool server "
            f"and ended with it; relayed status: {relayed_admission(model.status_results)}",
            sub_checks,
        )

    return check


def _issue_legacy_key(tree: ServiceTree) -> UUID:
    if tree.profile.profile_id is None:
        raise AcceptanceError("the profile has no identity")
    python = (tree.package / "python.exe").resolve(strict=True)
    control = tree.run_directory / f"key-request-{uuid4().hex}.json"

    def request() -> str:
        result = run_command(
            [
                str(python),
                "-I",
                str(Path(__file__).with_name("key_requester.py")),
                str(tree.profile.profile_id),
                str(control),
                str(Path(agent_key_proposal.__file__).resolve(strict=True)),
            ],
            cwd=tree.root,
            environment=tree.environment,
            timeout_seconds=_KEY_SECONDS,
            errors="replace",
        )
        if result.returncode != 0:
            raise LadderCheckError("the legacy key request failed")
        return result.stdout

    with ThreadPoolExecutor(max_workers=1) as pool:
        requested = pool.submit(request)
        _attend_until(tree, control, _requester_process, requested.done)
        if not control.is_file():
            requested.result(timeout=_KEY_SECONDS)
            raise LadderCheckError("the legacy key request published no receipt")
        receipt = json.loads(control.read_text(encoding="utf-8"))["receipt"]
        refusal = _approve(tree, receipt)
        if refusal is not None:
            raise LadderCheckError(f"the person's approval of the legacy key was refused: {refusal}")
        output = requested.result(timeout=_KEY_SECONDS)
    control.unlink(missing_ok=True)
    return UUID(json.loads(output.strip().splitlines()[-1])["credential_reference"])


def _requester_process(process_id: int) -> bool:
    """Say whether ``process_id`` is this probe's own key requester, read from the process table."""
    try:
        process = psutil.Process(process_id)
        launched = any(parent.pid == psutil.Process().pid for parent in process.parents())
        return launched and any(Path(item).name == "key_requester.py" for item in process.cmdline())
    except psutil.Error:
        return False


def _attend_until(tree: ServiceTree, published: Path, owned: Callable[[int], bool], ended: Callable[[], bool]) -> None:
    """Answer the person's attendance ask of the probe's own client until ``published`` appears.

    An outside client of a held profile waits for the person's attendance; the
    person approves only the ask whose process the probe itself started.
    """
    deadline = time.monotonic() + _KEY_SECONDS
    while not published.is_file() and not ended() and time.monotonic() < deadline:
        inventory = tree.holder.command("attendance_inventory")
        candidates = inventory.get("candidates")
        for candidate in candidates if isinstance(candidates, list) else ():
            if not isinstance(candidate, dict):
                continue
            process_id, attendance_id = candidate.get("process_id"), candidate.get("attendance_id")
            if type(process_id) is int and isinstance(attendance_id, str) and owned(process_id):
                decided = tree.holder.command("attendance_decision", attendance_id=attendance_id, approve=True)
                if decided.get("kind") != "attendance_decided" or decided.get("approved") is not True:
                    raise LadderCheckError("the person's attendance decision was not recorded")
        time.sleep(0.5)


def _approve(tree: ServiceTree, receipt: Mapping[str, Any]) -> str | None:
    """Approve the exact request as the person; return the refusal's registered code, or ``None``."""
    result = run_command(
        [
            str(tree.programs.runtime),
            "--format",
            "json",
            "config",
            "profile",
            "automation",
            "approve",
            str(receipt["request_id"]),
            "--review-digest",
            str(receipt["review_digest"]),
            "--secrets-stdin",
        ],
        cwd=tree.root,
        environment=tree.environment,
        input_text=json.dumps({"passphrase": tree.profile.password}),
        timeout_seconds=_KEY_SECONDS,
        errors="replace",
    )
    if result.returncode == 0:
        return None
    try:
        envelope = json.loads(result.stdout or result.stderr)
    except ValueError:
        return f"exit {result.returncode}"
    error = envelope.get("error") if isinstance(envelope, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return str(code) if code is not None else f"exit {result.returncode}"


def _forget_legacy_key(tree: ServiceTree, reference: UUID) -> None:
    script = (
        "import sys\n"
        "from cadrumo.adapters.persistence.storage.custody.automation_native_identity import CLIENT_NAMESPACE\n"
        "from cadrumo.adapters.persistence.storage.custody.automation_store_composition import "
        "installed_automation_secret_store\n"
        "installed_automation_secret_store().delete(CLIENT_NAMESPACE, sys.argv[1])\n"
    )
    result = run_command(
        [str((tree.package / "python.exe").resolve(strict=True)), "-I", "-c", script, str(reference)],
        cwd=tree.root,
        environment=tree.environment,
        timeout_seconds=60,
        errors="replace",
    )
    if result.returncode != 0:
        raise LadderCheckError("the legacy key's native credential was not removed")


def _legacy_stdio_key(run: ServiceTreeRun) -> RungCheck:
    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        tree = run.tree()
        door_help = run_command([str(tree.programs.mcp), "--help"], cwd=tree.root, errors="replace").stdout
        arguments = ["--profile-id", str(tree.profile.profile_id)]
        if "--credential-reference" not in door_help:
            refused = run_command(
                [str(tree.programs.mcp), *arguments, "--credential-reference", str(uuid4())],
                cwd=tree.root,
                environment=tree.environment,
                timeout_seconds=60,
                errors="replace",
            )
            if refused.returncode == 0:
                raise LadderCheckError("the stdio key launch was not refused")
            return CheckOutcome(RungState.PASSED, "inverted: the stdio key launch is refused")
        before = len(person_sessions(tree))
        reference = _issue_legacy_key(tree)
        try:
            content = anyio.run(
                _stdio_status,
                tree.programs.mcp,
                [*arguments, "--credential-reference", str(reference)],
                tree.environment,
                tree.run_directory,
            )
        finally:
            _forget_legacy_key(tree, reference)
        held = held_status(content)
        if held is None or held.get("profile_id") != str(tree.profile.profile_id):
            raise LadderCheckError("the stdio key door did not admit its key")
        if len(person_sessions(tree)) != before:
            raise LadderCheckError("the person's session count did not return to its starting value")
        return CheckOutcome(RungState.PASSED, "the stdio key door admits its key")

    return check


def _inside_console(run: ServiceTreeRun) -> RungCheck:
    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        run.tree()
        raise DriverMissingError("a tool server started in the profile console")

    return check


def service_tree_checks(run: ServiceTreeRun) -> dict[str, RungCheck]:
    """Return the keep-green rungs' checks, sharing one service tree."""
    return {
        "inside.bundled-agent": _inside_bundled_agent(run),
        "inside.console": _inside_console(run),
        "legacy.stdio-key": _legacy_stdio_key(run),
    }
