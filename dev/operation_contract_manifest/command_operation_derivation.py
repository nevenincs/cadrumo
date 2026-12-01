"""Derive the registered operations each command can submit, and render the table that records them.

The command line uses hand-written call sites, and no command declaration
names which operations its handler submits. This module derives that relation
from three live sources: the command graph, which names each executable
command's handler; the command-line package and shared client code, read for
the submissions each handler can reach; and the operation registry, whose
request types settle a submission whose operation the source selects by the
type of its request.

A command can also send a connection request or installation act without
submitting an operation. The connection requests are derived by tracing the
records constructed by each command's handler, so a command that sends one
is not read as a command that sends nothing.

Both shipped executables are read: ``aeat`` and ``cadrumo-runtime``, which
owns authentication administration. Each has its own rows, and an operation
is recorded as having no command only when neither executable submits it.

The derivation is the authority and the recorded table is its copy. Run this
module to write the table again after a command, or what a command submits or
sends, changes::

    python -m dev.operation_contract_manifest.command_operation_derivation --connection-requests

``--connection-requests`` records the connection requests each command sends
beside its operations, and the recorded table carries them. Without it, only
the operation rows are written.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from types import UnionType
from typing import Annotated, Final, TypeAliasType, Union, get_args, get_origin

from pydantic import BaseModel

from cadrumo.entrypoints.cli.command_specs import COMMAND_GRAPH
from cadrumo.entrypoints.operation_composition import build_production_operation_registry
from cadrumo.entrypoints.tests.source_tree_support import SourceTree
from cadrumo.tests.inventory import SRC_CADRUMO, production_python_files, python_files_under
from cadrumo_client.commands.graph import CommandSpecGraph
from dev.first_party_source import is_production_source
from dev.operation_contract_manifest.submission_flow import SubmissionFlow
from dev.operation_contract_manifest.submission_source import FlowValue, Submission, SubmissionReading, Symbol

type CliPath = tuple[str, ...]
"""An executable command's operator path, without the executable's own name."""

SCANNED_PACKAGES: Final[tuple[str, ...]] = (
    "cadrumo/entrypoints/cli/",
    "cadrumo_client/commands/",
    "cadrumo_client/transport/",
)
"""The packages a command handler's submissions can come from: the command line and the shared client."""

COMMAND_LINE_PACKAGE: Final[str] = "cadrumo/entrypoints/cli/"

AUTHENTICATION_COMMAND_LINE_PACKAGE: Final[str] = "cadrumo_runtime/commands/"
"""The ``cadrumo-runtime`` command package, which owns authentication administration."""

AUTHENTICATION_SCANNED_PACKAGES: Final[tuple[str, ...]] = (*SCANNED_PACKAGES, AUTHENTICATION_COMMAND_LINE_PACKAGE)
"""The packages a ``cadrumo-runtime`` command handler's submissions can come from."""

SUBMISSION_RECORD: Final[Symbol] = ("cadrumo_client/contracts/operation_access.py", "OperationSubmit")
"""The record whose construction is a submission."""

CONNECTION_REQUEST_PACKAGE: Final[str] = "cadrumo_client/contracts/"
"""The package that defines the connection request records."""

OPERATION_EXCHANGE_MODULE: Final[str] = "cadrumo_client.contracts.operation_access"
"""The records a command sends around a registered operation; the operation rows already speak for them."""

PROFILE_ADMISSION_ACTION: Final[str] = "profile_login"
"""The request that admits a command to a profile session.

Every command that works on a profile sends it before anything else, so it
says where a command is admitted and nothing about what the command then does.
A reader asking whether a command's work reaches the runtime looks past it.
"""

TABLE_PATH: Final[Path] = SRC_CADRUMO / "entrypoints" / "cli" / "command_operation_table.py"

_LINE_LENGTH: Final[int] = 120


@dataclass(frozen=True, slots=True)
class SelectedOperations:
    """The operations one command selects where the source cannot say which.

    A selection is not trusted. It is accepted only while the command still
    reaches a submission whose operation the reading cannot narrow to one, and
    only for operations inside the family that submission is selected from. A
    selection the reading no longer needs fails rather than lingering.
    """

    cli_path: CliPath
    operation_ids: frozenset[str]
    reason: str


