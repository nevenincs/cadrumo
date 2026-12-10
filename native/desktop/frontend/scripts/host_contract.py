"""Produce one desktop host module's wire types from the JSON schema of the host's own serde types.

Each module in :data:`HOST_CONTRACTS` keeps a schema file beside its Rust source, which a host unit test
keeps equal to the serde types the module sends and receives (``src-tauri/src/shell/host_schema.rs``
builds it). This module writes the window's TypeScript from that file, so the window reads the host's
types and never a copy of them:

* every definition the schema's ``roots``, port and commands reach, each under its schema name; a field
  the schema does not require may be left out of the wire;
* each generic of ``x-cadrumo-generics`` once, with its parameter, in place of the definitions the host
  instantiated it as (``AeatAccessOutcome_for_AeatLogoutResult`` is written ``AeatAccessOutcome<AeatLogoutResult>``);
* ``x-cadrumo-port``, the port the window implements over the module's commands, each method with its
  parameters and the answer it resolves to;
* ``x-cadrumo-commands``, the module's command catalogue as the window's command map names it: each
  command's arguments, or ``Authorized`` for a command that takes a raw body, and its result.

``scripts/host-contract.mjs`` drives this module and formats what it writes; run that, not this. Given
a module name, this module writes one JSON object to standard output: the repository's TypeScript
module bound as ``bound``, which the driver refuses a longer formatted module by, the frontend-relative
path of the module as ``target``, and the unformatted source as ``module``.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, cast, override

from dev.fixture_projections.typescript_wire_types import TypeScriptWriter, jsdoc, reach, refs, ts_name
from dev.quality.typescript_module_size import MAX_PHYSICAL_LINES

_SHELL: Final = Path(__file__).resolve().parents[2] / "src-tauri" / "src" / "shell"


@dataclass(frozen=True)
class Served:
    """A generated module of served models' window types, which a host schema may name types of."""

    specifier: str
    """How the host module's generated file imports it."""
    target: str
    """Its frontend-relative path, read for the types it exports."""


@dataclass(frozen=True)
class HostContract:
    """Where one module's schema is, the window module written from it, and what that module imports.

    ``served`` is the module whose types the schema names by ``x-cadrumo-reference``: documents the
    host relays unchanged, typed by the models that serve them rather than retyped by the host.
    """

    schema: Path
    target: str
    imports: tuple[str, ...] = ()
    served: Served | None = None


#: Each host module whose window types are generated, by the name the driver takes.
HOST_CONTRACTS: Final[Mapping[str, HostContract]] = {
    "aeat-access": HostContract(
        _SHELL / "aeat_access" / "aeat_access.schema.json",
        "src/shell/aeatAccessContract.ts",
        ('import type { Authorized } from "../ipc/contract";',),
    ),
    "agent-access": HostContract(
        _SHELL / "agent_access" / "agent_access.schema.json",
        "src/shell/agentAccessContract.ts",
        ('import type { Authorized } from "../ipc/contract";',),
    ),
    "sign-in": HostContract(_SHELL / "sign_in" / "sign_in.schema.json", "src/ipc/signInContract.ts"),
    "aeat-sync": HostContract(_SHELL / "aeat_sync" / "aeat_sync.schema.json", "src/shell/aeatSyncContract.ts"),
    "borrador-guide": HostContract(
        _SHELL / "aeat_sync" / "borrador_guide.schema.json", "src/shell/borradorGuideContract.ts"
    ),
    "setup": HostContract(_SHELL / "setup" / "setup.schema.json", "src/ipc/componentSetup.ts"),
    "installation": HostContract(
        _SHELL / "installation" / "installation.schema.json",
        "src/shell/installationHostContract.ts",
        ('import type { Authorized } from "../ipc/contract";',),
        Served("./installationContract", "src/shell/installationContract.ts"),
    ),
    "webview": HostContract(_SHELL / "webview.schema.json", "src/shell/webviewContract.ts"),
}

_PARAMETER: Final = "x-cadrumo-parameter"
"""Marks where a generic's parameter stands in the instance it is read from."""
_REFERENCE: Final = "x-cadrumo-reference"
"""Names a type of the contract's served module, for a document the host relays unchanged."""
_FRONTEND: Final = Path(__file__).resolve().parents[1]


def _served_names(node: object) -> set[str]:
    """Every served type ``node`` names by ``x-cadrumo-reference``, at any depth."""
    if isinstance(node, list):
        return {name for item in cast(list[object], node) for name in _served_names(item)}
    if not isinstance(node, dict):
        return set()
    mapping = cast(dict[str, object], node)
    named: set[str] = {cast(str, mapping[_REFERENCE])} if _REFERENCE in mapping else set()
    for value in mapping.values():
        named |= _served_names(value)
    return named


