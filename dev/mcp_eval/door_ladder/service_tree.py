"""The keep-green rungs on a verified native package: the bundled agent's tool server and the stdio key door.

Service-tree admission exists only in a runtime started from a package, whose
service descriptors name the agent service. The session here starts that
package's runtime on a marked development root, a synthetic signed-in
profile, a held person session and the agent service admitted under it, as
the desktop host does, with the stand-in provider in the directory admitted
for external programs and the gateway bearer the starter minted. K1 begins
one run through the gateway, reads the raw status reply of the tool server
the bundled agent mounted, reads that server's ancestry itself, and starts the
same tool server outside the tree, which must be refused. K3 issues a key as
the person does and launches the stdio key door with it; once the door entry
no longer takes a key, the same launch must be refused instead.
"""

from __future__ import annotations

import json
import re
import secrets
import sys
import time
from collections.abc import Generator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final
from uuid import UUID, uuid4

import anyio
import httpx2
import psutil
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

from cadrumo_agent_service.installed_client import SERVICE_ID
from cadrumo_runtime.application.development_root import mark_development_root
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
from .evaluation import CheckOutcome, DriverMissingError, LadderCheckError, RungCheck
from .stand_in_launcher import place_stand_in
from .verdicts import RungState

SOURCE_ROOT: Final = REPO_ROOT / "src"
"""The checkout's source tree a package is compared with."""
STAND_IN_PROGRAM: Final = "claude"
"""The provider program the stand-in replaces; its lane is the one the run begins."""
_MOUNT_SECONDS: Final = 180.0
_STATUS_SECONDS: Final = 90.0
_KEY_SECONDS: Final = 150.0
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
    console = agent is not None and any(
        re.search(r"(?i)attribution|console", name) and bool(value) for name, value in agent.items()
    )
    return {
        "inside.bundled-agent": service_missing,
        "inside.console": (*service_missing, *(() if console else ("package.console-helper",))),
        "legacy.stdio-key": (),
    }


def _held_status(content: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Return the held session a status reply shows, or ``None`` when it shows no admission."""
    if content.get("authenticated") is True and isinstance(content.get("profile_id"), str):
        return content
    held = content.get("status")
    return held if isinstance(held, dict) and isinstance(held.get("session_id"), str) else None


async def _stdio_status(
    command: Path, arguments: list[str], environment: Mapping[str, str], cwd: Path
) -> dict[str, Any]:
    parameters = StdioServerParameters(command=str(command), args=arguments, env=dict(environment), cwd=cwd)
    with anyio.fail_after(_STATUS_SECONDS):
        async with Client(parameters, mode="legacy") as client:
            result = await client.call_tool("status", {})
    return result.structured_content if isinstance(result.structured_content, dict) else {}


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
    gateway_bearer: bytearray
    stand_in_records: Path


@contextmanager
def service_tree(package: Path, run_directory: Path) -> Generator[ServiceTree]:
    """Start the package's runtime, sign a synthetic profile in, hold it and admit the agent service."""
    if sys.platform != "win32":
        raise DriverMissingError("a held person session on this system")
    from dev.runtime_lifecycle.windows_holder import WindowsRuntimeSessionHolder

    programs = Programs.of(package)
    root = run_directory / "storage"
    root.mkdir(parents=True)
    mark_development_root(root)
    stand_in_records = run_directory / "stand-in" / "records"
    stand_in = place_stand_in(run_directory / "stand-in" / "bin", STAND_IN_PROGRAM, stand_in_records)
    environment = consumer_environment(root)
    environment["CADRUMO_LOG_STDERR_LEVEL"] = "WARNING"
    environment["CADRUMO_EXTERNAL_BIN_DIRS"] = str(stand_in.parent)
    with ExitStack() as cleanup:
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
            kept_gateway,
            stand_in_records,
        )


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


