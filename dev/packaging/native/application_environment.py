"""Validate the package's application environment declaration and compile its launch profiles."""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import replace
from enum import StrEnum
from pathlib import Path
from typing import Any

from .environment_components import (
    declare_components,
    declare_host_classes,
    declare_native_host,
    declare_temporary_member,
)
from .environment_declaration_constants import (
    BASE_GROUPS,
    BASE_NAME,
    NAME,
    NAME_KINDS,
    NAME_ROLES,
    PATH_ENTRIES,
    PLATFORMS,
    SCHEMA,
    SLOT,
)
from .environment_declaration_primitives import (
    DECLARATION,
    fail,
    require_keys,
    require_list,
    require_strings,
    require_table,
)
from .environment_launch_vectors import declare_agent, declare_launch_vectors
from .environment_models import (
    ApplicationEnvironment,
    ExternalPathDefault,
    FixedValue,
    Invocation,
)
from .environment_path import declare_external_path_defaults
from .environment_profiles import declare_fixed, declare_invocations, declare_profiles
from .environment_root import declare_root, declare_vectors
from .operational_settings import parse_settings


def _names(raw: object) -> dict[str, dict[str, str]]:
    names: dict[str, dict[str, str]] = {}
    for name, entry in require_table(raw, "names").items():
        if not NAME.fullmatch(name):
            raise fail(f"name is not an upper-case environment name: {name!r}")
        entry = require_table(entry, f"names.{name}")
        require_keys(entry, f"names.{name}", {"kind", "role"})
        if entry["kind"] not in NAME_KINDS:
            raise fail(f"names.{name} has an undeclared kind {entry['kind']!r}")
        if entry["role"] not in NAME_ROLES:
            raise fail(f"names.{name} has an undeclared role {entry['role']!r}")
        names[name] = {"kind": entry["kind"], "role": entry["role"]}
    return names


def _groups(raw: object, names: Mapping[str, Mapping[str, str]]) -> dict[str, tuple[str, ...]]:
    groups: dict[str, tuple[str, ...]] = {}
    for group, members in require_table(raw, "groups").items():
        if not SLOT.fullmatch(group):
            raise fail(f"group name is malformed: {group!r}")
        groups[group] = require_strings(members, f"groups.{group}", NAME)
        for member in groups[group]:
            role = names.get(member, {}).get("role")
            if role not in {"location", "operator", "package"}:
                raise fail(
                    f"groups.{group} admits {member}, which is not a declared operator, location or package name"
                )
    return groups


def _base(raw: object) -> dict[str, dict[str, tuple[str, ...]]]:
    table = require_table(raw, "base")
    require_keys(table, "base", set(PLATFORMS))
    base: dict[str, dict[str, tuple[str, ...]]] = {}
    for platform in PLATFORMS:
        groups = require_table(table[platform], f"base.{platform}")
        require_keys(groups, f"base.{platform}", set(BASE_GROUPS))
        base[platform] = _base_groups(groups, platform)
        listed = _base_names(base[platform], platform)
        if len(listed) != len(set(listed)):
            raise fail(f"base.{platform} lists a name in more than one group")
        if platform == "windows" and any(name != name.upper() for name in listed):
            raise fail("base.windows names must be upper case; Windows compares names without case")
    return base


def _base_groups(groups: dict[str, Any], platform: str) -> dict[str, tuple[str, ...]]:
    return {
        group: require_strings(groups[group], f"base.{platform}.{group}", BASE_NAME) if groups[group] else ()
        for group in BASE_GROUPS
    }


def _base_names(groups: dict[str, tuple[str, ...]], platform: str) -> list[str]:
    names = [name for group in groups.values() for name in group]
    return [name.upper() for name in names] if platform == "windows" else names