_OVERVIEW_READ_REASON: Final[str] = (
    "the overview read helper indexes one enum-derived id family by the kind field of the request it is given, "
    "and all six reads share one request type"
)
SELECTED_OPERATIONS: Final[tuple[SelectedOperations, ...]] = (
    SelectedOperations(("app", "overview", "agenda"), frozenset({"overview.agenda"}), _OVERVIEW_READ_REASON),
    SelectedOperations(("app", "overview", "backlog"), frozenset({"overview.backlog"}), _OVERVIEW_READ_REASON),
    SelectedOperations(("app", "overview", "calendar"), frozenset({"overview.calendar"}), _OVERVIEW_READ_REASON),
    SelectedOperations(("app", "overview", "explain"), frozenset({"overview.explain"}), _OVERVIEW_READ_REASON),
    SelectedOperations(("app", "overview", "prepare"), frozenset({"overview.prepare"}), _OVERVIEW_READ_REASON),
    SelectedOperations(("app", "overview", "status"), frozenset({"overview.status"}), _OVERVIEW_READ_REASON),
)

_AUTOMATION_READ_REASON: Final[str] = (
    "the automation inventory read takes its definition id from the public contract it looks up, "
    "and that lookup is not a constant the reading follows"
)
_AUTOMATION_DECISION_REASON: Final[str] = (
    "a decision first reads the inventory to find the reviewed request, then takes the approve or decline "
    "definition id from the contract the decision argument selects"
)
AUTHENTICATION_SELECTED_OPERATIONS: Final[tuple[SelectedOperations, ...]] = (
    SelectedOperations(
        ("config", "profile", "automation", "approve"),
        frozenset({"user-profile.automation-inventory", "user-profile.automation-approve"}),
        _AUTOMATION_DECISION_REASON,
    ),
    SelectedOperations(
        ("config", "profile", "automation", "decline"),
        frozenset({"user-profile.automation-inventory", "user-profile.automation-decline"}),
        _AUTOMATION_DECISION_REASON,
    ),
    SelectedOperations(
        ("config", "profile", "automation", "disclosures"),
        frozenset({"user-profile.automation-inventory"}),
        _AUTOMATION_READ_REASON,
    ),
    SelectedOperations(
        ("config", "profile", "automation", "inspect"),
        frozenset({"user-profile.automation-inventory"}),
        _AUTOMATION_READ_REASON,
    ),
    SelectedOperations(
        ("config", "profile", "automation", "list"),
        frozenset({"user-profile.automation-inventory"}),
        _AUTOMATION_READ_REASON,
    ),
)
"""The operations ``cadrumo-runtime`` commands select where the source cannot say which."""


@dataclass(frozen=True, slots=True)
class CommandOperationDerivation:
    """The derived join, and everything that keeps it from being exact.

    ``operations`` holds every executable command, with an empty set for one
    that submits nothing. ``reached_submitters`` names every symbol some
    command reaches that can submit. ``findings`` is empty when the join is
    exact: each entry names one place the reading could not settle, one
    selection that is wrong or no longer needed, or one submission no command
    accounts for.
    """

    operations: Mapping[CliPath, frozenset[str]]
    operations_without_command: frozenset[str]
    reached_submitters: frozenset[Symbol]
    findings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Settled:
    """What one submission resolves to: its operations, or the family it selects from."""

    operation_ids: frozenset[str]
    family: frozenset[str] | None = None