def _served_import(contract: HostContract, named: set[str]) -> str | None:
    """The import of the served types ``named``, each of which the served module must export."""
    if not named:
        return None
    if contract.served is None:
        raise SystemExit(
            f"the host's schema names served types but its contract names no served module: {sorted(named)}"
        )
    exported = set(
        re.findall(r"^export type (\w+)\b", (_FRONTEND / contract.served.target).read_text(encoding="utf-8"), re.M)
    )
    missing = sorted(named - exported)
    if missing:
        raise SystemExit(f"{contract.served.target} exports no {missing}")
    return f'import type {{ {", ".join(sorted(named))} }} from "{contract.served.specifier}";'


class HostWriter(TypeScriptWriter):
    """The TypeScript writer, reading also what serde's tagged enums and generics write into a schema."""

    def __init__(self, defs: Mapping[str, Any], generics: Mapping[str, tuple[str, Mapping[str, str]]]) -> None:
        """Write ``defs``; ``generics`` maps each generic to its parameter and its instances' arguments."""
        omittable = {
            name: frozenset(node["properties"]) - frozenset(node.get("required", ()))
            for name, node in defs.items()
            if isinstance(node, dict) and "properties" in node
        }
        super().__init__(defs, sent_only=set(), omittable=omittable)
        self._generics = generics
        self._instances = {
            instance: (generic, argument)
            for generic, (_, instances) in generics.items()
            for instance, argument in instances.items()
        }

    def instance(self, name: str) -> bool:
        """Whether ``name`` is a generic's instance, written as the generic with its argument."""
        return name in self._instances

    @override
    def type_of(self, node: Mapping[str, Any] | bool) -> str:
        """Also an inline object, a list of types, a parameter, and any JSON value (``true``)."""
        if isinstance(node, bool) or not node:
            return "unknown"
        if _REFERENCE in node:
            return cast(str, node[_REFERENCE])
        if _PARAMETER in node:
            return cast(str, node[_PARAMETER])
        if "$ref" not in node and "const" not in node and "enum" not in node and "properties" in node:
            return self._object_type(node)
        kinds = node.get("type")
        if isinstance(kinds, list):
            rest = {key: value for key, value in node.items() if key != "type"}
            return " | ".join(
                self.type_of({"type": kind} if kind == "null" else {**rest, "type": kind})
                for kind in cast(list[str], kinds)
            )
        return super().type_of(node)

    @override
    def _array_type(self, node: Mapping[str, Any]) -> str:
        """An array is written read-only: the window only reads what the host serves and hands over."""
        written = super()._array_type(node)
        return written if written.startswith("[") else f"readonly {written}"

    def _object_type(self, node: Mapping[str, Any]) -> str:
        required = set(node.get("required", ()))
        fields = [
            f"{prop}{'' if prop in required else '?'}: {self.type_of(schema)}"
            for prop, schema in node["properties"].items()
        ]
        return "{ " + "; ".join(fields) + " }"

    @override
    def _reference_type(self, reference: str) -> str:
        name = reference.rsplit("/", 1)[-1]
        if name in self._instances:
            generic, argument = self._instances[name]
            return f"{generic}<{self._reference_type('#/$defs/' + argument)}>"
        return super()._reference_type(reference)

    def generic(self, name: str) -> str:
        """The generic ``name`` with its parameter, read from its instances, which must agree."""
        parameter, instances = self._generics[name]
        nodes = [
            cast(dict[str, Any], _parameterised(self._defs[instance], argument, parameter))
            for instance, argument in instances.items()
        ]
        if len({json.dumps(node, sort_keys=True) for node in nodes}) != 1:
            raise SystemExit(f"the instances of {name} differ beyond their parameter {parameter}")
        node = nodes[0]
        lines = jsdoc(node.get("description"), indent="")
        lines.append(f"export type {name}<{parameter}> = {self.type_of(node)};")
        return "\n".join(lines)


def _parameterised(node: object, argument: str, parameter: str) -> object:
    """``node`` with each reference to ``argument`` replaced by the parameter, its name dropped."""
    if isinstance(node, list):
        return [_parameterised(item, argument, parameter) for item in cast(list[object], node)]
    if not isinstance(node, dict):
        return node
    mapping = cast(dict[str, object], node)
    if mapping.get("$ref") == f"#/$defs/{argument}":
        return {_PARAMETER: parameter}
    return {key: _parameterised(value, argument, parameter) for key, value in mapping.items() if key != "title"}