def parse(text: str) -> ApplicationEnvironment:
    """Validate the declaration's text against schema 1."""
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise fail(f"is not valid TOML: {error}") from error
    require_keys(
        document,
        "the declaration",
        {"schema", "names", "groups", "base", "pins", "path", "profiles", "host_classes", "native_host"}
        | {"components", "root"},
        {"invocations", "launch_vectors", "agent", "package_fixed", "settings"},
    )
    if document["schema"] != SCHEMA or isinstance(document["schema"], bool):
        raise fail(f"schema must be {SCHEMA}")
    names = _names(document["names"])
    groups = _groups(document["groups"], names)
    base = _base(document["base"])
    pins = require_table(document["pins"], "pins")
    require_keys(pins, "pins", {"temporary", "temporary_member", "authority"})
    temporary = require_strings(pins["temporary"], "pins.temporary", NAME)
    if any(names.get(name, {}).get("role") != "pin" for name in temporary):
        raise fail("pins.temporary must list declared pin names")
    authority = declare_fixed(pins["authority"], "pins.authority", names, role="fixed")
    if authority.source != "layout_path":
        raise fail("pins.authority must name a layout path")
    temporary_member = declare_temporary_member(pins["temporary_member"])
    path, entries, external_path_defaults, windows_system, posix_system = _parse_path(document["path"], names, base)
    root_table = require_table(document["root"], "root")
    root = declare_root(root_table, names)
    profiles = declare_profiles(document["profiles"], names, groups, root["variable"])
    package_fixed = tuple(
        declare_fixed(value, f"package_fixed[{index}]", names, role="fixed", allow_build_setting=True)
        for index, value in enumerate(require_list(document.get("package_fixed", []), "package_fixed"))
    )
    _validate_package_fixed(package_fixed, profiles)
    _validate_agent_declaration(document, names, profiles)
    invocations = declare_invocations(document.get("invocations", []))
    native_host = declare_native_host(document["native_host"])
    _validate_profile_invocations(invocations, profiles)
    return ApplicationEnvironment(
        names=names,
        groups=groups,
        base=base,
        temporary=temporary,
        authority=authority,
        path_entries=entries,
        path_external=path["external"],
        external_path_defaults=external_path_defaults,
        windows_system=(
            windows_system["variable"],
            require_strings(windows_system["subpaths"], "path.windows_system.subpaths"),
        ),
        posix_system=posix_system,
        profiles=profiles,
        invocations=invocations,
        temporary_member=temporary_member,
        host_classes=declare_host_classes(document["host_classes"]),
        native_host=native_host,
        components=declare_components(document["components"], names),
        root=root,
        vectors=declare_vectors(root_table.get("vectors"), root),
        launch_vectors=declare_launch_vectors(document.get("launch_vectors", []), profiles, native_host),
        package_fixed=package_fixed,
        settings=parse_settings(document.get("settings", {})),
    )


def _validate_agent_declaration(
    document: dict[str, Any],
    names: Mapping[str, Mapping[str, str]],
    profiles: dict[str, dict[str, Any]],
) -> None:
    if "agent" in document:
        declare_agent(document["agent"], names, profiles)
    elif any(entry["agent_names"] for entry in profiles.values()):
        raise fail("a profile admits the agent's names, and the declaration has no agent table")


def _parse_path(
    raw: object, names: Mapping[str, Mapping[str, str]], base: Mapping[str, Mapping[str, tuple[str, ...]]]
) -> tuple[dict[str, Any], tuple[str, ...], tuple[ExternalPathDefault, ...], dict[str, Any], tuple[str, ...]]:
    path = require_table(raw, "path")
    require_keys(path, "path", {"entries", "external", "windows_system", "posix_system"}, {"external_defaults"})
    entries = require_strings(path["entries"], "path.entries")
    if not set(entries) <= PATH_ENTRIES or "executable" not in entries:
        raise fail(f"path.entries must be drawn from {sorted(PATH_ENTRIES)} and include executable")
    if names.get(path["external"], {}).get("kind") != "directory_list":
        raise fail("path.external must name a declared directory_list name")
    external_path_defaults = declare_external_path_defaults(path.get("external_defaults", []), base)
    windows_system = require_table(path["windows_system"], "path.windows_system")
    require_keys(windows_system, "path.windows_system", {"variable", "subpaths"})
    if not isinstance(windows_system["variable"], str) or not BASE_NAME.fullmatch(windows_system["variable"]):
        raise fail("path.windows_system.variable is malformed")
    if windows_system["variable"] not in base["windows"]["system"]:
        raise fail("path.windows_system.variable must be a windows system base name")
    posix_system = require_strings(path["posix_system"], "path.posix_system")
    if not all(entry.startswith("/") for entry in posix_system):
        raise fail("path.posix_system entries must be absolute")
    return path, entries, external_path_defaults, windows_system, posix_system


def _validate_package_fixed(package_fixed: tuple[FixedValue, ...], profiles: dict[str, dict[str, Any]]) -> None:
    if any(value.source != "build_setting" for value in package_fixed):
        raise fail("package_fixed must name build settings")
    package_names = {value.name for value in package_fixed}
    if len(package_names) != len(package_fixed):
        raise fail("package_fixed repeats a name")
    for entry in profiles.values():
        if package_names & {
            *entry["operator"],
            *entry["pass"],
            *(slot.name for slot in entry["slots"]),
            *(value.name for value in entry["fixed"]),
        }:
            raise fail("a profile cannot admit or override a package_fixed name")


