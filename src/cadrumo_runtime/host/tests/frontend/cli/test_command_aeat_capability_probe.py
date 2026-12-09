"""A command that reaches AEAT declares the ``aeat`` capability.

Profile-bound runtime admission protects private AEAT operations: reading AEAT
for the wrong taxpayer is a confidentiality breach even when nothing local
changes. A command that reaches AEAT without declaring its capability would
escape the CLI's capability policy, so this probe drives every runnable
command in the AEAT and runtime CLIs that does not declare ``aeat`` but may leave the host (``network``) or
belongs to the ``config auth`` family, which reads the configured AEAT
credentials, through its owning CLI under the offline seal, and fails naming each
one that reaches for AEAT.

Detection signal
----------------
Three in-process observations, any one of which is an AEAT contact:

* a host the sealed run tried to resolve or connect to that is AEAT's own or
  the Cl@ve identity provider AEAT delegates to, classified by
  ``core.remote_authority``;
* an import of a Sede client module executed by the command's own handler,
  which catches a handler that lazily imports the client before refusing for
  want of a session (a composition root that merely binds the client into a
  port registry is wiring, not a read, and is not counted); and
* the start of any function defined in a Sede client module.

The Sede client modules are declared, and a test holds the declaration to the
source tree: every module under ``adapters/outbound/aeat`` that defines or
names ``default_browser_session_factory``, the one factory every AEAT browser
session is built from, must be declared, and nothing else may be.

Every run carries a synthetic, self-signed certificate naming the seeded
taxpayer, configured through settings. Without it a session-gated flow refuses
at credential loading, before it builds a Sede session, and shows none of the
three signals; with it the flow reaches the Sede client and stops at the sealed
browser launch. What remains out of reach is a command whose arguments or prior
local state the synthetic run cannot satisfy. The positive controls prove the
instrument fires on real AEAT commands, and the teeth test proves it flags an
undeclared one.
"""

from __future__ import annotations

import ast
import dis
import importlib
import importlib.util
import inspect
import json
import os
import socket
import sys
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from functools import cache
from pathlib import Path
from types import CodeType, FunctionType, ModuleType
from typing import IO, Final

import pytest
from click.testing import CliRunner

import cadrumo
from cadrumo.application.live.notification_ports import NotificationsSnapshot, NotificationType, RemoteNotification
from cadrumo.application.live.notifications import NotificationsService
from cadrumo.core.bucket_pointer import require_active_bucket_id
from cadrumo.core.config import load_settings
from cadrumo.core.external_constants import load_external_constants
from cadrumo.core.period import Period, PeriodKind, accepted_filing_period_codes
from cadrumo.core.remote_authority import canonical_remote_hostname, is_aeat_host, is_sanctioned_gov_idp_host
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo.domain.user_profile.values import UserProfileFact
from cadrumo.entrypoints.cli.command_specs import COMMAND_GRAPH
from cadrumo.entrypoints.live_state_composition import compose_notifications_ports
from cadrumo.tests.offline_seal import OfflineGuard, offline_guard_fixture
from cadrumo_client.commands.compiler import build_command_app
from cadrumo_client.commands.graph import CommandSpecGraph
from cadrumo_client.commands.shared_contracts import (
    BindingState,
    DeferredTarget,
    LazyBinding,
    ResultSchemaSpec,
    SchemaState,
    TranslationKey,
)
from cadrumo_client.commands.spec import CommandSpec, ExecutionPolicySpec, InvocationSpec
from cadrumo_client.commands.tests.command_drive_support import (
    PROBE_PROFILE_TAX_ID,
    command_path,
    free_monitoring_tool,
    handler_code,
    is_runnable,
    synthetic_argv,
)
from cadrumo_client.contracts.command_ports import CommandNodeKind, CommandWriteRoute, ProfileAuthenticationPosture
from cadrumo_runtime.commands.command_targets import resolve_deferred_target

from .....commands.command_specs import RUNTIME_COMMAND_GRAPH
from .....commands.tests.config.runtime_cli import invoke_runtime_cli
from .cli_runner import cadrumo_click_command, invoke_uncached_typer_app, structured_result_channel
from .command_drive_support import seeded_probe_runtime, synthetic_aeat_credentials
from .portable_human_cli_runtime import PortableHumanCliRuntime

