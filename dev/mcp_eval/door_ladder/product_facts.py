"""Read what the product offers, from the product itself, for capability detection.

The facts come from three places only: the door entry's own help, the
operation contract manifest the product ships (with each key operation's
result schema), and the product's contract and door packages read as source
(frame vocabulary, string literals, public names). Nothing here reads a plan,
a ledger or a list of what has been built.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import inspect
import json
import pkgutil
import re
import sys
import sysconfig
import typing
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Final

from pydantic import BaseModel

from dev.packaging.command_execution import run_command

_HELP_SECONDS: Final = 60.0
_CONTRACTS_PACKAGE: Final = "cadrumo_client.contracts"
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


def _literal_values(annotation: object) -> Iterator[str]:
    if typing.get_origin(annotation) is typing.Literal:
        yield from (value for value in typing.get_args(annotation) if isinstance(value, str))


def _contract_modules() -> Iterator[object]:
    package = importlib.import_module(_CONTRACTS_PACKAGE)
    for module in pkgutil.iter_modules(package.__path__):
        yield importlib.import_module(f"{_CONTRACTS_PACKAGE}.{module.name}")


def contract_vocabulary() -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    """Return the frame actions, the frame and reply kinds, and the class and module names of the contracts."""
    actions: set[str] = set()
    kinds: set[str] = set()
    names: set[str] = set()
    for module in _contract_modules():
        module_name = getattr(module, "__name__", "")
        names.add(module_name.rsplit(".", 1)[-1])
        for name, value in vars(module).items():
            if not inspect.isclass(value) or value.__module__ != module_name:
                continue
            names.add(name)
            if not issubclass(value, BaseModel):
                continue
            for field_name, field_info in value.model_fields.items():
                if field_name == "action":
                    actions.update(_literal_values(field_info.annotation))
                elif field_name == "kind":
                    kinds.update(_literal_values(field_info.annotation))
    return frozenset(actions), frozenset(kinds), frozenset(names)


def _source_files(package: str) -> Iterator[Path]:
    spec = importlib.util.find_spec(package)
    if spec is None or spec.submodule_search_locations is None:
        raise RuntimeError(f"the product package {package} is not installed")
    for location in spec.submodule_search_locations:
        for path in sorted(Path(location).rglob("*.py")):
            if "tests" not in path.relative_to(location).parts:
                yield path


def _module_names(tree: ast.Module) -> Iterator[str]:
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.name
        elif isinstance(node, ast.Assign):
            yield from (target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            yield node.target.id


def door_source_vocabulary() -> tuple[frozenset[str], frozenset[str]]:
    """Return every string literal and every module-level name of the door package's own modules."""
    literals: set[str] = set()
    names: set[str] = set()
    for path in _source_files(_DOOR_PACKAGE):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        names.update(_module_names(tree))
        literals.update(
            node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)
        )
    return frozenset(literals), frozenset(names)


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


def gather_product_facts(entry: Path | None = None) -> ProductFacts:
    """Ask the product in this environment for every fact the parts are detected from."""
    from cadrumo.application.operations.contract_manifest import load_operation_contract_manifest

    operation_ids = frozenset(load_operation_contract_manifest().entries)
    actions, kinds, names = contract_vocabulary()
    literals, door_names = door_source_vocabulary()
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
    )
