"""A full profile export still carries evidence bundles a profile stored earlier.

The product no longer writes or reads evidence bundles, but their namespace
stays registered because a stored profile can still hold rows in it. A full
custody export must carry every populated namespace under its natural key, so
the carry recovers each bundle's identifier from the stored envelope alone.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import ClassVar, Final, override

import pytest
from pydantic import BaseModel, ConfigDict

from .....core.storage_taxonomy import StorageCustodyProfile
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from ..envelope.secure_bound_repository import SecureBoundRepository
from ..profile_custody_carry import collect_profile_custody_carry
from ..runtime_repository import secure_object_repository_for_active_bucket
from ..secure_object_namespaces import APPLICATION_EVIDENCE_BUNDLE_NAMESPACE
from .secure_sql import isolated_runtime_profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_BUNDLE_ID = "c" * 64
_WORK_UNIT_ID = "d" * 64


class _StoredBundle(BaseModel):
    """The shape an evidence bundle was stored with: its key plus fields the carry never reads."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bundle_id: str
    manifest_version: int
    work_unit_id: str
    notes: str


class _StoredBundleRepository(SecureBoundRepository[_StoredBundle]):
    namespace: ClassVar[str] = APPLICATION_EVIDENCE_BUNDLE_NAMESPACE.namespace
    sensitivity: ClassVar = APPLICATION_EVIDENCE_BUNDLE_NAMESPACE.sensitivity
    schema_version: ClassVar[int] = APPLICATION_EVIDENCE_BUNDLE_NAMESPACE.schema_version
    payload_type: Final[type[_StoredBundle]] = _StoredBundle

    @override
    def extract_identifier(self, payload: _StoredBundle) -> str:
        return payload.bundle_id


def test_a_stored_evidence_bundle_is_carried_under_its_bundle_id_with_the_stored_payload(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    namespace = APPLICATION_EVIDENCE_BUNDLE_NAMESPACE
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        objects = secure_object_repository_for_active_bucket()
        _StoredBundleRepository(objects=objects).save(
            _StoredBundle(bundle_id=_BUNDLE_ID, manifest_version=1, work_unit_id=_WORK_UNIT_ID, notes="synthetic")
        )
        material = collect_profile_custody_carry(
            bucket_id=profile.bucket_id,
            profile=StorageCustodyProfile.FULL,
            profile_decode_context=operation.profile_decode_context(),
            operation=operation,
        )
        carried = [item for item in material.carried_objects if item.namespace == namespace.namespace]
        assert [item.object_key for item in carried] == [_BUNDLE_ID]
        stored = objects.load(
            namespace.namespace,
            _BUNDLE_ID,
            expected_class=namespace.sensitivity,
            max_supported_version=namespace.schema_version,
        )
        assert stored is not None
        assert stored.payload == base64.b64decode(carried[0].payload_b64)


def test_a_structured_export_does_not_carry_evidence_bundles(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        _StoredBundleRepository(objects=secure_object_repository_for_active_bucket()).save(
            _StoredBundle(bundle_id=_BUNDLE_ID, manifest_version=1, work_unit_id=_WORK_UNIT_ID, notes="synthetic")
        )
        material = collect_profile_custody_carry(
            bucket_id=profile.bucket_id,
            profile=StorageCustodyProfile.STRUCTURED,
            profile_decode_context=operation.profile_decode_context(),
            operation=operation,
        )
        assert all(
            item.namespace != APPLICATION_EVIDENCE_BUNDLE_NAMESPACE.namespace for item in material.carried_objects
        )
