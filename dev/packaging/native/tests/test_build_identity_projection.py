"""Component identities reach the C header, the version resources and the manifest; the package keeps its own."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ..assembly_identity import agent_closure, package_binaries, package_build_record, package_components
from ..build_stamp import SOURCE_COMMIT_VARIABLE, BuildStamp, ComponentIdentity, supplied_source_commit
from ..layout import application_images, load_layout
from ..metadata import LAYOUT_HEADER, generate, generate_unstamped

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]

STAMP = BuildStamp("2026101903", 412, "1980-10-19T08:30:00Z")


def test_the_shared_record_and_header_carry_the_interpreter_identity_and_both_display_versions(
    tmp_path: Path,
) -> None:
    # The Linux backend renders no resources, so no build tools are needed.
    generate(tmp_path, STAMP, tmp_path, target="linux-x86-64")
    record = json.loads((tmp_path / "build.json").read_text(encoding="utf-8"))
    version = record["version"]
    assert record["interpreter"] == {
        "build_id": "2026101903",
        "build_sequence": 412,
        "build_number": 412,
        "build_date": "1980-10-19T08:30:00Z",
    }
    # The package identity is allocated at staging, and the type belongs to each staged package.
    assert not {"build_id", "build_sequence", "build_type", "display_version"} & set(record)
    header = (tmp_path / "build_metadata.h").read_text(encoding="utf-8")
    assert '#define CADRUMO_BUILD_ID "2026101903"' in header
    assert '#define CADRUMO_BUILD_SEQUENCE "412"' in header
    assert '#define CADRUMO_BUILD_NUMBER "412"' in header
    assert f'#define CADRUMO_DISPLAY_VERSION_RELEASE "{version}+2026101903"' in header
    assert f'#define CADRUMO_DISPLAY_VERSION_DEBUG "{version}+2026101903.debug"' in header
    selection = header[header.index("#ifndef CADRUMO_BUILD_DEBUG") :]
    debug, release = selection.split("#else")
    assert '#define CADRUMO_BUILD_TYPE "debug"' in debug and "CADRUMO_DISPLAY_VERSION_DEBUG" in debug
    assert '#define CADRUMO_BUILD_TYPE "release"' in release and "CADRUMO_DISPLAY_VERSION_RELEASE" in release


def test_the_unstamped_outputs_are_the_stamped_run_s_identity_free_outputs_alone(tmp_path: Path) -> None:
    stamped, unstamped = tmp_path / "stamped", tmp_path / "unstamped"
    generate(stamped, STAMP, tmp_path, target="linux-x86-64")
    generate_unstamped(unstamped, target="linux-x86-64")
    assert sorted(path.name for path in unstamped.iterdir()) == [LAYOUT_HEADER]
    assert (unstamped / LAYOUT_HEADER).read_bytes() == (stamped / LAYOUT_HEADER).read_bytes()


def test_the_unstamped_windows_outputs_are_the_layout_header_and_the_identity_manifests(tmp_path: Path) -> None:
    generate_unstamped(tmp_path, target="windows-x86-64")
    manifests = [f"{image}-{kind}.manifest" for image in ("desktop", "process") for kind in ("development", "release")]
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted([LAYOUT_HEADER, *manifests])
    for name in manifests:
        assert b"urn:schemas-microsoft-com:msix.v1" in (tmp_path / name).read_bytes()


def _identity(component: str, build_id: str, sequence: int) -> ComponentIdentity:
    return ComponentIdentity(component, "0" * 64, "0.6.0", BuildStamp(build_id, sequence, "1980-10-19T08:30:00Z"))


def test_components_name_every_cadrumo_built_binary_with_its_own_component_build() -> None:
    layout = load_layout("windows-x86-64")
    identities = {
        "interpreter": _identity("interpreter", "2026101901", 1),
        "manager": _identity("manager", "2026101902", 2),
        "desktop": _identity("desktop", "2026101903", 3),
    }
    binaries = package_binaries(layout, interpreter=False, development=True, images=application_images(layout))
    components = package_components(binaries, identities, "debug")
    roles = {item["path"]: (item["name"], item["role"], item["component"]) for item in components}
    assert roles == {
        "python.exe": ("python", "interpreter", "interpreter"),
        "python_d.exe": ("python_d", "development-interpreter", "interpreter"),
        "bin/cadrumo_python.dll": ("cadrumo_python", "bridge", "interpreter"),
        "bin/aeat.exe": ("aeat", "entrypoint", "interpreter"),
        "bin/cadrumo-mcp.exe": ("cadrumo-mcp", "entrypoint", "interpreter"),
        "bin/cadrumo-mcp-door.exe": ("cadrumo-mcp-door", "entrypoint", "interpreter"),
        "bin/cadrumo-runtime.exe": ("cadrumo-runtime", "entrypoint", "interpreter"),
        "bin/cadrumo-agent-service.exe": ("cadrumo-agent-service", "entrypoint", "interpreter"),
        "bin/cadrumo-agent.exe": ("cadrumo-agent", "bundled-image", "interpreter"),
        "cadrumo.exe": ("cadrumo", "desktop", "desktop"),
        "cadrumo-manager.exe": ("cadrumo-manager", "manager", "manager"),
    }
    assert [item["path"] for item in components] == sorted(roles)
    manager = next(item for item in components if item["role"] == "manager")
    assert (manager["build_id"], manager["build_sequence"], manager["build_type"], manager["display_version"]) == (
        "2026101902",
        2,
        "debug",
        "0.6.0+2026101902.debug",
    )
    assert {item["build_id"] for item in components if item["component"] == "interpreter"} == {"2026101901"}
    interpreter_only = package_binaries(layout, interpreter=True, development=False, images=())
    assert [role for role, _ in interpreter_only] == ["bridge", "interpreter"]


def test_the_staged_record_carries_the_package_identity_beside_the_interpreter_identity() -> None:
    shared = {"version": "0.6.0", "interpreter": {"build_id": "2026101901", "build_number": 1}}
    commit = "0123456789abcdef0123456789abcdef01234567"
    record = package_build_record(
        shared, BuildStamp("2026101907", 7, "1980-10-19T09:00:00Z"), "release", source_commit=commit
    )
    assert record["interpreter"] == shared["interpreter"]
    assert (record["build_id"], record["build_sequence"], record["build_number"]) == ("2026101907", 7, 7)
    assert (record["build_type"], record["display_version"]) == ("release", "0.6.0+2026101907")
    assert record["source_commit"] == commit


def test_a_stage_built_without_a_supplied_commit_records_none_rather_than_a_guess() -> None:
    record = package_build_record(
        {"version": "0.6.0"}, BuildStamp("2026101907", 7, "1980-10-19T09:00:00Z"), "debug", source_commit=None
    )
    assert "source_commit" in record
    assert record["source_commit"] is None


def test_the_supplied_commit_is_read_from_the_builder_and_must_be_a_full_hash() -> None:
    commit = "fedcba9876543210fedcba9876543210fedcba98"
    assert supplied_source_commit({SOURCE_COMMIT_VARIABLE: commit}) == commit
    assert supplied_source_commit({SOURCE_COMMIT_VARIABLE: f" {commit}\n"}) == commit
    assert supplied_source_commit({}) is None
    assert supplied_source_commit({SOURCE_COMMIT_VARIABLE: ""}) is None
    for refused in ("fedcba9", commit.upper(), commit + "0", "HEAD", "dev"):
        with pytest.raises(ValueError, match=SOURCE_COMMIT_VARIABLE):
            supplied_source_commit({SOURCE_COMMIT_VARIABLE: refused})


def test_the_agent_closure_lists_its_installed_versions_by_name() -> None:
    installed = {"langgraph": "1.2.3", "anyio": "4.9.0", "cadrumo": "0.6.0", "cadrumo-agent": "0.4.0"}
    assert agent_closure(installed, ["langgraph", "anyio"]) == [
        {"name": "anyio", "version": "4.9.0"},
        {"name": "langgraph", "version": "1.2.3"},
    ]
