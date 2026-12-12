"""Read what the product offers, from the product itself, for capability detection.

The facts come from four places only: the door entry's own help, the
operation contract manifest the product ships (with each key operation's
result schema), the product's contract and door packages read as source
(frame vocabulary, string literals, public names), and a real runtime of this
environment asked which door frames it serves. Nothing here reads a plan, a
ledger or a list of what has been built.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import re
import sys
import sysconfig
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Final

from dev.first_party_source import is_test_source
from dev.packaging.command_execution import run_command

_HELP_SECONDS: Final = 60.0
_CONTRACTS_PACKAGE: Final = "cadrumo_client.contracts"
_CLIENT_PACKAGE: Final = "cadrumo_client"
_DOOR_PACKAGE: Final = "cadrumo_mcp"
_REDACTION_MODULE: Final = "cadrumo.core.redaction.rules"


@dataclass(frozen=True, slots=True)
class ProductFacts:
    """The product vocabulary a part's detection may consult."""

    door_help: str
    operation_ids: frozenset[str]
    frame_actions: frozenset[str]
    frame_kinds: frozenset[str]
    contract_names: frozenset[str]
    door_literals: frozenset[str]
    door_names: frozenset[str]
    redaction_names: frozenset[str]
    key_result_schemas: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    served_frames: frozenset[str] = frozenset()
    """The door frame actions a real runtime answered with anything but its guard's refusal."""
    contract_fields: frozenset[str] = frozenset()
    """Every field of a contract class, as ``Class.field``."""
    frame_senders: Mapping[str, frozenset[str]] = field(default_factory=lambda: MappingProxyType({}))
    """Per frame action, the client functions that build that frame or call one that does."""
    door_calls: frozenset[str] = frozenset()
    """Every function and method name the door package's own modules call or hand to a call."""


def operation_tokens(definition_id: str) -> frozenset[str]:
    """Split an operation id into its lower-case words."""
    return frozenset(str(token) for token in re.split(r"[.\-_]", definition_id.lower()) if token)


def door_entry_path() -> Path:
    """Return this environment's door entry: the ``cadrumo-mcp`` console script."""
    suffix = ".exe" if sys.platform == "win32" else ""
    return Path(sysconfig.get_path("scripts")) / f"cadrumo-mcp{suffix}"


def door_help(entry: Path) -> str:
    """Return the door entry's ``--help`` text; a door that cannot answer it is a broken product."""
    completed = run_command([str(entry), "--help"], cwd=entry.parent, timeout_seconds=_HELP_SECONDS, errors="replace")
    if completed.returncode != 0 or not completed.stdout.strip():
        raise RuntimeError(f"the door entry did not answer --help (exit {completed.returncode})")
    return completed.stdout


def _literal_strings(node: ast.expr | None, aliases: Mapping[str, frozenset[str]]) -> frozenset[str]:
    """Return the strings a ``Literal[...]`` annotation, or a name bound to one, admits."""
    empty = frozenset[str]()
    if isinstance(node, ast.Name):
        return aliases.get(node.id, empty)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _literal_strings(node.left, aliases) | _literal_strings(node.right, aliases)
    if not isinstance(node, ast.Subscript):
        return empty
    head = node.value
    if (isinstance(head, ast.Name) and head.id == "Literal") or (
        isinstance(head, ast.Attribute) and head.attr == "Literal"
    ):
        items = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
        return frozenset(
            str(item.value) for item in items if isinstance(item, ast.Constant) and isinstance(item.value, str)
        )
    if isinstance(head, ast.Name) and head.id == "Annotated":
        first = node.slice.elts[0] if isinstance(node.slice, ast.Tuple) else node.slice
        return _literal_strings(first, aliases)
    return empty


def _literal_aliases(trees: Mapping[Path, ast.Module]) -> dict[str, frozenset[str]]:
    """Return the package's module-level names bound to a ``Literal[...]`` of strings."""
    aliases: dict[str, frozenset[str]] = {}
    for tree in trees.values():
        for node in tree.body:
            if isinstance(node, ast.TypeAlias):
                name, value = node.name.id, node.value
            elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                name, value = node.targets[0].id, node.value
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
                name, value = node.target.id, node.value
            else:
                continue
            found = _literal_strings(value, {})
            if found:
                aliases[name] = found
    return aliases


def contract_vocabulary() -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    """Return the frame actions, the frame and reply kinds, and the class and module names of the contracts.

    The contracts are read as source: the strings each ``action`` and ``kind``
    field's ``Literal`` annotation admits, directly or through a named alias of
    the package, and every top-level class and module name.
    """
    trees = {path: ast.parse(path.read_text(encoding="utf-8")) for path in _source_files(_CONTRACTS_PACKAGE)}
    aliases = _literal_aliases(trees)
    actions: set[str] = set()
    kinds: set[str] = set()
    names: set[str] = set()
    for path, tree in trees.items():
        if path.stem != "__init__":
            names.add(path.stem)
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            names.add(node.name)
            for member in node.body:
                if not isinstance(member, ast.AnnAssign) or not isinstance(member.target, ast.Name):
                    continue
                if member.target.id == "action":
                    actions.update(_literal_strings(member.annotation, aliases))
                elif member.target.id == "kind":
                    kinds.update(_literal_strings(member.annotation, aliases))
    return frozenset(actions), frozenset(kinds), frozenset(names)