def _gateway_lane(catalog: object, provider: str) -> tuple[str, str] | None:
    """Find the stand-in's lane in a catalog read: its transport and first model, as served."""
    if isinstance(catalog, dict):
        transport = catalog.get("transport")
        if catalog.get("provider") == provider and isinstance(transport, str):
            models = catalog.get("models")
            first = models[0] if isinstance(models, list) and models else None
            model = first.get("id") if isinstance(first, dict) else first
            if isinstance(model, str):
                return str(transport), str(model)
        values: list[object] = list(catalog.values())
    elif isinstance(catalog, list):
        values = list(catalog)
    else:
        return None
    for value in values:
        found = _gateway_lane(value, provider)
        if found is not None:
            return found
    return None


def _begin_run(tree: ServiceTree, transport: str, model: str) -> int:
    port = tree.agent_event["gateway_port"]
    body = {
        "run_id": uuid4().hex,
        "message": _RUN_MESSAGE,
        "agent": {
            "provider": STAND_IN_PROGRAM,
            "transport": transport,
            "model": model,
            "workspace_root": tree.agent_event["workspace_root"],
        },
    }
    authorization = "Bearer " + bytes(tree.gateway_bearer).decode("ascii")
    with httpx2.Client(timeout=60, follow_redirects=False) as client:
        response = client.post(f"http://127.0.0.1:{port}/v1/runs", json=body, headers={"Authorization": authorization})
    return response.status_code


def _wait_for(path: Path, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.is_file():
            return True
        time.sleep(0.5)
    return False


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
        if tree.agent_event.get("event") != "agent_ready":
            raise LadderCheckError(f"the agent did not start: {tree.agent_event.get('code')}")
        service = _service_process(tree.service_image)
        status_code = _begin_mount(tree)
        record = tree.stand_in_records / "mount-status.json"
        if not _wait_for(record, _MOUNT_SECONDS):
            raise LadderCheckError(f"the bundled agent mounted no tool server (run start answered {status_code})")
        try:
            mounts = mounts_in_tree(tree.programs.mcp, service)
            if len(mounts) != 1:
                raise LadderCheckError(f"{len(mounts)} tool servers descend from the service tree")
            reply = json.loads(record.read_text(encoding="utf-8")).get("status_reply")
            result = reply.get("result") if isinstance(reply, dict) else None
            content = result.get("structuredContent") if isinstance(result, dict) else None
            held = _held_status(content) if isinstance(content, dict) else None
            if held is None or not isinstance(result, dict) or result.get("isError") is True:
                raise LadderCheckError("the tool server inside the service tree was not admitted")
            if held.get("profile_id") != str(tree.profile.profile_id):
                raise LadderCheckError("the tool server inside the tree was admitted for another profile")
        finally:
            (tree.stand_in_records / "release").touch()
        outside = anyio.run(
            _stdio_status, tree.programs.mcp, ["--surface", "full"], tree.environment, tree.run_directory
        )
        if _held_status(outside) is not None:
            raise LadderCheckError(OUTSIDE_ADMITTED)
        return CheckOutcome(RungState.PASSED, "admitted inside the tree with the door absent; refused outside it")

    return check


def _begin_mount(tree: ServiceTree) -> int:
    from dev.runtime_lifecycle.service_admin_channel import service_admin

    catalog = service_admin(tree.admin_bearer, tree.admin_port, "catalog")
    lane = _gateway_lane(catalog, STAND_IN_PROGRAM)
    if lane is None:
        raise DriverMissingError("a lane for the stand-in provider in the service catalog")
    return _begin_run(tree, *lane)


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
        if not _wait_for(control, _KEY_SECONDS):
            raise LadderCheckError("the legacy key request published no receipt")
        receipt = json.loads(control.read_text(encoding="utf-8"))["receipt"]
        if _approve(tree, receipt) != 0:
            raise LadderCheckError("the person's approval of the legacy key was refused")
        output = requested.result(timeout=_KEY_SECONDS)
    control.unlink(missing_ok=True)
    return UUID(json.loads(output.strip().splitlines()[-1])["credential_reference"])


def _approve(tree: ServiceTree, receipt: Mapping[str, Any]) -> int:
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
        input_text=json.dumps({"password": tree.profile.password}),
        timeout_seconds=_KEY_SECONDS,
        errors="replace",
    )
    return result.returncode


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
        held = _held_status(content)
        if held is None or held.get("profile_id") != str(tree.profile.profile_id):
            raise LadderCheckError("the stdio key door did not admit its key")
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