def derive_command_operations(
    *,
    handlers: Mapping[CliPath, Symbol | None],
    flow: SubmissionFlow,
    operation_request_types: Mapping[str, Symbol],
    command_line_symbols: Iterable[Symbol],
    selections: Iterable[SelectedOperations],
) -> CommandOperationDerivation:
    """Derive, for each executable command, the registered operations its handler can submit.

    Args:
        handlers: Each executable command's handler, or ``None`` for a command
            declared without an implementation, which submits nothing.
        flow: The submission reading over the source tree.
        operation_request_types: Each registered operation's request class.
        command_line_symbols: The symbols every submission of which a command
            must account for. One that submits must be reached by some command.
        selections: The operations named for commands the source cannot settle.
    """
    registered = frozenset(operation_request_types)
    ids_by_type: dict[Symbol, set[str]] = {}
    for operation_id, request_type in operation_request_types.items():
        ids_by_type.setdefault(request_type, set()).add(operation_id)

    entries = tuple(handler for handler in handlers.values() if handler is not None)
    accounted = tuple(command_line_symbols)
    reading = flow.read((*entries, *accounted))
    reached_by_commands = frozenset(flow.reach(entries))
    findings: list[str] = list(reading.untyped_receivers)

    pending_selections = _pending_selections(selections, findings)

    operations: dict[CliPath, frozenset[str]] = {}
    for cli_path in sorted(handlers):
        operations[cli_path] = _command_operations(
            cli_path,
            handlers[cli_path],
            flow,
            reading,
            ids_by_type,
            pending_selections.pop(cli_path, None),
            registered,
            findings,
        )

    findings.extend(
        f"{_spelled(cli_path)}: a selection names a command the graph does not declare as executable"
        for cli_path in sorted(pending_selections)
    )
    findings.extend(_unreached_submission_findings(accounted, reading, reached_by_commands))
    return CommandOperationDerivation(
        operations=operations,
        operations_without_command=registered.difference(*operations.values()),
        reached_submitters=frozenset(symbol for symbol in reached_by_commands if bool(reading.submissions.get(symbol))),
        findings=tuple(sorted(set(findings))),
    )


def _unreached_submission_findings(
    accounted: tuple[Symbol, ...], reading: SubmissionReading, reached_by_commands: frozenset[Symbol]
) -> list[str]:
    """Report every command-line submission that no executable command reaches."""
    return list(
        f"{symbol[0]}:{symbol[1]} submits an operation and no command reaches it"
        for symbol in accounted
        if bool(reading.submissions.get(symbol)) and symbol not in reached_by_commands
    )


def _pending_selections(
    selections: Iterable[SelectedOperations], findings: list[str]
) -> dict[CliPath, SelectedOperations]:
    """Index selections while reporting duplicate command claims before settlement."""
    pending_selections: dict[CliPath, SelectedOperations] = {}
    for selection in selections:
        if selection.cli_path in pending_selections:
            findings.append(f"{_spelled(selection.cli_path)}: more than one selection names this command")
        pending_selections[selection.cli_path] = selection

    return pending_selections


def _command_operations(
    cli_path: CliPath,
    handler: Symbol | None,
    flow: SubmissionFlow,
    reading: SubmissionReading,
    ids_by_type: Mapping[Symbol, set[str]],
    selection: SelectedOperations | None,
    registered: frozenset[str],
    findings: list[str],
) -> frozenset[str]:
    """Resolve one handler's submissions and check its explicit ambiguous selections."""
    submitted: set[str] = set()
    families: list[tuple[str, frozenset[str]]] = []
    if handler is not None and not flow.defines(handler):
        findings.append(
            f"{_spelled(cli_path)}: handler {handler[0]}:{handler[1]} is not a function of the scanned packages"
        )
    for submission in () if handler is None else reading.submissions.get(handler, ()):
        settled = _settle(submission, ids_by_type)
        submitted |= settled.operation_ids
        if settled.family is not None:
            families.append((submission.site, settled.family))
        elif not settled.operation_ids:
            findings.append(f"{_spelled(cli_path)}: the submission at {submission.site} names no operation")
    findings.extend(_selection_findings(cli_path, families, selection, registered))
    if selection is not None and families:
        submitted |= selection.operation_ids
    findings.extend(
        f"{_spelled(cli_path)}: {operation_id!r} is not a registered operation"
        for operation_id in sorted(submitted - registered)
    )
    return frozenset(submitted)


def _payload_operation_ids(payload: FlowValue, ids_by_type: Mapping[Symbol, set[str]]) -> frozenset[str] | None:
    """Keep opaque payload types unknown while resolving completely known payload classes."""
    payload_is_known = not payload.opaque and not payload.parameters
    by_type = frozenset[str]().union(*(ids_by_type.get(cls, ()) for cls in payload.types)) if payload_is_known else None
    return by_type