def _validate_profile_invocations(invocations: tuple[Invocation, ...], profiles: dict[str, dict[str, Any]]) -> None:
    for invocation in invocations:
        if invocation.profile not in profiles:
            raise fail(f"an invocation selects an undeclared profile {invocation.profile!r}")
    for profile, entry in profiles.items():
        invoked = any(invocation.profile == profile for invocation in invocations)
        entry["invoked"] = invoked
    _validate_invocation_patterns(invocations, profiles)


def _validate_invocation_patterns(invocations: tuple[Invocation, ...], profiles: dict[str, dict[str, Any]]) -> None:
    for image in {entry["image"] for entry in profiles.values()}:
        defaults = [name for name, entry in profiles.items() if entry["image"] == image and not entry["invoked"]]
        if len(defaults) > 1:
            raise fail(f"image {image} has more than one profile without an invocation: {defaults}")
    _validate_platform_patterns(invocations, profiles)


def _validate_platform_patterns(invocations: tuple[Invocation, ...], profiles: dict[str, dict[str, Any]]) -> None:
    for platform in PLATFORMS:
        patterns = [
            (profiles[invocation.profile]["image"], invocation.arguments)
            for invocation in invocations
            if invocation.platform in {platform, "all"}
        ]
        if len(patterns) != len(set(patterns)):
            raise fail(f"two invocations share one image and argument pattern on {platform}")


def load(root: Path, *, package_values: Mapping[str, str] | None = None) -> ApplicationEnvironment:
    """Read declaration metadata without consulting publisher provisioning."""
    declaration = parse((root / DECLARATION).read_text(encoding="utf-8"))
    return declaration if package_values is None else _with_package_values(declaration, package_values)


def _with_package_values(declaration: ApplicationEnvironment, values: Mapping[str, str]) -> ApplicationEnvironment:
    expected = {fixed.name for fixed in declaration.package_fixed}
    if set(values) != expected or any(not value or "\0" in value for value in values.values()):
        raise fail("package-fixed build values are missing or invalid")
    vectors = tuple(
        {**vector, "environment": {**vector["environment"], **values}} if vector["refusal"] is None else vector
        for vector in declaration.launch_vectors
    )
    return replace(declaration, package_values=dict(values), launch_vectors=vectors)


class ContractProvisioning(StrEnum):
    """What a generated native contract binds for the declared package-fixed values."""

    PUBLISHER = "publisher"
    """The publisher's validated build provisioning: the only contract a package embeds."""
    NONE = "none"
    """No package-fixed value: host unit tests and lints build where no provisioning exists."""
    SYNTHETIC = "synthetic"
    """Obviously fake values, so launch tests exercise package-fixed values without the publisher's."""


def load_for_build(root: Path) -> ApplicationEnvironment:
    """Bind validated publisher provisioning for native contract generation."""
    return bind_build_provisioning(load(root), root)


def load_unprovisioned(root: Path) -> ApplicationEnvironment:
    """Read the declaration for a contract no package embeds: no package-fixed value is bound.

    Host unit tests and lints compile against this contract, so they build where no
    publisher provisioning exists; their launch profiles set no package-fixed name.
    """
    return replace(load(root), package_fixed=())


def load_synthetically_provisioned(root: Path) -> ApplicationEnvironment:
    """Bind an obviously fake value for every declared package-fixed setting.

    The launch tests of a test build compile against this contract, so they prove how
    package-fixed values reach every image without the publisher's provisioning.
    """
    from .synthetic_provisioning import synthetic_build_setting

    declaration = load(root)
    values = {fixed.name: synthetic_build_setting(fixed.value) for fixed in declaration.package_fixed}
    return _with_package_values(declaration, values)


def load_provisioned(root: Path, provisioning: ContractProvisioning) -> ApplicationEnvironment:
    """Read the declaration with the package-fixed values ``provisioning`` selects."""
    match provisioning:
        case ContractProvisioning.PUBLISHER:
            return load_for_build(root)
        case ContractProvisioning.NONE:
            return load_unprovisioned(root)
        case ContractProvisioning.SYNTHETIC:
            return load_synthetically_provisioned(root)


def bind_build_provisioning(declaration: ApplicationEnvironment, root: Path) -> ApplicationEnvironment:
    """Resolve declared fixed inputs through their canonical build owners."""
    from ..google_oauth import GOOGLE_OAUTH_ENV, build_client_json

    values: dict[str, str] = {}
    for fixed in declaration.package_fixed:
        if fixed.value != GOOGLE_OAUTH_ENV:
            raise fail("package_fixed names an unknown build setting")
        values[fixed.name] = build_client_json(root).get_secret_value()
    return _with_package_values(declaration, values)
