"""Bind service admission policy to the final staged native image bytes."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from cadrumo.adapters.persistence.storage.secure_object_namespaces import (
    ATTACHMENT_DISCLOSURE_GRANTS_NAMESPACE,
    ATTACHMENT_RELEASE_LEDGER_NAMESPACE,
    EXTENSION_SETTINGS_NAMESPACE,
    LOCAL_MODEL_LIST_NAMESPACE,
)
from cadrumo.application.operations.person_acts import operation_is_persons_act
from cadrumo.core.hashing import canonical_json_bytes, sha256_hex
from cadrumo_client.contracts.access_vocabulary import AccessAction
from cadrumo_client.contracts.model_runs import MODEL_RUN_CAPABILITY, MODEL_RUN_LANE_ID_PATTERN

from .hashing import digest
from .layout import ApplicationImage, entrypoint_files

if TYPE_CHECKING:
    from cadrumo.application.operations.contract_manifest import ManifestOperationRegistry

# The leading arguments that start the runtime console script as a role of the desktop image.
_RUNTIME_ROLE = ("--role", "runtime")
# The network MCP door's own image, its fixed module, and the leading argument that makes it serve HTTP.
DOOR_SERVICE_ID = "cadrumo-mcp-door"
_DOOR_MODULE = "cadrumo_mcp.mcp.main"
_DOOR_ARGUMENTS = ("--http",)


def _public_operations(build_registry: Callable[[], ManifestOperationRegistry]) -> list[str]:
    registry = build_registry()
    operations = sorted(
        contract.definition_id
        for contract in registry.public_contract_set.definitions
        if not operation_is_persons_act(
            contract.definition_id, ephemeral_secret_required=contract.ephemeral_secret_required
        )
    )
    return operations


def stage_service_descriptors(root: Path, layout: dict[str, Any], images: tuple[ApplicationImage, ...]) -> str:
    """Write immutable policy only after relocation has fixed executable hashes."""
    from cadrumo.entrypoints.operation_composition import build_manifest_operation_registry

    entrypoints = entrypoint_files(layout)
    operations = _public_operations(build_manifest_operation_registry)
    ceiling = {
        "operations": operations,
        "actions": sorted(action.value for action in AccessAction),
        "disclosures": [],
        "periods": None,
        "allow_period_independent": True,
        "allow_delegation": False,
        "allow_changes_records": True,
        "allow_network": True,
    }
    service: dict[str, Any] = {
        "service_id": "cadrumo-agent-service",
        "launch_image": entrypoints["cadrumo-agent-service"],
        "launch_module": "cadrumo_agent_service.bootstrap",
        "image_digest": digest(root / entrypoints["cadrumo-agent-service"]),
        "record_capabilities": [
            {
                "capability": "provider-settings",
                "namespace": EXTENSION_SETTINGS_NAMESPACE.namespace,
                "schema_version": EXTENSION_SETTINGS_NAMESPACE.schema_version,
                "classification": EXTENSION_SETTINGS_NAMESPACE.sensitivity.value,
                # A provider-settings record is keyed by its lane id.
                "key_pattern": MODEL_RUN_LANE_ID_PATTERN,
                "maximum_bytes": 32768,
                "actions": ["read", "write", "delete", "generation"],
            },
            # The person's local model list, in its own namespace so a list
            # change never moves the provider-settings generation.
            {
                "capability": "model-role-selections",
                "namespace": LOCAL_MODEL_LIST_NAMESPACE.namespace,
                "schema_version": LOCAL_MODEL_LIST_NAMESPACE.schema_version,
                "classification": LOCAL_MODEL_LIST_NAMESPACE.sensitivity.value,
                "key_pattern": "^selections$",
                "maximum_bytes": 32768,
                "actions": ["read", "write", "delete", "generation"],
            },
            # The person's remembered attachment grants, and an append-only
            # account of every release: its capability cannot delete a record.
            {
                "capability": "attachment-disclosure-grants",
                "namespace": ATTACHMENT_DISCLOSURE_GRANTS_NAMESPACE.namespace,
                "schema_version": ATTACHMENT_DISCLOSURE_GRANTS_NAMESPACE.schema_version,
                "classification": ATTACHMENT_DISCLOSURE_GRANTS_NAMESPACE.sensitivity.value,
                "key_pattern": "^remembered$",
                "maximum_bytes": 32768,
                "actions": ["read", "write", "delete", "generation"],
            },
            {
                "capability": "attachment-release-ledger",
                "namespace": ATTACHMENT_RELEASE_LEDGER_NAMESPACE.namespace,
                "schema_version": ATTACHMENT_RELEASE_LEDGER_NAMESPACE.schema_version,
                "classification": ATTACHMENT_RELEASE_LEDGER_NAMESPACE.sensitivity.value,
                "key_pattern": "^release-[0-9a-f]{32}$",
                "maximum_bytes": 2048,
                "actions": ["read", "write"],
            },
        ],
        # Hosted MCP processes attend through this service's session. The runtime
        # verifies their process ancestry and intersects their scope with this
        # ceiling; they retain the original human session as their authority root.
        "operation_scope": dict(ceiling, allow_delegation=True),
        "allow_descendants": True,
        "allowed_parent_images": [],
        # Profile workers' model runs reach cadrumo-agent only through this service.
        "service_capabilities": [MODEL_RUN_CAPABILITY],
    }
    parents = [
        {"launch_image": image.package_path, "image_digest": digest(root / image.package_path)}
        for image in images
        if image.desktop
    ]
    holder_image = entrypoints["cadrumo-runtime"]
    holder_arguments: list[str] = []
    if layout["backend"] == "windows" and parents:
        # Windows hosts the desktop's runtime children in its own role-dispatch image, which
        # also runs the runtime and its workers, so the holder is bound to its invocation.
        holder_image = parents[0]["launch_image"]
        holder_arguments = [*_RUNTIME_ROLE, "session", "hold"]
    holder: dict[str, Any] = {
        "service_id": "desktop-session",
        "launch_image": holder_image,
        "launch_module": "cadrumo_runtime.host.bootstrap",
        "image_digest": digest(root / holder_image),
        "record_capabilities": [],
        "operation_scope": dict(ceiling, operations=[], actions=[]),
        "allow_descendants": False,
        "allowed_parent_images": parents,
    }
    if holder_arguments:
        holder["launch_arguments"] = holder_arguments
    staged = [service, holder]
    if parents:
        # The door is started by the desktop application and only verifies keys: the runtime
        # grants its class on the desktop's registration, never by this descriptor's scope.
        door_image = entrypoints[DOOR_SERVICE_ID]
        staged.append(
            {
                "service_id": DOOR_SERVICE_ID,
                "launch_image": door_image,
                "launch_module": _DOOR_MODULE,
                "image_digest": digest(root / door_image),
                "record_capabilities": [],
                "operation_scope": dict(ceiling, operations=[], actions=[]),
                "allow_descendants": False,
                "allowed_parent_images": parents,
                "launch_arguments": list(_DOOR_ARGUMENTS),
            }
        )
    descriptors: list[Mapping[str, Any]] = []
    for descriptor in staged:
        descriptor["descriptor_digest"] = sha256_hex(canonical_json_bytes(descriptor))
        descriptors.append(descriptor)
    relative = layout["files"]["service_descriptors"]
    if not isinstance(relative, str):
        raise TypeError("service descriptor member must be a string")
    destination = root / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(canonical_json_bytes(descriptors))
    return relative


def refresh_service_image_digests(root: Path, relative: str) -> None:
    """Preserve staged policy while rebinding a quiescent native image update."""
    path = root / relative
    descriptors = json.loads(path.read_bytes())
    if not isinstance(descriptors, list):
        raise ValueError("service descriptor inventory must be a list")
    for descriptor in descriptors:
        expected = descriptor.pop("descriptor_digest")
        if sha256_hex(canonical_json_bytes(descriptor)) != expected:
            raise ValueError("staged descriptor policy digest differs")
        members = [descriptor, *descriptor["allowed_parent_images"]]
        for member in members:
            image = root / member["launch_image"]
            if (
                not image.resolve(strict=True).is_relative_to(root.resolve(strict=True))
                or image.is_symlink()
                or image.is_junction()
            ):
                raise ValueError("staged descriptor image escapes the package")
            member["image_digest"] = digest(image)
        descriptor["descriptor_digest"] = sha256_hex(canonical_json_bytes(descriptor))
    path.write_bytes(canonical_json_bytes(descriptors))