def _settle(submission: Submission, ids_by_type: Mapping[Symbol, set[str]]) -> _Settled:
    """Resolve one submission against the registry's request types.

    An operation is only ever submitted with its own request type. Where the
    definition id reduces to constants, that fact narrows them to the ones
    whose request type the payload was built from. Where it does not, the same
    fact names the operation outright when exactly one operation takes that
    request type, and otherwise names the family the command selects from.
    """
    identity = submission.identity.settled()
    payload = submission.payload.settled()
    by_type = _payload_operation_ids(payload, ids_by_type)
    if not identity.opaque and not identity.parameters:
        consistent = identity.constants & by_type if (by_type is not None and by_type) else frozenset[str]()
        return _Settled(operation_ids=consistent or identity.constants)
    family = by_type or identity.members
    if len(family) == 1:
        return _Settled(operation_ids=identity.constants | family)
    return _Settled(operation_ids=identity.constants, family=family)


def _selection_findings(
    cli_path: CliPath,
    families: list[tuple[str, frozenset[str]]],
    selection: SelectedOperations | None,
    registered: frozenset[str],
) -> list[str]:
    """Hold a selection to the submissions it settles: needed, sufficient, and inside their families."""
    spelled = _spelled(cli_path)
    if selection is None:
        return [
            f"{spelled}: the submission at {site} selects its operation at run time from {sorted(family)}; "
            "name the operations this command selects in SELECTED_OPERATIONS, or spell the definition id "
            "so the source says it"
            for site, family in families
        ]
    if not families:
        return [f"{spelled}: the source now settles every submission, so its selection must be removed"]
    findings = [
        f"{spelled}: the selection names {operation_id!r}, which is not a registered operation"
        for operation_id in sorted(selection.operation_ids - registered)
    ]
    if not selection.reason.strip():
        findings.append(f"{spelled}: the selection states no reason")
    findings.extend(
        f"{spelled}: the selection names none of {sorted(family)}, which the submission at {site} selects from"
        for site, family in families
        if family and not selection.operation_ids & family
    )
    findings.extend(_outside_selection_findings(spelled, families, selection))
    return findings


def _outside_selection_findings(
    spelled: str,
    families: list[tuple[str, frozenset[str]]],
    selection: SelectedOperations,
) -> list[str]:
    """Refuse selected ids outside every completely known candidate family."""
    findings: list[str] = []
    if all(family for _site, family in families):
        outside = selection.operation_ids.difference(*(family for _site, family in families))
        findings.extend(
            f"{spelled}: the selection names {operation_id!r}, which no unsettled submission selects from"
            for operation_id in sorted(outside)
        )
    return findings


def _spelled(cli_path: CliPath) -> str:
    return " ".join(cli_path) if cli_path else "(root)"


def live_command_handlers(graph: CommandSpecGraph = COMMAND_GRAPH) -> dict[CliPath, Symbol | None]:
    """Name the handler of every executable node of one live command graph, ``aeat``'s by default."""
    handlers: dict[CliPath, Symbol | None] = {}
    for node in graph.nodes():
        binding = node.spec.handler
        if binding is None:
            continue
        target = binding.target
        handlers[node.path[1:]] = None if target is None else (_module_file(target.module), target.qualname)
    return handlers


def live_operation_request_types() -> dict[str, Symbol]:
    """Name the request class of every operation in the production registry."""
    return {
        definition.definition_id: (
            _module_file(definition.request_type.__module__),
            definition.request_type.__qualname__,
        )
        for definition in build_production_operation_registry().definitions
    }


def _module_file(module: str) -> str:
    return module.replace(".", "/") + ".py"


def live_submission_flow() -> SubmissionFlow:
    """Return a fresh submission reading over the live command-line package and shared client."""
    tree = SourceTree(SRC_CADRUMO.parent, packages=frozenset({SRC_CADRUMO.name, "cadrumo_client"}))
    return SubmissionFlow(tree, scanned=SCANNED_PACKAGES, submission=SUBMISSION_RECORD)


def command_line_files() -> tuple[str, ...]:
    """Name every production file of the command-line package, relative to the source tree."""
    root = SRC_CADRUMO.parent
    paths = (path.relative_to(root).as_posix() for path in production_python_files())
    return tuple(path for path in paths if path.startswith(COMMAND_LINE_PACKAGE))