__all__ = ["offline_guard_fixture"]

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_SEDE_CLIENT_FACTORY: Final = "default_browser_session_factory"

#: Every AEAT adapter module that defines or names the Sede session factory.
_SEDE_CLIENT_MODULES: Final = (
    "cadrumo.adapters.outbound.aeat.browser.connectivity",
    "cadrumo.adapters.outbound.aeat.browser.factory",
    "cadrumo.adapters.outbound.aeat.browser.sede_view",
    "cadrumo.adapters.outbound.aeat.sede.censal_datos",
    "cadrumo.adapters.outbound.aeat.sede.groi_check",
    "cadrumo.adapters.outbound.aeat.sede.iva_compensation_wallet",
    "cadrumo.adapters.outbound.aeat.sede.nif_iva_check",
    "cadrumo.adapters.outbound.aeat.sede.notifications",
    "cadrumo.adapters.outbound.aeat.verify.contract",
)
_AEAT_ADAPTERS: Final = ("adapters", "outbound", "aeat")

#: Optional parameters a command's own handler requires one of.
_HANDLER_REQUIRED_OPTIONS: Final[dict[str, tuple[str, ...]]] = {}

#: Commands that read their own document from standard input. The profile
#: passphrase reaches them through a descriptor that is a different source, and
#: their standard input is a real, empty pipe.
_STDIN_DOCUMENT_COMMANDS: Final = frozenset(
    {"app_ledger_evidence_add_stream", "app_ledger_import_stream", "app_ledger_invoice_import_stream"}
)

#: The quarterly self-assessment modelo the period-scoped live reads are asked
#: for; any modelo the Sede register holds would do.
_LIVE_MODELO: Final = "303"


@cache
def _filing_year() -> int:
    """The last filing year the published authority authors, a year every live read accepts."""
    with bundled_indexed_authority().operation() as operation:
        return operation.supported_filing_years().horizon


@cache
def _quarterly_period_code() -> str:
    """The first filing-period code the period vocabulary accepts as a quarter."""
    year = _filing_year()
    return next(code for code in accepted_filing_period_codes() if Period.from_year_and_code(year, code).is_quarterly)


#: The annual income-tax modelo a reconcile pull is asked for: a natural-person
#: profile opens its work unit with no further profile facts.
_ANNUAL_MODELO: Final = "100"


@cache
def _annual_period_code() -> str:
    """The filing-period code the period vocabulary classifies as annual."""
    year = _filing_year()
    return next(
        code
        for code in accepted_filing_period_codes()
        if Period.from_year_and_code(year, code).kind is PeriodKind.ANNUAL
    )


def _supplied_values(key: str) -> dict[str, str]:
    """Domain-valid values for the parameters a live read validates against the period vocabulary."""
    year = str(_filing_year())
    period = _quarterly_period_code()
    return {
        "app_live_expedientes_pull": {"year": year},
        "app_live_filed_pull": {"modelos": _LIVE_MODELO, "year": year},
        "app_live_filed_pull_sources": {"modelo": _LIVE_MODELO, "year": year, "period": period},
        "app_live_iva_wallet_pull": {"year": year, "period": period},
        "app_live_iva_wallet_pull_evidence": {
            "year_from": year,
            "year_to": year,
            "target_year": year,
            "target_period": period,
        },
        "app_live_justificante_pull": {"modelo": _LIVE_MODELO, "year": year, "period": period},
        "app_live_notifications_document_pull": {"certificado_id": _READ_NOTIFICATION_ID},
        "app_modelo_reconcile_pull": {"modelo": _ANNUAL_MODELO, "year": year, "period": _annual_period_code()},
    }.get(key, {})


#: A synthetic AEAT certificado identifier (ten to sixteen digits).
_READ_NOTIFICATION_ID: Final = "1000000000000001"