def port_definition(port: Mapping[str, Any], writer: HostWriter) -> str:
    """The exported port type, one method per entry of the schema's port section."""
    lines = jsdoc(port.get("description"), indent="")
    lines.append(f"export type {port['name']} = {{")
    for method in port["methods"]:
        parameters = ", ".join(
            f"{parameter['name']}: {writer.type_of(parameter['schema'])}" for parameter in method["parameters"]
        )
        lines.extend(jsdoc(method.get("description"), indent="  "))
        lines.append(f"  {method['method']}({parameters}): Promise<{writer.type_of(method['result'])}>;")
    lines.append("};")
    return "\n".join(lines)


def commands_definition(catalogue: Mapping[str, Any], writer: HostWriter) -> str:
    """The exported command catalogue: each command's arguments, or a raw body, and its result."""
    lines = jsdoc(catalogue.get("description"), indent="")
    lines.append(f"export interface {catalogue['name']} {{")
    for command in catalogue["commands"]:
        arguments = command["args"]
        if arguments is None:
            args = "Authorized"
        elif not arguments:
            # `{}` admits any non-null value; a command that takes nothing takes an empty record.
            args = "Record<never, never>"
        else:
            args = "{ " + "; ".join(f"{item['name']}: {writer.type_of(item['schema'])}" for item in arguments) + " }"
        lines.extend(jsdoc(command.get("description"), indent="  "))
        lines.append(f"  {command['command']}: {{ args: {args}; result: {writer.type_of(command['result'])} }};")
    lines.append("}")
    return "\n".join(lines)


def _in_field_order(node: object) -> object:
    """``node`` with each object's properties in the order the host declares them.

    The schema lists properties alphabetically but ``required`` in declaration order, which every
    property the host serialises is part of.
    """
    if isinstance(node, list):
        return [_in_field_order(item) for item in cast(list[object], node)]
    if not isinstance(node, dict):
        return node
    mapping = {key: _in_field_order(value) for key, value in cast(dict[str, object], node).items()}
    properties = mapping.get("properties")
    if isinstance(properties, dict):
        fields = cast(dict[str, object], properties)
        declared = [name for name in cast(list[str], mapping.get("required", [])) if name in fields]
        mapping["properties"] = {name: fields[name] for name in [*declared, *sorted(set(fields) - set(declared))]}
    return mapping


def _sections(document: Mapping[str, Any]) -> list[Any]:
    port = document.get("x-cadrumo-port")
    commands = document.get("x-cadrumo-commands")
    return [section for section in (port, commands) if section is not None]


def render(name: str) -> str:
    """The generated module of host module ``name``, before the frontend's formatter writes it."""
    contract = HOST_CONTRACTS[name]
    document = cast(dict[str, Any], _in_field_order(json.loads(contract.schema.read_text(encoding="utf-8"))))
    defs = cast(dict[str, Any], document["$defs"])
    named = {each for node in [*defs.values(), *_sections(document)] for each in refs(node)}
    unknown = sorted(named - set(defs))
    if unknown:
        raise SystemExit(f"the host's schema names definitions it does not define: {unknown}")
    generics = {
        generic["name"]: (generic["parameter"], generic["instances"])
        for generic in document.get("x-cadrumo-generics", ())
    }
    writer = HostWriter(defs, generics)
    start = [*document["roots"], *(each for section in _sections(document) for each in refs(section))]
    reached = reach(defs, start)
    names = sorted(
        (each for each in reached if not writer.instance(each) and not writer.inlined(each)),
        key=ts_name,
    )
    definitions = [writer.generic(generic) for generic in sorted(generics)]
    definitions.extend(writer.definition(each) for each in names)
    if (port := document.get("x-cadrumo-port")) is not None:
        definitions.append(port_definition(port, writer))
    if (commands := document.get("x-cadrumo-commands")) is not None:
        definitions.append(commands_definition(commands, writer))
    relative = contract.schema.relative_to(_SHELL.parents[2]).as_posix()
    header = (
        "// Generated by scripts/host_contract.py from the JSON schema of the desktop\n"
        f"// host's own types, {relative}; do not edit. Regenerate with\n"
        f"// `node scripts/host-contract.mjs --module {name}`; `--check` fails when it is stale.\n"
    )
    served = _served_import(contract, _served_names([*(defs[each] for each in reached), *_sections(document)]))
    imports = "".join(line + "\n" for line in (*contract.imports, *((served,) if served is not None else ())))
    return header + (("\n" + imports) if imports else "") + "\n" + "\n\n".join(definitions) + "\n"


def main() -> None:
    """Write the module bound, the target and the unformatted module of the named host module."""
    if len(sys.argv) != 2 or sys.argv[1] not in HOST_CONTRACTS:
        raise SystemExit(f"name one host module: {sorted(HOST_CONTRACTS)}")
    name = sys.argv[1]
    sys.stdout.write(
        json.dumps(
            {"bound": MAX_PHYSICAL_LINES, "target": HOST_CONTRACTS[name].target, "module": render(name)},
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