def authentication_command_line_files() -> tuple[str, ...]:
    """Name every production file of the ``cadrumo-runtime`` command package, relative to the source tree."""
    root = SRC_CADRUMO.parent
    package = root / AUTHENTICATION_COMMAND_LINE_PACKAGE
    return tuple(
        path.relative_to(root).as_posix()
        for path in python_files_under(package, include_data=False)
        if is_production_source(path, root=package)
    )


@cache
def derive_live_authentication_command_operations() -> CommandOperationDerivation:
    """Derive the join of the ``cadrumo-runtime`` command graph, read over its own package and the shared client."""
    from cadrumo_runtime.commands.command_specs import RUNTIME_COMMAND_GRAPH

    tree = SourceTree(SRC_CADRUMO.parent, packages=frozenset({SRC_CADRUMO.name, "cadrumo_client", "cadrumo_runtime"}))
    flow = SubmissionFlow(tree, scanned=AUTHENTICATION_SCANNED_PACKAGES, submission=SUBMISSION_RECORD)
    return derive_command_operations(
        handlers=live_command_handlers(RUNTIME_COMMAND_GRAPH),
        flow=flow,
        operation_request_types=live_operation_request_types(),
        command_line_symbols=tuple(
            symbol for path in authentication_command_line_files() for symbol in flow.symbols(path)
        ),
        selections=AUTHENTICATION_SELECTED_OPERATIONS,
    )


def operations_without_any_command(*derivations: CommandOperationDerivation) -> frozenset[str]:
    """Name the registered operations no command of any of the given executables submits."""
    return frozenset[str].intersection(*(derivation.operations_without_command for derivation in derivations))


@cache
def derive_live_command_operations() -> CommandOperationDerivation:
    """Derive the join from the live command graph, source tree and production registry.

    The reading and every syntax tree it parsed are dropped with this call;
    only the derived join is kept.
    """
    flow = live_submission_flow()
    return derive_command_operations(
        handlers=live_command_handlers(),
        flow=flow,
        operation_request_types=live_operation_request_types(),
        command_line_symbols=tuple(symbol for path in command_line_files() for symbol in flow.symbols(path)),
        selections=SELECTED_OPERATIONS,
    )


def derive_command_connection_requests(
    *,
    handlers: Mapping[CliPath, Symbol | None],
    flow: SubmissionFlow,
    request_actions: Mapping[Symbol, frozenset[str]],
    request_package: str,
) -> dict[CliPath, frozenset[str]]:
    """Name, for each executable command, the connection requests its handler can send.

    A handler is read as sending every request record its reachable code names
    outside an annotation, because a record is constructed where it is named.
    Only code outside the package that defines the records is read that way:
    that package names every record in the tables that describe the door, and
    describing a record sends nothing.

    Like the operation rows, the result is an upper bound on what the source
    names: a record with several actions contributes all of them, since the
    source names the record and not which action it was given. A request sent
    through a method whose receiver the source gives no class for is not
    followed, so a command that only sends requests that way is read as naming
    none of them.

    Args:
        handlers: Each executable command's handler, or ``None`` for a command
            declared without an implementation, which sends nothing.
        flow: A reading whose scanned packages include the one that defines
            the request records, so a reference to a record is followed to it.
        request_actions: The actions of each request record, by its symbol.
        request_package: The package that defines the request records.
    """
    sent: dict[CliPath, frozenset[str]] = {}
    for cli_path in sorted(handlers):
        handler = handlers[cli_path]
        reached = () if handler is None else flow.reach((handler,))
        named = {
            target
            for symbol in reached
            if not symbol[0].startswith(request_package)
            for target in flow.named_by(symbol)
        }
        sent[cli_path] = frozenset(action for symbol in named for action in request_actions.get(symbol, ()))
    return sent


def live_connection_request_actions() -> dict[Symbol, frozenset[str]]:
    """Name every action carried by a connection request record, excluding operation exchanges."""
    from cadrumo_client.contracts.profile_access import Request

    return {
        (_module_file(record.__module__), record.__qualname__): frozenset(
            get_args(record.model_fields["action"].annotation)
        )
        for record in _union_records(Request.model_fields["root"].annotation)
        if record.__module__ != OPERATION_EXCHANGE_MODULE
    }