def _seed_read_notification(runtime: PortableHumanCliRuntime) -> None:
    """Record, through the real notifications service, a snapshot holding one row AEAT reports read."""
    assert require_active_bucket_id() == str(runtime.profile_id)
    sede = str(load_external_constants().aeat.domains.sede)
    year = _filing_year()
    row = RemoteNotification(
        certificado_id=_READ_NOTIFICATION_ID,
        tipo=NotificationType.NOTIFICACION,
        concepto="Probe notification",
        titular_nif=PROBE_PROFILE_TAX_ID,
        titular_nombre="Ana Perez",
        destinatario_nif=PROBE_PROFILE_TAX_ID,
        destinatario_nombre="Ana Perez",
        fecha_emision=date(year, 1, 15),
        fecha_notificacion=date(year, 1, 20),
        modo_notificacion="Electronica",
        leida=True,
        source_url=sede,
    )
    snapshot = NotificationsSnapshot(rows=(row,), captured_at=datetime.now(UTC), source_url=sede)
    with bundled_indexed_authority().operation() as operation, validating_governed_facts(operation):
        NotificationsService(ports=compose_notifications_ports(settings=load_settings())).capture(
            bucket_id=str(runtime.profile_id),
            snapshot=snapshot,
            authenticated_identity=PROBE_PROFILE_TAX_ID,
        )


def _seed_live_work_unit(runtime: PortableHumanCliRuntime) -> None:
    """Open the modelo work unit a reconcile pull resolves, through the real ``work create`` verb."""
    result = runtime.invoke(
        [
            "--format",
            "json",
            "app",
            "modelo",
            "work",
            "create",
            "--modelo",
            _ANNUAL_MODELO,
            "--year",
            str(_filing_year()),
            "--period",
            _annual_period_code(),
            "--allow-not-applicable",
        ],
    )
    assert result.exit_code == 0, result.output


#: Profile facts a modelo work unit requires before it can be opened.
_PROFILE_FACTS: Final[dict[str, tuple[UserProfileFact, ...]]] = {
    "app_modelo_reconcile_pull": (
        UserProfileFact(path="tax_residence.jurisdiction_scope", value="common_regime"),
        UserProfileFact(path="activities.description", value="economic activity"),
    ),
}

#: Local state a command reads before it reaches the Sede, seeded through real repositories.
_SEEDERS: Final[dict[str, Callable[[PortableHumanCliRuntime], None]]] = {
    "app_live_notifications_document_pull": _seed_read_notification,
    "app_modelo_reconcile_pull": _seed_live_work_unit,
}


#: AEAT-declaring commands whose synthetic run reaches the Sede client, proving
#: the instrument fires on real code paths.
_POSITIVE_CONTROLS: Final = (
    "app_live_expedientes_pull",
    "app_live_filed_discover",
    "app_live_filed_list",
    "app_live_filed_pull",
    "app_live_filed_pull_all",
    "app_live_filed_pull_sources",
    "app_live_iva_wallet_pull",
    "app_live_iva_wallet_pull_evidence",
    "app_live_iva_wallet_pull_history",
    "app_live_justificante_pull",
    "app_live_notifications_document_pull",
    "app_live_notifications_pull",
    "app_live_verify_tgvi",
    "config_auth_login",
    "config_profile_censo_pull",
    "config_repair_connectivity",
    "app_modelo_reconcile_pull",
)

#: Deliberate registered guards replace unreachable contact premises. Each
#: entry has an exact CLI refusal control and a supervisor test of no effects.
_AEAT_EXEMPTIONS: Final[dict[str, str]] = {
    "app_live_verify_nif_iva": (
        "The registered NIF-IVA capture deliberately refuses before provider/browser work; "
        "test_the_nif_iva_guard_refuses_without_contact observes its exact CLI code/effect, "
        "and test_verify_capture_operation::test_nif_iva_check_refuses_before_any_browser_or_provider_work "
        "proves the owning supervisor refuses with no effect."
    ),
}

#: The command group whose members read the configured AEAT credentials and
#: session, and so are driven whatever network capability they declare.
_AUTHENTICATION_FAMILY: Final = ("config", "auth")


# --- the Sede client ------------------------------------------------------


def _names_sede_factory(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Name | ast.FunctionDef | ast.AsyncFunctionDef) and _SEDE_CLIENT_FACTORY in (
            getattr(node, "id", None),
            getattr(node, "name", None),
        ):
            return True
        if isinstance(node, ast.Attribute) and node.attr == _SEDE_CLIENT_FACTORY:
            return True
        if isinstance(node, ast.ImportFrom) and any(alias.name == _SEDE_CLIENT_FACTORY for alias in node.names):
            return True
    return False