def contract_fields() -> frozenset[str]:
    """Return every annotated field of a contract class, as ``Class.field``."""
    fields: set[str] = set()
    for path in _source_files(_CONTRACTS_PACKAGE):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.ClassDef):
                fields.update(
                    f"{node.name}.{member.target.id}"
                    for member in node.body
                    if isinstance(member, ast.AnnAssign) and isinstance(member.target, ast.Name)
                )
    return frozenset(fields)


def _callable_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _called_names(node: ast.AST) -> frozenset[str]:
    """Return the names ``node`` calls, or hands to a call as a callable to run, by plain or last dotted name."""
    called: set[str] = set()
    for item in ast.walk(node):
        if isinstance(item, ast.Call):
            for target in (item.func, *item.args):
                name = _callable_name(target)
                if name is not None:
                    called.add(name)
    return frozenset(called)


def frame_senders() -> Mapping[str, frozenset[str]]:
    """Return, per contract frame action, the client functions that build that frame or call one that does.

    A frame class is the contract class whose ``action`` admits the action;
    the senders close over calls within the client package, so a method that
    calls a function that builds the frame sends it too.
    """
    contract_trees = {path: ast.parse(path.read_text(encoding="utf-8")) for path in _source_files(_CONTRACTS_PACKAGE)}
    aliases = _literal_aliases(contract_trees)
    classes: dict[str, frozenset[str]] = {}
    for tree in contract_trees.values():
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            for member in node.body:
                if (
                    isinstance(member, ast.AnnAssign)
                    and isinstance(member.target, ast.Name)
                    and member.target.id == "action"
                ):
                    classes[node.name] = _literal_strings(member.annotation, aliases)
    functions: list[tuple[str, frozenset[str]]] = [
        (node.name, _called_names(node))
        for path in _source_files(_CLIENT_PACKAGE)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    senders: dict[str, frozenset[str]] = {}
    for action in sorted({action for actions in classes.values() for action in actions}):
        frame_classes = frozenset(name for name, actions in classes.items() if action in actions)
        reached = set(frame_classes)
        while True:
            grown = reached | {name for name, called in functions if called & reached}
            if grown == reached:
                break
            reached = grown
        senders[action] = frozenset(reached - frame_classes)
    return MappingProxyType(senders)


def _source_files(package: str) -> Iterator[Path]:
    spec = importlib.util.find_spec(package)
    if spec is None or spec.submodule_search_locations is None:
        raise RuntimeError(f"the product package {package} is not installed")
    for location in spec.submodule_search_locations:
        for path in sorted(Path(location).rglob("*.py")):
            if not is_test_source(path, root=location):
                yield path


def _module_names(tree: ast.Module) -> Iterator[str]:
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.name
        elif isinstance(node, ast.Assign):
            yield from (target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            yield node.target.id


def door_source_vocabulary() -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    """Return every string literal, module-level name and called name of the door package's own modules."""
    literals: set[str] = set()
    names: set[str] = set()
    calls: set[str] = set()
    for path in _source_files(_DOOR_PACKAGE):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        names.update(_module_names(tree))
        calls.update(_called_names(tree))
        literals.update(
            node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)
        )
    return frozenset(literals), frozenset(names), frozenset(calls)


def redaction_rule_names() -> frozenset[str]:
    """Return the module-level names of the product's redaction rules."""
    spec = importlib.util.find_spec(_REDACTION_MODULE)
    if spec is None or spec.origin is None:
        raise RuntimeError("the product's redaction rules are not installed")
    path = Path(spec.origin)
    return frozenset(_module_names(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))))


def key_result_schemas(operation_ids: frozenset[str]) -> Mapping[str, str]:
    """Return the JSON result schema of each registered operation whose id names a key."""
    from cadrumo.entrypoints.operation_composition import build_manifest_operation_registry

    keyed = sorted(item for item in operation_ids if operation_tokens(item) & {"key", "keys"})
    if not keyed:
        return MappingProxyType(dict[str, str]())
    registry = build_manifest_operation_registry()
    schemas: dict[str, str] = {}
    for definition_id in keyed:
        result_type = registry.lookup(definition_id).result_type
        if result_type is not None:
            schemas[definition_id] = json.dumps(result_type.model_json_schema(), sort_keys=True)
    return MappingProxyType(schemas)


def gather_product_facts(run_directory: Path, entry: Path | None = None) -> ProductFacts:
    """Ask the product in this environment for every fact the parts are detected from.

    The served door frames are read from a runtime started on a fresh marked
    root under ``run_directory``.
    """
    from cadrumo.application.operations.contract_manifest import load_operation_contract_manifest

    from .harness import environment_programs
    from .served_frames import runtime_served_frames

    operation_ids = frozenset(load_operation_contract_manifest().entries)
    actions, kinds, names = contract_vocabulary()
    literals, door_names, door_calls = door_source_vocabulary()
    return ProductFacts(
        door_help=door_help(door_entry_path() if entry is None else entry),
        operation_ids=operation_ids,
        frame_actions=actions,
        frame_kinds=kinds,
        contract_names=names,
        door_literals=literals,
        door_names=door_names,
        redaction_names=redaction_rule_names(),
        key_result_schemas=key_result_schemas(operation_ids),
        served_frames=runtime_served_frames(environment_programs(), run_directory / "served-frames"),
        contract_fields=contract_fields(),
        frame_senders=frame_senders(),
        door_calls=door_calls,
    )
