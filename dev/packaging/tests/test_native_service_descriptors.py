"""Service admission images agree with each platform's desktop child launcher."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cadrumo.core.hashing import canonical_json_bytes, sha256_hex
from cadrumo_client.contracts.access_vocabulary import OperationsMode
from cadrumo_client.contracts.service_access import InstalledServiceDescriptor, ServiceCapability
from dev.packaging.native.hashing import digest
from dev.packaging.native.layout import application_images, entrypoint_files, load_layout
from dev.packaging.native.service_descriptors import (
    DOOR_SERVICE_ID,
    refresh_service_image_digests,
    stage_service_descriptors,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


@pytest.mark.parametrize(
    ("platform", "with_desktop", "expected_holder"),
    [
        ("windows-x64", True, "cadrumo.exe"),
        ("windows-x64", False, "bin/cadrumo-runtime.exe"),
        ("linux-x86-64", True, "bin/cadrumo-runtime"),
        ("macos-arm64", True, "bin/cadrumo-runtime"),
    ],
)
def test_holder_admission_binds_the_platform_launcher(
    tmp_path: Path, platform: str, with_desktop: bool, expected_holder: str
) -> None:
    layout = load_layout(platform)
    images = tuple(image for image in application_images(layout) if with_desktop or not image.desktop)
    for relative in [*entrypoint_files(layout).values(), *(image.package_path for image in images)]:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(relative.encode())

    relative = stage_service_descriptors(tmp_path, layout, images)

    descriptors = json.loads((tmp_path / relative).read_bytes())
    holder = next(item for item in descriptors if item["service_id"] == "desktop-session")
    assert holder["launch_image"] == expected_holder
    expected_arguments = ["--role", "runtime", "session", "hold"] if expected_holder == "cadrumo.exe" else None
    assert holder.get("launch_arguments") == expected_arguments
    assert holder["image_digest"] == digest(tmp_path / expected_holder)
    assert holder["allowed_parent_images"] == [
        {"launch_image": image.package_path, "image_digest": digest(tmp_path / image.package_path)}
        for image in images
        if image.desktop
    ]
    assert not holder["allow_descendants"]
    assert holder["operation_scope"]["operations"] == []
    expected_digest = holder.pop("descriptor_digest")
    assert expected_digest == sha256_hex(canonical_json_bytes(holder))


def test_only_the_agent_service_is_admitted_for_model_runs_through_the_runtime_contract(tmp_path: Path) -> None:
    layout = load_layout("windows-x64")
    images = application_images(layout)
    for relative in [*entrypoint_files(layout).values(), *(image.package_path for image in images)]:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(relative.encode())

    relative = stage_service_descriptors(tmp_path, layout, images)

    descriptors = {
        descriptor.service_id: descriptor
        for descriptor in (
            InstalledServiceDescriptor.model_validate_json(json.dumps(item))
            for item in json.loads((tmp_path / relative).read_bytes())
        )
    }
    assert {service_id for service_id, item in descriptors.items() if item.declares(ServiceCapability.MODEL_RUN)} == {
        "cadrumo-agent-service"
    }


def _staged(tmp_path: Path, platform: str, *, with_desktop: bool) -> tuple[dict[str, Any], str, list[dict[str, Any]]]:
    layout = load_layout(platform)
    images = tuple(image for image in application_images(layout) if with_desktop or not image.desktop)
    for relative in [*entrypoint_files(layout).values(), *(image.package_path for image in images)]:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(relative.encode())
    relative = stage_service_descriptors(tmp_path, layout, images)
    return layout, relative, json.loads((tmp_path / relative).read_bytes())


@pytest.mark.parametrize("platform", ["windows-x64", "linux-x86-64", "linux-aarch64", "macos-arm64"])
def test_the_door_is_its_own_image_started_only_by_a_desktop_image_with_no_authority(
    tmp_path: Path, platform: str
) -> None:
    layout, _relative, descriptors = _staged(tmp_path, platform, with_desktop=True)
    door = next(item for item in descriptors if item["service_id"] == DOOR_SERVICE_ID)
    image = entrypoint_files(layout)[DOOR_SERVICE_ID]
    assert image == f"bin/cadrumo-mcp-door{layout['entrypoint_suffix']}"
    assert door["launch_image"] == image
    assert door["image_digest"] == digest(tmp_path / image)
    assert door["image_digest"] != digest(tmp_path / entrypoint_files(layout)["cadrumo-mcp"])
    assert door["launch_module"] == "cadrumo_mcp.mcp.main"
    assert door["launch_arguments"] == ["--http"]
    desktop = [image for image in application_images(layout) if image.desktop]
    assert desktop
    assert door["allowed_parent_images"] == [
        {"launch_image": item.package_path, "image_digest": digest(tmp_path / item.package_path)} for item in desktop
    ]
    assert not door["allow_descendants"]
    assert door["record_capabilities"] == []
    parsed = InstalledServiceDescriptor.model_validate_json(json.dumps(door))
    assert parsed.operation_scope.operations_mode is OperationsMode.LISTED
    assert not parsed.operation_scope.operations
    assert not parsed.operation_scope.actions
    assert not parsed.operation_scope.allow_delegation
    assert parsed.service_capabilities == ()
    expected_digest = door.pop("descriptor_digest")
    assert expected_digest == sha256_hex(canonical_json_bytes(door))


def test_a_package_without_a_desktop_image_stages_no_door(tmp_path: Path) -> None:
    _layout, _relative, descriptors = _staged(tmp_path, "windows-x64", with_desktop=False)
    assert DOOR_SERVICE_ID not in {item["service_id"] for item in descriptors}


def test_a_quiescent_image_update_rebinds_the_door_and_its_desktop_parents(tmp_path: Path) -> None:
    layout, relative, _descriptors = _staged(tmp_path, "linux-x86-64", with_desktop=True)
    image = entrypoint_files(layout)[DOOR_SERVICE_ID]
    parent = next(item for item in application_images(layout) if item.desktop).package_path
    (tmp_path / image).write_bytes(b"updated door")
    (tmp_path / parent).write_bytes(b"updated desktop")

    refresh_service_image_digests(tmp_path, relative)

    door = next(
        item for item in json.loads((tmp_path / relative).read_bytes()) if item["service_id"] == DOOR_SERVICE_ID
    )
    assert door["image_digest"] == digest(tmp_path / image)
    assert door["allowed_parent_images"][0]["image_digest"] == digest(tmp_path / parent)
    expected_digest = door.pop("descriptor_digest")
    assert expected_digest == sha256_hex(canonical_json_bytes(door))