def scanned_sede_client_modules() -> frozenset[str]:
    """Every AEAT adapter module the source tree shows defining or naming the Sede session factory."""
    source_root = Path(cadrumo.__file__).resolve().parent
    package_root = source_root.joinpath(*_AEAT_ADAPTERS)
    modules: set[str] = set()
    for path in package_root.rglob("*.py"):
        relative = path.relative_to(source_root)
        if "tests" in relative.parts:
            continue
        if _names_sede_factory(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            parts = relative.with_suffix("").parts
            modules.add(".".join(("cadrumo", *(parts[:-1] if parts[-1] == "__init__" else parts))))
    return frozenset(modules)


def _nested_codes(code: CodeType) -> Iterator[CodeType]:
    yield code
    for constant in code.co_consts:
        if isinstance(constant, CodeType):
            yield from _nested_codes(constant)


def _module_codes(module: ModuleType) -> Iterator[CodeType]:
    """Yield the code the module's own source defines, never a decorator's shared wrapper."""
    source = os.path.normcase(str(Path(module.__file__ or "").resolve()))
    for value in vars(module).values():
        members: list[object] = [value]
        if isinstance(value, type) and value.__module__ == module.__name__:
            members = list(vars(value).values())
        for member in members:
            for candidate in (member, getattr(member, "__func__", None), getattr(member, "fget", None)):
                if not isinstance(candidate, FunctionType):
                    continue
                code = inspect.unwrap(candidate).__code__
                if os.path.normcase(str(Path(code.co_filename).resolve())) == source:
                    yield from _nested_codes(code)


@cache
def sede_client_codes() -> frozenset[CodeType]:
    """Every code object defined in a declared Sede client module."""
    codes: set[CodeType] = set()
    for name in _SEDE_CLIENT_MODULES:
        codes.update(_module_codes(importlib.import_module(name)))
    return frozenset(codes)


# --- observation ----------------------------------------------------------


@dataclass(slots=True)
class AeatContactObservation:
    """What one driven command did toward AEAT, and whether it ran at all."""

    imports: list[str] = field(default_factory=list)
    starts: list[str] = field(default_factory=list)
    handler_started: bool = False

    def contacts(self, guard: OfflineGuard) -> list[str]:
        """Name every AEAT contact the run made, in the order observed."""
        hosts = [f"host {host}" for host in guard.hosts if is_aeat_host(host) or is_sanctioned_gov_idp_host(host)]
        return [*hosts, *(f"import {name}" for name in self.imports), *(f"call {name}" for name in self.starts)]


def _imported_names(
    name: str,
    globals_: Mapping[str, object] | None,
    fromlist: Sequence[str] | None,
    level: int,
) -> set[str]:
    package = None if globals_ is None else globals_.get("__package__")
    if level:
        if not isinstance(package, str):
            return set()
        base = importlib.util.resolve_name("." * level + name, package)
    else:
        base = name
    return {base, *(f"{base}.{item}" for item in fromlist or ())}


def _import_sites(code: CodeType) -> dict[int, tuple[str, int, tuple[str, ...]]]:
    """Map each import instruction in ``code`` to its module name, level and from-list."""
    instructions = [instruction for instruction in dis.get_instructions(code) if instruction.opname != "EXTENDED_ARG"]
    sites: dict[int, tuple[str, int, tuple[str, ...]]] = {}
    for index, instruction in enumerate(instructions):
        if instruction.opname != "IMPORT_NAME":
            continue
        level, fromlist = instructions[index - 2].argval, instructions[index - 1].argval
        site = (str(instruction.argval), int(level), tuple(fromlist or ()))
        sites[instruction.offset] = site
        sites[instruction.start_offset] = site
    return sites


@contextmanager
def observe_aeat_contact(handler: CodeType) -> Generator[AeatContactObservation]:
    """Record the handler's Sede-client imports, Sede-client calls and the handler's start."""
    modules = frozenset(_SEDE_CLIENT_MODULES)
    codes = sede_client_codes()
    import_sites = _import_sites(handler)
    observation = AeatContactObservation()

    def on_instruction(code: CodeType, instruction_offset: int) -> object:
        site = import_sites.get(instruction_offset) if code is handler else None
        frame = inspect.currentframe()
        caller = None if frame is None else frame.f_back
        if site is not None and caller is not None and caller.f_code is handler:
            name, level, fromlist = site
            observation.imports.extend(sorted(_imported_names(name, caller.f_globals, fromlist, level) & modules))
        return None

    monitoring = sys.monitoring
    tool_id = free_monitoring_tool()

    def on_start(code: CodeType, instruction_offset: int) -> object:
        del instruction_offset
        if code is handler:
            observation.handler_started = True
        else:
            observation.starts.append(code.co_qualname)
        return None

    watched = {handler, *codes}
    monitoring.use_tool_id(tool_id, "aeat-capability-probe")
    try:
        monitoring.register_callback(tool_id, monitoring.events.PY_START, on_start)
        monitoring.register_callback(tool_id, monitoring.events.INSTRUCTION, on_instruction)
        for code in watched:
            events = monitoring.events.PY_START
            if code is handler:
                events |= monitoring.events.INSTRUCTION
            monitoring.set_local_events(tool_id, code, events)
        yield observation
    finally:
        for code in watched:
            monitoring.set_local_events(tool_id, code, monitoring.events.NO_EVENTS)
        monitoring.register_callback(tool_id, monitoring.events.PY_START, None)
        monitoring.register_callback(tool_id, monitoring.events.INSTRUCTION, None)
        monitoring.free_tool_id(tool_id)


# --- population -----------------------------------------------------------


def aeat_suspects_without_aeat(graph: CommandSpecGraph) -> tuple[CommandSpec, ...]:
    """Every runnable command without ``aeat`` that may leave the host or reads AEAT credentials."""
    return tuple(
        spec
        for spec in graph.specs
        if is_runnable(spec)
        and "aeat" not in spec.policy.expanded_capabilities
        and (
            "network" in spec.policy.expanded_capabilities
            or command_path(graph, spec)[: len(_AUTHENTICATION_FAMILY)] == _AUTHENTICATION_FAMILY
        )
    )


# Tax commands and runtime authentication remain independent executable graphs.
# Probe both through their owners so moving a command cannot remove its coverage.
_PROBE_GRAPHS: Final = (COMMAND_GRAPH, RUNTIME_COMMAND_GRAPH)
_POPULATION: Final = tuple(spec for graph in _PROBE_GRAPHS for spec in aeat_suspects_without_aeat(graph))


def _owning_graph(key: str) -> CommandSpecGraph:
    owners = [graph for graph in _PROBE_GRAPHS if key in graph.by_key() and is_runnable(graph.spec(key))]
    assert len(owners) == 1, f"{key} must have exactly one runnable command owner"
    return owners[0]


def _drive(key: str, tmp_path: Path, *, json_output: bool = False) -> tuple[AeatContactObservation, int, str]:
    graph = _owning_graph(key)
    spec = graph.spec(key)
    handler = spec.handler
    assert handler is not None and handler.state is BindingState.TARGET and handler.target is not None
    workdir = tmp_path / "probe-inputs"
    workdir.mkdir()
    argv = synthetic_argv(
        graph,
        spec,
        workdir,
        also=_HANDLER_REQUIRED_OPTIONS.get(key, ()),
        values=_supplied_values(key),
    )
    with (
        synthetic_aeat_credentials(workdir) as certificate,
        seeded_probe_runtime(
            tmp_path, extra_facts=_PROFILE_FACTS.get(key, ()), certificate_path=certificate
        ) as runtime,
    ):
        seeder = _SEEDERS.get(key)
        if seeder is not None:
            seeder(runtime)
        with observe_aeat_contact(handler_code(handler.target, resolver=graph.resolver)) as observed:
            arguments = ["--format", "json", *argv] if json_output else argv
            if key in _STDIN_DOCUMENT_COMMANDS:
                passphrase = load_settings().cadrumo_dev_test_database_password.get_secret_value()
                with _secrets_descriptor(json.dumps({"profile_passphrase": passphrase})) as (descriptor, document):
                    command = ["--profile", runtime.label, "--profile-secrets-fd", str(descriptor), *arguments]
                    if graph is RUNTIME_COMMAND_GRAPH:
                        result = invoke_runtime_cli(command, input=document)
                    else:
                        # Typer's runner takes only text; Click's reads the real pipe the gate compares.
                        result = structured_result_channel(
                            CliRunner().invoke(cadrumo_click_command(), command, input=document), command
                        )
                assert passphrase not in result.output
            elif (
                graph is RUNTIME_COMMAND_GRAPH
                and spec.profile_authentication is ProfileAuthenticationPosture.RESUME_FALLBACK
            ):
                passphrase = load_settings().cadrumo_dev_test_database_password.get_secret_value()
                result = invoke_runtime_cli(
                    ["--profile", runtime.label, "--profile-secrets-stdin", *arguments],
                    input=json.dumps({"profile_passphrase": passphrase}),
                )
                assert passphrase not in result.output
            elif graph is RUNTIME_COMMAND_GRAPH:
                result = invoke_runtime_cli(arguments)
            else:
                result = runtime.invoke(arguments)
    return observed, result.exit_code, result.output


@contextmanager
def _secrets_descriptor(secrets: str) -> Generator[tuple[int, IO[bytes]]]:
    """Yield a descriptor holding the profile secrets and an empty document on a distinct stdin pipe."""
    secrets_reader, secrets_writer = os.pipe()
    document_reader, document_writer = os.pipe()
    os.close(document_writer)
    try:
        with os.fdopen(secrets_writer, "wb") as stream:
            stream.write(secrets.encode("utf-8"))
        with os.fdopen(document_reader, "rb") as document:
            yield secrets_reader, document
    finally:
        with suppress(OSError):
            os.close(secrets_reader)


def test_the_declared_sede_client_is_the_one_in_the_source_tree() -> None:
    scanned = scanned_sede_client_modules()

    assert "cadrumo.adapters.outbound.aeat.browser.factory" in scanned
    assert len(scanned) > 1, "only the factory itself names the Sede client"
    assert sorted(_SEDE_CLIENT_MODULES) == sorted(scanned)
    assert sede_client_codes()


def test_every_aeat_command_is_a_positive_control_or_a_reasoned_exemption() -> None:
    """A stale exemption or an undriven AEAT command fails."""
    declaring = {
        spec.key
        for graph in _PROBE_GRAPHS
        for spec in graph.specs
        if is_runnable(spec) and "aeat" in spec.policy.capabilities
    }

    assert set(_POSITIVE_CONTROLS) | set(_AEAT_EXEMPTIONS) == declaring
    assert not set(_POSITIVE_CONTROLS) & set(_AEAT_EXEMPTIONS)
    assert all(reason.strip() for reason in _AEAT_EXEMPTIONS.values())
    assert set(_SEEDERS) | set(_PROFILE_FACTS) <= set(_POSITIVE_CONTROLS)


def test_the_population_covers_network_commands_and_the_authentication_family() -> None:
    keys = {spec.key for spec in _POPULATION}

    assert {"config_google_probe", "config_auth_test", "config_auth_status"} <= keys
    assert _owning_graph("config_auth_login") is RUNTIME_COMMAND_GRAPH
    for spec in RUNTIME_COMMAND_GRAPH.specs:
        if is_runnable(spec) and command_path(RUNTIME_COMMAND_GRAPH, spec)[:2] == _AUTHENTICATION_FAMILY:
            assert spec.key in keys | set(_POSITIVE_CONTROLS) | set(_AEAT_EXEMPTIONS)
    assert not keys & set(_POSITIVE_CONTROLS)
    for key in _HANDLER_REQUIRED_OPTIONS:
        assert key in keys


@pytest.mark.parametrize("key", [spec.key for spec in _POPULATION])
def test_a_command_without_aeat_never_reaches_aeat(
    key: str,
    tmp_path: Path,
    offline_guard: OfflineGuard,
) -> None:
    observed, exit_code, output = _drive(key, tmp_path)
    spec = _owning_graph(key).spec(key)

    assert observed.contacts(offline_guard) == [], (
        f"{key} reaches AEAT without declaring the aeat capability; "
        f"capabilities={sorted(spec.policy.expanded_capabilities)}"
    )
    assert observed.handler_started, f"{key} never reached its behavior target (exit {exit_code}); output={output}"


@pytest.mark.parametrize("key", _POSITIVE_CONTROLS)
def test_the_instrument_fires_on_a_command_that_declares_aeat(
    key: str,
    tmp_path: Path,
    offline_guard: OfflineGuard,
) -> None:
    assert "aeat" in _owning_graph(key).spec(key).policy.expanded_capabilities
    observed, exit_code, output = _drive(key, tmp_path)

    assert observed.handler_started, f"{key} never reached its behavior target (exit {exit_code}); output={output}"
    assert observed.contacts(offline_guard), (
        f"{key} declares aeat but its run showed no AEAT contact; exit {exit_code}; output={output}"
    )


def test_the_nif_iva_guard_refuses_without_contact(tmp_path: Path, offline_guard: OfflineGuard) -> None:
    """A deliberate registered refusal reaches the handler but has no provider effect."""
    observed, exit_code, output = _drive("app_live_verify_nif_iva", tmp_path, json_output=True)
    assert observed.handler_started
    assert observed.contacts(offline_guard) == []
    assert exit_code != 0
    envelope = json.loads(output)
    assert envelope["error"]["code"] == "REFUSED_APPLICATION_LIVE_NIF_IVA_CERTIFICATE_REQUIRED"
    context = envelope["error"]["context"]
    assert context["terminal_condition"] == "refused"
    assert context["effect"] == "none"


# --- detector teeth -------------------------------------------------------

_NO_SCHEMA: Final = ResultSchemaSpec(SchemaState.NOT_SUPPORTED)
_TEETH_TARGET: Final = DeferredTarget(".test_command_aeat_capability_probe", "reach_the_sede", __package__)


def reach_the_sede(ctx: object) -> None:
    """Reach AEAT the way an under-declared handler would."""
    del ctx
    from cadrumo.adapters.outbound.aeat.browser import factory

    del factory
    host = canonical_remote_hostname(load_external_constants().aeat.domains.sede)
    assert host is not None
    socket.create_connection((host, 443), timeout=1)


def _network_policy() -> ExecutionPolicySpec:
    return ExecutionPolicySpec(
        capabilities=frozenset({"network"}),
        side_effects=frozenset({"none"}),
        performance="external-io",
        write_route=CommandWriteRoute.NONE,
    )


def _teeth_graph() -> CommandSpecGraph:
    root = CommandSpec(
        "root",
        None,
        "aeat",
        kind=CommandNodeKind.ROOT,
        help_key=TranslationKey("cli.root.app_help"),
        short_help_key=None,
        invocation=InvocationSpec(no_args_is_help=True),
        parameters=(),
        policy=ExecutionPolicySpec(
            capabilities=frozenset({"state-free"}),
            side_effects=frozenset({"none"}),
            performance="metadata",
            write_route=CommandWriteRoute.NONE,
        ),
        handler=None,
        result_schema=_NO_SCHEMA,
    )
    leaf = CommandSpec(
        "undeclared_sede_read",
        "root",
        "undeclared-sede-read",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.root.version_help"),
        short_help_key=None,
        invocation=InvocationSpec(context_parameter="ctx"),
        parameters=(),
        policy=_network_policy(),
        handler=LazyBinding.available(_TEETH_TARGET),
        result_schema=_NO_SCHEMA,
    )
    return CommandSpecGraph((root, leaf), resolver=resolve_deferred_target)


def test_the_probe_flags_a_network_command_that_reaches_aeat_undeclared(
    offline_guard: OfflineGuard,
) -> None:
    graph = _teeth_graph()
    population = aeat_suspects_without_aeat(graph)
    assert [spec.key for spec in population] == ["undeclared_sede_read"]
    argv = synthetic_argv(graph, population[0], Path())

    with observe_aeat_contact(handler_code(_TEETH_TARGET, resolver=graph.resolver)) as observed:
        invoke_uncached_typer_app(build_command_app(graph), argv)

    sede_host = canonical_remote_hostname(load_external_constants().aeat.domains.sede)
    assert observed.handler_started
    assert observed.contacts(offline_guard) == [
        f"host {sede_host}",
        "import cadrumo.adapters.outbound.aeat.browser.factory",
    ]