def _union_records(annotation: object) -> Iterator[type[BaseModel]]:
    """Yield every record of a request union, through the named and annotated unions it is built from."""
    if isinstance(annotation, TypeAliasType):
        yield from _union_records(annotation.__value__)
    elif get_origin(annotation) is Annotated:
        yield from _union_records(get_args(annotation)[0])
    elif get_origin(annotation) in (Union, UnionType):
        for member in get_args(annotation):
            yield from _union_records(member)
    elif isinstance(annotation, type) and issubclass(annotation, BaseModel):
        yield annotation
    else:
        raise TypeError(f"the request door carries a member that is not a record: {annotation!r}")


def _live_invocation_service_bindings(tree: SourceTree) -> dict[tuple[Symbol, str], Symbol]:
    """Read the actual host's callable injection; the interface does not construct its host."""
    owner = "cadrumo_runtime/host/frontend/cli/app.py"
    service: Symbol = ("cadrumo/entrypoints/cli/invocation_services.py", "CliInvocationServices")
    origins = tree.name_origins(owner)
    bindings: dict[tuple[Symbol, str], Symbol] = {}
    for call in ast.walk(tree.parsed(owner)):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
            continue
        if origins.get(call.func.id) != service:
            continue
        _collect_service_bindings(call, service, origins, bindings)
    return bindings


def _collect_service_bindings(
    call: ast.Call,
    service: Symbol,
    origins: Mapping[str, Symbol],
    bindings: dict[tuple[Symbol, str], Symbol],
) -> None:
    """Resolve concrete host injections and reject conflicting callable ownership."""
    for argument in call.keywords:
        target = origins.get(argument.value.id) if isinstance(argument.value, ast.Name) else None
        if argument.arg is None or target is None:
            raise ValueError("the CLI host's callable injection cannot be resolved from source")
        key = (service, argument.arg)
        if key in bindings and bindings[key] != target:
            raise ValueError("the CLI host binds conflicting invocation services")
        bindings[key] = target


@cache
def derive_live_command_connection_requests() -> Mapping[CliPath, frozenset[str]]:
    """Derive requests through the live handlers and their source-bound host effects."""
    tree = SourceTree(SRC_CADRUMO.parent, packages=frozenset({SRC_CADRUMO.name, "cadrumo_client", "cadrumo_runtime"}))
    flow = SubmissionFlow(
        tree,
        scanned=(*SCANNED_PACKAGES, CONNECTION_REQUEST_PACKAGE, "cadrumo_runtime/host/frontend/cli/"),
        submission=SUBMISSION_RECORD,
        callable_members=_live_invocation_service_bindings(tree),
    )
    return derive_command_connection_requests(
        handlers=live_command_handlers(),
        flow=flow,
        request_actions=live_connection_request_actions(),
        request_package=CONNECTION_REQUEST_PACKAGE,
    )


_TABLE_HEADER: Final[str] = '''"""The registered operations each executable command can submit.

Generated from the command graph, the source of the command handlers and the
operation registry. Do not edit it by hand. After a command, or what a command
submits or sends, changes, write it again with::

    python -m dev.operation_contract_manifest.command_operation_derivation --connection-requests

Each row pairs one executable command with one operation its handler can
submit. ``aeat`` commands and ``cadrumo-runtime`` commands have separate rows,
and an operation has no command only when neither executable submits it. The
command is spelled by its operator path without the executable's own name, so
the root callback of each executable has the empty path. A command that submits
nothing has one row whose operation is ``None``: that it submits nothing is
recorded, not left out. A group's rows describe the group's own callback and
not the commands below it.

A command can also send a connection request or installation act. Those rows
pair the command with the request action, and a command that sends none has no
such row.

The rows are an upper bound on one handler's reachable code. A command with
several modes lists every operation any mode can submit and every request any
mode can send.
"""

from __future__ import annotations

from typing import Final

'''


def render_command_operation_table(
    derivation: CommandOperationDerivation,
    connection_requests: Mapping[CliPath, frozenset[str]] | None = None,
    *,
    authentication: CommandOperationDerivation | None = None,
) -> str:
    """Render the derived join as the source of the recorded table module.

    Args:
        derivation: The derived command-to-operation join of ``aeat``.
        connection_requests: The connection requests each command sends. When given,
            the table also records one row for each command and each request,
            and a command that sends none has no such row.
        authentication: The derived join of ``cadrumo-runtime``. When given,
            the table records its rows apart, and an operation either
            executable submits is not recorded as having no command.
    """
    lines = [_TABLE_HEADER, "COMMAND_OPERATION_ROWS: Final[tuple[tuple[tuple[str, ...], str | None], ...]] = (\n"]
    lines.extend(_operation_rows(derivation))
    lines.append(")\n")
    lines.append('"""One row for each executable ``aeat`` command and each operation it can submit."""\n\n')
    without_command = derivation.operations_without_command
    if authentication is not None:
        lines.append(
            "AUTHENTICATION_COMMAND_OPERATION_ROWS: Final[tuple[tuple[tuple[str, ...], str | None], ...]] = (\n"
        )
        lines.extend(_operation_rows(authentication))
        lines.append(")\n")
        lines.append(
            '"""One row for each executable ``cadrumo-runtime`` command and each operation it can submit."""\n\n'
        )
        without_command = operations_without_any_command(derivation, authentication)
    lines.append("OPERATIONS_WITHOUT_COMMAND: Final[tuple[str, ...]] = (\n")
    lines.extend(f'    "{operation_id}",\n' for operation_id in sorted(without_command))
    lines.append(")\n")
    lines.append('"""Every registered operation no command of either executable submits."""\n')
    if connection_requests is not None:
        lines.append("\nCOMMAND_CONNECTION_REQUEST_ROWS: Final[tuple[tuple[tuple[str, ...], str], ...]] = (\n")
        for cli_path in sorted(connection_requests):
            lines.extend(_row(cli_path, action) for action in sorted(connection_requests[cli_path]))
        lines.append(")\n")
        lines.append(
            '"""One row for each executable command and each connection request or installation act it can send."""\n'
        )
    return "".join(lines)


def _operation_rows(derivation: CommandOperationDerivation) -> Iterator[str]:
    """Render one row per command and operation, and one ``None`` row for a command that submits nothing."""
    for cli_path in sorted(derivation.operations):
        operation_ids = sorted(derivation.operations[cli_path])
        yield from (_row(cli_path, operation_id) for operation_id in operation_ids or (None,))


def _row(cli_path: CliPath, operation_id: str | None) -> str:
    """Render one row the way the formatter lays it out: on one line when it fits, exploded when it does not."""
    spelled_path = "(" + ", ".join(f'"{token}"' for token in cli_path) + ("," if len(cli_path) == 1 else "") + ")"
    spelled_operation = "None" if operation_id is None else f'"{operation_id}"'
    single = f"    ({spelled_path}, {spelled_operation}),\n"
    if len(single) - 1 <= _LINE_LENGTH:
        return single
    return f"    (\n        {spelled_path},\n        {spelled_operation},\n    ),\n"


def main(arguments: Sequence[str] = ()) -> int:
    """Write the recorded table from the live derivation, refusing while the derivation has findings.

    ``--connection-requests`` also records the connection requests each command sends.
    """
    unknown = sorted(set(arguments) - {"--connection-requests"})
    if unknown:
        print(f"unknown argument: {' '.join(unknown)}")
        return 2
    derivation = derive_live_command_operations()
    authentication = derive_live_authentication_command_operations()
    findings = (*derivation.findings, *(f"cadrumo-runtime {finding}" for finding in authentication.findings))
    if findings:
        print("the command-operation join is not exact; the table was not written:")
        for finding in findings:
            print(f"  - {finding}")
        return 1
    connection_requests = derive_live_command_connection_requests() if "--connection-requests" in arguments else None
    rendered = render_command_operation_table(derivation, connection_requests, authentication=authentication)
    TABLE_PATH.write_text(rendered, encoding="utf-8", newline="\n")
    print(f"wrote {TABLE_PATH} ({len(derivation.operations)} commands)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
